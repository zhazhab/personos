#!/usr/bin/env python3
"""Local Herdr terminal multiplexer driver for PersonOS multi-agent orchestration (hc + legacy, GUI space linkage)."""
from __future__ import annotations

import json
import os
import re
import secrets
import shutil
import subprocess
import threading
import time
from pathlib import Path
from typing import Any

import aggregate
import common
import harness

MANAGED_WORKSPACE_LABEL = "personos-agents"
_STATUS_TTL_SEC = 8.0
_STATUS_LOCK = threading.Lock()
_STATUS_CACHE: tuple[float, dict[str, Any]] | None = None
_REGISTRY_LOCK = threading.Lock()
_REGISTRY_CACHE: tuple[str, int, int, dict[str, Any]] | None = None

_SAFE_AGENT_NAME_RE = re.compile(r"^[a-z][a-z0-9_-]{0,31}$")
_PANE_ID_RE = re.compile(r"^(?:w[0-9]+:p[0-9]+|(?:[a-zA-Z0-9._-]+/)?t[0-9a-z]+)$")
_STATUS_KV_RE = re.compile(r"^\s+([a-zA-Z0-9_]+)\s*:\s*(.+?)\s*$")
_HC_BINARY_NAMES = ("hc", "herdr-core")
_NOT_FOUND_TOKS = ("not_found", "not found", "no such", "unknown", "does not exist", "finished", "closed")
_AGENT_KIND_ALIASES = {"antigravity": "agy", "agy": "agy", "claude": "claude", "claude-code": "claude", "claude code": "claude", "codex": "codex"}

_now_iso = common.now_iso


def managed_registry_path() -> Path:
    return aggregate.DATA_DIR / f"herdr-managed--{aggregate.safe_hostname()}.json"


def _is_disabled() -> bool:
    return os.environ.get("PERSONOS_HERDR_DISABLE", "").strip().lower() in ("1", "true", "yes")


def _find_binary_ignoring_disable() -> str | None:
    if env_bin := (os.environ.get("HERDR_BIN_PATH") or "").strip():
        p = Path(env_bin).expanduser()
        if p.is_file() and os.access(str(p), os.X_OK):
            return str(p)
    sp = harness._expanded_search_path()
    for name in ("hc", "herdr-core", "herdr"):
        if found := shutil.which(name, path=sp):
            return found
        cand = Path.home() / ".local" / "bin" / name
        if cand.is_file() and os.access(str(cand), os.X_OK):
            return str(cand)
    return None


def resolve_herdr_binary() -> str | None:
    return None if _is_disabled() else _find_binary_ignoring_disable()


def cli_mode(binary: str | None = None) -> str:
    b = binary if binary is not None else resolve_herdr_binary()
    return "hc" if (b and Path(b).name.lower() in _HC_BINARY_NAMES) else "legacy"


def _load_registry_unlocked() -> dict[str, Any]:
    global _REGISTRY_CACHE
    path = managed_registry_path()
    try:
        st = path.stat()
    except OSError:
        return {"workspace_id": "", "panes": {}}
    key = str(path)
    if _REGISTRY_CACHE and _REGISTRY_CACHE[:3] == (key, st.st_mtime_ns, st.st_size):
        reg = _REGISTRY_CACHE[3]
        return {"workspace_id": reg["workspace_id"], "panes": dict(reg["panes"])}
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
        if isinstance(raw, dict):
            panes = raw.get("panes")
            reg = {"workspace_id": str(raw.get("workspace_id") or ""), "panes": dict(panes) if isinstance(panes, dict) else {}}
            _REGISTRY_CACHE = (key, st.st_mtime_ns, st.st_size, reg)
            return {"workspace_id": reg["workspace_id"], "panes": dict(reg["panes"])}
    except Exception:
        pass
    return {"workspace_id": "", "panes": {}}


def _save_registry_unlocked(reg: dict[str, Any]) -> None:
    global _REGISTRY_CACHE
    path = managed_registry_path()
    common.write_atomic_json(path, reg)
    try:
        st = path.stat()
        _REGISTRY_CACHE = (str(path), st.st_mtime_ns, st.st_size, {"workspace_id": str(reg.get("workspace_id") or ""), "panes": dict(reg.get("panes") or {})})
    except OSError:
        _REGISTRY_CACHE = None


def get_managed_panes() -> dict[str, dict[str, Any]]:
    with _REGISTRY_LOCK:
        return dict(_load_registry_unlocked().get("panes") or {})


def _clean_target(target: str) -> str | None:
    c = (target or "").strip()
    if c.startswith("herdr:"):
        c = c[6:]
    return c if (c and not c.startswith("-")) else None


def resolve_managed_pane_id(target: str) -> str | None:
    clean = _clean_target(target)
    if not clean:
        return None
    with _REGISTRY_LOCK:
        panes = _load_registry_unlocked().get("panes") or {}
        if clean in panes:
            return clean
        return next((pid for pid, m in panes.items() if isinstance(m, dict) and str(m.get("name") or "") == clean), None)


def is_managed_pane(pane_id: str) -> bool:
    clean = _clean_target(pane_id)
    if not clean:
        return False
    with _REGISTRY_LOCK:
        return clean in (_load_registry_unlocked().get("panes") or {})


def is_managed_target(target: str) -> bool:
    return resolve_managed_pane_id(target) is not None


def _register_managed_pane(pane_id: str, info: dict[str, Any], *, workspace_id: str = "") -> None:
    with _REGISTRY_LOCK:
        reg = _load_registry_unlocked()
        if workspace_id:
            reg["workspace_id"] = workspace_id
        panes = reg.setdefault("panes", {})
        panes[pane_id] = {**info, "pane_id": pane_id, "updated_at": _now_iso()}
        if len(panes) > 120:
            for old_pid, _ in sorted(panes.items(), key=lambda kv: str(kv[1].get("created_at") or ""))[: len(panes) - 120]:
                panes.pop(old_pid, None)
        _save_registry_unlocked(reg)


