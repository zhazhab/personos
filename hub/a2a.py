#!/usr/bin/env python3
"""Persona-style Agent-to-Agent (A2A) protocol engine for PersonOS Hub."""
from __future__ import annotations

import hmac
import json
import os
from pathlib import Path
import re
import secrets
import threading
import time
from typing import Any, Callable

import aggregate
import common
import harness
import herdr_driver

_A2A_LOCK = threading.Lock()
_DELIVERY_LOCK = threading.Lock()
_TOKEN_LOCK = threading.Lock()
_ACTIVE_WATCHERS: dict[str, threading.Event] = {}
_INFLIGHT_MSGS: dict[str, threading.Event] = {}

_MAX_TASKS = 120
_MAX_MSG_INDEX = 320
_MAX_RUN_TOKENS = 256
_RUN_TOKEN_TTL_SEC = 24 * 3600.0
_MAX_ACTIVE_LAUNCHES = 3
_MAX_READ_BYTES = 40_000
_ACTIVE_WAIT_DEADLINE_SEC = 600.0

_TASK_ID_RE = re.compile(r"^a2a_[a-zA-Z0-9_-]{6,48}$")
_DIRECTIVE_RE = re.compile(r"^\s*A2A\s+(a2a_[a-zA-Z0-9_-]{6,48})\s+(input_required|failed|answer)\s*$", re.IGNORECASE)
_WS_RE = re.compile(r"\s+")

TERMINAL_STATES = ("completed", "failed", "cancelled")
ACTIVE_STATES = ("running", "input_required")
REPORT_STATUSES = ("progress", "input_required", "completed", "failed")

_now_iso = common.now_iso
_normalize_timeout_sec = common.normalize_timeout_sec


def has_active_watcher(task_id: str) -> bool:
    if not (tid := (task_id or "").strip()):
        return False
    with _DELIVERY_LOCK:
        ev = _ACTIVE_WATCHERS.get(tid)
        return ev is not None and not ev.is_set()


def a2a_dir() -> Path:
    return aggregate.DATA_DIR / f"a2a--{aggregate.safe_hostname()}"


def _index_path() -> Path:
    return a2a_dir() / "index.json"


def _queues_path() -> Path:
    return a2a_dir() / "queues.json"


def _msg_index_path() -> Path:
    return a2a_dir() / "msg_index.json"


def _tokens_path() -> Path:
    return a2a_dir() / "tokens.json"


def _task_path(task_id: str) -> Path | None:
    return a2a_dir() / f"{task_id}.json" if _TASK_ID_RE.match(task_id or "") else None


def personos_tool_path() -> Path:
    return (aggregate.ROOT / "scripts" / "personos-tool").resolve()


def default_hub_url() -> str:
    if env_url := (os.environ.get("PERSONOS_HUB_URL") or "").strip():
        return env_url.rstrip("/")
    return f"http://127.0.0.1:{os.environ.get('PERSONOS_HUB_PORT') or '8790'}"


# ---------------- Scoped Per-Run Credentials (Stat-Cached) ----------------


def _load_tokens_unlocked() -> dict[str, dict[str, Any]]:
    raw, _ = common.read_json_stat_cached(_tokens_path())
    if not isinstance(raw, dict):
        return {}
    now = time.time()
    return {k: dict(v) for k, v in raw.items() if isinstance(k, str) and isinstance(v, dict) and float(v.get("expires_epoch") or 0) > now}


def _save_tokens_unlocked(tokens: dict[str, dict[str, Any]]) -> None:
    if len(tokens) > _MAX_RUN_TOKENS:
        for old_k, _ in sorted(tokens.items(), key=lambda kv: float(kv[1].get("created_epoch") or 0))[: len(tokens) - _MAX_RUN_TOKENS]:
            tokens.pop(old_k, None)
    harness._atomic_write_json(_tokens_path(), tokens)


def issue_run_token(*, session_id: str, permission_mode: str = "read_only", task_id: str = "", is_subagent: bool = False, parent_session_id: str = "") -> str:
    tok = f"pos_run_{secrets.token_hex(24)}"
    now = time.time()
    rec = {
        "session_id": (session_id or "").strip(), "permission_mode": harness.cap_permission_mode(permission_mode, permission_mode),
        "task_id": (task_id or "").strip(), "is_subagent": bool(is_subagent),
        "parent_session_id": (parent_session_id or "").strip(), "created_epoch": now, "expires_epoch": now + _RUN_TOKEN_TTL_SEC,
    }
    with _TOKEN_LOCK:
        tokens = _load_tokens_unlocked()
        tokens[tok] = rec
        _save_tokens_unlocked(tokens)
    return tok


def bind_run_token_session(token: str, *, session_id: str, subagent_id: str = "") -> None:
    if not (tok := (token or "").strip()):
        return
    with _TOKEN_LOCK:
        tokens = _load_tokens_unlocked()
        if (rec := tokens.get(tok)) is not None:
            if session_id:
                rec["session_id"] = session_id.strip()
            if subagent_id:
                rec["subagent_id"] = subagent_id.strip()
            _save_tokens_unlocked(tokens)


def verify_run_token(token: str) -> dict[str, Any] | None:
    provided = (token or "").strip()
    if not provided.startswith("pos_run_"):
        return None
    with _TOKEN_LOCK:
        for stored_tok, rec in _load_tokens_unlocked().items():
            if hmac.compare_digest(provided, stored_tok):
                return dict(rec)
    return None


# ---------------- Persona Envelope, Directives & Quoted Session Context ----------------


def render_a2a_envelope(*, task_id: str, sender: str, state: str, text: str, is_request: bool = True, tool_path: Path | str | None = None) -> str:
    exe_json = json.dumps(str(tool_path or personos_tool_path()), ensure_ascii=False)
    lines = [
        f"PersonOS A2A 任务 {task_id} 来自 {sender or '主会话'}，状态为 {state}。",
        "这是会话间的消息。原有任务范围和用户审批要求继续有效。",
        ("用任务 ID 调用 a2a_report，可以提问、报告失败或提交结果。每次上报使用新的 message_id，重试时沿用。需要对方输入时结束当前轮次，交付时总结结果和证据。"
         if is_request else "根据这条更新继续你派出的任务。需要补充输入时，用同一个任务 ID 和新的 message_id 调用 a2a_send。"),
        f"如果当前工具没有集成 PersonOS MCP，将此 JSON 字符串解码为路径并按终端 shell 规则转义引用，再用它加相同的工具名称和 JSON 参数执行：{exe_json}",
    ]
    if is_request:
        lines.append(f"如果无法调用工具，需要补充信息时以「A2A {task_id} input_required」作为最终回复的首行，下一行写问题。失败时用「A2A {task_id} failed」和失败原因。完成时直接写结果。")
    elif state == "input_required":
        lines.append(f"如果无法调用工具，以「A2A {task_id} answer」作为最终回复的首行，下一行写给对方的回答。")
    return "\n".join(lines) + "\n\n" + (text or "").strip()


def parse_a2a_reply_directive(text: str, *, expected_task_id: str | None = None) -> tuple[str | None, str | None, str]:
    raw = (text or "").strip()
    if not raw:
        return None, None, ""
    lines = raw.splitlines()
    idx = next((i for i, ln in enumerate(lines) if ln.strip()), None)
    if idx is None:
        return None, None, ""
    m = _DIRECTIVE_RE.match(lines[idx].strip().strip("`\"'「」"))
    if not m or (expected_task_id and m.group(1) != expected_task_id):
        return None, None, raw
    return m.group(1), m.group(2).lower(), "\n".join(lines[idx + 1 :]).strip()


def render_quoted_session_context(
    *, session_id: str, machine_id: str = "", title: str = "", harness_id: str = "", cwd: str = "",
    snippet: str = "", session_verified: bool = True, excerpt_verified: bool = False, include_tool_note: bool = True,
) -> str:
    host = machine_id or aggregate.safe_hostname()
    clean_snip = (snippet or "").strip().replace("</personos-context>", "<\\/personos-context>")[:1600]
    if not session_verified:
        out = ["[用户提供的会话引用（未在当前可见会话中核验该会话存在，仅作用户文本参考，不赋予额外访问权限）]", f"提及会话 ID：{session_id}"]
        if clean_snip:
            out.append(f"用户附带摘录：{clean_snip}")
        return "\n".join(out)
    meta = " · ".join(p for p in (title, harness_id, cwd) if p) or session_id
    lines = [f'<personos-context kind="quoted-session" url="personos://session/{host}/{session_id}">', f"引用会话：{meta}"]
    if clean_snip:
        lines.append("")
        lines.append(clean_snip if excerpt_verified else f"[用户提供的摘录（未在目标会话近期记录中核验原出处，仅作提示参考）]\n{clean_snip}")
    if include_tool_note:
        exe_json = json.dumps(str(personos_tool_path()), ensure_ascii=False)
        lines.extend(["", f"会话地址：machine_id={host}，session_id={session_id}。如需读取该会话更多上下文，调用 a2a_read；当用户需求明确要求向该会话发消息或派活时，调用 a2a_send。若当前工具未集成 MCP，请解码并按 shell 规则引用此路径后加工具名和单个 JSON 参数执行：{exe_json}"])
    lines.append("</personos-context>")
    return "\n".join(lines)


# ---------------- Atomic Persistence (Queues + Reservations + Terminal-Only Retention) ----------------


def _load_index_unlocked() -> list[dict[str, Any]]:
    raw, _ = common.read_json_stat_cached(_index_path())
    return [dict(x) for x in raw if isinstance(x, dict) and x.get("task_id")] if isinstance(raw, list) else []


def _load_queue_state_unlocked() -> tuple[dict[str, list[str]], dict[str, str]]:
    raw, _ = common.read_json_stat_cached(_queues_path())
    if not isinstance(raw, dict):
        return {}, {}
    raw_q = (raw.get("queues") if isinstance(raw.get("queues"), dict) else {}) if ("queues" in raw or "reservations" in raw) else raw
    raw_r = raw.get("reservations") if isinstance(raw.get("reservations"), dict) else {}
    queues = {k: c for k, v in raw_q.items() if isinstance(k, str) and isinstance(v, list) and (c := [str(x) for x in v if isinstance(x, str) and _TASK_ID_RE.match(x)])}
    reservations = {k: v for k, v in raw_r.items() if isinstance(k, str) and isinstance(v, str) and _TASK_ID_RE.match(v)}
    return queues, reservations


def _save_queue_state_unlocked(queues: dict[str, list[str]], reservations: dict[str, str]) -> None:
    harness._atomic_write_json(_queues_path(), {"queues": {k: v for k, v in queues.items() if v}, "reservations": {k: v for k, v in reservations.items() if v}})


def _save_index_unlocked(entries: list[dict[str, Any]]) -> None:
    queues, reservations = _load_queue_state_unlocked()
    pinned = set(reservations.values()) | {tid for q in queues.values() for tid in q}
    protected = [e for e in entries if str(e.get("state") or "") not in TERMINAL_STATES or str(e.get("task_id") or "") in pinned]
    terminal = [e for e in entries if str(e.get("state") or "") in TERMINAL_STATES and str(e.get("task_id") or "") not in pinned]
    key_fn = lambda x: str(x.get("updated_at") or x.get("created_at") or "")
    terminal.sort(key=key_fn, reverse=True)
    budget = max(20, _MAX_TASKS - len(protected))
    for stale in terminal[budget:]:
        if (tp := _task_path(str(stale.get("task_id") or ""))) and tp.exists():
            tp.unlink(missing_ok=True)
    harness._atomic_write_json(_index_path(), sorted(protected + terminal[:budget], key=key_fn, reverse=True))


