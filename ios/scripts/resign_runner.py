#!/usr/bin/env python3
"""Official Apple toolchain (xcodebuild + devicectl) 7-day wireless auto-resign runner.

Runs natively under Python so launchd-triggered runs avoid macOS TCC restrictions
on /bin/zsh reading iCloud Drive files, and keeps DerivedData outside iCloud Drive.
Preserves HealthKit entitlements, Keychain Bearer token, and app cache in-place.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import plistlib
import subprocess
import sys
import time
from datetime import datetime, timezone
from pathlib import Path

ROOT_DIR = Path(__file__).resolve().parent.parent.parent
IOS_DIR = Path(__file__).resolve().parent.parent
APP_DIR = IOS_DIR / "PersonOS"
PROJ = APP_DIR / "PersonOS.xcodeproj"
ENV_FILE = IOS_DIR / ".local_signing.env"
STAMP_FILE = IOS_DIR / ".last_ios_resign"
UI_VERIFY_STAMP = ROOT_DIR / "hub" / "data" / "ui_test_runs" / ".ios_ui_verified.json"
DEVICES_JSON = Path("/tmp/personos_ios_devices.json")
DERIVED_DIR = Path.home() / "Library" / "Caches" / "PersonOS" / "DerivedData"

REQUIRED_IOS_SCREENSHOTS = (
    "ios_01_chat_welcome.png",
    "ios_02_chat_active.png",
    "ios_03_quote_sheet.png",
    "ios_04_midrun_queue.png",
    "ios_05_subagent_card.png",
    "ios_06_subagent_sheet.png",
    "ios_07_model_sheet.png",
    "ios_08_history_sheet.png",
    "ios_09_today.png",
    "ios_10_body.png",
    "ios_11_finance_overview.png",
    "ios_11b_finance_investing.png",
    "ios_12_finance_cashflow.png",
    "ios_12b_balance_sheet.png",
    "ios_13_system.png",
)

# Bounded subprocesses so a hung xcodebuild (e.g. waiting for the phone to unlock) can't block later runs.
DEVICE_LIST_TIMEOUT_SEC = 25
BUILD_TIMEOUT_SEC = 30 * 60
INSTALL_TIMEOUT_SEC = 10 * 60
# Free-provisioning profiles last 7 days: renew within 48h of actual expiry and warn after 5 days.
RENEW_BEFORE_EXPIRY_HOURS = 48
WARN_AFTER_DAYS = 5
AUTH_FAILURE_MARKERS = (
    "no accounts",
    "session has expired",
    "sign in with your apple id",
    "authentication failed",
    "unable to log in with account",
)


def compute_ios_tree_hash() -> str:
    h = hashlib.sha256()
    for rel in ("ios/PersonOS/Sources", "ios/PersonOS/Widget", "ios/PersonOS/UITests"):
        base = ROOT_DIR / rel
        if not base.exists():
            continue
        for p in sorted(base.rglob("*.swift")):
            h.update(str(p.relative_to(ROOT_DIR)).encode("utf-8"))
            h.update(b"\0")
            h.update(p.read_bytes())
            h.update(b"\0")
    for extra in (
        "ios/PersonOS/Info.plist",
        "ios/PersonOS/project.yml",
        "ios/PersonOS/PersonOS.xcodeproj/project.pbxproj",
        "scripts/ui_test_hub.py",
        "hub/server.py",
        "hub/finance.py",
        "hub/harness.py",
        "hub/subagents.py",
        "hub/a2a.py",
        "hub/herdr_driver.py",
        "hub/memory.py",
    ):
        ep = ROOT_DIR / extra
        if ep.exists():
            h.update(extra.encode("utf-8"))
            h.update(b"\0")
            h.update(ep.read_bytes())
            h.update(b"\0")
    return h.hexdigest()


def check_ui_verification_gate() -> tuple[bool, str]:
    if not UI_VERIFY_STAMP.exists():
        return False, "未找到 iOS 模拟器 UI 截图验收记录，请先运行 ./scripts/check.sh --premerge 并逐张核查截图后再安装到真机。"
    try:
        data = json.loads(UI_VERIFY_STAMP.read_text(encoding="utf-8"))
    except Exception:
        return False, "UI 验收记录损坏，请重新运行 ./scripts/check.sh --premerge。"
    cur_hash = compute_ios_tree_hash()
    if data.get("ios_tree_hash") != cur_hash:
        return False, "当前 ios/、工程文件或后端契约自上次模拟器 UI 测试后已有修改！请先运行 ./scripts/check.sh --premerge 并逐张查看最新截图，确认无界面 bug 后再装机。"
    shots = set(data.get("screenshots") or [])
    missing = [s for s in REQUIRED_IOS_SCREENSHOTS if s not in shots]
    if missing:
        return False, f"上次 UI 测试缺少必需截图（{', '.join(missing[:4])}），请重新运行 ./scripts/check.sh --premerge。"
    return True, f"UI 验收通过（{len(shots)} 张必需截图齐备，验证于 {data.get('verified_at')}）"


def notify(title: str, msg: str) -> None:
    try:
        safe_title = title.replace('"', '\\"')
        safe_msg = msg.replace('"', '\\"')
        subprocess.run(
            ["osascript", "-e", f'display notification "{safe_msg}" with title "{safe_title}"'],
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            timeout=5,
        )
    except Exception:
        pass


def load_env_file(path: Path) -> dict[str, str]:
    out: dict[str, str] = {}
    if not path.exists():
        return out
    for raw in path.read_text(encoding="utf-8").splitlines():
        line = raw.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, val = line.split("=", 1)
        out[key.strip()] = val.strip().strip('"').strip("'")
    return out


def read_stamp(path: Path) -> tuple[int, str | None]:
    """Stamp format: line 1 = epoch of last successful install, optional line 2 = profile ExpirationDate."""
    if not path.exists():
        return 0, None
    try:
        lines = path.read_text(encoding="utf-8").strip().splitlines()
        epoch = int(lines[0].strip()) if lines else 0
        expiry = lines[1].strip() if len(lines) > 1 and lines[1].strip() else None
        return epoch, expiry
    except (OSError, ValueError):
        return 0, None


def parse_expiry(raw: str | None) -> datetime | None:
    if not raw:
        return None
    local_tz = datetime.now().astimezone().tzinfo
    for fmt in ("%Y-%m-%d %H:%M", "%Y-%m-%dT%H:%M:%S%z", "%Y-%m-%d %H:%M:%S"):
        try:
            dt = datetime.strptime(raw.strip(), fmt)
            return dt if dt.tzinfo else dt.replace(tzinfo=local_tz)
        except ValueError:
            continue
    try:
        dt = datetime.fromisoformat(raw.strip().replace("Z", "+00:00"))
        return dt if dt.tzinfo else dt.replace(tzinfo=local_tz)
    except ValueError:
        return None


def hours_until_expiry(last_expiry: str | None, now: datetime | None = None) -> float | None:
    exp = parse_expiry(last_expiry)
    if exp is None:
        return None
    cur = now or datetime.now().astimezone()
    return (exp - cur).total_seconds() / 3600.0


def read_profile_expiry(app_path: Path) -> datetime | None:
    """Parse ExpirationDate from the built app's embedded.mobileprovision (None if unavailable)."""
    profile = app_path / "embedded.mobileprovision"
    if not profile.is_file():
        return None
    try:
        res = subprocess.run(
            ["security", "cms", "-D", "-i", str(profile)],
            capture_output=True,
            timeout=15,
        )
        if res.returncode != 0:
            return None
        exp = plistlib.loads(res.stdout).get("ExpirationDate")
    except Exception:
        return None
    if not isinstance(exp, datetime):
        return None
    return exp if exp.tzinfo else exp.replace(tzinfo=timezone.utc)