def _unregister_managed_pane(pane_id: str) -> None:
    with _REGISTRY_LOCK:
        reg = _load_registry_unlocked()
        if pane_id in reg.setdefault("panes", {}):
            reg["panes"].pop(pane_id, None)
            _save_registry_unlocked(reg)


def _run_herdr(args: list[str], *, timeout: float = 10.0) -> tuple[int, str, str]:
    binary = resolve_herdr_binary()
    if not binary:
        return 127, "", "herdr_not_installed"
    try:
        proc = subprocess.run([binary, *args], capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=timeout, env=harness.build_subprocess_env(), check=False)
        return proc.returncode, proc.stdout or "", proc.stderr or ""
    except subprocess.TimeoutExpired:
        return 124, "", f"herdr command timed out after {timeout}s"
    except OSError as exc:
        return 126, "", str(exc)


def _parse_herdr_error(stderr: str, stdout: str, rc: int) -> str:
    raw = (stderr or stdout or "").strip()
    if not raw:
        return f"herdr exited with code {rc}"
    if raw.startswith("{"):
        try:
            obj = json.loads(raw)
            if isinstance(obj, dict):
                err = obj.get("error")
                if isinstance(err, dict):
                    return f"{str(err.get('code') or '').strip()}: {str(err.get('message') or '').strip()}".strip(": ") or raw[:300]
                if isinstance(err, str) and err:
                    return err[:300]
                if obj.get("message"):
                    return str(obj["message"])[:300]
        except Exception:
            pass
    return raw.splitlines()[0][:300]


def _run_herdr_json(args: list[str], *, timeout: float = 10.0) -> tuple[dict[str, Any] | None, str | None]:
    rc, out, err = _run_herdr(args, timeout=timeout)
    if rc != 0:
        return None, _parse_herdr_error(err, out, rc)
    text = out.strip()
    if not text:
        return {}, None
    try:
        parsed = json.loads(text)
        return (parsed, None) if isinstance(parsed, dict) else ({"result": parsed}, None)
    except json.JSONDecodeError:
        return {"text": text}, None


def _herdr_gui_space_enabled() -> bool:
    if os.environ.get("PERSONOS_HERDR_GUI_SPACE", "1").strip().lower() in ("0", "false", "no"):
        return False
    if os.environ.get("HERDR_BIN_PATH") and not os.environ.get("HERDR_APP_BIN_PATH"):
        return False
    return True


def _resolve_herdr_app_binary() -> str | None:
    if env_bin := (os.environ.get("HERDR_APP_BIN_PATH") or "").strip():
        p = Path(env_bin).expanduser()
        return str(p) if (p.is_file() and os.access(str(p), os.X_OK)) else None
    if found := shutil.which("herdr-app", path=harness._expanded_search_path()):
        return found
    for cand in (
        Path.home() / ".local" / "bin" / "herdr-app",
        Path.home() / "Applications" / "Herdr.app" / "Contents" / "MacOS" / "Herdr",
        Path("/Applications/Herdr.app/Contents/MacOS/Herdr"),
    ):
        if cand.is_file() and os.access(str(cand), os.X_OK):
            return str(cand)
    return None


def _find_gui_space_id(spaces_data: Any) -> str:
    spaces = spaces_data.get("spaces") if isinstance(spaces_data, dict) else (spaces_data if isinstance(spaces_data, list) else [])
    for sp in spaces or []:
        if isinstance(sp, dict) and str(sp.get("name") or "").strip() == MANAGED_WORKSPACE_LABEL and sp.get("id"):
            return str(sp["id"]).strip()
    return ""


def format_subagent_tab_label(label: str, *, permission_mode: str = "", task_id: str = "") -> str:
    """Format a compact, scannable Herdr GUI tab/pane label like `[写] 修复Herdr挂载 · 5a39`."""
    clean = re.sub(r"\s+", " ", (label or "").strip())
    mode = (permission_mode or "").strip().lower()
    mode_tag = "写" if mode == "workspace_write" else ("读" if mode else "")
    short_id = ""
    tid = (task_id or "").strip()
    if tid:
        tail = tid.rsplit("_", 1)[-1]
        if len(tail) >= 4:
            short_id = tail[-4:].lower()
    prefix = f"[{mode_tag}] " if mode_tag and not clean.startswith(f"[{mode_tag}]") else ""
    suffix = f" · {short_id}" if short_id and short_id not in clean.lower() else ""
    max_body = max(8, 36 - len(prefix) - len(suffix))
    body = (clean or "PersonOS 子任务")[:max_body].rstrip()
    return f"{prefix}{body}{suffix}"[:40]


def _ensure_herdr_gui_space(*, cwd: Path | str | None = None) -> str:
    """Best-effort bind `hc` subagents to a dedicated `personos-agents` Space in Herdr GUI (never steals focus)."""
    if not _herdr_gui_space_enabled():
        return ""
    app_bin = _resolve_herdr_app_binary()
    if not app_bin:
        return ""
    env = harness.build_subprocess_env()
    try:
        r = subprocess.run([app_bin, "ls"], capture_output=True, text=True, timeout=2.5, env=env, check=False)
        if r.returncode != 0 or not r.stdout.strip():
            return ""
        if sid := _find_gui_space_id(json.loads(r.stdout)):
            return sid
        payload: dict[str, Any] = {"name": MANAGED_WORKSPACE_LABEL, "tab": "常驻", "focus": False}
        if cwd is not None and str(cwd).strip():
            try:
                cwd_path = Path(cwd).expanduser()
                if cwd_path.is_dir():
                    payload["folder"] = str(cwd_path)
            except OSError:
                pass
        cr = subprocess.run(
            [app_bin, "do", "space.new", json.dumps(payload, ensure_ascii=False)],
            capture_output=True, text=True, timeout=3.0, env=env, check=False,
        )
        if cr.returncode == 0 and cr.stdout.strip():
            cd = json.loads(cr.stdout)
            if isinstance(cd, dict):
                sp_val = cd.get("space")
                sid = str((sp_val.get("id") if isinstance(sp_val, dict) else sp_val) or cd.get("space_id") or cd.get("id") or "").strip()
                if sid:
                    return sid
        if cr.returncode == 0:
            r2 = subprocess.run([app_bin, "ls"], capture_output=True, text=True, timeout=2.5, env=env, check=False)
            if r2.returncode == 0 and r2.stdout.strip():
                return _find_gui_space_id(json.loads(r2.stdout))
    except Exception:
        pass
    return ""