def _load_msg_index_unlocked() -> dict[str, dict[str, Any]]:
    raw, _ = common.read_json_stat_cached(_msg_index_path())
    return {k: dict(v) for k, v in raw.items() if isinstance(k, str) and isinstance(v, dict)} if isinstance(raw, dict) else {}


def _save_msg_index_unlocked(idx: dict[str, dict[str, Any]]) -> None:
    if len(idx) > _MAX_MSG_INDEX:
        for old_k, _ in sorted(idx.items(), key=lambda kv: str(kv[1].get("at") or ""))[: len(idx) - _MAX_MSG_INDEX]:
            idx.pop(old_k, None)
    harness._atomic_write_json(_msg_index_path(), idx)


def _compute_waiting_fields(task: dict[str, Any]) -> tuple[str | None, int, str | None]:
    if str(task.get("state") or "") in TERMINAL_STATES or not (ws := task.get("waiting_since")):
        return None, 0, None
    wr = str(task["waiting_reason"]) if task.get("waiting_reason") else None
    dt = common.parse_iso_dt(str(ws))
    return str(ws), (max(0, int((common.now_utc() - dt).total_seconds())) if dt else 0), wr


def _decorate_task_view(task: dict[str, Any]) -> dict[str, Any]:
    view = dict(task)
    ws, wsec, wr = _compute_waiting_fields(view)
    view.update({"waiting_since": ws, "waiting_seconds": wsec, "waiting_reason": wr, "personaWaitingSince": ws, "personaWaitingSeconds": wsec, "personaWaitingReason": wr})
    view.pop("seen_message_ids", None)
    return view


def _summary_of(task: dict[str, Any]) -> dict[str, Any]:
    ws, wsec, wr = _compute_waiting_fields(task)
    return {
        "task_id": task["task_id"], "state": task.get("state") or "queued", "status_text": task.get("status_text") or "",
        "title": task.get("title") or "A2A 任务", "goal": str(task.get("goal") or "")[:240],
        "sender_session_id": task.get("sender_session_id") or "", "recipient_session_id": task.get("recipient_session_id") or "",
        "recipient_kind": task.get("recipient_kind") or "", "is_subagent": bool(task.get("is_subagent", False)),
        "parent_session_id": task.get("parent_session_id") or "", "subagent_id": task.get("subagent_id") or "",
        "herdr_pane_id": task.get("herdr_pane_id") or "", "herdr_agent_name": task.get("herdr_agent_name") or "",
        "backend": task.get("backend") or "", "harness": task.get("harness") or "", "model": task.get("model") or "",
        "permission_mode": task.get("permission_mode") or "read_only",
        "pending_question": str(task.get("pending_question") or "")[:400],
        "summary": str(task.get("summary") or "")[:360], "error": str(task.get("error") or "")[:240],
        "waiting_since": ws, "waiting_seconds": wsec, "waiting_reason": wr,
        "created_at": task.get("created_at"), "updated_at": task.get("updated_at"), "finished_at": task.get("finished_at"),
    }


