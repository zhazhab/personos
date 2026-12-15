#!/usr/bin/env python3
"""Proactive silent-unless-urgent heartbeat daemon for personos."""
from __future__ import annotations

import argparse
import hashlib
import json
import subprocess
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

HUB_DIR = Path(__file__).resolve().parent
if str(HUB_DIR) not in sys.path:
    sys.path.insert(0, str(HUB_DIR))

import aggregate  # noqa: E402
import common  # noqa: E402
import notify  # noqa: E402
import server  # noqa: E402

is_quiet_hours = notify.is_quiet_hours
send_macos_notification = notify.send_macos_notification


def collect_urgent_notifications(state: dict[str, Any]) -> list[dict[str, str]]:
    """Extract only high-signal notifications worth interrupting the user for."""
    alerts: list[dict[str, str]] = []
    for a in (state.get("cashflow") or {}).get("alerts") or []:
        if a.get("severity") == "high":
            alerts.append({"key": f"cf:{a.get('id') or a.get('title')}", "title": "PersonOS · 账单高危预警", "body": f"{a.get('title')}（打开 :8790 账单监控查看）"})

    body = state.get("body") or {}
    rd = body.get("readiness") or {}
    if rd.get("level") == "red" and (rd.get("data_lag_days") or 0) <= 1:
        alerts.append({"key": f"body:red:{body.get('as_of_date')}", "title": f"PersonOS · 今日训练红灯 ({rd.get('recommendation')})", "body": (rd.get("reasons") or ["恢复指标受压"])[0]})

    for c in (state.get("investing") or {}).get("companies") or []:
        d = c.get("days_to_review")
        if d is not None and d <= 3:
            tag = f"还有 {d} 天" if d >= 0 else f"已逾期 {abs(d)} 天"
            alerts.append({"key": f"inv:review:{c.get('slug')}:{c.get('next_review')}", "title": f"PersonOS · 投资复核临近 ({c.get('company')})", "body": f"计划复核日 {c.get('next_review')}（{tag}）"})

    led = (state.get("portfolio") or {}).get("ledger") or {}
    if (led.get("conflictsCount") or 0) > 0:
        alerts.append({"key": f"port:conflicts:{led.get('contentHash')}", "title": "PersonOS · 资产账本存在冲突", "body": f"检测到 {led['conflictsCount']} 条账本事件冲突，请按需打开 Portfolio 看板或运行 CLI 裁决。"})

    sys_info = state.get("system") or {}
    if (sys_info.get("error_count") or 0) > 0:
        alerts.append({"key": f"sys:errors:{sys_info.get('error_count')}", "title": "PersonOS · 系统体检异常", "body": f"doctor 检出 {sys_info['error_count']} 项错误，请查看 :8790 系统神经。"})
    return alerts


def filter_unnotified(alerts: list[dict[str, str]], seen: dict[str, str], now: datetime, cooldown_hours: float = 24.0) -> list[dict[str, str]]:
    fresh: list[dict[str, str]] = []
    for a in alerts:
        fp = hashlib.sha256(f"{a['key']}|{a['body']}".encode("utf-8")).hexdigest()[:16]
        prev_dt = aggregate.parse_iso_dt(seen.get(fp))
        if prev_dt and (now - prev_dt) < timedelta(hours=cooldown_hours):
            continue
        fresh.append({**a, "fp": fp})
    return fresh


def run_cashflow_sync(*, offline: bool = False) -> None:
    sync_script = aggregate.ROOT / "domains" / "cashflow" / "core" / "sync.py"
    if not sync_script.exists():
        return
    cmd = [sys.executable, str(sync_script), *(["--offline"] if offline else [])]
    try:
        subprocess.run(cmd, cwd=str(sync_script.parent.parent), stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=45, check=False)
    except Exception:
        pass


run_cashflow_offline_sync = run_cashflow_sync


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Run PersonOS proactive silent heartbeat.")
    parser.add_argument("--dry-run", action="store_true")
    parser.add_argument("--ignore-quiet-hours", action="store_true")
    parser.add_argument("--offline", action="store_true")
    args = parser.parse_args(argv)

    run_cashflow_sync(offline=args.offline)
    state = server.build_state_payload(write_brief=True)
    now = common.now_utc()
    host = state.get("host") or aggregate.safe_hostname()
    mem_path = aggregate.DATA_DIR / f"heartbeat_state--{host}.json"
    seen: dict[str, str] = {}
    if mem_path.exists():
        try:
            loaded = json.loads(mem_path.read_text(encoding="utf-8"))
            if isinstance(loaded, dict) and isinstance(loaded.get("seen"), dict):
                seen = loaded["seen"]
        except (OSError, json.JSONDecodeError):
            pass

    all_urgent = collect_urgent_notifications(state)
    to_notify = filter_unnotified(all_urgent, seen, now)
    quiet = is_quiet_hours(now.astimezone()) and not args.ignore_quiet_hours

    sent = 0
    if not args.dry_run and not quiet:
        for item in to_notify[:3]:
            if send_macos_notification(item["title"], item["body"]):
                seen[item["fp"]] = now.isoformat()
                sent += 1
        pruned = {k: v for k, v in seen.items() if (dt := aggregate.parse_iso_dt(v)) and (now - dt) < timedelta(days=7)}
        aggregate.write_atomic(mem_path, {"updated_at": now.isoformat(), "seen": pruned})

    print(f"heartbeat ok: host={host} urgent={len(all_urgent)} fresh={len(to_notify)} sent={sent} quiet={quiet}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