def _label_herdr_gui_terminal(address: str, space_id: str, display_label: str) -> str:
    """Best-effort name both the adopted Herdr GUI tab and pane for an `hc` subagent (never steals focus)."""
    if not (address and space_id and display_label and _herdr_gui_space_enabled()):
        return ""
    app_bin = _resolve_herdr_app_binary()
    if not app_bin:
        return ""
    env = harness.build_subprocess_env()
    tab_id = pane_id = ""
    try:
        for attempt in range(3):
            r = subprocess.run([app_bin, "ls"], capture_output=True, text=True, timeout=2.0, env=env, check=False)
            if r.returncode == 0 and r.stdout.strip():
                data = json.loads(r.stdout)
                spaces = data.get("spaces") if isinstance(data, dict) else (data if isinstance(data, list) else [])
                for sp in spaces or []:
                    if not isinstance(sp, dict) or str(sp.get("id") or "").strip() != space_id:
                        continue
                    for tb in sp.get("tabs") or []:
                        if not isinstance(tb, dict):
                            continue
                        for tm in tb.get("terminals") or []:
                            if isinstance(tm, dict) and str(tm.get("terminal") or "").strip() == address:
                                tab_id = str(tb.get("id") or "").strip()
                                pane_id = str(tm.get("pane") or "").strip()
                                break
                        if tab_id:
                            break
                    if tab_id:
                        break
            if tab_id:
                break
            if attempt < 2:
                time.sleep(0.25)
        target_tab = tab_id or f"adopt:tb:{address}"
        target_pane = pane_id or f"adopt:p:{address}"
        rr = subprocess.run(
            [app_bin, "do", "tab.rename", json.dumps({"id": target_tab, "name": display_label}, ensure_ascii=False)],
            capture_output=True, text=True, timeout=2.0, env=env, check=False,
        )
        subprocess.run(
            [app_bin, "do", "pane.rename", json.dumps({"pane": target_pane, "name": display_label}, ensure_ascii=False)],
            capture_output=True, text=True, timeout=2.0, env=env, check=False,
        )
        if rr.returncode == 0:
            return target_tab
    except Exception:
        pass
    return tab_id


def _parse_status_text(raw: str) -> dict[str, Any]:
    sec, vals = "", {"client_version": "", "server_version": "", "socket": "", "status": "", "compat": ""}
    for line in (raw or "").splitlines():
        if not line.strip():
            continue
        if not line.startswith(" ") and line.rstrip().endswith(":"):
            sec = line.strip().rstrip(":").lower()
            continue
        if m := _STATUS_KV_RE.match(line):
            k, v = m.group(1).lower(), m.group(2).strip()
            if sec == "client" and k == "version":
                vals["client_version"] = v
            elif sec == "server":
                if k == "status":
                    vals["status"] = v.lower()
                elif k == "version":
                    vals["server_version"] = v
                elif k == "socket":
                    vals["socket"] = v
                elif k in ("endpoint_compatible", "private_protocol_compatible"):
                    vals["compat"] = v.lower()
    return {"running": vals["status"] == "running" and vals["compat"] != "no", "client_version": vals["client_version"], "server_version": vals["server_version"], "socket": vals["socket"]}


def invalidate_status_cache() -> None:
    global _STATUS_CACHE
    with _STATUS_LOCK:
        _STATUS_CACHE = None


def status(*, force: bool = False) -> dict[str, Any]:
    global _STATUS_CACHE
    now = time.monotonic()
    with _STATUS_LOCK:
        if not force and _STATUS_CACHE and (now - _STATUS_CACHE[0]) < _STATUS_TTL_SEC:
            return dict(_STATUS_CACHE[1])

    disabled, binary = _is_disabled(), resolve_herdr_binary()
    with _REGISTRY_LOCK:
        reg = _load_registry_unlocked()
    info: dict[str, Any] = {
        "installed": False, "running": False, "available": False, "disabled": disabled, "binary": binary or "",
        "cli_mode": "none", "client_version": "", "server_version": "", "socket": "",
        "managed_workspace_id": str(reg.get("workspace_id") or ""), "managed_panes_count": len(reg.get("panes") or {}), "error": "",
    }
    if disabled or not binary:
        info["installed"] = bool(_find_binary_ignoring_disable()) if disabled else False
        info["binary"] = ""
        info["error"] = "已禁用 Herdr 集成" if disabled else "本机未安装 hc / herdr"
    else:
        mode = cli_mode(binary)
        info.update(installed=True, cli_mode=mode)
        if mode == "hc":
            data, err = _run_herdr_json(["server", "status", "--json"], timeout=3.0)
            if err or not isinstance(data, dict) or data.get("pid") is None:
                info["error"] = err or "Herdr Core 服务未运行"
            else:
                ver = str(data.get("version") or "")
                core_obj = data.get("core") if isinstance(data.get("core"), dict) else {}
                info.update(running=True, available=True, client_version=ver, server_version=ver, socket=str(core_obj.get("name") or ""), live_terminals=int(data.get("live") or 0))
        else:
            rc, out, err = _run_herdr(["status"], timeout=3.0)
            if rc != 0:
                info["error"] = _parse_herdr_error(err, out, rc)
            else:
                p = _parse_status_text(out)
                info.update(running=p["running"], available=p["running"], client_version=p["client_version"], server_version=p["server_version"], socket=p["socket"], error="" if p["running"] else "Herdr 服务未运行")
    with _STATUS_LOCK:
        _STATUS_CACHE = (now, info)
    return dict(info)