def fmt_local(dt: datetime) -> str:
    return dt.astimezone().strftime("%Y-%m-%d %H:%M")


def find_online_iphone(wanted: str) -> tuple[str, str, str] | None:
    try:
        res = subprocess.run(
            ["xcrun", "devicectl", "list", "devices", "--json-output", str(DEVICES_JSON)],
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            timeout=DEVICE_LIST_TIMEOUT_SEC,
        )
    except subprocess.TimeoutExpired as exc:
        raise RuntimeError(f"xcrun devicectl 列设备超时（>{DEVICE_LIST_TIMEOUT_SEC}s）。") from exc
    if res.returncode != 0 or not DEVICES_JSON.exists():
        raise RuntimeError("xcrun devicectl 不可用，请确认已安装 Xcode 且 xcode-select 指向 Xcode.app。")
    data = json.loads(DEVICES_JSON.read_text(encoding="utf-8"))
    for d in data.get("result", {}).get("devices", []):
        hw = d.get("hardwareProperties") or {}
        conn = d.get("connectionProperties") or {}
        dev = d.get("deviceProperties") or {}
        if hw.get("platform") != "iOS":
            continue
        identifier = d.get("identifier") or ""
        udid = hw.get("udid") or ""
        name = dev.get("name") or "iPhone"
        tunnel = conn.get("tunnelState") or ""
        paired = conn.get("pairingState") or ""
        transport = conn.get("transportType") or ""
        if wanted != "AUTO" and wanted not in (identifier, udid, name):
            continue
        if paired == "paired" and (transport in ("wired", "localNetwork") or tunnel in ("connected", "available")):
            return identifier, udid, name
    return None


