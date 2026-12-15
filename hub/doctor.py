#!/usr/bin/env python3
"""Health and migration diagnostic check for personos (single-pass launchctl list cache)."""
from __future__ import annotations

import argparse
import json
import subprocess
import sys
import time
from pathlib import Path
from typing import Any, Callable

from aggregate import ROOT, build_brief, resolve_domain_path

LaunchdProbe = Callable[[str], "tuple[bool, int | None]"]

_LAUNCHD_LIST_CACHE: tuple[float, dict[str, int | None]] | None = None
_PROBE_TTL_SEC = 120.0


def _load_launchd_table() -> dict[str, int | None] | None:
    """Query ALL user LaunchAgents in one single `launchctl list` call (8x faster than 10x `launchctl print`)."""
    global _LAUNCHD_LIST_CACHE
    now_m = time.monotonic()
    if _LAUNCHD_LIST_CACHE and (now_m - _LAUNCHD_LIST_CACHE[0]) < _PROBE_TTL_SEC:
        return _LAUNCHD_LIST_CACHE[1]
    try:
        out = subprocess.run(["launchctl", "list"], capture_output=True, text=True, timeout=5, check=False)
    except (OSError, subprocess.TimeoutExpired):
        return None
    if out.returncode != 0:
        return None
    table: dict[str, int | None] = {}
    for line in (out.stdout or "").splitlines()[1:]:
        parts = line.split("\t")
        if len(parts) < 3:
            continue
        pid_s, status_s, label = parts[0].strip(), parts[1].strip(), parts[2].strip()
        try:
            code: int | None = int(status_s) if pid_s == "-" else 0
        except ValueError:
            code = None
        table[label] = code
    _LAUNCHD_LIST_CACHE = (now_m, table)
    return table


def probe_launchd(label: str) -> tuple[bool, int | None]:
    table = _load_launchd_table()
    if table is None:
        return True, None
    return (True, table[label]) if label in table else (False, None)


def check_launch_agents(personos_root: Path, home_dir: Path | None = None, probe: LaunchdProbe | None = None) -> list[tuple[str, str]]:
    if probe is None and home_dir is None:
        probe = probe_launchd
    la_dir = (home_dir or Path.home()) / "Library" / "LaunchAgents"
    try:
        if not la_dir.exists():
            return [("info", f"未读取到 {la_dir}（尚无 LaunchAgent）")]
    except OSError:
        return [("info", f"当前环境无权读取 {la_dir}，跳过本机 LaunchAgent 检查")]

    d = personos_root / "domains"
    targets = [
        ("com.personos.hub.plist", str(personos_root / "hub" / "server.py")),
        ("com.personos.heartbeat.plist", str(personos_root / "hub" / "heartbeat.py")),
        ("com.personos.routines.plist", str(personos_root / "routines" / "runner.py")),
        ("com.personos.ios-resign.plist", str(personos_root / "ios" / "scripts" / "resign_runner.py")),
        ("com.local.portfolio.dashboard.plist", str(d / "portfolio")),
        ("com.local.portfolio.refresh.plist", str(d / "portfolio")),
        ("com.local.portfolio.cleanup.plist", str(d / "portfolio")),
        ("com.local.portfolio.menubar.plist", str(d / "portfolio")),
        ("com.body-tracing.sync.plist", str(d / "body-tracing")),
        ("com.body-tracing.web.plist", str(d / "body-tracing")),
    ]
    findings: list[tuple[str, str]] = []
    for filename, expected in targets:
        plist = la_dir / filename
        try:
            if not plist.exists():
                continue
            content = plist.read_text(encoding="utf-8", errors="ignore")
        except OSError as exc:
            findings.append(("info", f"无法读取 {plist.name}: {exc}"))
            continue
        if expected not in content:
            findings.append(("error", f"LaunchAgent {filename} 仍指向旧路径，请运行 scripts/install-macos.sh 更新"))
        elif probe is None:
            findings.append(("ok", f"LaunchAgent {filename} 已指向新路径"))
        else:
            label = filename.removesuffix(".plist")
            loaded, last_exit = probe(label)
            if not loaded:
                findings.append(("warn", f"LaunchAgent {label} 已安装但没有加载，请运行 scripts/install-macos.sh 重新注册"))
            elif last_exit not in (None, 0):
                findings.append(("error", f"LaunchAgent {label} 最近一次运行失败（退出码 {last_exit}），查看 ~/Library/Logs 下对应日志"))
            else:
                findings.append(("ok", f"LaunchAgent {label} 路径正确，最近运行正常"))
    return findings


def check_antigravity_automations(personos_root: Path, home_dir: Path | None = None) -> list[tuple[str, str]]:
    sidecars_dir = (home_dir or Path.home()) / ".gemini" / "config" / "sidecars"
    try:
        if not sidecars_dir.exists():
            return []
    except OSError:
        return [("info", f"当前环境无权读取 {sidecars_dir}，跳过本机自动化路径检查")]

    legacy = ("com~apple~CloudDocs/body-tracing", "com~apple~CloudDocs/portfolio", "com~apple~CloudDocs/llm-wiki")
    expected_prefix = str(personos_root / "domains")
    findings: list[tuple[str, str]] = []
    for cfg in sorted(sidecars_dir.glob("*/sidecar.json")):
        try:
            content = cfg.read_text(encoding="utf-8", errors="ignore")
        except OSError as exc:
            findings.append(("info", f"无法读取自动化配置 {cfg.parent.name}: {exc}"))
            continue
        if any(m in content for m in legacy):
            findings.append(("error", f"Antigravity 自动化 {cfg.parent.name} 仍包含旧 iCloud 路径，请更新为 personos/domains/*"))
        elif expected_prefix in content:
            findings.append(("ok", f"Antigravity 自动化 {cfg.parent.name} 已指向新路径"))
    return findings