def is_available(*, force: bool = False) -> bool:
    return bool(status(force=force).get("available"))


def list_workspaces() -> list[dict[str, Any]]:
    if cli_mode() == "hc":
        return []
    data, err = _run_herdr_json(["workspace", "list"], timeout=5.0)
    if err or not data:
        return []
    res = data.get("result") if isinstance(data.get("result"), dict) else data
    raw = res.get("workspaces") if isinstance(res, dict) else None
    return [w for w in raw if isinstance(w, dict)] if isinstance(raw, list) else []


def _agent_row(raw: dict[str, Any], managed_panes: dict[str, dict[str, Any]], *, is_hc: bool = False) -> dict[str, Any]:
    if is_hc or ("address" in raw and not raw.get("pane_id")):
        pid = str(raw.get("address") or "").strip()
        labels = raw.get("labels") if isinstance(raw.get("labels"), dict) else {}
        fg = raw.get("foreground") if isinstance(raw.get("foreground"), dict) else {}
        sf = raw.get("status")
        st = str((sf.get("state") if isinstance(sf, dict) else sf) or "unknown").strip().lower()
        app = str(sf.get("app") or "").strip().lower() if isinstance(sf, dict) else ""
        kind = str(raw.get("agent") or app or fg.get("name") or labels.get("personos_harness") or "").strip().lower()
        name, cwd = str(raw.get("name") or "").strip(), str(fg.get("cwd") or raw.get("cwd") or "").strip()
        where = str(raw.get("where") or labels.get("where") or "").strip()
        title = str(raw.get("title") or where or name or kind or pid).strip()
        ws_id, tab_id, term_id, focused = str(labels.get("herdr.space") or where or ""), str(labels.get("herdr.tab") or ""), str(raw.get("pid") or pid), False
        mm = managed_panes.get(pid)
        managed = mm is not None or str(labels.get("managed_by") or "") == "personos"
        tid, sid = str((mm or {}).get("task_id") or labels.get("personos_task") or ""), str((mm or {}).get("subagent_id") or labels.get("personos_subagent") or "")
    else:
        pid = str(raw.get("pane_id") or "").strip()
        kind = str(raw.get("agent") or raw.get("kind") or "").strip().lower()
        name, st = str(raw.get("name") or raw.get("agent_name") or "").strip(), str(raw.get("agent_status") or raw.get("status") or "unknown").strip().lower()
        cwd = str(raw.get("foreground_cwd") or raw.get("cwd") or "").strip()
        title = str(raw.get("terminal_title_stripped") or raw.get("terminal_title") or name or kind or pid).strip()
        ws_id, tab_id, term_id, focused = str(raw.get("workspace_id") or ""), str(raw.get("tab_id") or ""), str(raw.get("terminal_id") or ""), bool(raw.get("focused", False))
        mm = managed_panes.get(pid)
        managed, tid, sid = mm is not None, str((mm or {}).get("task_id") or ""), str((mm or {}).get("subagent_id") or "")
    return {
        "pane_id": pid, "workspace_id": ws_id, "tab_id": tab_id, "terminal_id": term_id,
        "agent": _AGENT_KIND_ALIASES.get(kind, kind), "name": name, "status": st or "unknown", "cwd": cwd, "title": title,
        "focused": focused, "session_id": f"herdr:{pid}" if pid else "",
        "aliases": [x for x in (f"herdr:{name}" if name else "", pid) if x],
        "managed": managed, "managed_task_id": tid, "managed_subagent_id": sid,
    }


def list_agents() -> list[dict[str, Any]]:
    managed, is_hc = get_managed_panes(), cli_mode() == "hc"
    data, err = _run_herdr_json(["ls", "--json"] if is_hc else ["agent", "list"], timeout=5.0)
    if err or not data:
        return []
    rows = data.get("terminals") if is_hc else ((data.get("result") if isinstance(data.get("result"), dict) else data).get("agents"))
    if not isinstance(rows, list):
        return []
    out = []
    for row in rows:
        if not isinstance(row, dict) or (is_hc and str(row.get("state") or "live").lower() != "live"):
            continue
        norm = _agent_row(row, managed, is_hc=is_hc)
        if norm["pane_id"]:
            out.append(norm)
    return out


def get_agent_checked(target: str) -> tuple[dict[str, Any] | None, str | None]:
    clean = _clean_target(target)
    if not clean:
        return None, "invalid_target"
    is_hc = cli_mode() == "hc"
    data, err = _run_herdr_json(["get", clean, "--json"] if is_hc else ["agent", "get", clean], timeout=5.0)
    if err:
        return None, ("not_found" if any(t in err.lower() for t in ("not found", "no such", "unknown", "does not exist")) else "ipc_error")
    if not isinstance(data, dict):
        return None, "not_found"
    if is_hc:
        if not data.get("address"):
            return None, "not_found"
        if str(data.get("state") or "live").lower() != "live":
            return None, "exited"
        return _agent_row(data, get_managed_panes(), is_hc=True), None
    res = data.get("result") if isinstance(data.get("result"), dict) else data
    ag = res.get("agent") if isinstance(res, dict) and isinstance(res.get("agent"), dict) else res
    if not isinstance(ag, dict) or not (ag.get("pane_id") or ag.get("agent")):
        return None, "not_found"
    return _agent_row(ag, get_managed_panes()), None