def run_xcodebuild(build_cmd: list[str]) -> tuple[int, bool]:
    """Run xcodebuild, streaming output while detecting Apple ID sign-in expiry markers."""
    auth_expired = False
    proc = subprocess.Popen(
        build_cmd,
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        text=True,
        errors="replace",
    )
    deadline = time.monotonic() + BUILD_TIMEOUT_SEC
    try:
        assert proc.stdout is not None
        for line in proc.stdout:
            sys.stdout.write(line)
            sys.stdout.flush()
            low = line.lower()
            if any(m in low for m in AUTH_FAILURE_MARKERS):
                auth_expired = True
            if time.monotonic() > deadline:
                proc.kill()
                raise subprocess.TimeoutExpired(build_cmd, BUILD_TIMEOUT_SEC)
        rc = proc.wait(timeout=max(1.0, deadline - time.monotonic()))
        return rc, auth_expired
    except subprocess.TimeoutExpired:
        proc.kill()
        raise


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="PersonOS iOS 7-day wireless auto-resign runner.")
    parser.add_argument("--force", action="store_true", help="Ignore MIN_INTERVAL_DAYS and build/install now.")
    parser.add_argument("--skip-ui-check", action="store_true", help="Emergency bypass for UI screenshot verification gate (human only).")
    args = parser.parse_args(argv)

    if not PROJ.is_dir():
        print(f"[personos-ios] 未找到 Xcode 工程：{PROJ}（请先运行 zsh ios/scripts/bootstrap_xcode.sh）", file=sys.stderr)
        return 1

    if args.force and not args.skip_ui_check:
        ok, msg = check_ui_verification_gate()
        if not ok:
            print(f"[personos-ios] ✗ 交付门禁拦截：{msg}", file=sys.stderr)
            return 2
        print(f"[personos-ios] ✓ {msg}", flush=True)

    cfg = load_env_file(ENV_FILE)
    team = cfg.get("DEVELOPMENT_TEAM") or os.environ.get("DEVELOPMENT_TEAM") or ""
    wanted_device = cfg.get("DEVICE_UDID") or "AUTO"
    min_days = int(cfg.get("MIN_INTERVAL_DAYS") or "4")

    now_epoch = int(time.time())
    last_epoch, last_expiry = read_stamp(STAMP_FILE)
    age_days = (now_epoch - last_epoch) // 86400 if last_epoch > 0 else 999
    remaining_hours = hours_until_expiry(last_expiry)
    expiry_urgent = remaining_hours is None or remaining_hours <= RENEW_BEFORE_EXPIRY_HOURS

    if not args.force and last_epoch > 0 and age_days < min_days and not expiry_urgent:
        print(
            f"[personos-ios] 距上次续签 {age_days} 天（阈值 {min_days} 天），距到期还有 {remaining_hours:.1f}h，跳过。"
        )
        return 0

    def fail(reason: str, code: int = 1, urgent_notify: bool = False) -> int:
        print(f"[personos-ios] {reason}", file=sys.stderr, flush=True)
        if urgent_notify or last_epoch == 0 or age_days >= WARN_AFTER_DAYS or expiry_urgent:
            since = "尚无成功续签记录" if last_epoch == 0 else f"已 {age_days} 天未成功续签"
            expiry_hint = f"，签名到期 {last_expiry}" if last_expiry else ""
            notify("PersonOS iOS 续签失败", f"{since}{expiry_hint}：{reason[:96]}")
        return code

    try:
        found = find_online_iphone(wanted_device)
    except RuntimeError as exc:
        return fail(str(exc))

    if found is None:
        print("[personos-ios] 当前未在局域网/USB 检测到在线的配对 iPhone，稍后重试。")
        if last_epoch > 0 and (age_days >= WARN_AFTER_DAYS or expiry_urgent):
            expiry_hint = f"（签名到期 {last_expiry}）" if last_expiry else ""
            notify("PersonOS iOS 即将到期", f"已 {age_days} 天未完成自动续签{expiry_hint}，请把 iPhone 连到同一 Wi-Fi 并解锁一次。")
        return 0

    core_id, hw_udid, dev_name = found
    dest_id = hw_udid or core_id
    print(f"[personos-ios] 检测到在线设备：{dev_name} ({dest_id})，开始 Release 优化编译与无线续签...", flush=True)

    DERIVED_DIR.mkdir(parents=True, exist_ok=True)
    build_cmd = [
        "xcodebuild",
        "-project",
        str(PROJ),
        "-scheme",
        "PersonOS",
        "-configuration",
        "Release",
        "-destination",
        f"id={dest_id}",
        "-derivedDataPath",
        str(DERIVED_DIR),
        "-allowProvisioningUpdates",
        "-allowProvisioningDeviceRegistration",
    ]
    if team:
        build_cmd.append(f"DEVELOPMENT_TEAM={team}")

    try:
        rc, auth_expired = run_xcodebuild(build_cmd)
    except subprocess.TimeoutExpired:
        return fail(f"xcodebuild 超时（>{BUILD_TIMEOUT_SEC // 60} 分钟），可能在等待 iPhone 解锁或签名授权")
    if rc != 0:
        if auth_expired:
            return fail(
                "Xcode Apple ID 登录已失效（No Accounts / 会话过期），请打开 Xcode → Settings → Accounts 重新登录后重试",
                rc,
                urgent_notify=True,
            )
        return fail(f"xcodebuild 失败（exit {rc}）", rc)

    app_path = DERIVED_DIR / "Build" / "Products" / "Release-iphoneos" / "PersonOS.app"
    if not app_path.is_dir():
        return fail(f"构建产物未找到：{app_path}")

    print(f"[personos-ios] 正在无线安装覆盖到 {dev_name}（保留本地缓存、钥匙串与 HealthKit 权限）...", flush=True)
    try:
        install_res = subprocess.run(
            ["xcrun", "devicectl", "device", "install", "app", "--device", core_id, str(app_path)],
            timeout=INSTALL_TIMEOUT_SEC,
        )
    except subprocess.TimeoutExpired:
        return fail(f"devicectl 安装超时（>{INSTALL_TIMEOUT_SEC // 60} 分钟）")
    if install_res.returncode != 0:
        return fail(f"devicectl 安装失败（exit {install_res.returncode}）", install_res.returncode)

    expiry = read_profile_expiry(app_path)
    expiry_txt = fmt_local(expiry) if expiry else ""
    STAMP_FILE.write_text(f"{now_epoch}\n{expiry_txt}\n", encoding="utf-8")
    stamp_human = datetime.now().strftime("%Y-%m-%d %H:%M")
    if expiry:
        print(f"[personos-ios] ✓ 续签与安装成功（{stamp_human}），描述文件到期：{expiry_txt}。", flush=True)
        notify("PersonOS iOS 续签成功", f"已无线刷新 {dev_name} 上的 PersonOS（Release），签名到期 {expiry_txt}。")
    else:
        print(f"[personos-ios] ✓ 续签与安装成功（{stamp_human}），未能读取描述文件到期时间。", flush=True)
        notify("PersonOS iOS 续签成功", f"已无线安装到 {dev_name}（未能读取签名到期时间）。")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