def check_routines(personos_root: Path, *, routines_status: dict[str, Any] | None = None) -> list[tuple[str, str]]:
    cfg_path = personos_root / "routines" / "config.json"
    if not cfg_path.exists():
        return [("info", "未检测到 routines/config.json（未启用例行任务模块）")]
    if str(personos_root) not in sys.path:
        sys.path.insert(0, str(personos_root))
    try:
        from routines import runner as routine_runner, scheduler as routine_scheduler
        from routines.tasks import get_handler
        cfg = json.loads(cfg_path.read_text(encoding="utf-8"))
    except Exception as exc:
        return [("error", f"routines 模块/配置加载失败：{exc}")]

    findings: list[tuple[str, str]] = []
    for r in cfg.get("routines") or []:
        rid = r.get("id") or "<unnamed>"
        ok, err = routine_scheduler.validate_schedule(r.get("schedule") or {})
        if not ok:
            findings.append(("error", f"routine/{rid} 排期配置无效：{err}"))
        if get_handler(str(r.get("handler") or rid)) is None:
            findings.append(("error", f"routine/{rid} 指向未知处理器：{r.get('handler') or rid}"))
    if findings:
        return findings

    data_dir = personos_root / "routines" / "data"
    st = routines_status or routine_runner.build_routines_status(config_path=cfg_path, data_dir=data_dir, runs_dir=data_dir / "runs")
    findings.append(("ok", f"routines 模块正常（已启用 {st['enabled_count']}/{st['total_count']}，当前待补跑 {st['due_count']}）"))
    for r in st.get("routines") or []:
        lr = r.get("latest_run") or {}
        if lr.get("status") == "error":
            findings.append(("warn", f"routine/{r['id']} 最近一次运行失败：{lr.get('summary')}"))
    return findings


def check_global_skills(home_dir: Path | None = None) -> list[tuple[str, str]]:
    skill = (home_dir or Path.home()) / ".agents" / "skills" / "strength-next-week" / "SKILL.md"
    try:
        if not skill.exists():
            return []
        content = skill.read_text(encoding="utf-8")
    except OSError:
        return [("info", "当前环境无权读取全局 ~/.agents/skills，跳过全局 Skill 路径检查")]
    if "力量训练记录" in content:
        return [("warn", f"全局 skill {skill} 仍指向已删除的旧目录「力量训练记录」，需更新到 personos/domains/body-tracing")]
    if "personos/domains/body-tracing" in content:
        return [("ok", f"全局 skill {skill.parent.name} 已指向新路径")]
    return []


def collect_system_checks(brief: dict[str, Any], *, routines_status: dict[str, Any] | None = None) -> list[tuple[str, str]]:
    """Shared system check list used by both CLI doctor and Hub `/api/state`."""
    checks: list[tuple[str, str]] = []
    for dom_id, info in (brief.get("domains") or {}).items():
        status = info.get("status")
        if status == "ok":
            checks.append(("ok", f"domain/{dom_id} ({info['path']}) 正常，age={info.get('age_hours')}h"))
        elif status == "missing":
            checks.append(("error", f"domain/{dom_id} 目录缺失：{info['path']}"))
            legacy = ROOT.parent / Path(info["path"]).name
            if legacy.exists():
                checks.append(("info", f"检测到旧路径目录尚在上级位置：{legacy.name}（待迁入 {info['path']}）"))
        else:
            checks.append(("warn", f"domain/{dom_id} 降级：{info.get('reason') or '; '.join(info.get('issues') or [])}"))
        dom_path = resolve_domain_path(info["path"])
        if dom_path.exists() and not (dom_path / ".git").exists():
            checks.append(("warn", f"domain/{dom_id} 未检测到独立 .git 目录"))

    wiki_dir, port_dir = ROOT / "domains" / "llm-wiki", ROOT / "domains" / "portfolio"
    if wiki_dir.exists() and port_dir.exists():
        ok_sib = (wiki_dir.parent / "portfolio").resolve() == port_dir.resolve()
        checks.append(("ok", "llm-wiki -> ../portfolio 兄弟相对路径契约有效") if ok_sib else ("error", "llm-wiki 与 portfolio 不再为兄弟目录"))

    checks.extend(check_routines(ROOT, routines_status=routines_status))
    checks.extend(check_launch_agents(ROOT))
    checks.extend(check_antigravity_automations(ROOT))
    checks.extend(check_global_skills())
    return checks


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Inspect personos domains, snapshots, and local bindings.")
    parser.add_argument("--json", action="store_true")
    args = parser.parse_args(argv)
    checks = collect_system_checks(build_brief())
    errors = [m for lvl, m in checks if lvl == "error"]
    warns = [m for lvl, m in checks if lvl == "warn"]
    if args.json:
        print(json.dumps({"root": str(ROOT), "ok": not errors, "errors": errors, "warnings": warns, "checks": [{"level": l, "message": m} for l, m in checks]}, ensure_ascii=False, indent=2))
    else:
        print(f"personos doctor · {ROOT}")
        tags = {"ok": "[OK]  ", "warn": "[WARN]", "error": "[ERR] ", "info": "[INFO]"}
        for lvl, msg in checks:
            print(f"  {tags.get(lvl, '[INFO]')} {msg}")
        print(f"Summary: {len(errors)} error(s), {len(warns)} warning(s)")
    return 1 if errors else 0


if __name__ == "__main__":
    raise SystemExit(main())