def get_agent(target: str) -> dict[str, Any] | None:
    return get_agent_checked(target)[0]


def read_agent(target: str, *, lines: int = 120, source: str = "recent-unwrapped") -> tuple[str | None, str | None]:
    clean = _clean_target(target)
    if not clean:
        return None, "invalid_target"
    eff_lines = max(20, min(500, int(lines)))
    is_hc = cli_mode() == "hc"
    args = ["read", clean, "--lines", str(eff_lines), "--json"] if is_hc else ["agent", "read", clean, "--source", source if source in ("visible", "recent", "recent-unwrapped", "detection") else "recent-unwrapped", "--lines", str(eff_lines)]
    data, err = _run_herdr_json(args, timeout=8.0)
    if err or data is None:
        return None, err or "agent_read_failed"
    res = data if is_hc else (data.get("result") if isinstance(data.get("result"), dict) else data)
    if isinstance(res, dict):
        for k in ("text", "output", "content"):
            if isinstance(res.get(k), str):
                return res[k], None
        if isinstance(res.get("lines"), list):
            return "\n".join(str(x) for x in res["lines"]), None
    return (data["text"], None) if isinstance(data.get("text"), str) else (json.dumps(res, ensure_ascii=False), None)


def send_prompt(target: str, text: str, *, wait: bool = False, until: list[str] | None = None, timeout_ms: int | None = None) -> tuple[dict[str, Any] | None, str | None]:
    clean = _clean_target(target)
    if not clean:
        return None, "invalid_target"
    cli_timeout = 20.0
    if cli_mode() == "hc":
        args = ["send", "--json", *(["--wait"] if wait else [])]
        if timeout_ms is not None:
            sec = max(2, min(1800, int(round(int(timeout_ms) / 1000.0))))
            args.extend(["--timeout", str(sec)])
            if wait:
                cli_timeout = sec + 15.0
        return _run_herdr_json([*args, clean, text], timeout=cli_timeout)
    args = ["agent", "prompt", clean, text, *(["--wait"] if wait else [])]
    for st in until or []:
        if st in ("idle", "working", "blocked", "done", "unknown"):
            args.extend(["--until", st])
    if timeout_ms is not None:
        ms = max(2000, min(1_800_000, int(timeout_ms)))
        args.extend(["--timeout", str(ms)])
        if wait:
            cli_timeout = (ms / 1000.0) + 15.0
    return _run_herdr_json(args, timeout=cli_timeout)


def send_keys(target: str, *keys: str, require_managed: bool = True) -> tuple[bool, str | None]:
    clean = _clean_target(target)
    if not clean or not keys:
        return False, "missing_target_or_keys" if not keys else "invalid_target"
    if require_managed:
        if not (clean := resolve_managed_pane_id(clean)):
            return False, "refused_unmanaged_pane"
    cmd = ["keys", "--json", clean, *keys] if cli_mode() == "hc" else ["agent", "send-keys", clean, *keys]
    _, err = _run_herdr_json(cmd, timeout=6.0)
    return (err is None), err


def make_safe_agent_name(seed: str = "") -> str:
    c = re.sub(r"[^a-z0-9_-]+", "_", (seed or "").strip().lower()).strip("_-")
    c = (f"pos_{c}" if c and not c[0].isalpha() else (c or f"pos_{secrets.token_hex(4)}"))[:32]
    return c if _SAFE_AGENT_NAME_RE.match(c) else f"pos_{secrets.token_hex(4)}"


_AGY_READONLY_PERSONOS_TOOL_ALLOW = (
    r"command(regex:(?s)^(?:python3\s+)?[\"']?(?:[^\"'\n;&|><`]*/)?scripts/personos-tool[\"']?(?:\s.*)?$)"
)
_AGY_READONLY_DENY_RULES = (
    "write_file(*)",
    "command(rm)",
    "command(mv)",
    "command(cp)",
    "command(touch)",
    "command(mkdir)",
    "command(rmdir)",
    "command(tee)",
    "command(chmod)",
    "command(chown)",
    "command(ln)",
    "command(dd)",
    "command(truncate)",
    "command(install)",
    "command(git add)",
    "command(git commit)",
    "command(git push)",
    "command(git checkout)",
    "command(git switch)",
    "command(git reset)",
    "command(git clean)",
    "command(git rebase)",
    "command(git merge)",
    "command(git apply)",
    "command(git stash)",
    "command(git cherry-pick)",
    "command(git pull)",
)
_AGY_SAFE_INHERIT_KEYS = ("colorScheme", "modelProvider", "customModelsConfig", "gcp", "useG1Credits", "sandboxProxy")
_CLAUDE_READONLY_DISALLOWED_TOOLS = "Edit,Write,NotebookEdit"
_CLAUDE_READONLY_ALLOWED_TOOLS = (
    "Read,Glob,Grep,WebSearch,"
    "Bash(find *),Bash(ls *),Bash(grep *),Bash(rg *),Bash(cat *),Bash(head *),Bash(tail *),Bash(wc *),"
    "Bash(git status*),Bash(git log*),Bash(git diff*),Bash(git show*),Bash(*personos-tool*)"
)


def _load_agy_user_settings() -> dict[str, Any]:
    path = Path.home() / ".gemini" / "antigravity-cli" / "settings.json"
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
        return raw if isinstance(raw, dict) else {}
    except Exception:
        return {}