def _load_task_unlocked(task_id: str) -> dict[str, Any] | None:
    if not (tp := _task_path(task_id)) or not tp.exists():
        return None
    try:
        data = json.loads(tp.read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else None
    except Exception:
        return None


def _save_task_unlocked(task: dict[str, Any]) -> None:
    if not (tid := str(task.get("task_id") or "")) or not (tp := _task_path(tid)):
        return
    task["updated_at"] = _now_iso()
    harness._atomic_write_json(tp, task)
    entries = [e for e in _load_index_unlocked() if e.get("task_id") != tid]
    entries.insert(0, _summary_of(task))
    _save_index_unlocked(entries)


def _finalize_task_unlocked(
    task: dict[str, Any], *, state: str, status_text: str, error: str = "", result: str | None = None,
    receipt: dict[str, Any] | None = None, message: dict[str, Any] | None = None, release_slot: bool = True,
) -> tuple[dict[str, Any], str]:
    now = _now_iso()
    task.update({
        "state": state, "status_text": status_text, "pending_question": "",
        "waiting_since": None, "waiting_reason": None, "active_wait_started_at": None, "finished_at": now,
    })
    if state == "completed":
        task["result"] = result if result is not None else (task.get("result") or "（任务已完成）")
        task["summary"] = common.extract_summary(task["result"])
        task["error"] = ""
    else:
        task["error"] = error
        if error:
            task["summary"] = error[:320]
    if receipt:
        task.setdefault("receipts", []).append({**receipt, "at": receipt.get("at") or now})
    if message:
        task.setdefault("messages", []).append({**message, "created_at": message.get("created_at") or now})
    rec_sid = str(task.get("recipient_session_id") or "")
    if release_slot:
        _release_recipient_slot_unlocked(rec_sid, task["task_id"])
    _save_task_unlocked(task)
    return dict(task), rec_sid


def load_task(task_id: str) -> dict[str, Any] | None:
    with _A2A_LOCK:
        raw = _load_task_unlocked(task_id)
        return _decorate_task_view(raw) if raw is not None else None


def list_tasks(*, caller_session_id: str = "", parent_session_id: str = "", state: str = "", limit: int = 30, owner_ui: bool = False) -> list[dict[str, Any]]:
    with _A2A_LOCK:
        entries = _load_index_unlocked()
    cid, pid, st = _canonical_session_id(caller_session_id), _canonical_session_id(parent_session_id), (state or "").strip().lower()
    out: list[dict[str, Any]] = []
    cap = max(1, min(limit, _MAX_TASKS))
    for e in entries:
        if (not owner_ui and (not cid or not _authorize_task_participant(e, cid))) or (owner_ui and cid and not _authorize_task_participant(e, cid)):
            continue
        if pid and e.get("parent_session_id") != pid and e.get("sender_session_id") != pid:
            continue
        if st and str(e.get("state") or "").lower() != st:
            continue
        ws, wsec, wr = _compute_waiting_fields(e)
        out.append({**e, "waiting_since": ws, "waiting_seconds": wsec, "waiting_reason": wr})
        if len(out) >= cap:
            break
    return out


# ---------------- Identity, Authorization & Session Discovery ----------------


def _canonical_session_id(session_id: str | None) -> str:
    sid = (session_id or "").strip()
    if sid.startswith("herdr:") and (res := herdr_driver.resolve_managed_pane_id(sid)):
        return f"herdr:{res}"
    return sid


def _authorize_task_participant(task: dict[str, Any], caller_session_id: str, *, role: str = "any", owner_ui: bool = False) -> bool:
    if owner_ui:
        return True
    if not (cid := _canonical_session_id(caller_session_id)):
        return False
    senders = {_canonical_session_id(str(task.get(k) or "")) for k in ("sender_session_id", "parent_session_id")} - {""}
    recipients = {_canonical_session_id(str(task.get("recipient_session_id") or "")), str(task.get("subagent_id") or "").strip()}
    for k in ("herdr_pane_id", "herdr_agent_name"):
        if task.get(k):
            recipients.add(f"herdr:{task[k]}")
    recipients.discard("")
    return cid in (senders if role == "sender" else (recipients if role == "recipient" else (senders | recipients)))


def _is_subagent_session(session_id: str, *, caller_is_subagent: bool = False) -> bool:
    if caller_is_subagent:
        return True
    if not (sid := _canonical_session_id(session_id)):
        return False
    if sid.startswith("sub_") or (sid.startswith("herdr:") and herdr_driver.is_managed_target(sid)):
        return True
    with _A2A_LOCK:
        return any(e.get("is_subagent") and _authorize_task_participant(e, sid, role="recipient") for e in _load_index_unlocked())


def _resolve_caller_permission_ceiling(caller_session_id: str, claimed_ceiling: str | None, *, owner_ui: bool = False, token_record: dict[str, Any] | None = None) -> str:
    if token_record is not None:
        pm = str(token_record.get("permission_mode") or "read_only")
        return harness.cap_permission_mode(pm, pm)
    cid = _canonical_session_id(caller_session_id)
    if cid and not cid.startswith(("herdr:", "sub_")):
        if (th := harness.load_thread(cid)) is not None:
            tpm = str(th.get("permission_mode") or "read_only")
            return harness.cap_permission_mode(claimed_ceiling or tpm, tpm)
    if cid.startswith("sub_"):
        try:
            import subagents as subagents_mod
            if (sub := subagents_mod.load_subagent(cid)) is not None:
                spm = str(sub.get("permission_mode") or "read_only")
                return harness.cap_permission_mode(claimed_ceiling or spm, spm)
        except Exception:
            return "read_only"
    if cid.startswith("herdr:") and (pid := herdr_driver.resolve_managed_pane_id(cid)):
        ppm = str((herdr_driver.get_managed_panes().get(pid) or {}).get("permission_mode") or "read_only")
        return harness.cap_permission_mode(claimed_ceiling or ppm, ppm)
    if owner_ui:
        hpm = str(harness.load_config().get("permission_mode") or "read_only")
        return harness.cap_permission_mode(claimed_ceiling or hpm, hpm)
    return "read_only"


def _collect_eligible_sessions(*, include_previews: bool = False) -> list[dict[str, Any]]:
    host, sessions = aggregate.safe_hostname(), []
    if herdr_driver.is_available():
        for ag in herdr_driver.list_agents():
            if ag.get("managed") or not (sid := ag.get("session_id") or ""):
                continue
            sessions.append({
                "machine_id": host, "session_id": sid, "aliases": list(ag.get("aliases") or []), "kind": "herdr",
                "title": ag.get("title") or ag.get("name") or ag.get("pane_id"), "harness": ag.get("agent") or "unknown",
                "model": "", "state": ag.get("status") or "unknown", "cwd": ag.get("cwd") or "",
                "pane_id": ag.get("pane_id") or "", "workspace_id": ag.get("workspace_id") or "",
                "focused": bool(ag.get("focused", False)), "writable": True, "is_subagent": False, "updated_at": _now_iso(),
            })
    for th in harness.list_threads(limit=40):
        tid = str(th.get("id") or "")
        if not tid or th.get("is_subagent") or th.get("archived") or th.get("hidden"):
            continue
        row = {
            "machine_id": host, "session_id": tid, "aliases": [], "kind": "thread",
            "title": th.get("title") or "PersonOS 主对话", "harness": th.get("harness") or "agy",
            "model": th.get("model") or "", "state": "running" if th.get("is_running") else "idle",
            "cwd": str(aggregate.ROOT), "permission_mode": th.get("permission_mode") or "workspace_write",
            "message_count": th.get("message_count") or 0, "writable": True, "is_subagent": False,
            "updated_at": th.get("updated_at") or th.get("created_at"),
        }
        if include_previews:
            row["preview"] = th.get("preview") or ""
        sessions.append(row)
    return sessions


def _can_caller_view_subagent(*, subagent_id: str = "", pane_id: str = "", parent_thread_id: str = "", caller_session_id: str = "", owner_ui: bool = False) -> bool:
    if owner_ui:
        return True
    if not (cid := _canonical_session_id(caller_session_id)):
        return False
    if (subagent_id and cid == subagent_id) or (pane_id and cid == f"herdr:{pane_id}") or (parent_thread_id and cid == _canonical_session_id(parent_thread_id)):
        return True
    with _A2A_LOCK:
        return any(
            e.get("is_subagent") and ((subagent_id and e.get("subagent_id") == subagent_id) or (pane_id and e.get("herdr_pane_id") == pane_id))
            and _authorize_task_participant(e, cid)
            for e in _load_index_unlocked()
        )


def resolve_session(session_id: str, *, allow_subagent: bool = False, caller_session_id: str = "", owner_ui: bool = False) -> tuple[dict[str, Any] | None, str | None]:
    if not (needle := (session_id or "").strip()):
        return None, "missing_session_id"
    eligible = _collect_eligible_sessions(include_previews=owner_ui)
    for matches, err_tag in (([s for s in eligible if s["session_id"] == needle], "ambiguous_session_id"), ([s for s in eligible if needle in (s.get("aliases") or [])], "ambiguous_session_alias")):
        if len(matches) == 1:
            return matches[0], None
        if len(matches) > 1:
            return None, f"{err_tag}:{needle}"
    if allow_subagent:
        if needle.startswith("sub_"):
            try:
                import subagents as subagents_mod
                if (sub := subagents_mod.load_subagent(needle)) is not None:
                    if not _can_caller_view_subagent(subagent_id=needle, parent_thread_id=str(sub.get("parent_thread_id") or ""), caller_session_id=caller_session_id, owner_ui=owner_ui):
                        return None, f"forbidden_subagent_access:{needle}"
                    return {"machine_id": aggregate.safe_hostname(), "session_id": needle, "aliases": [], "kind": "subagent", "title": sub.get("title") or "后台子任务", "harness": sub.get("harness") or "agy", "model": sub.get("model") or "", "state": sub.get("status") or "unknown", "cwd": str(aggregate.ROOT), "is_subagent": True, "writable": sub.get("status") == "input_required"}, None
            except Exception:
                pass
        if needle.startswith("herdr:") or herdr_driver.is_managed_target(needle):
            if (ag := herdr_driver.get_agent(herdr_driver.resolve_managed_pane_id(needle) or needle)) is not None:
                if ag.get("managed") and not _can_caller_view_subagent(subagent_id=str(ag.get("managed_subagent_id") or ""), pane_id=str(ag.get("pane_id") or ""), caller_session_id=caller_session_id, owner_ui=owner_ui):
                    return None, f"forbidden_subagent_access:{needle}"
                return {"machine_id": aggregate.safe_hostname(), "session_id": ag["session_id"], "aliases": list(ag.get("aliases") or []), "kind": "herdr", "title": ag.get("title") or ag["pane_id"], "harness": ag.get("agent") or "unknown", "model": "", "state": ag.get("status") or "unknown", "cwd": ag.get("cwd") or "", "pane_id": ag.get("pane_id") or "", "is_subagent": bool(ag.get("managed")), "writable": True}, None
    return None, f"session_not_found:{needle}"


# ---------------- Tool 1 & 2: a2a_sessions & a2a_read ----------------


def a2a_sessions(*, presets: bool = False, caller_session_id: str = "", include_self: bool = False, owner_ui: bool = False) -> dict[str, Any]:
    cid = _canonical_session_id(caller_session_id)
    sessions = _collect_eligible_sessions(include_previews=owner_ui)
    if cid and not include_self:
        sessions = [s for s in sessions if s["session_id"] != cid and cid not in (s.get("aliases") or [])]
    out: dict[str, Any] = {"ok": True, "machine_id": aggregate.safe_hostname(), "herdr": herdr_driver.status(), "sessions": sessions}
    if presets:
        cfg_p = harness.build_config_payload(force_probe=False)
        preset_rows = [{"tier": h["id"], "launcher": h["id"], "name": h["name"], "model": h.get("model") or "", "effort": h.get("effort") or "", "available": bool(h.get("available") and h.get("enabled", True)), "description": h.get("description") or ""} for h in (cfg_p.get("harnesses") or [])]
        out["computers"] = [{"machine_id": out["machine_id"], "online": True, "herdr_available": bool(out["herdr"].get("available")), "presets": preset_rows}]
    return out


def _tail_utf8_bytes(text: str, max_bytes: int = _MAX_READ_BYTES) -> str:
    raw = (text or "").encode("utf-8")
    return (text or "") if len(raw) <= max_bytes else ("…（已按 40KB 上限截断前文）\n" + raw[-max_bytes:].decode("utf-8", errors="ignore"))


def a2a_read(*, session_id: str, turns: int = 2, machine_id: str | None = None, caller_session_id: str = "", owner_ui: bool = False) -> dict[str, Any]:
    host = aggregate.safe_hostname()
    if machine_id and str(machine_id).strip() and str(machine_id).strip() != host:
        return {"ok": False, "error": f"machine_not_enrolled:{machine_id}"}
    try:
        eff_turns = max(1, min(10, int(turns)))
    except (TypeError, ValueError):
        eff_turns = 2
    sess, err = resolve_session(session_id, allow_subagent=True, caller_session_id=caller_session_id, owner_ui=owner_ui)
    if err or sess is None:
        return {"ok": False, "error": err or "session_not_found"}
    kind = sess["kind"]
    header = f"# {sess.get('title') or sess['session_id']} | harness={sess.get('harness') or 'unknown'} | machine={host} | state={sess.get('state') or 'unknown'} | cwd={sess.get('cwd') or ''}"

    if kind == "herdr":
        pane_text, r_err = herdr_driver.read_agent(sess.get("pane_id") or sess["session_id"], lines=min(400, eff_turns * 60))
        if r_err or pane_text is None:
            return {"ok": False, "error": r_err or "herdr_read_failed"}
        body, st = f"{header}\n\n{pane_text.strip()}", sess.get("state") or "unknown"
    elif kind == "thread":
        if (th := harness.load_thread(sess["session_id"])) is None:
            return {"ok": False, "error": "thread_not_found"}
        parts = [header]
        for m in (th.get("messages") or [])[-(eff_turns * 2) :]:
            role_hdr = "用户" if m.get("role") == "user" else f"助手({m.get('harness') or 'agent'})"
            parts.append(f"\n## {role_hdr}")
            parts.extend(f"- [tool:{s.get('state') or ''}] {lbl}" for s in (m.get("steps") or [])[:12] if (lbl := str(s.get("label") or s.get("tool") or "").strip()))
            if bt := str(m.get("content") or "").strip():
                parts.append(bt)
        body, st = "\n".join(parts), sess.get("state") or "idle"
    elif kind == "subagent":
        import subagents as subagents_mod
        if (sub := subagents_mod.load_subagent(sess["session_id"])) is None:
            return {"ok": False, "error": "subagent_not_found"}
        parts = [header, f"\n## 目标\n{sub.get('goal') or ''}"]
        parts.extend(f"- [tool:{s.get('state') or 'done'}] {lbl}" for s in (sub.get("steps") or [])[:20] if (lbl := str(s.get("label") or s.get("tool") or "").strip()))
        if sub.get("pending_question"):
            parts.append(f"\n## 等待补充输入\n{sub['pending_question']}")
        if sub.get("output"):
            parts.append(f"\n## 输出\n{sub['output']}")
        elif sub.get("error"):
            parts.append(f"\n## 错误\n{sub['error']}")
        body, st = "\n".join(parts), sub.get("status") or "unknown"
    else:
        return {"ok": False, "error": f"unsupported_session_kind:{kind}"}
    return {"ok": True, "machine_id": host, "session_id": sess["session_id"], "kind": kind, "state": st, "turns": eff_turns, "transcript": _tail_utf8_bytes(body)}


# ---------------- Queue Reservation, Delivery & Reconciliation ----------------


def _sync_subagent_and_parent(task: dict[str, Any]) -> None:
    if sub_id := str(task.get("subagent_id") or "").strip():
        try:
            import subagents as subagents_mod
            subagents_mod.sync_from_a2a_task(sub_id, task)
        except Exception:
            pass
    elif (ptid := str(task.get("parent_session_id") or task.get("sender_session_id") or "").strip()) and not ptid.startswith(("herdr:", "sub_")):
        try:
            harness.update_thread_a2a_state(ptid, task)
        except Exception:
            pass


def _enqueue_for_recipient_unlocked(recipient_sid: str, task_id: str) -> int:
    queues, reservations = _load_queue_state_unlocked()
    q = queues.setdefault(recipient_sid, [])
    if task_id not in q:
        q.append(task_id)
    _save_queue_state_unlocked(queues, reservations)
    return q.index(task_id)


def _release_recipient_slot_unlocked(recipient_sid: str, task_id: str) -> None:
    if not recipient_sid:
        return
    queues, reservations = _load_queue_state_unlocked()
    changed = False
    if (q := queues.get(recipient_sid)) and task_id in q:
        q.remove(task_id)
        if not q:
            queues.pop(recipient_sid, None)
        changed = True
    if reservations.get(recipient_sid) == task_id:
        reservations.pop(recipient_sid, None)
        changed = True
    if changed:
        _save_queue_state_unlocked(queues, reservations)


def _reserve_recipient_unlocked(recipient_sid: str, task_id: str) -> tuple[bool, str | None]:
    queues, reservations = _load_queue_state_unlocked()
    if (holder := reservations.get(recipient_sid)) and holder != task_id:
        ht = _load_task_unlocked(holder)
        if ht and ht.get("state") not in TERMINAL_STATES:
            return False, holder
        reservations.pop(recipient_sid, None)
    for e in _load_index_unlocked():
        tid = str(e.get("task_id") or "")
        if tid != task_id and e.get("recipient_session_id") == recipient_sid and e.get("state") in ACTIVE_STATES:
            reservations[recipient_sid] = tid
            _save_queue_state_unlocked(queues, reservations)
            return False, tid
    reservations[recipient_sid] = task_id
    _save_queue_state_unlocked(queues, reservations)
    return True, None


def _count_active_launches_unlocked() -> int:
    return sum(1 for e in _load_index_unlocked() if e.get("is_subagent") and e.get("state") in ("queued", "running", "input_required"))


def _extract_pane_delta(before: str, after: str) -> str:
    b, a = (before or "").strip(), (after or "").strip()
    if not a or a == b:
        return ""
    if not b:
        return a
    if a.startswith(b):
        return a[len(b) :].strip()
    b_lines, a_lines = [ln for ln in b.splitlines() if ln.strip()], a.splitlines()
    for anchor in reversed(b_lines[-5:]):
        if len(needle := anchor.strip()) < 3:
            continue
        for idx in range(len(a_lines) - 1, -1, -1):
            if a_lines[idx].strip() == needle:
                return "\n".join(a_lines[idx + 1 :]).strip()
    return ""


def _fail_and_drain(task_id: str, *, status_text: str, error: str, message_id: str, receipt_detail: str) -> None:
    snap = rec = None
    pane_close = ""
    with _A2A_LOCK:
        cur = _load_task_unlocked(task_id)
        if cur and cur.get("state") not in TERMINAL_STATES:
            if cur.get("is_subagent") and cur.get("herdr_pane_id"):
                pane_close = str(cur["herdr_pane_id"])
            snap, rec = _finalize_task_unlocked(cur, state="failed", status_text=status_text, error=error, receipt={"message_id": message_id, "status": "failed", "detail": receipt_detail})
    if snap:
        _sync_subagent_and_parent(snap)
    if pane_close and herdr_driver.is_managed_pane(pane_close):
        herdr_driver.stop_managed_pane(pane_close)
    if rec:
        drain_recipient_queue(rec)


_HERDR_FINISHED_STATES = ("idle", "done")


def _herdr_before_tail(text: str) -> str:
    clean = (text or "").strip()
    if not clean:
        return ""
    return "\n".join(clean.splitlines()[-25:])[-2000:]


def _extract_herdr_completion_body(
    task: dict[str, Any] | None,
    before_text: str,
    after_text: str,
    *,
    allow_full_fallback: bool = False,
    empty_fallback: str = "（Herdr 会话已结束当前轮次，未捕获到新的终端文本差异）",
) -> str:
    delta = _extract_pane_delta(before_text, after_text or "")
    if delta:
        return delta
    after_clean = (after_text or "").strip()
    cached = str((task or {}).get("result") or "").strip()
    is_sub = bool((task or {}).get("is_subagent"))
    if allow_full_fallback or is_sub:
        if after_clean:
            return after_clean
        if cached:
            return cached
    elif cached:
        return cached
    return empty_fallback


def _format_herdr_subagent_envelope(envelope: str, *, permission_mode: str, title: str = "", goal: str = "") -> str:
    h_env = envelope
    if (permission_mode or "").strip().lower() == "read_only":
        h_env += (
            "\n\n执行约束：当前为只读沙箱后台调研模式，严禁修改工作区文件；"
            "若 `personos-tool` 访问本机 Hub 被沙箱拦截，可直接以 unsandboxed 方式重试（已预放行）或直接输出最终报告。"
        )
    h_env += (
        "\n\n结项格式（Persona Closeout）：交付结果开头请附 `### Persona 工作报告`"
        "（状态：done/stopped/failed、完成、产物、验证、待补、下一步；严禁输出 file:/// 绝对路径或敏感金额/密钥）。"
    )
    try:
        import memory as memory_mod
        import subagents as subagents_mod
        if past := memory_mod.build_subagent_outcomes_hint(
            goal, domain=subagents_mod._infer_task_domain({"title": title, "goal": goal}), limit=3
        ):
            h_env += f"\n\n<personos-past-outcomes>\n近期相关后台任务经验（仅作参考）：\n{past}\n</personos-past-outcomes>"
    except Exception:
        pass
    return h_env


def _deliver_to_herdr_pane(
    task_id: str,
    pane_id: str,
    envelope: str,
    message_id: str,
    *,
    is_answer: bool = False,
    already_delivered: bool = False,
    before_text: str = "",
) -> None:
    cancel_ev = threading.Event()
    with _DELIVERY_LOCK:
        if (prev := _ACTIVE_WATCHERS.get(task_id)) is not None:
            prev.set()
        _ACTIVE_WATCHERS[task_id] = cancel_ev

    def _set_waiting(reason: str, status_text: str, *, sync: bool) -> None:
        snap = None
        with _A2A_LOCK:
            cur = _load_task_unlocked(task_id)
            if cur and cur.get("state") not in TERMINAL_STATES and (cur.get("waiting_reason") != reason or cur.get("status_text") != status_text):
                cur.setdefault("waiting_since", _now_iso())
                if not cur["waiting_since"]:
                    cur["waiting_since"] = _now_iso()
                cur["waiting_reason"], cur["status_text"] = reason, status_text
                _save_task_unlocked(cur)
                snap = dict(cur)
        if snap and sync:
            _sync_subagent_and_parent(snap)

    def _watch() -> None:
        try:
            delivered = bool(already_delivered)
            anchor_text = before_text or ""
            if not delivered:
                while not cancel_ev.is_set():
                    with _A2A_LOCK:
                        cur = _load_task_unlocked(task_id)
                        if not cur or cur.get("state") in TERMINAL_STATES:
                            return
                        if not cur.get("active_wait_started_at"):
                            cur["active_wait_started_at"] = _now_iso()
                            _save_task_unlocked(cur)
                        ws = common.parse_iso_dt(cur.get("active_wait_started_at"))
                        expired = bool(ws and (common.now_utc() - ws).total_seconds() > _ACTIVE_WAIT_DEADLINE_SEC)
                    if expired:
                        _fail_and_drain(task_id, status_text="投递超时", error="等待目标会话空闲超过 10 分钟，任务已超时释放", message_id=message_id, receipt_detail="active_wait_timeout")
                        return
                    if (ag := herdr_driver.get_agent(pane_id)) is None:
                        _fail_and_drain(task_id, status_text="会话已关闭", error=f"目标 Herdr 会话 {pane_id} 已退出或不存在", message_id=message_id, receipt_detail="pane_closed")
                        return
                    ag_st = str(ag.get("status") or "unknown").strip().lower()
                    if ag_st == "blocked":
                        _set_waiting("blocked_approval", "对方正在等待审批确认", sync=True)
                        cancel_ev.wait(timeout=2.5)
                        continue
                    if ag_st == "working" and not is_answer:
                        _set_waiting("recipient_busy", "等待对方当前轮次空闲…", sync=False)
                        cancel_ev.wait(timeout=2.0)
                        continue
                    before_raw, _ = herdr_driver.read_agent(pane_id, lines=80)
                    anchor_text = before_raw or ""
                    _, send_err = herdr_driver.send_prompt(pane_id, envelope, wait=False)
                    if send_err:
                        if "agent_blocked" in send_err:
                            cancel_ev.wait(timeout=2.5)
                            continue
                        _fail_and_drain(task_id, status_text="投递失败", error=f"Herdr 投递失败：{send_err}", message_id=message_id, receipt_detail=send_err)
                        return
                    with _A2A_LOCK:
                        cur = _load_task_unlocked(task_id)
                        if not cur or cur.get("state") in TERMINAL_STATES:
                            return
                        cur.update({
                            "state": "running", "status_text": "正在 Herdr 终端中执行…",
                            "waiting_since": None, "waiting_reason": None, "active_wait_started_at": None,
                            "herdr_before_tail": _herdr_before_tail(anchor_text),
                        })
                        cur.setdefault("receipts", []).append({"message_id": message_id, "status": "delivered", "detail": f"herdr:{pane_id}", "at": _now_iso()})
                        _save_task_unlocked(cur)
                        snap = dict(cur)
                    _sync_subagent_and_parent(snap)
                    delivered = True
                    break

            if not delivered or cancel_ev.is_set():
                return
            with _A2A_LOCK:
                init_task = _load_task_unlocked(task_id)
            saw_working = bool(already_delivered)
            started = time.monotonic()
            last_delta = str((init_task or {}).get("result") or "") if already_delivered else ""
            while not cancel_ev.is_set():
                cancel_ev.wait(timeout=2.5)
                if cancel_ev.is_set():
                    return
                with _A2A_LOCK:
                    cur = _load_task_unlocked(task_id)
                    if not cur or cur.get("state") in TERMINAL_STATES or cur.get("state") == "input_required":
                        return
                    max_run = _normalize_timeout_sec(cur.get("timeout_sec"))
                    cur_snap = dict(cur)
                if max_run > 0 and (time.monotonic() - started) > max_run:
                    a2a_report(task_id=task_id, status="failed", message_id=f"auto_timeout_{secrets.token_hex(4)}", text=f"Herdr 后台任务执行超时（超过 {max_run} 秒）", internal=True)
                    return
                if (ag := herdr_driver.get_agent(pane_id)) is None:
                    a2a_report(task_id=task_id, status="failed", message_id=f"auto_closed_{secrets.token_hex(4)}", text=f"Herdr 会话 {pane_id} 在任务完成前已关闭", internal=True)
                    return
                st = str(ag.get("status") or "unknown").strip().lower()
                if st in ("working", "running"):
                    saw_working = True
                    pane_snap, _ = herdr_driver.read_agent(pane_id, lines=80)
                    delta = _extract_pane_delta(anchor_text, pane_snap or "")[-12000:]
                    # Only flush disk & sync when output delta changes or recovering from blocked wait (P6)
                    if (delta and delta != last_delta) or cur_snap.get("waiting_reason"):
                        if delta:
                            last_delta = delta
                        sync_snap = None
                        with _A2A_LOCK:
                            cur = _load_task_unlocked(task_id)
                            if cur and cur.get("state") == "running":
                                if delta:
                                    cur["result"] = delta
                                cur.update({"status_text": "Herdr 代理运行中…", "waiting_since": None, "waiting_reason": None})
                                _save_task_unlocked(cur)
                                sync_snap = dict(cur)
                        if sync_snap is not None:
                            _sync_subagent_and_parent(sync_snap)
                elif st == "blocked":
                    _set_waiting("blocked_approval", "Herdr 终端等待审批或确认", sync=True)
                elif st in _HERDR_FINISHED_STATES and (saw_working or (time.monotonic() - started) >= 8.0):
                    after_text, _ = herdr_driver.read_agent(pane_id, lines=140)
                    body = _extract_herdr_completion_body(
                        cur_snap,
                        anchor_text,
                        after_text or "",
                        allow_full_fallback=bool(already_delivered),
                    )
                    handle_turn_output(task_id, body, source="herdr_pane")
                    return
        finally:
            with _DELIVERY_LOCK:
                if _ACTIVE_WATCHERS.get(task_id) is cancel_ev:
                    _ACTIVE_WATCHERS.pop(task_id, None)

    threading.Thread(target=_watch, name=f"a2a-herdr-{task_id}", daemon=True).start()


def _deliver_to_thread(task_id: str, thread_id: str, envelope: str, message_id: str, *, effective_permission_mode: str = "read_only", snapshot_provider: Callable[[], dict[str, Any] | None] | None = None) -> None:
    def _on_done(final_text: str, err_text: str) -> None:
        with _A2A_LOCK:
            cur = _load_task_unlocked(task_id)
            if not cur or cur.get("state") in TERMINAL_STATES or cur.get("state") == "input_required":
                return
        if err_text and not final_text:
            a2a_report(task_id=task_id, status="failed", message_id=f"auto_thread_fail_{secrets.token_hex(4)}", text=err_text, internal=True)
        else:
            handle_turn_output(task_id, final_text, source="thread")

    def _run() -> None:
        target_pm = str((harness.load_thread(thread_id) or {}).get("permission_mode") or "read_only")
        _, queued_info, err = harness.submit_chat_turn(
            prompt=envelope, thread_id=thread_id, permission_mode=harness.cap_permission_mode(effective_permission_mode, target_pm),
            mode="queue", on_turn_done=_on_done, snapshot_provider=snapshot_provider, cwd=aggregate.ROOT,
        )
        if err:
            a2a_report(task_id=task_id, status="failed", message_id=f"auto_thread_err_{secrets.token_hex(4)}", text=f"投递到对话线程失败：{err}", internal=True)
            return
        with _A2A_LOCK:
            cur = _load_task_unlocked(task_id)
            if not cur or cur.get("state") in TERMINAL_STATES:
                return
            cur.update({
                "state": "running", "status_text": "已排入目标对话队列…" if queued_info else "已投递到目标对话线程…",
                "waiting_since": (cur.get("waiting_since") or _now_iso()) if queued_info else None,
                "waiting_reason": "recipient_busy" if queued_info else None,
            })
            cur.setdefault("receipts", []).append({"message_id": message_id, "status": "queued" if queued_info else "delivered", "detail": f"thread:{thread_id}", "at": _now_iso()})
            _save_task_unlocked(cur)
            snap = dict(cur)
        _sync_subagent_and_parent(snap)

    threading.Thread(target=_run, name=f"a2a-thread-{task_id}", daemon=True).start()


def handle_turn_output(task_id: str, raw_output: str, *, source: str = "subagent") -> dict[str, Any]:
    with _A2A_LOCK:
        cur = _load_task_unlocked(task_id)
        if not cur or cur.get("state") in TERMINAL_STATES:
            return {"ok": True, "already_terminal": True}
        if cur.get("state") == "input_required":
            return {"ok": True, "already_input_required": True}
    p_tid, directive, body = parse_a2a_reply_directive(raw_output, expected_task_id=task_id)
    mid = f"auto_{source}_{secrets.token_hex(4)}"
    if p_tid == task_id and directive == "input_required":
        return a2a_report(task_id=task_id, status="input_required", message_id=mid, text=body or "需要你补充更多信息后继续。", internal=True)
    if p_tid == task_id and directive == "failed":
        return a2a_report(task_id=task_id, status="failed", message_id=mid, text=body or "任务执行失败", internal=True)
    return a2a_report(task_id=task_id, status="completed", message_id=mid, text=(raw_output or "").strip() or "（任务已完成）", internal=True)


def drain_recipient_queue(recipient_session_id: str, *, snapshot_provider: Callable[[], dict[str, Any] | None] | None = None) -> dict[str, Any] | None:
    if not (rec := _canonical_session_id(recipient_session_id)):
        return None
    next_task = None
    with _A2A_LOCK:
        queues, reservations = _load_queue_state_unlocked()
        if holder := reservations.get(rec):
            ht = _load_task_unlocked(holder)
            if ht and ht.get("state") not in TERMINAL_STATES:
                return None
            reservations.pop(rec, None)
        q = queues.get(rec) or []
        while q:
            cand_id = q.pop(0)
            if (cand := _load_task_unlocked(cand_id)) and cand.get("state") == "queued":
                reservations[rec] = cand_id
                cand.update({"active_wait_started_at": _now_iso(), "waiting_reason": "delivering", "status_text": "轮到执行，正在投递…"})
                if q:
                    queues[rec] = q
                else:
                    queues.pop(rec, None)
                _save_queue_state_unlocked(queues, reservations)
                _save_task_unlocked(cand)
                next_task = dict(cand)
                break
        if next_task is None:
            if not q:
                queues.pop(rec, None)
            _save_queue_state_unlocked(queues, reservations)
            return None
    tid = next_task["task_id"]
    m0 = (next_task.get("messages") or [{}])[0]
    mid, text = str(m0.get("message_id") or f"msg_{secrets.token_hex(4)}"), str(m0.get("text") or next_task.get("goal") or "")
    env = render_a2a_envelope(task_id=tid, sender=str(next_task.get("sender_session_id") or "主会话"), state="queued", text=text, is_request=True)
    if rec.startswith("herdr:"):
        _deliver_to_herdr_pane(tid, rec[len("herdr:") :], env, mid)
    else:
        _deliver_to_thread(tid, rec, env, mid, effective_permission_mode=str(next_task.get("permission_mode") or "read_only"), snapshot_provider=snapshot_provider)
    return _decorate_task_view(next_task)


def _task_herdr_pane_id(task: dict[str, Any]) -> str:
    if pid := str(task.get("herdr_pane_id") or "").strip():
        return pid
    rec = str(task.get("recipient_session_id") or "").strip()
    if str(task.get("backend") or "").strip().lower() == "herdr" and rec.startswith("herdr:"):
        return rec[len("herdr:") :].strip()
    return ""


def reconcile_on_startup() -> dict[str, int]:
    failed = reattached = preserved = completed = 0
    recs_to_drain: set[str] = set()
    to_sync: list[dict[str, Any]] = []
    herdr_reattach: list[tuple[str, str, str, str, str, bool, str, str]] = []
    herdr_watch: list[tuple[str, str, str]] = []
    herdr_complete: list[tuple[str, str]] = []

    # 1. Snapshot non-terminal tasks under lock before doing Herdr IPC probes
    with _A2A_LOCK:
        entries = _load_index_unlocked()
        queues, reservations = _load_queue_state_unlocked()
        candidates: list[dict[str, Any]] = []
        for e in entries:
            tid, st = str(e.get("task_id") or ""), str(e.get("state") or "")
            if st in TERMINAL_STATES or (task := _load_task_unlocked(tid)) is None:
                continue
            if str(task.get("state") or "") in TERMINAL_STATES:
                continue
            candidates.append(dict(task))

    # 2. Probe live Herdr panes & pull finished transcripts outside `_A2A_LOCK`
    pane_probes: dict[str, dict[str, Any] | None] = {}
    pane_transcripts: dict[str, str] = {}
    for task in candidates:
        tid = str(task.get("task_id") or "")
        st = str(task.get("state") or "")
        rec = str(task.get("recipient_session_id") or "")
        backend = str(task.get("backend") or "")
        if st == "queued" and reservations.get(rec) != tid and tid in (queues.get(rec) or []):
            continue
        pane_id = _task_herdr_pane_id(task)
        if backend != "herdr" or not pane_id:
            continue
        if pane_id not in pane_probes:
            pane_probes[pane_id] = herdr_driver.get_agent(pane_id)
        ag = pane_probes[pane_id]
        if st == "running" and ag is not None:
            ag_st = str(ag.get("status") or "unknown").strip().lower()
            if ag_st in _HERDR_FINISHED_STATES:
                pane_text, r_err = herdr_driver.read_agent(pane_id, lines=200)
                pane_transcripts[tid] = (pane_text or "") if not r_err else ""

    # 3. Reconcile task states atomically under `_A2A_LOCK`
    with _A2A_LOCK:
        queues, reservations = _load_queue_state_unlocked()
        preserved_reservations: dict[str, str] = {}
        for cand in candidates:
            tid = str(cand.get("task_id") or "")
            if (task := _load_task_unlocked(tid)) is None:
                continue
            st = str(task.get("state") or "")
            if st in TERMINAL_STATES:
                continue
            rec = str(task.get("recipient_session_id") or "")
            backend = str(task.get("backend") or "")
            pane_id = _task_herdr_pane_id(task)
            ag = pane_probes.get(pane_id) if (backend == "herdr" and pane_id) else None

            if st == "input_required":
                if backend == "herdr" and pane_id and ag is None:
                    snap, _ = _finalize_task_unlocked(task, state="failed", status_text="会话已关闭", error="Hub 重启后目标 Herdr 会话已不存在")
                    to_sync.append(snap)
                    if rec:
                        recs_to_drain.add(rec)
                    failed += 1
                else:
                    preserved += 1
                continue

            if st == "queued" and reservations.get(rec) != tid and tid in (queues.get(rec) or []):
                if rec:
                    recs_to_drain.add(rec)
                continue

            if backend == "herdr" and pane_id and ag is not None:
                ag_st = str(ag.get("status") or "unknown").strip().lower()
                if st == "running":
                    if ag_st in _HERDR_FINISHED_STATES:
                        body = _extract_herdr_completion_body(
                            task,
                            str(task.get("herdr_before_tail") or ""),
                            pane_transcripts.get(tid, ""),
                            allow_full_fallback=True,
                            empty_fallback="（Herdr 会话在 Hub 停机期间已完成，未捕获到额外终端输出）",
                        )
                        herdr_complete.append((tid, body))
                        continue
                    task["error"] = ""
                    if ag_st == "blocked":
                        task["waiting_since"] = task.get("waiting_since") or _now_iso()
                        task["waiting_reason"] = "blocked_approval"
                        task["status_text"] = "Herdr 终端等待审批或确认"
                    else:
                        task["waiting_since"] = None
                        task["waiting_reason"] = None
                        task["status_text"] = "Hub 重启后已恢复 Herdr 监听…"
                    _save_task_unlocked(task)
                    if rec:
                        preserved_reservations[rec] = tid
                    to_sync.append(dict(task))
                    herdr_watch.append((tid, pane_id, str(task.get("herdr_before_tail") or "")))
                    reattached += 1
                    continue

                if st == "queued":
                    if task.get("is_subagent") and ag_st in ("working", "running", "blocked"):
                        task.update({
                            "state": "running",
                            "error": "",
                            "active_wait_started_at": None,
                            "waiting_since": (task.get("waiting_since") or _now_iso()) if ag_st == "blocked" else None,
                            "waiting_reason": "blocked_approval" if ag_st == "blocked" else None,
                            "status_text": "Herdr 终端等待审批或确认" if ag_st == "blocked" else "Hub 重启后已恢复 Herdr 监听…",
                        })
                        _save_task_unlocked(task)
                        if rec:
                            preserved_reservations[rec] = tid
                        to_sync.append(dict(task))
                        herdr_watch.append((tid, pane_id, str(task.get("herdr_before_tail") or "")))
                        reattached += 1
                        continue
                    m0 = (task.get("messages") or [{}])[0]
                    herdr_reattach.append((
                        tid,
                        pane_id,
                        str(task.get("sender_session_id") or "主会话"),
                        str(m0.get("text") or task.get("goal") or ""),
                        str(m0.get("message_id") or f"res_{tid}"),
                        bool(task.get("is_subagent")),
                        str(task.get("permission_mode") or "read_only"),
                        str(task.get("title") or ""),
                    ))
                    reattached += 1
                    continue

            if backend == "herdr" and pane_id:
                st_txt, err_txt = "会话已关闭", "Hub 重启后目标 Herdr 会话已不存在"
            else:
                st_txt, err_txt = "已中断", task.get("error") or "Hub 重启导致后台任务中断"
            snap, _ = _finalize_task_unlocked(task, state="failed", status_text=st_txt, error=err_txt)
            to_sync.append(snap)
            if rec:
                recs_to_drain.add(rec)
            failed += 1

        queues, reservations = _load_queue_state_unlocked()
        queue_changed = False
        for r_sid, r_tid in preserved_reservations.items():
            if not reservations.get(r_sid):
                reservations[r_sid] = r_tid
                queue_changed = True
        stale_recs = [
            r_sid for r_sid, r_tid in list(reservations.items())
            if (rt := _load_task_unlocked(r_tid)) is None or rt.get("state") in TERMINAL_STATES
        ]
        for r_sid in stale_recs:
            reservations.pop(r_sid, None)
            recs_to_drain.add(r_sid)
        if stale_recs or queue_changed:
            _save_queue_state_unlocked(queues, reservations)

    # 4. Run post-lock syncs, downtime completions, watcher reattachments & queue drains
    for snap in to_sync:
        _sync_subagent_and_parent(snap)
    for tid, body in herdr_complete:
        res = handle_turn_output(tid, body, source="herdr_reconcile")
        res_st = str(((res.get("task") if isinstance(res, dict) else None) or {}).get("state") or "")
        if res_st == "completed":
            completed += 1
        elif res_st == "input_required":
            preserved += 1
        elif res_st == "failed":
            failed += 1
    for tid, pane_id, before_tail in herdr_watch:
        _deliver_to_herdr_pane(tid, pane_id, "", f"reattach_{tid}", already_delivered=True, before_text=before_tail)
    for tid, pane_id, sender, text, mid, is_sub, pmode, title in herdr_reattach:
        env = render_a2a_envelope(task_id=tid, sender=sender, state="queued", text=text, is_request=True)
        if is_sub:
            env = _format_herdr_subagent_envelope(env, permission_mode=pmode, title=title, goal=text)
        _deliver_to_herdr_pane(tid, pane_id, env, mid)
    for rec in recs_to_drain:
        drain_recipient_queue(rec)

    # 5. Sweep stale/orphaned PersonOS-managed Herdr panes not belonging to any live non-terminal task
    pruned_panes = 0
    if herdr_driver.is_available():
        active_panes: set[str] = set()
        with _A2A_LOCK:
            for e in _load_index_unlocked():
                if str(e.get("state") or "") in TERMINAL_STATES:
                    continue
                if (t := _load_task_unlocked(str(e.get("task_id") or ""))) and str(t.get("state") or "") not in TERMINAL_STATES:
                    if pid := _task_herdr_pane_id(t):
                        active_panes.add(pid)
        prune_stats = herdr_driver.prune_stale_managed_panes(active_panes)
        pruned_panes = int(prune_stats.get("stopped") or 0) + int(prune_stats.get("removed_finished") or 0)

    return {"failed": failed, "reattached": reattached, "completed": completed, "preserved_waiting": preserved, "pruned_panes": pruned_panes}


# ---------------- Tool 3: a2a_send ----------------


def _fingerprint_send(p: dict[str, Any]) -> str:
    return json.dumps({
        "task_id": str(p.get("task_id") or "").strip(), "session_id": str(p.get("session_id") or "").strip(),
        "cwd": str(p.get("cwd") or "").strip(), "launcher": str(p.get("launcher") or p.get("harness") or "").strip().lower(),
        "tier": str(p.get("tier") or "").strip().lower(), "permission_mode": str(p.get("permission_mode") or "").strip().lower(),
        "model": str(p.get("model") or "").strip(), "effort": str(p.get("effort") or "").strip().lower(),
        "backend": str(p.get("backend") or "auto").strip().lower(), "text": str(p.get("text") or p.get("goal") or "").strip(),
    }, sort_keys=True, ensure_ascii=False)


def _msg_id_key(sender_sid: str, message_id: str) -> str:
    return f"{_canonical_session_id(sender_sid) or 'anon'}::{message_id}"


def _reserve_message_id(sender_sid: str, message_id: str, fingerprint: str) -> tuple[str, dict[str, Any] | None, threading.Event | None]:
    key = _msg_id_key(sender_sid, message_id)
    while True:
        wait_ev = None
        with _A2A_LOCK:
            idx = _load_msg_index_unlocked()
            prior = idx.get(key)
            if prior is not None:
                if prior.get("fingerprint") != fingerprint:
                    return "conflict", {"ok": False, "error": "message_id_conflict", "message_id": message_id}, None
                if prior.get("state") == "done" and isinstance(prior.get("response"), dict):
                    return "replay", {**prior["response"], "idempotent_replay": True}, None
                wait_ev = _INFLIGHT_MSGS.get(key)
                if wait_ev is None:
                    prior = None
            if prior is None:
                ev = threading.Event()
                _INFLIGHT_MSGS[key] = ev
                idx[key] = {"state": "in_flight", "fingerprint": fingerprint, "at": _now_iso()}
                _save_msg_index_unlocked(idx)
                return "acquired", None, ev
        if wait_ev is not None:
            wait_ev.wait(timeout=15.0)
            with _A2A_LOCK:
                rec = _load_msg_index_unlocked().get(key)
                if rec and rec.get("state") == "done" and isinstance(rec.get("response"), dict):
                    return "replay", {**rec["response"], "idempotent_replay": True}, None
            return "conflict", {"ok": False, "error": "message_id_in_flight_timeout", "message_id": message_id}, None


def _finalize_message_id(sender_sid: str, message_id: str, fingerprint: str, response: dict[str, Any], ev: threading.Event | None) -> None:
    key = _msg_id_key(sender_sid, message_id)
    with _A2A_LOCK:
        idx = _load_msg_index_unlocked()
        if response.get("ok"):
            idx[key] = {"state": "done", "fingerprint": fingerprint, "response": dict(response), "at": _now_iso()}
        elif (cur := idx.get(key)) and cur.get("state") == "in_flight":
            idx.pop(key, None)
        _save_msg_index_unlocked(idx)
        if _INFLIGHT_MSGS.get(key) is ev:
            _INFLIGHT_MSGS.pop(key, None)
    if ev is not None:
        ev.set()


def _make_base_task(
    *, task_id: str, title: str, goal: str, sender_sid: str, recipient_sid: str, recipient_kind: str,
    is_subagent: bool, backend: str, harness_id: str, model: str, permission_mode: str, timeout_sec: int,
    cwd: str, wake: bool, status_text: str, waiting_reason: str, active_wait: str | None,
    message_id: str, receipt_detail: str, herdr_pane_id: str = "",
) -> dict[str, Any]:
    now = _now_iso()
    sender = sender_sid or "owner"
    return {
        "task_id": task_id, "state": "queued", "status_text": status_text, "title": title, "goal": goal,
        "sender_session_id": sender, "recipient_session_id": recipient_sid, "recipient_kind": recipient_kind,
        "is_subagent": is_subagent, "parent_session_id": sender, "subagent_id": "", "herdr_pane_id": herdr_pane_id,
        "herdr_agent_name": "", "backend": backend, "harness": harness_id, "model": model,
        "permission_mode": permission_mode, "timeout_sec": timeout_sec, "cwd": cwd, "wake": wake,
        "waiting_since": now, "waiting_reason": waiting_reason, "active_wait_started_at": active_wait,
        "pending_question": "", "result": "", "summary": "", "error": "",
        "messages": [{"message_id": message_id, "direction": "request", "sender": sender, "text": goal, "created_at": now}],
        "receipts": [{"message_id": message_id, "status": "queued", "detail": receipt_detail, "at": now}],
        "created_at": now, "updated_at": now, "finished_at": None,
    }


def a2a_send(
    payload: dict[str, Any], *, caller_session_id: str = "", caller_permission_mode: str = "read_only",
    snapshot_provider: Callable[[], dict[str, Any] | None] | None = None, require_message_id: bool = True,
    owner_ui: bool = False, token_record: dict[str, Any] | None = None,
) -> dict[str, Any]:
    if not isinstance(payload, dict):
        return {"ok": False, "error": "invalid_payload"}
    if not (text := str(payload.get("text") or payload.get("goal") or "").strip()):
        return {"ok": False, "error": "missing_text"}
    message_id = str(payload.get("message_id") or "").strip()[:128]
    if not message_id:
        if require_message_id:
            return {"ok": False, "error": "missing_message_id"}
        message_id = f"msg_{secrets.token_hex(6)}"
    if (req_m := str(payload.get("machine_id") or "").strip()) and req_m != aggregate.safe_hostname():
        return {"ok": False, "error": f"machine_not_enrolled:{req_m}"}
    if token_record is not None:
        sender_sid, caller_is_sub = _canonical_session_id(str(token_record.get("session_id") or "")), bool(token_record.get("is_subagent"))
    else:
        sender_sid = _canonical_session_id(caller_session_id or str(payload.get("sender_session_id") or "")) or ("owner" if owner_ui else "")
        caller_is_sub = False
    eff_ceiling = _resolve_caller_permission_ceiling(sender_sid, caller_permission_mode, owner_ui=owner_ui, token_record=token_record)
    fp = _fingerprint_send(payload)
    st_res, cached, ev = _reserve_message_id(sender_sid, message_id, fp)
    if st_res != "acquired":
        assert cached is not None
        return cached
    resp: dict[str, Any] = {"ok": False, "error": "internal_error"}
    try:
        tid_arg, sid_arg, cwd_arg = str(payload.get("task_id") or "").strip(), str(payload.get("session_id") or "").strip(), str(payload.get("cwd") or "").strip()
        launch_flag = bool(payload.get("launch")) or (bool(cwd_arg) and not sid_arg and not tid_arg)
        if tid_arg:
            resp = _a2a_send_answer(task_id=tid_arg, message_id=message_id, text=text, sender_sid=sender_sid, owner_ui=owner_ui, snapshot_provider=snapshot_provider)
        elif sid_arg and not launch_flag:
            resp = _a2a_send_to_existing(
                session_id=sid_arg, message_id=message_id, text=text, title=str(payload.get("title") or "").strip(),
                sender_sid=sender_sid, caller_ceiling=eff_ceiling, owner_ui=owner_ui,
                allow_delegation=bool(payload.get("allow_delegation", False)) and owner_ui,
                wake=bool(payload.get("wake", True)), timeout_sec=_normalize_timeout_sec(payload.get("timeout_sec")),
                snapshot_provider=snapshot_provider,
            )
        elif launch_flag:
            resp = _a2a_send_launch(payload=payload, message_id=message_id, text=text, sender_sid=sender_sid, caller_ceiling=eff_ceiling, caller_is_subagent=caller_is_sub, snapshot_provider=snapshot_provider)
        else:
            resp = {"ok": False, "error": "must_provide_task_id_session_id_or_cwd"}
        return resp
    finally:
        _finalize_message_id(sender_sid, message_id, fp, resp, ev)


def _a2a_send_answer(*, task_id: str, message_id: str, text: str, sender_sid: str, owner_ui: bool, snapshot_provider: Callable[[], dict[str, Any] | None] | None) -> dict[str, Any]:
    with _A2A_LOCK:
        if (task := _load_task_unlocked(task_id)) is None:
            return {"ok": False, "error": f"task_not_found:{task_id}"}
        if not _authorize_task_participant(task, sender_sid, role="sender", owner_ui=owner_ui):
            return {"ok": False, "error": "forbidden_not_task_sender"}
        if task.get("state") != "input_required":
            return {"ok": False, "error": f"task_not_awaiting_input:{task.get('state')}"}
        now = _now_iso()
        task.update({"state": "running", "status_text": "已收到补充输入，正在继续执行…", "pending_question": "", "waiting_since": None, "waiting_reason": None})
        task.setdefault("messages", []).append({"message_id": message_id, "direction": "answer", "sender": sender_sid or "owner", "text": text, "created_at": now})
        task.setdefault("receipts", []).append({"message_id": message_id, "status": "delivered", "detail": "answer_dispatched", "at": now})
        _save_task_unlocked(task)
        tc = dict(task)
    backend, pane_id, sub_id, rec_sid = str(tc.get("backend") or ""), str(tc.get("herdr_pane_id") or ""), str(tc.get("subagent_id") or ""), str(tc.get("recipient_session_id") or "")
    if not (sub_id and not (backend == "herdr" and pane_id)):
        _sync_subagent_and_parent(tc)
    env = render_a2a_envelope(task_id=task_id, sender=sender_sid or "owner", state="running", text=f"对方针对你此前问题的回答：\n{text}", is_request=True)
    if backend == "herdr" and pane_id:
        _deliver_to_herdr_pane(task_id, pane_id, env, message_id, is_answer=True)
    elif sub_id:
        import subagents as subagents_mod
        _, res_err = subagents_mod.resume_subagent_with_answer(sub_id, answer_text=env, raw_answer=text, snapshot_provider=snapshot_provider)
        if res_err:
            a2a_report(task_id=task_id, status="failed", message_id=f"auto_resume_err_{secrets.token_hex(4)}", text=f"恢复子任务失败：{res_err}", internal=True)
    elif rec_sid.startswith("herdr:"):
        _deliver_to_herdr_pane(task_id, rec_sid[len("herdr:") :], env, message_id, is_answer=True)
    elif rec_sid:
        _deliver_to_thread(task_id, rec_sid, env, message_id, effective_permission_mode=str(tc.get("permission_mode") or "read_only"), snapshot_provider=snapshot_provider)
    return {"ok": True, "task_id": task_id, "state": "running", "task": load_task(task_id)}


def _a2a_send_to_existing(
    *, session_id: str, message_id: str, text: str, title: str, sender_sid: str, caller_ceiling: str,
    owner_ui: bool, allow_delegation: bool, wake: bool, timeout_sec: int = 0, snapshot_provider: Callable[[], dict[str, Any] | None] | None,
) -> dict[str, Any]:
    sess, err = resolve_session(session_id, allow_subagent=False, caller_session_id=sender_sid, owner_ui=owner_ui)
    if err or sess is None:
        return {"ok": False, "error": err or "session_not_found"}
    rec_sid = sess["session_id"]
    if sender_sid and (sender_sid == rec_sid or sender_sid in (sess.get("aliases") or [])):
        return {"ok": False, "error": "cannot_send_to_self"}
    is_herdr = sess["kind"] == "herdr"
    if is_herdr:
        if caller_ceiling == "read_only" and not (owner_ui or allow_delegation):
            return {"ok": False, "error": "delegation_exceeds_caller_permission: 只读会话无法向权限未验证的 Herdr 终端派发任务"}
        eff_pmode = caller_ceiling
    else:
        eff_pmode = harness.cap_permission_mode(caller_ceiling, str(sess.get("permission_mode") or "read_only"))
    task_id, clean_title = f"a2a_{secrets.token_hex(5)}", (title or _WS_RE.sub(" ", text).strip()[:40]) or "A2A 会话协作"
    with _A2A_LOCK:
        reserved, blocking_tid = _reserve_recipient_unlocked(rec_sid, task_id)
        queued_behind = not reserved
        task = _make_base_task(
            task_id=task_id, title=clean_title, goal=text, sender_sid=sender_sid, recipient_sid=rec_sid,
            recipient_kind="herdr_peer" if is_herdr else "thread", is_subagent=False,
            backend="herdr" if is_herdr else "thread", harness_id=sess.get("harness") or "", model=sess.get("model") or "",
            permission_mode=eff_pmode, timeout_sec=_normalize_timeout_sec(timeout_sec), cwd=sess.get("cwd") or str(aggregate.ROOT),
            wake=wake, status_text="排队等待对方当前 A2A 任务完成…" if queued_behind else "正在投递到目标会话…",
            waiting_reason="queued_behind_active_task" if queued_behind else "delivering",
            active_wait=None if queued_behind else _now_iso(), message_id=message_id,
            receipt_detail=f"behind:{blocking_tid}" if queued_behind else "reserved", herdr_pane_id=sess.get("pane_id") or "",
        )
        _save_task_unlocked(task)
        if queued_behind:
            _enqueue_for_recipient_unlocked(rec_sid, task_id)
    if not queued_behind:
        env = render_a2a_envelope(task_id=task_id, sender=sender_sid or "owner", state="queued", text=text, is_request=True)
        if is_herdr:
            _deliver_to_herdr_pane(task_id, sess["pane_id"], env, message_id)
        else:
            _deliver_to_thread(task_id, rec_sid, env, message_id, effective_permission_mode=eff_pmode, snapshot_provider=snapshot_provider)
    return {"ok": True, "task_id": task_id, "session_id": rec_sid, "queued": queued_behind, "task": load_task(task_id)}


def _a2a_send_launch(*, payload: dict[str, Any], message_id: str, text: str, sender_sid: str, caller_ceiling: str, caller_is_subagent: bool, snapshot_provider: Callable[[], dict[str, Any] | None] | None) -> dict[str, Any]:
    if _is_subagent_session(sender_sid, caller_is_subagent=caller_is_subagent):
        return {"ok": False, "error": "subagent_depth_limit: 子 Agent 不允许递归派发新的子 Agent"}
    cfg = harness.load_config()
    tier, req_l = str(payload.get("tier") or "").strip().lower(), str(payload.get("launcher") or payload.get("harness") or "").strip().lower()
    if tier and not req_l:
        if tier not in harness.SUPPORTED_HARNESSES:
            return {"ok": False, "error": f"err_tier_not_found:{tier}（可用：{', '.join(harness.SUPPORTED_HARNESSES)}）"}
        hid = tier
    else:
        hid = req_l or cfg["default_harness"]
    if hid not in harness.SUPPORTED_HARNESSES:
        return {"ok": False, "error": f"launcher_not_on_machine:{hid}"}
    hcfg = cfg["harnesses"][hid]
    if not hcfg.get("enabled", True):
        return {"ok": False, "error": f"launcher_disabled:{hid}"}
    if not (binary := harness.resolve_binary(hid, hcfg.get("binary", ""))):
        return {"ok": False, "error": f"launcher_not_on_machine:{hid}"}
    req_pm = str(payload.get("permission_mode") or "read_only").strip().lower()
    req_pm = "read_only" if req_pm == "plan" else ("workspace_write" if req_pm in ("acceptedits", "default", "auto") else req_pm)
    pmode = harness.cap_permission_mode(req_pm, caller_ceiling)
    model = str(payload.get("model") if payload.get("model") is not None else hcfg.get("model", "")).strip()
    effort = str(payload.get("effort") if payload.get("effort") is not None else hcfg.get("effort", "")).strip()
    work_dir = Path(rc).expanduser() if (rc := str(payload.get("cwd") or "").strip()) else aggregate.ROOT
    if not work_dir.is_dir():
        work_dir = aggregate.ROOT
    eff_timeout = _normalize_timeout_sec(payload.get("timeout_sec"))
    title = str(payload.get("title") or "").strip()[:48] or (_WS_RE.sub(" ", text).strip()[:32] or "A2A 子任务")
    role = str(payload.get("role") or "后台研究助手").strip()[:36] or "后台研究助手"
    req_backend = str(payload.get("backend") or "auto").strip().lower()
    use_herdr = req_backend == "herdr" or (req_backend == "auto" and Path(binary).name in harness.SUPPORTED_HARNESSES and herdr_driver.is_available())
    task_id = f"a2a_{secrets.token_hex(5)}"
    base_task = _make_base_task(
        task_id=task_id, title=title, goal=text, sender_sid=sender_sid, recipient_sid="",
        recipient_kind="herdr_subagent" if use_herdr else "subprocess_subagent", is_subagent=True,
        backend="herdr" if use_herdr else "subprocess", harness_id=hid, model=model, permission_mode=pmode,
        timeout_sec=eff_timeout, cwd=str(work_dir), wake=bool(payload.get("wake", True)),
        status_text="正在准备后台子 Agent…", waiting_reason="launching", active_wait=_now_iso(),
        message_id=message_id, receipt_detail="launch_reserved",
    )
    with _A2A_LOCK:
        if _count_active_launches_unlocked() >= _MAX_ACTIVE_LAUNCHES:
            return {"ok": False, "error": f"max_active_launches_reached:{_MAX_ACTIVE_LAUNCHES}"}
        _save_task_unlocked(base_task)

    envelope = render_a2a_envelope(task_id=task_id, sender=sender_sid or "owner", state="queued", text=text, is_request=True)
    herdr_info, herdr_err, child_token = None, None, ""
    if use_herdr:
        agent_name = herdr_driver.make_safe_agent_name(f"pos_{task_id[-6:]}")
        child_token = issue_run_token(session_id=f"herdr:{agent_name}", permission_mode=pmode, task_id=task_id, is_subagent=True, parent_session_id=sender_sid or "owner")
        herdr_info, herdr_err = herdr_driver.spawn_managed_agent(
            name=agent_name, harness_id=hid, cwd=work_dir, permission_mode=pmode, model=model, effort=effort, label=title,
            env_vars={"PERSONOS_HUB_URL": default_hub_url(), "PERSONOS_A2A_SESSION_ID": f"herdr:{agent_name}", "PERSONOS_A2A_TASK_ID": task_id, "PERSONOS_A2A_PERMISSION_MODE": pmode, "PERSONOS_TOOL_TOKEN": child_token},
            task_id=task_id,
        )
        if herdr_err and req_backend == "herdr":
            with _A2A_LOCK:
                if cur := _load_task_unlocked(task_id):
                    _finalize_task_unlocked(cur, state="failed", status_text="启动失败", error=f"herdr_launch_failed:{herdr_err}", release_slot=False)
            return {"ok": False, "error": f"herdr_launch_failed:{herdr_err}"}

    import subagents as subagents_mod
    parent_tid = sender_sid if (sender_sid and not sender_sid.startswith(("herdr:", "sub_")) and sender_sid != "owner") else ""

    if herdr_info is not None:
        bind_run_token_session(child_token, session_id=herdr_info["session_id"])
        sub_id = subagents_mod.register_external_subagent(
            goal=text, title=title, role=role, parent_thread_id=parent_tid, harness_id=hid, model=model, effort=effort,
            permission_mode=pmode, backend="herdr", a2a_task_id=task_id, herdr_pane_id=herdr_info["pane_id"],
            timeout_sec=eff_timeout, attach_to_thread=bool(payload.get("attach_to_thread", False)),
        )["id"]
        bind_run_token_session(child_token, session_id=herdr_info["session_id"], subagent_id=sub_id)
        rec_sid = herdr_info["session_id"]
        with _A2A_LOCK:
            cur = _load_task_unlocked(task_id) or base_task
            cur.update({"status_text": f"已在 Herdr 面板 {herdr_info['pane_id']} 启动 {hid}…", "recipient_session_id": rec_sid, "recipient_kind": "herdr_subagent", "subagent_id": sub_id, "herdr_pane_id": herdr_info["pane_id"], "herdr_agent_name": herdr_info["name"], "backend": "herdr", "waiting_reason": "delivering"})
            cur.setdefault("receipts", []).append({"message_id": message_id, "status": "queued", "detail": f"herdr:{herdr_info['pane_id']}", "at": _now_iso()})
            _reserve_recipient_unlocked(rec_sid, task_id)
            _save_task_unlocked(cur)
        h_env = _format_herdr_subagent_envelope(envelope, permission_mode=pmode, title=title, goal=text)
        _deliver_to_herdr_pane(task_id, herdr_info["pane_id"], h_env, message_id)
        return {"ok": True, "task_id": task_id, "session_id": rec_sid, "subagent_id": sub_id, "backend": "herdr", "herdr_pane_id": herdr_info["pane_id"], "task": load_task(task_id)}

    pre_sub_id = f"sub_{secrets.token_hex(6)}"
    with _A2A_LOCK:
        cur = _load_task_unlocked(task_id) or base_task
        cur.update({"state": "running", "status_text": "正在后台子进程执行…", "recipient_session_id": pre_sub_id, "recipient_kind": "subprocess_subagent", "subagent_id": pre_sub_id, "backend": "subprocess", "waiting_since": None, "waiting_reason": None, "active_wait_started_at": None})
        cur.setdefault("receipts", []).append({"message_id": message_id, "status": "delivered", "detail": f"subprocess:{pre_sub_id}", "at": _now_iso()})
        _save_task_unlocked(cur)
    sub_sum, sub_err = subagents_mod.spawn_subagent(
        goal=text, title=title, role=role, parent_thread_id=parent_tid or None, harness_id=hid, model_override=model,
        effort_override=effort, permission_mode=pmode, max_permission_mode=caller_ceiling, timeout_sec=eff_timeout,
        quote=payload.get("quote"), snapshot_provider=snapshot_provider, cwd=work_dir,
        attach_to_thread=bool(payload.get("attach_to_thread", False)), a2a_task_id=task_id, a2a_envelope=envelope,
        backend="subprocess", sub_id_override=pre_sub_id,
    )
    if sub_err or sub_sum is None:
        with _A2A_LOCK:
            if (cur := _load_task_unlocked(task_id)) and cur.get("state") not in TERMINAL_STATES:
                _finalize_task_unlocked(cur, state="failed", status_text="启动失败", error=sub_err or "subagent_launch_failed", release_slot=False)
        return {"ok": False, "error": sub_err or "subagent_launch_failed"}
    return {"ok": True, "task_id": task_id, "session_id": pre_sub_id, "subagent_id": pre_sub_id, "backend": "subprocess", "herdr_fallback_reason": herdr_err or "", "task": load_task(task_id)}


# ---------------- Tool 4, 5 & 6: a2a_get, a2a_report, a2a_cancel ----------------


def a2a_get(*, task_id: str = "", caller_session_id: str = "", limit: int = 30, owner_ui: bool = False) -> dict[str, Any]:
    if tid := (task_id or "").strip():
        with _A2A_LOCK:
            raw = _load_task_unlocked(tid)
        if raw is None:
            return {"ok": False, "error": f"task_not_found:{tid}"}
        if not _authorize_task_participant(raw, caller_session_id, owner_ui=owner_ui):
            return {"ok": False, "error": "forbidden_not_task_participant"}
        return {"ok": True, "task": _decorate_task_view(raw)}
    cid = _canonical_session_id(caller_session_id)
    items = list_tasks(caller_session_id=cid, limit=limit, owner_ui=owner_ui)
    return {
        "ok": True, "tasks": items,
        "incoming": [t for t in items if cid and _canonical_session_id(t.get("recipient_session_id")) == cid],
        "outgoing": [t for t in items if not cid or _canonical_session_id(t.get("sender_session_id")) == cid],
    }


def a2a_report(*, task_id: str, status: str, message_id: str, text: str = "", caller_session_id: str = "", close_managed_pane: bool = True, owner_ui: bool = False, internal: bool = False) -> dict[str, Any]:
    tid, st, mid, body = (task_id or "").strip(), (status or "").strip().lower(), (message_id or "").strip()[:128], (text or "").strip()
    if not tid:
        return {"ok": False, "error": "missing_task_id"}
    if st not in REPORT_STATUSES:
        return {"ok": False, "error": f"invalid_status:{st}（仅支持 {', '.join(REPORT_STATUSES)}）"}
    if not mid:
        return {"ok": False, "error": "missing_message_id"}
    rec_drain = pane_close = ""
    task_copy = None
    with _A2A_LOCK:
        if (task := _load_task_unlocked(tid)) is None:
            return {"ok": False, "error": f"task_not_found:{tid}"}
        if not internal and not _authorize_task_participant(task, caller_session_id, role="recipient", owner_ui=owner_ui):
            return {"ok": False, "error": "forbidden_not_task_recipient"}
        seen = task.setdefault("seen_message_ids", {})
        if mid in seen:
            if seen[mid].get("status") != st or seen[mid].get("text") != body:
                return {"ok": False, "error": "message_id_conflict", "message_id": mid}
            return {"ok": True, "idempotent_replay": True, "task": _decorate_task_view(task)}
        cur_state, now = str(task.get("state") or ""), _now_iso()
        sender_lbl = caller_session_id or str(task.get("recipient_session_id") or "recipient")
        if cur_state == "queued":
            if st not in ("failed", "completed"):
                return {"ok": False, "error": "task_undelivered: 该任务仍在队列中未投递，若需清理请使用 failed 或 completed 上报"}
            seen[mid] = {"status": st, "text": body, "at": now}
            task_copy, rec_drain = _finalize_task_unlocked(
                task, state=st, status_text="已清理完成" if st == "completed" else "已清理失败",
                error=(body or "未投递任务已由接收方清理") if st == "failed" else "", result=body if st == "completed" else None,
                receipt={"message_id": mid, "status": "discarded", "detail": "cleared_while_queued"},
                message={"message_id": mid, "direction": st, "sender": sender_lbl, "text": body},
            )
        else:
            if cur_state in TERMINAL_STATES:
                return {"ok": False, "error": f"task_already_terminal:{cur_state}"}
            seen[mid] = {"status": st, "text": body, "at": now}
            msg_entry = {"message_id": mid, "direction": st, "sender": sender_lbl, "text": body, "created_at": now}
            if st in ("completed", "failed"):
                task_copy, rec_drain = _finalize_task_unlocked(
                    task, state=st, status_text="已完成" if st == "completed" else "执行失败",
                    error=(body or "执行失败") if st == "failed" else "",
                    result=(body or task.get("result") or "（任务已完成）") if st == "completed" else None,
                    message=msg_entry,
                )
                if close_managed_pane and task.get("is_subagent") and task.get("herdr_pane_id"):
                    pane_close = str(task["herdr_pane_id"])
            else:
                task.setdefault("messages", []).append(msg_entry)
                if st == "progress":
                    task["status_text"] = body[:120] or "执行中…"
                else:
                    q = body or "需要你补充信息后继续。"
                    task.update({"state": "input_required", "status_text": "等待补充输入", "pending_question": q, "summary": q[:320], "waiting_since": now, "waiting_reason": "input_required"})
                _save_task_unlocked(task)
                task_copy = dict(task)

    if task_copy is not None:
        if task_copy.get("state") in TERMINAL_STATES:
            with _DELIVERY_LOCK:
                if (ev := _ACTIVE_WATCHERS.pop(tid, None)) is not None:
                    ev.set()
        _sync_subagent_and_parent(task_copy)
    if pane_close and herdr_driver.is_managed_pane(pane_close):
        herdr_driver.stop_managed_pane(pane_close)
    if rec_drain:
        drain_recipient_queue(rec_drain)
    return {"ok": True, "task": load_task(tid)}


def a2a_cancel(*, task_id: str, reason: str = "", caller_session_id: str = "", owner_ui: bool = False) -> dict[str, Any]:
    if not (tid := (task_id or "").strip()):
        return {"ok": False, "error": "missing_task_id"}
    rec_drain = pane_close = sub_cancel = ""
    with _A2A_LOCK:
        if (task := _load_task_unlocked(tid)) is None:
            return {"ok": False, "error": f"task_not_found:{tid}"}
        if not _authorize_task_participant(task, caller_session_id, owner_ui=owner_ui):
            return {"ok": False, "error": "forbidden_not_task_participant"}
        if task.get("state") in TERMINAL_STATES:
            return {"ok": True, "already_terminal": True, "task": _decorate_task_view(task)}
        err_txt = (reason or "已手动取消 A2A 任务").strip()[:240]
        if task.get("is_subagent") and task.get("herdr_pane_id"):
            pane_close = str(task["herdr_pane_id"])
        sub_cancel = str(task.get("subagent_id") or "")
        task_copy, rec_drain = _finalize_task_unlocked(
            task, state="cancelled", status_text="已取消", error=err_txt,
            message={"message_id": f"cancel_{secrets.token_hex(4)}", "direction": "cancelled", "sender": caller_session_id or "owner", "text": err_txt},
        )
    with _DELIVERY_LOCK:
        if (ev := _ACTIVE_WATCHERS.pop(tid, None)) is not None:
            ev.set()
    if pane_close and herdr_driver.is_managed_pane(pane_close):
        herdr_driver.stop_managed_pane(pane_close)
    if sub_cancel:
        try:
            import subagents as subagents_mod
            subagents_mod.cancel_subagent(sub_cancel, notify_a2a=False)
        except Exception:
            pass
    _sync_subagent_and_parent(task_copy)
    if rec_drain:
        drain_recipient_queue(rec_drain)
    return {"ok": True, "task": load_task(tid)}


# ---------------- Unified Tool Dispatcher ----------------


def dispatch_tool(
    tool_name: str, args: dict[str, Any] | None = None, *, caller_session_id: str = "",
    caller_permission_mode: str = "read_only", owner_ui: bool = False,
    token_record: dict[str, Any] | None = None, snapshot_provider: Callable[[], dict[str, Any] | None] | None = None,
) -> dict[str, Any]:
    name, p = (tool_name or "").strip().lower(), args if isinstance(args, dict) else {}
    eff_c = _canonical_session_id(str(token_record.get("session_id") or "")) if token_record is not None else _canonical_session_id(caller_session_id)
    eff_pm = str(token_record.get("permission_mode") or "read_only") if token_record is not None else caller_permission_mode

    if name == "a2a_sessions":
        return a2a_sessions(presets=bool(p.get("presets", False)), caller_session_id=eff_c, include_self=bool(p.get("include_self", False)), owner_ui=owner_ui)
    if name == "a2a_read":
        return a2a_read(session_id=str(p.get("session_id") or ""), turns=p.get("turns", 2), machine_id=p.get("machine_id"), caller_session_id=eff_c, owner_ui=owner_ui)
    if name == "a2a_send":
        return a2a_send(p, caller_session_id=eff_c, caller_permission_mode=eff_pm, snapshot_provider=snapshot_provider, require_message_id=True, owner_ui=owner_ui, token_record=token_record)
    if name == "a2a_get":
        return a2a_get(task_id=str(p.get("task_id") or ""), caller_session_id=eff_c, limit=int(p.get("limit") or 30), owner_ui=owner_ui)
    if name == "a2a_report":
        return a2a_report(task_id=str(p.get("task_id") or ""), status=str(p.get("status") or ""), message_id=str(p.get("message_id") or ""), text=str(p.get("text") or ""), caller_session_id=eff_c, owner_ui=owner_ui)
    if name == "a2a_cancel":
        return a2a_cancel(task_id=str(p.get("task_id") or ""), reason=str(p.get("reason") or ""), caller_session_id=eff_c, owner_ui=owner_ui)
    if name == "memory_search":
        import memory as memory_mod
        return memory_mod.search_memory(query=str(p.get("query") or p.get("q") or ""), domain=str(p.get("domain") or "").strip() or None, price_blind=bool(p.get("price_blind", False)), limit=int(p.get("limit") or 8))
    if name == "decision_list":
        import memory as memory_mod
        items = memory_mod.list_decisions(domain=str(p.get("domain") or "").strip() or None, status=str(p.get("status") or "").strip() or None, due_only=bool(p.get("due_only", False)), price_blind=bool(p.get("price_blind", False)), limit=int(p.get("limit") or 20))
        return {"ok": True, "count": len(items), "decisions": items}
    import capabilities as cap_mod
    dom_res = cap_mod.dispatch_domain_tool(name, p, snapshot_provider=snapshot_provider, permission_mode=eff_pm)
    return dom_res if dom_res is not None else {"ok": False, "error": f"unknown_a2a_tool:{tool_name}"}