def _build_agy_readonly_settings(*, cwd: Path | str | None = None) -> dict[str, Any]:
    """Build session-only `agy --settings` JSON for unattended read-only Herdr tasks.

    Avoids `--mode plan` (which prepends `/plan` and defaults `toolPermission` to `request-review`,
    causing `Run this command?` interactive approval deadlocks). Instead runs in `--sandbox` with
    `proceed-in-sandbox`, hard-denies `write_file(*)` and mutating shell commands, preserves
    `trustedWorkspaces` to avoid trust prompts, and pre-allows `scripts/personos-tool` for Hub IPC.
    """
    user_cfg = _load_agy_user_settings()
    cfg: dict[str, Any] = {k: user_cfg[k] for k in _AGY_SAFE_INHERIT_KEYS if k in user_cfg}

    trusted: list[str] = []
    raw_trusted = user_cfg.get("trustedWorkspaces")
    if isinstance(raw_trusted, list):
        for item in raw_trusted:
            if isinstance(item, str) and item.strip() and item.strip() not in trusted:
                trusted.append(item.strip())
    for cand in (cwd, aggregate.ROOT, Path.home()):
        if cand is None or str(cand).strip() == "":
            continue
        try:
            resolved = str(Path(cand).expanduser().resolve())
        except Exception:
            resolved = str(cand)
        if resolved and resolved not in trusted:
            trusted.append(resolved)

    deny_rules = list(_AGY_READONLY_DENY_RULES)
    user_perms = user_cfg.get("permissions")
    if isinstance(user_perms, dict) and isinstance(user_perms.get("deny"), list):
        for rule in user_perms["deny"]:
            if isinstance(rule, str) and rule.strip() and rule.strip() not in deny_rules:
                deny_rules.append(rule.strip())

    cfg.update({
        "agentMode": "",
        "enableTerminalSandbox": True,
        "toolPermission": "proceed-in-sandbox",
        "artifactReviewPolicy": "always-proceed",
        "allowNonWorkspaceAccess": True,
        "trustedWorkspaces": trusted,
        "permissions": {
            "allow": [_AGY_READONLY_PERSONOS_TOOL_ALLOW],
            "deny": deny_rules,
        },
    })
    return cfg


def build_interactive_agent_args(
    harness_id: str,
    *,
    permission_mode: str,
    model: str = "",
    effort: str = "",
    cwd: Path | str | None = None,
) -> list[str]:
    hid, is_w = (harness_id or "").strip().lower(), (permission_mode or "read_only").strip().lower() == "workspace_write"
    model, effort = (model or "").strip(), (effort or "").strip()
    if hid == "claude":
        args = (
            ["--permission-mode", "acceptEdits"]
            if is_w
            else [
                "--permission-mode",
                "dontAsk",
                f"--disallowedTools={_CLAUDE_READONLY_DISALLOWED_TOOLS}",
                f"--allowedTools={_CLAUDE_READONLY_ALLOWED_TOOLS}",
            ]
        )
        return args + (["--model", model] if model else []) + (["--effort", effort] if effort else [])
    if hid == "codex":
        args = ["-s", "workspace-write" if is_w else "read-only", "-a", "never"]
        return args + (["-m", model] if model else []) + (["-c", f'model_reasoning_effort="{effort}"'] if effort else [])
    if hid == "agy":
        if is_w:
            args = ["--mode", "accept-edits", "--dangerously-skip-permissions"]
        else:
            ro_settings = json.dumps(_build_agy_readonly_settings(cwd=cwd), ensure_ascii=False, separators=(",", ":"))
            args = ["--sandbox", "--settings", ro_settings]
        return args + (["--model", model] if model else []) + (["--effort", effort] if effort else [])
    return []


def ensure_managed_workspace(cwd: Path) -> tuple[str | None, str | None]:
    for ws in list_workspaces():
        if str(ws.get("label") or "").strip() == MANAGED_WORKSPACE_LABEL and ws.get("workspace_id"):
            ws_id = str(ws["workspace_id"])
            with _REGISTRY_LOCK:
                reg = _load_registry_unlocked()
                if reg.get("workspace_id") != ws_id:
                    reg["workspace_id"] = ws_id
                    _save_registry_unlocked(reg)
            return ws_id, None
    data, err = _run_herdr_json(["workspace", "create", "--label", MANAGED_WORKSPACE_LABEL, "--cwd", str(cwd), "--no-focus"], timeout=10.0)
    if err or not data:
        return None, err or "workspace_create_failed"
    res = data.get("result") if isinstance(data.get("result"), dict) else data
    ws_id = str(((res.get("workspace") if isinstance(res, dict) else None) or {}).get("workspace_id") or "").strip()
    if not ws_id:
        return None, "missing_workspace_id"
    with _REGISTRY_LOCK:
        reg = _load_registry_unlocked()
        reg["workspace_id"] = ws_id
        _save_registry_unlocked(reg)
    return ws_id, None


def _resolve_agent_binary(harness_id: str) -> str:
    return harness.resolve_binary(harness_id) or (harness_id or "").strip().lower()


def spawn_managed_agent(
    *, name: str, harness_id: str, cwd: Path, permission_mode: str = "read_only", model: str = "", effort: str = "",
    label: str = "", env_vars: dict[str, str] | None = None, task_id: str = "", subagent_id: str = "", start_timeout_ms: int = 35000,
) -> tuple[dict[str, Any] | None, str | None]:
    if not is_available():
        return None, "herdr_unavailable"
    hid = (harness_id or "").strip().lower()
    if hid not in harness.SUPPORTED_HARNESSES:
        return None, f"unsupported_herdr_harness:{hid}"
    safe_name = make_safe_agent_name(name)
    tab_label = format_subagent_tab_label(label or safe_name, permission_mode=permission_mode, task_id=task_id)
    native_args = build_interactive_agent_args(hid, permission_mode=permission_mode, model=model, effort=effort, cwd=cwd)
    base_meta = {"name": safe_name, "harness": hid, "model": model, "permission_mode": permission_mode, "task_id": task_id, "subagent_id": subagent_id, "label": tab_label, "created_at": _now_iso()}

    if cli_mode() == "hc":
        gui_space = _ensure_herdr_gui_space(cwd=cwd)
        run_args = [
            "run", "--bg", "--json", "--name", safe_name, "--cwd", str(cwd), "--no-parent", "--no-notify",
            "--label", "managed_by=personos", "--label", f"personos_harness={hid}", "--label", f"personos_mode={permission_mode}", "--label", f"personos_label={tab_label}",
            *(["--label", f"herdr.space={gui_space}"] if gui_space else []),
            *(["--label", f"personos_task={task_id}"] if task_id else []),
            *(["--label", f"personos_subagent={subagent_id}"] if subagent_id else []),
            "--",
        ]
        if env_pairs := [f"{k}={v}" for k, v in (env_vars or {}).items() if k and v is not None]:
            run_args.extend(["/usr/bin/env", *env_pairs])
        run_args.extend([_resolve_agent_binary(hid), *native_args])
        run_data, run_err = _run_herdr_json(run_args, timeout=15.0)
        if run_err or not isinstance(run_data, dict):
            return None, run_err or "hc_run_failed"
        address = str(run_data.get("address") or "").strip()
        if not address:
            return None, "missing_terminal_address"
        pid_str = str(run_data.get("pid") or address)
        ws_label = gui_space or MANAGED_WORKSPACE_LABEL
        _register_managed_pane(address, {**base_meta, "workspace_id": ws_label, "tab_id": "", "terminal_id": pid_str, "cli_mode": "hc"}, workspace_id=ws_label)
        live_pid = pid_str
        deadline = time.monotonic() + min(15.0, max(2.0, start_timeout_ms / 1000.0))
        while time.monotonic() < deadline:
            live, l_err = _run_herdr_json(["get", address, "--json"], timeout=4.0)
            if l_err or not isinstance(live, dict):
                break
            if live.get("pid") is not None:
                live_pid = str(live["pid"]).strip() or live_pid
            if str(live.get("state") or "").lower() == "finished":
                if live_pid != pid_str:
                    _register_managed_pane(address, {**base_meta, "workspace_id": ws_label, "tab_id": "", "terminal_id": live_pid, "cli_mode": "hc"}, workspace_id=ws_label)
                stop_managed_pane(address)
                return None, f"hc_agent_exited_early:{live.get('exit_code')}"
            st_obj = live.get("status")
            if str(st_obj.get("state") if isinstance(st_obj, dict) else (st_obj or "")).lower() in ("idle", "done", "working", "blocked"):
                break
            time.sleep(0.35)
        gui_tab = _label_herdr_gui_terminal(address, gui_space, tab_label) if gui_space else ""
        if live_pid != pid_str or gui_tab:
            _register_managed_pane(address, {**base_meta, "workspace_id": ws_label, "tab_id": gui_tab, "terminal_id": live_pid, "cli_mode": "hc"}, workspace_id=ws_label)
        return {"pane_id": address, "tab_id": gui_tab, "workspace_id": ws_label, "terminal_id": live_pid, "name": safe_name, "harness": hid, "session_id": f"herdr:{address}"}, None

    ws_id, ws_err = ensure_managed_workspace(cwd)
    if ws_err or not ws_id:
        return None, ws_err or "managed_workspace_failed"
    tab_args = ["tab", "create", "--workspace", ws_id, "--cwd", str(cwd), "--label", tab_label, "--no-focus"]
    for k, v in (env_vars or {}).items():
        if k and v is not None:
            tab_args.extend(["--env", f"{k}={v}"])
    tab_data, tab_err = _run_herdr_json(tab_args, timeout=10.0)
    if tab_err or not tab_data:
        return None, tab_err or "tab_create_failed"
    res = tab_data.get("result") if isinstance(tab_data.get("result"), dict) else tab_data
    tab_id = str(((res.get("tab") if isinstance(res, dict) else None) or {}).get("tab_id") or "").strip()
    pane_obj = (res.get("root_pane") if isinstance(res, dict) else None) or {}
    pane_id, term_id = str(pane_obj.get("pane_id") or "").strip(), str(pane_obj.get("terminal_id") or "").strip()
    if not pane_id:
        return None, "missing_pane_id"
    _register_managed_pane(pane_id, {**base_meta, "workspace_id": ws_id, "tab_id": tab_id, "terminal_id": term_id}, workspace_id=ws_id)
    start_args = ["agent", "start", safe_name, "--kind", hid, "--pane", pane_id, "--timeout", str(max(5000, min(90000, int(start_timeout_ms))))]
    if native_args:
        start_args.extend(["--", *native_args])
    start_data, start_err = _run_herdr_json(start_args, timeout=(start_timeout_ms / 1000.0) + 12.0)
    if start_err:
        stop_managed_pane(pane_id)
        return None, start_err
    sres = (start_data or {}).get("result") if isinstance((start_data or {}).get("result"), dict) else {}
    live_tid = str(((sres.get("agent") if isinstance(sres.get("agent"), dict) else None) or {}).get("terminal_id") or term_id).strip()
    if live_tid and live_tid != term_id:
        _register_managed_pane(pane_id, {**base_meta, "workspace_id": ws_id, "tab_id": tab_id, "terminal_id": live_tid}, workspace_id=ws_id)
    return {"pane_id": pane_id, "tab_id": tab_id, "workspace_id": ws_id, "terminal_id": live_tid, "name": safe_name, "harness": hid, "session_id": f"herdr:{pane_id}"}, None


def stop_managed_pane(pane_id: str) -> tuple[bool, str | None]:
    pid = resolve_managed_pane_id(pane_id) or ""
    if not pid:
        return False, "refused_unmanaged_pane"
    with _REGISTRY_LOCK:
        reg_meta = dict((_load_registry_unlocked().get("panes") or {}).get(pid) or {})
    is_hc = cli_mode() == "hc"
    if (live_ag := get_agent(pid)) is not None:
        reg_tid = str(reg_meta.get("terminal_id") or "").strip()
        live_tid = str(live_ag.get("terminal_id") or "").strip()
        if is_hc:
            id_matches = (not reg_tid) or (not live_tid) or (reg_tid == live_tid) or (reg_tid == pid and bool(live_ag.get("managed")))
            if not id_matches:
                return False, "pane_identity_mismatch"
        else:
            if reg_tid and live_tid and reg_tid != live_tid:
                return False, "pane_identity_mismatch"
            if reg_meta.get("workspace_id") and live_ag.get("workspace_id") and str(reg_meta["workspace_id"]).strip() != str(live_ag["workspace_id"]).strip():
                return False, "pane_workspace_mismatch"
    if is_hc:
        try:
            _run_herdr(["interrupt", "--json", "--timeout", "2", pid], timeout=4.0)
        except Exception:
            pass
        _, kill_err = _run_herdr_json(["kill", "--json", pid], timeout=6.0)
        _, rm_err = _run_herdr_json(["rm", "--json", pid], timeout=5.0)
        if rm_err is not None and not any(k in rm_err.lower() for k in _NOT_FOUND_TOKS):
            time.sleep(0.25)
            _, rm_err = _run_herdr_json(["rm", "--json", pid], timeout=5.0)
        err = None if (kill_err is None or rm_err is None) else (kill_err or rm_err)
    else:
        for _ in range(2):
            try:
                _run_herdr(["agent", "send-keys", pid, "ctrl+c"], timeout=3.0)
            except Exception:
                pass
            time.sleep(0.1)
        _, err = _run_herdr_json(["pane", "close", pid], timeout=6.0)
    if err is None or any(k in err.lower() for k in _NOT_FOUND_TOKS):
        _unregister_managed_pane(pid)
        return True, None
    return False, err


def prune_stale_managed_panes(active_pane_ids: set[str] | list[str] | tuple[str, ...] = ()) -> dict[str, int]:
    """Sweep PersonOS-owned Herdr panes no longer attached to any active task, plus finished `hc` stubs and dead registry entries."""
    active = {c for x in (active_pane_ids or []) if (c := _clean_target(str(x)))}
    stopped = removed_finished = pruned_registry = 0
    if not is_available():
        return {"stopped": 0, "removed_finished": 0, "pruned_registry": 0}
    is_hc = cli_mode() == "hc"
    reg_panes = get_managed_panes()

    if is_hc:
        data, err = _run_herdr_json(["ls", "--all", "--json"], timeout=6.0)
        if err or not isinstance(data, dict):
            return {"stopped": 0, "removed_finished": 0, "pruned_registry": 0}
        rows = data.get("terminals")
        if not isinstance(rows, list):
            return {"stopped": 0, "removed_finished": 0, "pruned_registry": 0}
        seen_all: set[str] = set()
        for row in rows:
            if not isinstance(row, dict):
                continue
            addr = str(row.get("address") or "").strip()
            if not addr:
                continue
            seen_all.add(addr)
            if addr in active:
                continue
            in_reg = addr in reg_panes
            is_owned = in_reg
            if not is_owned:
                labels = row.get("labels") if isinstance(row.get("labels"), dict) else {}
                if str(labels.get("managed_by") or "").strip() == "personos":
                    is_owned = True
                elif str(row.get("name") or "").strip().startswith("pos_"):
                    det, d_err = _run_herdr_json(["get", addr, "--json"], timeout=4.0)
                    det_labels = (det.get("labels") if isinstance(det, dict) and isinstance(det.get("labels"), dict) else {}) if not d_err else {}
                    is_owned = str(det_labels.get("managed_by") or "").strip() == "personos"
            if not is_owned:
                continue
            st = str(row.get("state") or "live").strip().lower()
            if st != "live":
                _, rm_err = _run_herdr_json(["rm", "--json", addr], timeout=5.0)
                if rm_err is None or any(k in rm_err.lower() for k in _NOT_FOUND_TOKS):
                    removed_finished += 1
                    if in_reg:
                        _unregister_managed_pane(addr)
                        pruned_registry += 1
            elif in_reg:
                ok, _ = stop_managed_pane(addr)
                if ok:
                    stopped += 1
            else:
                try:
                    _run_herdr(["interrupt", "--json", "--timeout", "2", addr], timeout=4.0)
                except Exception:
                    pass
                _, k_err = _run_herdr_json(["kill", "--json", addr], timeout=6.0)
                _, r_err = _run_herdr_json(["rm", "--json", addr], timeout=5.0)
                if r_err is not None and not any(k in r_err.lower() for k in _NOT_FOUND_TOKS):
                    time.sleep(0.25)
                    _, r_err = _run_herdr_json(["rm", "--json", addr], timeout=5.0)
                if k_err is None or r_err is None or any(k in (r_err or "").lower() for k in _NOT_FOUND_TOKS):
                    stopped += 1
        for pid in list(reg_panes.keys()):
            if pid not in active and pid not in seen_all:
                _unregister_managed_pane(pid)
                pruned_registry += 1
        return {"stopped": stopped, "removed_finished": removed_finished, "pruned_registry": pruned_registry}

    live_ids = {str(ag.get("pane_id") or "").strip() for ag in list_agents() if ag.get("pane_id")}
    for pid in list(reg_panes.keys()):
        if pid in active:
            continue
        if pid in live_ids:
            ok, _ = stop_managed_pane(pid)
            if ok:
                stopped += 1
        else:
            _unregister_managed_pane(pid)
            pruned_registry += 1
    return {"stopped": stopped, "removed_finished": removed_finished, "pruned_registry": pruned_registry}
