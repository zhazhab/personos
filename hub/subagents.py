#!/usr/bin/env python3
"""Independent background subagent manager for long-running PersonOS tasks."""
from __future__ import annotations

from datetime import datetime, timezone
import json
from pathlib import Path
import queue
import re
import secrets
import threading
import time
from typing import Any, Callable

import aggregate
import common
import harness

_SUBAGENTS_LOCK = threading.Lock()
_SUBAGENT_RUNS_LOCK = threading.Lock()
_SUBAGENT_WORKERS = 3
_MAX_PENDING_JOBS = 32
_COMPLETED_RUN_TTL_SEC = 180.0
_MAX_RETAINED_COMPLETED_RUNS = 12
_MAX_SUBAGENTS = 60
_DEFAULT_TIMEOUT_SEC = 0
_HERDR_RECONCILE_INTERVAL_SEC = 5.0
_STREAM_PERSIST_INTERVAL_SEC = 3.5

_SUBAGENT_JOB_QUEUE: "queue.Queue[Callable[[], None]]" = queue.Queue(maxsize=_MAX_PENDING_JOBS)
_POOL_STARTED = False
_SUBAGENT_RUNS: dict[str, harness.RunSession] = {}
_SUBAGENT_BACKENDS: dict[str, str] = {}
_SUBAGENT_CANCEL_FLAGS: set[str] = set()
_DELETED_SUBAGENTS: set[str] = set()
_SUBAGENT_GEN: dict[str, int] = {}
_SUBAGENT_PROC_DONE: dict[str, threading.Event] = {}
_HERDR_RECONCILE_TS: dict[str, float] = {}

_SUBAGENT_ID_RE = re.compile(r"^sub_[a-zA-Z0-9_-]{6,48}$")
_CLOSEOUT_XML_RE = re.compile(r"<closeout\b([^>]*)>(.*?)</closeout>", re.DOTALL | re.IGNORECASE)
_CLOSEOUT_SEC_RE = re.compile(r"(?:^|\n)#{1,4}\s*(?:Persona\s*(?:工作报告|work\s*report)|工作报告|结项报告|结论摘要)[^\n]*\n(.*?)(?=\n#{1,3}\s|\Z)", re.DOTALL | re.IGNORECASE)
_CLOSEOUT_KV_RE = re.compile(r"^(?:\*\*)?([A-Za-z_\u4e00-\u9fff]+)(?:\*\*)?\s*[:：]\s*(.+)$")
_CLOSEOUT_SPLIT_RE = re.compile(r"[,，、;；\n]+")
_DID_SPLIT_RE = re.compile(r"[\n;；]+")
_WS_RE = re.compile(r"\s+")

_CLOSEOUT_FIELD_MAP = {
    "status": "status", "状态": "status", "phase": "phase", "阶段": "phase",
    "did": "did", "完成": "did", "完成内容": "did", "结论": "did",
    "artifact": "artifacts", "artifacts": "artifacts", "产物": "artifacts", "交付物": "artifacts",
    "verified": "verified", "验证": "verified", "核验": "verified",
    "missing": "missing", "未完成": "missing", "待补": "missing", "缺口": "missing",
    "waiting": "waiting", "等待": "waiting",
    "next": "next_reply", "next_reply": "next_reply", "下一步": "next_reply", "建议回复": "next_reply",
    "merged": "merged", "deployed": "deployed",
}

_now_iso = common.now_iso


def _normalize_timeout_sec(raw: Any) -> int:
    return common.normalize_timeout_sec(raw, default=_DEFAULT_TIMEOUT_SEC)


def _ensure_worker_pool() -> None:
    global _POOL_STARTED
    with _SUBAGENT_RUNS_LOCK:
        if _POOL_STARTED:
            return
        _POOL_STARTED = True
        for i in range(_SUBAGENT_WORKERS):
            threading.Thread(target=_pool_worker_loop, name=f"subagent-worker-{i}", daemon=True).start()


def _pool_worker_loop() -> None:
    while True:
        job = _SUBAGENT_JOB_QUEUE.get()
        try:
            job()
        except Exception:
            pass
        finally:
            _SUBAGENT_JOB_QUEUE.task_done()


def _prune_subagent_runs_unlocked() -> None:
    now = time.monotonic()
    for sid, fin in [(s, rs.finished_at or rs.created_at) for s, rs in _SUBAGENT_RUNS.items() if rs.done]:
        if (now - fin) > _COMPLETED_RUN_TTL_SEC:
            _SUBAGENT_RUNS.pop(sid, None)
            _SUBAGENT_BACKENDS.pop(sid, None)
            _SUBAGENT_CANCEL_FLAGS.discard(sid)
    rem = sorted(((s, rs.finished_at or rs.created_at) for s, rs in _SUBAGENT_RUNS.items() if rs.done), key=lambda x: x[1])
    for sid, _ in rem[: max(0, len(rem) - _MAX_RETAINED_COMPLETED_RUNS)]:
        _SUBAGENT_RUNS.pop(sid, None)
        _SUBAGENT_BACKENDS.pop(sid, None)
        _SUBAGENT_CANCEL_FLAGS.discard(sid)
    if len(_DELETED_SUBAGENTS) > 256:
        _DELETED_SUBAGENTS.intersection_update(_SUBAGENT_RUNS.keys())


def _is_deleted(sub_id: str) -> bool:
    with _SUBAGENT_RUNS_LOCK:
        return sub_id in _DELETED_SUBAGENTS


def subagents_dir() -> Path:
    return aggregate.DATA_DIR / f"subagents--{aggregate.safe_hostname()}"


def _index_path() -> Path:
    return subagents_dir() / "index.json"


def _task_path(sub_id: str) -> Path | None:
    return subagents_dir() / f"{sub_id}.json" if _SUBAGENT_ID_RE.match(sub_id or "") else None


def _load_index_unlocked() -> list[dict[str, Any]]:
    raw, _ = common.read_json_stat_cached(_index_path())
    return [x for x in raw if isinstance(x, dict) and x.get("id")] if isinstance(raw, list) else []


def _save_index_unlocked(entries: list[dict[str, Any]]) -> None:
    entries.sort(key=lambda x: str(x.get("updated_at") or x.get("created_at") or ""), reverse=True)
    for stale in entries[_MAX_SUBAGENTS:]:
        if (tp := _task_path(str(stale.get("id") or ""))) and tp.exists():
            tp.unlink(missing_ok=True)
    harness._atomic_write_json(_index_path(), entries[:_MAX_SUBAGENTS])


def _summary_of(task: dict[str, Any]) -> dict[str, Any]:
    return {
        "id": task["id"], "parent_thread_id": task.get("parent_thread_id") or "",
        "parent_message_id": task.get("parent_message_id") or "", "a2a_task_id": task.get("a2a_task_id") or "",
        "backend": task.get("backend") or "subprocess", "herdr_pane_id": task.get("herdr_pane_id") or "",
        "title": task.get("title") or "后台子任务", "goal": str(task.get("goal") or "")[:240],
        "role": task.get("role") or "后台子 Agent", "harness": task.get("harness") or "agy",
        "model": task.get("model") or "", "effort": task.get("effort") or "",
        "permission_mode": task.get("permission_mode") or "read_only", "status": task.get("status") or "queued",
        "status_text": task.get("status_text") or "", "pending_question": str(task.get("pending_question") or "")[:400],
        "summary": str(task.get("summary") or "")[:360], "error": str(task.get("error") or "")[:240],
        "steps_count": len(task.get("steps") or []), "duration_ms": task.get("duration_ms"),
        "run_id": task.get("run_id") or "", "created_at": task.get("created_at"),
        "started_at": task.get("started_at"), "finished_at": task.get("finished_at"),
        "updated_at": task.get("updated_at") or task.get("created_at"),
    }


def _save_task(task: dict[str, Any]) -> None:
    sid = str(task.get("id") or "")
    if not (tp := _task_path(sid)) or _is_deleted(sid):
        return
    with _SUBAGENTS_LOCK:
        if _is_deleted(sid):
            return
        task["updated_at"] = _now_iso()
        harness._atomic_write_json(tp, task)
        entries = [e for e in _load_index_unlocked() if e.get("id") != task["id"]]
        entries.insert(0, _summary_of(task))
        _save_index_unlocked(entries)


def _load_subagent_raw(sub_id: str) -> dict[str, Any] | None:
    if not (tp := _task_path(sub_id)):
        return None
    with _SUBAGENTS_LOCK:
        if not tp.exists():
            return None
        try:
            data = json.loads(tp.read_text(encoding="utf-8"))
            return data if isinstance(data, dict) else None
        except Exception:
            return None


def _make_subagent_title(title: str, goal: str) -> str:
    if clean := _WS_RE.sub(" ", (title or "").strip()):
        return clean[:48]
    g = _WS_RE.sub(" ", (goal or "").strip())
    return (g[:30] + ("…" if len(g) > 30 else "")) if g else "后台子任务"


def _build_subagent_system_instructions(role: str, permission_mode: str) -> str:
    mode_desc = (
        "允许读写本机工作区（禁止自动写回 Intervals.icu / 训记 / Portfolio 等外部系统，如需变更仅产出草稿供用户确认）"
        if permission_mode == "workspace_write"
        else "严格只读模式（仅分析、检索与生成报告，不修改任何文件）"
    )
    return "\n".join([
        f"你是 PersonOS 主会话派发的独立后台子 Agent（角色：{role}）。",
        "- 你正在后台独立执行一项长程/深度任务，不会阻塞用户的主对话；请扎实完成调研、查阅本地文件或分析，给出完整、可验证的结果。",
        "- 结项格式（Persona Closeout）：回复开头用 `### Persona 工作报告` 给出简洁结构化字段（省略空项），随后附详细依据：",
        "  - 状态：done / stopped / failed",
        "  - 完成：1–2 句核心结果",
        "  - 产物：涉及的文件名或文档（用行内代码短名，严禁 `file:///` 绝对路径）",
        "  - 验证：实际跑过的测试/核验结果",
        "  - 待补：若有未完成或风险项简述",
        "  - 下一步：如需用户决策或跟进给出简短建议",
        f"- 权限与铁律：{mode_desc}；绝不编造数字，不泄露精确持仓股数、成本、账户余额或密钥；不要输出 `personos-subagent` 递归派发块。",
    ])


# ---------------- Persona Closeout Parser & Lifecycle Helpers ----------------


def _normalize_receipt_status(task_status: str, closeout_status: str, error_text: str) -> str:
    ts, cs, err = (task_status or "").strip().lower(), (closeout_status or "").strip().lower(), (error_text or "").strip().lower()
    if ts == "cancelled":
        return "stopped"
    if ts == "failed":
        return "interrupted" if any(t in err for t in ("超时", "timeout", "中断", "重启", "已关闭", "closed", "interrupted")) else "failed"
    if cs in ("failed", "error", "失败"):
        return "failed"
    if cs in ("interrupted", "timeout", "中断", "超时"):
        return "interrupted"
    if cs in ("stopped", "cancelled", "partial", "blocked", "已停止", "已取消", "部分完成"):
        return "stopped"
    return "done"


def parse_closeout(markdown_text: str, *, task: dict[str, Any] | None = None) -> dict[str, Any]:
    text, t, parsed = (markdown_text or "").strip(), task or {}, {}
    if xml_m := _CLOSEOUT_XML_RE.search(text):
        attrs, body = xml_m.group(1) or "", xml_m.group(2) or ""
        for k in ("status", "phase"):
            if am := re.search(rf'{k}\s*=\s*["\']([^"\']+)["\']', attrs, re.IGNORECASE):
                parsed[k] = am.group(1).strip()
        for tag in ("status", "phase", "did", "artifact", "artifacts", "verified", "missing", "waiting", "next", "next_reply"):
            if tm := re.search(rf"<{tag}\b[^>]*>(.*?)</{tag}>", body, re.DOTALL | re.IGNORECASE):
                if val := _WS_RE.sub(" ", tm.group(1)).strip():
                    parsed[_CLOSEOUT_FIELD_MAP.get(tag.lower(), tag.lower())] = val
    if not parsed.get("did"):
        sec_m = _CLOSEOUT_SEC_RE.search(text)
        section = sec_m.group(1) if sec_m else text[:1800]
        for ln in section.splitlines():
            clean_ln = ln.strip().lstrip("-*• ").strip()
            if clean_ln and (km := _CLOSEOUT_KV_RE.match(clean_ln)):
                if (canon := _CLOSEOUT_FIELD_MAP.get(km.group(1).strip().lower())) and not parsed.get(canon):
                    if val := km.group(2).strip().strip("`*\"'「」[] ").strip():
                        parsed[canon] = val
    error_text = str(t.get("error") or "").strip()
    norm_st = _normalize_receipt_status(str(t.get("status") or "completed"), parsed.get("status", ""), error_text)
    did_text = (parsed.get("did") or "").strip()
    if not did_text:
        if norm_st == "done":
            did_text = str(t.get("summary") or common.extract_summary(text) or "已完成后台任务")
        else:
            did_text = error_text or str(t.get("summary") or ("后台任务已停止" if norm_st == "stopped" else "后台任务未正常完成"))
    artifacts: list[str] = []
    for p in _CLOSEOUT_SPLIT_RE.split(parsed.get("artifacts", "")):
        c = p.strip().strip("`\"' ").lstrip("-•* ").strip()
        if c and not c.startswith("file:///") and c not in artifacts:
            artifacts.append(c[:80])
            if len(artifacts) >= 6:
                break
    verified = (parsed.get("verified") or "").strip()
    for extra_k, lbl in (("merged", "Merged"), ("deployed", "Deployed")):
        if parsed.get(extra_k):
            verified = f"{verified} · {lbl}: {parsed[extra_k]}".strip(" ·")
    did_items = [x[:180] for p in _DID_SPLIT_RE.split(did_text) if (x := p.strip().lstrip("-•* ").strip())][:4] or ([did_text[:180]] if did_text else [])
    return {
        "subagent_id": str(t.get("id") or ""), "title": str(t.get("title") or "后台子任务")[:80],
        "status": norm_st, "phase": (parsed.get("phase") or str(t.get("role") or ""))[:40],
        "did": did_items, "artifacts": artifacts, "verified": verified[:200],
        "missing": (parsed.get("missing") or "").strip()[:200], "waiting": (parsed.get("waiting") or "").strip()[:200],
        "next_reply": (parsed.get("next_reply") or "").strip()[:200], "summary": did_text[:320],
        "duration_ms": t.get("duration_ms"), "error": error_text[:240],
        "created_at": str(t.get("finished_at") or _now_iso()),
    }


def _infer_task_domain(task: dict[str, Any]) -> str:
    try:
        import context_engine
        intents = context_engine.classify_turn_intents(f"{task.get('title') or ''} {task.get('goal') or ''}")
        return next((d for d in ("body", "investing", "cashflow") if d in intents), "general")
    except Exception:
        return "general"


def _sync_parent_thread(task: dict[str, Any]) -> None:
    if not _is_deleted(str(task.get("id") or "")) and (ptid := str(task.get("parent_thread_id") or "").strip()):
        harness.update_thread_subagent_state(ptid, task)


def _finalize_subagent_outcome(task: dict[str, Any]) -> None:
    sid = str(task.get("id") or "").strip()
    if not sid or _is_deleted(sid) or str(task.get("status") or "") not in ("completed", "failed", "cancelled"):
        return
    receipt = parse_closeout(str(task.get("output") or ""), task=task)
    task["closeout"] = receipt
    _save_task(task)
    if ptid := str(task.get("parent_thread_id") or "").strip():
        try:
            harness.append_subagent_receipt_message(
                ptid, receipt=receipt,
                source={"kind": "subagent_receipt", "label": str(task.get("title") or "后台子任务"), "subagent_id": sid, "detail": str(task.get("role") or "后台子 Agent")},
                harness_id=str(task.get("harness") or ""), model=str(task.get("model") or ""), duration_ms=task.get("duration_ms"),
            )
        except Exception:
            pass
    try:
        import memory as memory_mod
        did_j = "；".join(receipt["did"]) if isinstance(receipt.get("did"), list) else str(receipt.get("did") or "")
        memory_mod.record_task_outcome(
            subagent_id=sid, title=receipt["title"], status=receipt["status"], role=str(task.get("role") or ""),
            domain=_infer_task_domain(task), did=did_j or receipt["summary"], artifacts=receipt["artifacts"],
            verified=receipt["verified"], missing=receipt["missing"], error=receipt["error"], duration_ms=task.get("duration_ms"),
        )
    except Exception:
        pass


def _notify_completion(task: dict[str, Any]) -> None:
    if _is_deleted(str(task.get("id") or "")):
        return
    copy_map = {
        "input_required": ("PersonOS 后台子任务需要补充输入", "后台任务提出了一个需要你确认的问题，打开 PersonOS 回复后继续"),
        "completed": ("PersonOS 后台子任务已完成", "后台任务已完成，打开 PersonOS 查看完整结果"),
        "failed": ("PersonOS 后台子任务执行失败", "后台任务执行失败，打开 PersonOS 查看详情"),
    }
    if (st := task.get("status")) not in copy_map:
        return
    try:
        import notify as notify_mod
        title, body = copy_map[st]
        notify_mod.dispatch(title=title, body=body, key=f"subagent:{task['id']}:{st}", category="chat", level="normal", deeplink="personos://chat", thread_id=str(task.get("parent_thread_id") or "").strip() or None, subagent_id=str(task.get("id") or "").strip() or None)
    except Exception:
        pass


def _report_a2a_internal(task: dict[str, Any], status: str, text: str, prefix: str) -> None:
    if not (a2a_tid := str(task.get("a2a_task_id") or "").strip()):
        return
    try:
        import a2a as a2a_mod
        a2a_mod.a2a_report(task_id=a2a_tid, status=status, message_id=f"{prefix}_{secrets.token_hex(4)}", text=text, caller_session_id=str(task.get("id") or ""), internal=True)
    except Exception:
        pass


def _publish_terminal(rs: harness.RunSession | None, task: dict[str, Any]) -> None:
    if rs is None or rs.done:
        return
    sid, st, a2a_tid = str(task.get("id") or ""), str(task.get("status") or ""), str(task.get("a2a_task_id") or "")
    if st == "completed":
        rs.publish("done", {"subagent_id": sid, "a2a_task_id": a2a_tid, "parent_thread_id": task.get("parent_thread_id") or "", "status": "completed", "title": task["title"], "output": task.get("output") or "", "summary": task.get("summary") or "", "steps": task.get("steps") or [], "duration_ms": task.get("duration_ms") or 0, "task": _summary_of(task)})
    elif st == "input_required":
        rs.publish("done", {"subagent_id": sid, "a2a_task_id": a2a_tid, "status": "input_required", "pending_question": task.get("pending_question") or "", "output": task.get("output") or "", "summary": task.get("summary") or "", "task": _summary_of(task)})
    elif st in ("failed", "cancelled"):
        rs.publish("error", {"subagent_id": sid, "a2a_task_id": a2a_tid, "status": st, "error": task.get("error") or "执行失败", "output": task.get("output") or "", "summary": task.get("summary") or "", "duration_ms": task.get("duration_ms") or 0})


def _finish_subagent(
    task: dict[str, Any], *, status: str, status_text: str, error: str = "", pending_question: str = "",
    rs: harness.RunSession | None = None, notify: bool = False, a2a_prefix: str = "", a2a_text: str = "",
) -> None:
    task["status"], task["status_text"] = status, status_text
    if status == "input_required":
        task["pending_question"] = pending_question[:800]
        task["summary"] = pending_question[:320]
    else:
        task["pending_question"] = ""
        task["error"] = error
        task["finished_at"] = task.get("finished_at") or _now_iso()
    _save_task(task)
    _sync_parent_thread(task)
    if status in ("completed", "failed", "cancelled"):
        _finalize_subagent_outcome(task)
    if notify:
        _notify_completion(task)
    if a2a_prefix:
        _report_a2a_internal(task, status, a2a_text or error or pending_question or task.get("output") or "", a2a_prefix)
    _publish_terminal(rs, task)


# ---------------- Query, Herdr Reconciliation & Control ----------------


def _maybe_reconcile_herdr_task(sub_id: str, data: dict[str, Any]) -> dict[str, Any]:
    if data.get("backend") != "herdr" or data.get("status") not in ("queued", "running"):
        return data
    now_m = time.monotonic()
    with _SUBAGENT_RUNS_LOCK:
        if (now_m - _HERDR_RECONCILE_TS.get(sub_id, 0.0)) < _HERDR_RECONCILE_INTERVAL_SEC:
            return data
        _HERDR_RECONCILE_TS[sub_id] = now_m
    try:
        import a2a as a2a_mod
        import herdr_driver
        a2a_tid = str(data.get("a2a_task_id") or "").strip()
        if a2a_tid:
            a2a_task = a2a_mod.load_task(a2a_tid)
            if a2a_task and str(a2a_task.get("state") or "") in ("completed", "failed", "cancelled", "input_required"):
                sync_from_a2a_task(sub_id, a2a_task)
                return _load_subagent_raw(sub_id) or data
            if a2a_mod.has_active_watcher(a2a_tid):
                return data
        pane_id = str(data.get("herdr_pane_id") or "").strip()
        if not pane_id or not herdr_driver.is_available():
            return data
        ag, get_err = herdr_driver.get_agent_checked(pane_id)
        if get_err == "ipc_error":
            return data
        if ag is None:
            if a2a_tid:
                a2a_mod.a2a_report(task_id=a2a_tid, status="failed", message_id=f"reconcile_closed_{secrets.token_hex(4)}", text="Herdr 终端已关闭，任务未收到结项上报", internal=True)
                return _load_subagent_raw(sub_id) or data
            _finish_subagent(data, status="failed", status_text="已中断", error=data.get("error") or "Herdr 终端已关闭")
            return data
        if data.get("status") == "running" and str(ag.get("status") or "").lower() in ("done", "idle"):
            created_dt = aggregate.parse_iso_dt(data.get("started_at") or data.get("created_at"))
            if ((datetime.now(timezone.utc) - created_dt).total_seconds() if created_dt else 999.0) >= 15.0:
                pane_text, r_err = herdr_driver.read_agent(pane_id, lines=140)
                if not r_err and (body := (pane_text or "").strip()) and a2a_tid:
                    a2a_mod.handle_turn_output(a2a_tid, body, source="herdr_reconcile")
                    return _load_subagent_raw(sub_id) or data
    except Exception:
        pass
    return data


def load_subagent(sub_id: str) -> dict[str, Any] | None:
    if (data := _load_subagent_raw(sub_id)) is None:
        return None
    if data.get("backend") == "herdr" and data.get("status") in ("queued", "running"):
        data = _maybe_reconcile_herdr_task(sub_id, data)
    with _SUBAGENT_RUNS_LOCK:
        rs = _SUBAGENT_RUNS.get(sub_id)
        live = rs is not None and not rs.done
    data["live"] = live or (data.get("backend") == "herdr" and data.get("status") in ("queued", "running"))
    if not live and data.get("status") in ("queued", "running") and data.get("backend") != "herdr":
        data.update({"status": "failed", "error": data.get("error") or "Hub 重启导致后台任务中断", "status_text": "已中断"})
    return data


def list_subagents(*, thread_id: str | None = None, limit: int = 30) -> list[dict[str, Any]]:
    tid = (thread_id or "").strip()
    with _SUBAGENTS_LOCK:
        entries = _load_index_unlocked()
    reconciled = False
    for e in entries:
        if e.get("backend") == "herdr" and e.get("status") in ("queued", "running"):
            if (raw := _load_subagent_raw(sid := str(e.get("id") or ""))) is not None:
                if _maybe_reconcile_herdr_task(sid, raw).get("status") != e.get("status"):
                    reconciled = True
    if reconciled:
        with _SUBAGENTS_LOCK:
            entries = _load_index_unlocked()
    with _SUBAGENT_RUNS_LOCK:
        live_ids = {sid for sid, rs in _SUBAGENT_RUNS.items() if not rs.done}
    out: list[dict[str, Any]] = []
    cap = max(1, min(limit, _MAX_SUBAGENTS))
    for e in entries:
        if tid and str(e.get("parent_thread_id") or "") != tid:
            continue
        it = dict(e)
        if it.get("status") in ("queued", "running") and it.get("id") not in live_ids and it.get("backend") != "herdr":
            it.update({"status": "failed", "status_text": "已中断", "error": it.get("error") or "Hub 重启导致后台任务中断"})
        it["live"] = it.get("id") in live_ids or (it.get("backend") == "herdr" and it.get("status") in ("queued", "running"))
        out.append(it)
        if len(out) >= cap:
            break
    return out


def running_count(thread_id: str | None = None) -> int:
    return sum(1 for x in list_subagents(thread_id=thread_id, limit=_MAX_SUBAGENTS) if x.get("status") in ("queued", "running", "input_required"))


def get_subagent_run(sub_id: str) -> harness.RunSession | None:
    with _SUBAGENT_RUNS_LOCK:
        _prune_subagent_runs_unlocked()
        return _SUBAGENT_RUNS.get((sub_id or "").strip())


def active_subprocess_run_count() -> int:
    with _SUBAGENT_RUNS_LOCK:
        _prune_subagent_runs_unlocked()
        return sum(1 for sid, rs in _SUBAGENT_RUNS.items() if not rs.done and _SUBAGENT_BACKENDS.get(sid) != "herdr")


def notify_server_reloading(payload: dict[str, Any]) -> int:
    with _SUBAGENT_RUNS_LOCK:
        _prune_subagent_runs_unlocked()
        active = [rs for rs in _SUBAGENT_RUNS.values() if not rs.done]
    for rs in active:
        rs.publish("server_reloading", dict(payload))
    return len(active)


def close_streams_for_reload() -> None:
    with _SUBAGENT_RUNS_LOCK:
        active = [rs for rs in _SUBAGENT_RUNS.values() if not rs.done]
    for rs in active:
        rs.close_for_reload()


def cancel_active_subprocess_runs_for_timeout() -> list[harness.RunSession]:
    with _SUBAGENT_RUNS_LOCK:
        active = [(sid, rs) for sid, rs in _SUBAGENT_RUNS.items() if not rs.done and _SUBAGENT_BACKENDS.get(sid) != "herdr"]
        for sid, _ in active:
            _SUBAGENT_CANCEL_FLAGS.add(sid)
    sessions = [rs for _, rs in active]
    for rs in sessions:
        rs.cancel()
    return sessions


def reconcile_on_startup() -> dict[str, int]:
    """Finalize orphaned in-process subagents, rehydrate live Herdr SSE sessions, and backfill missed receipts."""
    interrupted = receipts_backfilled = rehydrated_herdr = 0
    now_utc = datetime.now(timezone.utc)
    with _SUBAGENTS_LOCK:
        entries = _load_index_unlocked()
    with _SUBAGENT_RUNS_LOCK:
        live_ids = {sid for sid, rs in _SUBAGENT_RUNS.items() if not rs.done}
    for e in entries:
        sid = str(e.get("id") or "").strip()
        if not sid or sid in live_ids:
            continue
        backend = str(e.get("backend") or "subprocess")
        st = str(e.get("status") or "")
        if backend == "herdr" and st in ("queued", "running"):
            if (task := _load_subagent_raw(sid)) is not None and task.get("status") in ("queued", "running") and not _is_deleted(sid):
                rs = harness.RunSession(run_id=str(task.get("run_id") or f"run_{sid}"), thread_id=sid)
                rs.publish("status", {"text": str(task.get("status_text") or "运行中…"), "status": str(task.get("status") or "running")})
                with _SUBAGENT_RUNS_LOCK:
                    _prune_subagent_runs_unlocked()
                    if sid not in _SUBAGENT_RUNS or _SUBAGENT_RUNS[sid].done:
                        _SUBAGENT_RUNS[sid] = rs
                        _SUBAGENT_BACKENDS[sid] = "herdr"
                        rehydrated_herdr += 1
        elif backend != "herdr" and st in ("queued", "running"):
            if (task := _load_subagent_raw(sid)) is not None and task.get("status") in ("queued", "running"):
                _finish_subagent(
                    task,
                    status="failed",
                    status_text="已中断",
                    error=task.get("error") or "Hub 重启导致后台任务中断",
                    notify=False,
                )
                interrupted += 1
        elif st in ("completed", "failed", "cancelled") and str(e.get("parent_thread_id") or "").strip():
            fin_dt = aggregate.parse_iso_dt(e.get("finished_at") or e.get("updated_at"))
            age_sec = (now_utc - fin_dt).total_seconds() if fin_dt else 999999.0
            if age_sec <= 86400.0:
                if (task := _load_subagent_raw(sid)) is not None and not _is_deleted(sid):
                    receipt = task.get("closeout") if isinstance(task.get("closeout"), dict) else parse_closeout(str(task.get("output") or ""), task=task)
                    if harness.append_subagent_receipt_message(
                        str(task.get("parent_thread_id") or ""),
                        receipt=receipt,
                        source={"kind": "subagent_receipt", "label": str(task.get("title") or "后台子任务"), "subagent_id": sid, "detail": str(task.get("role") or "后台子 Agent")},
                        harness_id=str(task.get("harness") or ""),
                        model=str(task.get("model") or ""),
                        duration_ms=task.get("duration_ms"),
                    ):
                        receipts_backfilled += 1
    return {"interrupted": interrupted, "receipts_backfilled": receipts_backfilled, "rehydrated_herdr": rehydrated_herdr}


def cancel_subagent(sub_id: str, *, notify_a2a: bool = True) -> bool:
    if not (sid := (sub_id or "").strip()):
        return False
    with _SUBAGENT_RUNS_LOCK:
        _SUBAGENT_CANCEL_FLAGS.add(sid)
        rs = _SUBAGENT_RUNS.get(sid)
    task = load_subagent(sid)
    pane_id, a2a_tid = str((task or {}).get("herdr_pane_id") or "").strip(), str((task or {}).get("a2a_task_id") or "").strip()
    cancelled = rs.cancel() if (rs is not None and not rs.done) else False
    if pane_id:
        try:
            import herdr_driver
            if herdr_driver.is_managed_pane(pane_id):
                herdr_driver.stop_managed_pane(pane_id)
                cancelled = True
        except Exception:
            pass
    if task and task.get("status") in ("queued", "running", "input_required"):
        _finish_subagent(task, status="cancelled", status_text="已取消", error="用户已取消该后台任务", rs=rs)
        cancelled = True
    if notify_a2a and a2a_tid:
        try:
            import a2a as a2a_mod
            a2a_mod.a2a_cancel(task_id=a2a_tid, reason="用户已取消该后台任务", owner_ui=True)
        except Exception:
            pass
    return cancelled


def delete_subagent(sub_id: str) -> bool:
    sid = (sub_id or "").strip()
    if not (tp := _task_path(sid)):
        return False
    prev_task = _load_subagent_raw(sid)
    pane_id = str((prev_task or {}).get("herdr_pane_id") or "").strip()
    a2a_tid = str((prev_task or {}).get("a2a_task_id") or "").strip()
    with _SUBAGENT_RUNS_LOCK:
        _DELETED_SUBAGENTS.add(sid)
        _SUBAGENT_CANCEL_FLAGS.add(sid)
        _SUBAGENT_BACKENDS.pop(sid, None)
        rs = _SUBAGENT_RUNS.pop(sid, None)
    if rs is not None and not rs.done:
        rs.cancel()
    with _SUBAGENTS_LOCK:
        existed = tp.exists()
        if existed:
            tp.unlink(missing_ok=True)
        entries = _load_index_unlocked()
        kept = [e for e in entries if e.get("id") != sid]
        if len(kept) != len(entries):
            existed = True
            _save_index_unlocked(kept)
    if pane_id:
        try:
            import herdr_driver
            if herdr_driver.is_managed_pane(pane_id):
                herdr_driver.stop_managed_pane(pane_id)
        except Exception:
            pass
    if a2a_tid:
        try:
            import a2a as a2a_mod
            a2a_mod.a2a_cancel(task_id=a2a_tid, reason="用户已删除该后台任务", owner_ui=True)
        except Exception:
            pass
    return existed


# ---------------- Registration, A2A Sync & Subprocess Execution ----------------


def _make_task_record(
    *, sub_id: str, run_id: str, parent_thread_id: str, parent_message_id: str, a2a_task_id: str,
    backend: str, herdr_pane_id: str, title: str, goal: str, role: str, quote: Any,
    harness_id: str, model: str, effort: str, permission_mode: str, timeout_sec: int,
    status: str, status_text: str, started_at: str | None, session_id: str = "",
) -> dict[str, Any]:
    now = _now_iso()
    return {
        "id": sub_id, "parent_thread_id": parent_thread_id, "parent_message_id": parent_message_id,
        "a2a_task_id": a2a_task_id, "backend": backend, "herdr_pane_id": herdr_pane_id,
        "card_id": f"card_{secrets.token_hex(5)}", "title": title, "goal": goal, "role": role,
        "quote": quote, "harness": harness_id, "model": model, "effort": effort,
        "permission_mode": permission_mode, "timeout_sec": timeout_sec, "status": status,
        "status_text": status_text, "pending_question": "", "steps": [], "output": "",
        "summary": "", "error": "", "session_id": session_id, "run_id": run_id,
        "duration_ms": 0, "created_at": now, "started_at": started_at, "finished_at": None, "updated_at": now,
    }


def _attach_and_init_rs(task: dict[str, Any], *, attach_to_thread: bool, init_status_text: str) -> harness.RunSession:
    _save_task(task)
    if attach_to_thread:
        attached = harness.attach_subagent_dispatch_to_thread(
            thread_id=task["parent_thread_id"] or None, task=task, harness_id=task["harness"],
            model=task["model"], effort=task["effort"], permission_mode=task["permission_mode"],
        )
        if attached and not task["parent_thread_id"]:
            task["parent_thread_id"] = attached["id"]
            _save_task(task)
    rs = harness.RunSession(run_id=task["run_id"], thread_id=task["parent_thread_id"] or task["id"])
    rs.publish("meta", {
        "subagent_id": task["id"], "a2a_task_id": task["a2a_task_id"], "backend": task["backend"],
        "herdr_pane_id": task["herdr_pane_id"], "run_id": task["run_id"], "parent_thread_id": task["parent_thread_id"],
        "title": task["title"], "role": task["role"], "harness": task["harness"], "model": task["model"],
        "permission_mode": task["permission_mode"], "status": task["status"],
    })
    rs.publish("status", {"text": init_status_text, "status": task["status"]})
    return rs


def register_external_subagent(
    *, goal: str, title: str = "", role: str = "后台研究助手", parent_thread_id: str = "", parent_message_id: str = "",
    harness_id: str = "agy", model: str = "", effort: str = "", permission_mode: str = "read_only",
    backend: str = "herdr", a2a_task_id: str = "", herdr_pane_id: str = "", timeout_sec: int | None = None,
    attach_to_thread: bool = False,
) -> dict[str, Any]:
    sub_id = f"sub_{secrets.token_hex(6)}"
    now = _now_iso()
    st_text = f"已在 Herdr 面板 {herdr_pane_id} 启动…" if herdr_pane_id else "运行中…"
    task = _make_task_record(
        sub_id=sub_id, run_id=f"run_{sub_id}", parent_thread_id=(parent_thread_id or "").strip(),
        parent_message_id=(parent_message_id or "").strip(), a2a_task_id=a2a_task_id, backend=backend,
        herdr_pane_id=herdr_pane_id, title=_make_subagent_title(title, goal), goal=(goal or "").strip(),
        role=(role or "后台研究助手").strip()[:36] or "后台研究助手", quote=None, harness_id=harness_id,
        model=model, effort=effort, permission_mode=permission_mode, timeout_sec=_normalize_timeout_sec(timeout_sec),
        status="running", status_text=st_text, started_at=now, session_id=f"herdr:{herdr_pane_id}" if herdr_pane_id else "",
    )
    rs = _attach_and_init_rs(task, attach_to_thread=attach_to_thread, init_status_text=st_text)
    with _SUBAGENT_RUNS_LOCK:
        _prune_subagent_runs_unlocked()
        _DELETED_SUBAGENTS.discard(sub_id)
        _SUBAGENT_RUNS[sub_id] = rs
        _SUBAGENT_BACKENDS[sub_id] = backend or "herdr"
    return _summary_of(task)


def sync_from_a2a_task(sub_id: str, a2a_task: dict[str, Any]) -> None:
    sid = (sub_id or "").strip()
    if not sid or _is_deleted(sid) or (task := _load_subagent_raw(sid)) is None:
        return
    st = str(a2a_task.get("state") or task.get("status") or "running")
    task["status"] = st
    task["status_text"] = str(a2a_task.get("status_text") or task.get("status_text") or "")[:120]
    task["pending_question"] = str(a2a_task.get("pending_question") or "")[:800]
    if a2a_task.get("result"):
        task["output"] = str(a2a_task["result"])
    if a2a_task.get("summary"):
        task["summary"] = str(a2a_task["summary"])[:360]
    elif task["pending_question"]:
        task["summary"] = task["pending_question"][:320]
    if a2a_task.get("error"):
        task["error"] = str(a2a_task["error"])[:240]
    elif st in ("running", "input_required", "completed"):
        task["error"] = ""
    if a2a_task.get("finished_at"):
        task["finished_at"] = a2a_task["finished_at"]
    _save_task(task)
    _sync_parent_thread(task)
    if st in ("completed", "failed", "cancelled"):
        _finalize_subagent_outcome(task)
    if st in ("completed", "failed", "input_required"):
        _notify_completion(task)
    with _SUBAGENT_RUNS_LOCK:
        rs = _SUBAGENT_RUNS.get(sid)
    if rs is not None and not rs.done:
        if st == "input_required":
            rs.publish("status", {"text": "等待补充输入", "status": "input_required", "pending_question": task["pending_question"], "a2a_task_id": task.get("a2a_task_id") or ""})
        elif st in ("completed", "failed", "cancelled"):
            _publish_terminal(rs, task)
        else:
            rs.publish("status", {"text": task["status_text"] or "执行中…", "status": st})


def _execute_subprocess_turn(
    *, task: dict[str, Any], rs: harness.RunSession, binary: str, effective_prompt: str,
    sys_prompt_arg: str, work_dir: Path, resume_id: str = "", run_gen: int = 0,
) -> None:
    sub_id, hid = task["id"], task["harness"]
    model, effort, pmode = task.get("model") or "", task.get("effort") or "", task.get("permission_mode") or "read_only"
    eff_timeout, a2a_tid, started_mono = _normalize_timeout_sec(task.get("timeout_sec")), str(task.get("a2a_task_id") or ""), time.monotonic()
    done_ev = threading.Event()
    with _SUBAGENT_RUNS_LOCK:
        _SUBAGENT_PROC_DONE[sub_id] = done_ev

    def _is_stale() -> bool:
        with _SUBAGENT_RUNS_LOCK:
            return _SUBAGENT_GEN.get(sub_id, 0) != run_gen

    try:
        try:
            import a2a as a2a_mod
            hub_url = a2a_mod.default_hub_url()
            run_token = a2a_mod.issue_run_token(session_id=sub_id, permission_mode=pmode, task_id=a2a_tid, is_subagent=True, parent_session_id=str(task.get("parent_thread_id") or ""))
        except Exception:
            hub_url, run_token = "http://127.0.0.1:8790", ""
        extra_env = {"PERSONOS_HUB_URL": hub_url, "PERSONOS_A2A_SESSION_ID": sub_id, "PERSONOS_A2A_PERMISSION_MODE": pmode}
        if a2a_tid:
            extra_env["PERSONOS_A2A_TASK_ID"] = a2a_tid
        if run_token:
            extra_env["PERSONOS_TOOL_TOKEN"] = run_token

        cmd = harness.build_command(hid, binary, effective_prompt, cwd=work_dir, permission_mode=pmode, model=model, effort=effort, resume_id=resume_id, system_prompt=sys_prompt_arg)
        state = harness.TurnStreamState(harness=hid, session_id=resume_id, model=model)
        last_persist = [time.monotonic()]

        def _on_ev(ev_name: str, ev_data: dict[str, Any]) -> None:
            if ev_name == "status" and ev_data.get("text"):
                task["status_text"] = str(ev_data["text"])[:120]
            rs.publish(ev_name, ev_data)
            now_m = time.monotonic()
            if now_m - last_persist[0] >= _STREAM_PERSIST_INTERVAL_SEC and not _is_stale():
                last_persist[0] = now_m
                task["steps"], task["output"], task["duration_ms"] = state.ordered_steps(), state.accumulated_text, int((now_m - started_mono) * 1000)
                _save_task(task)

        rc, stderr_lines, timed_out = harness.run_harness_stream(
            hid, cmd, cwd=work_dir, extra_env=extra_env, state=state, timeout_sec=eff_timeout, started_at=started_mono,
            is_cancelled=lambda: rs.cancelled, on_cancel_register=rs.set_cancel_callback, on_event=_on_ev,
        )
        if _is_stale():
            return
        raw_content = state.accumulated_text.strip() or state.final_text.strip()
        clean_content, _ = harness.extract_action_cards(raw_content)
        clean_content, _ = harness.extract_subagent_specs(clean_content)
        if not state.chunks and clean_content:
            rs.publish("delta", {"text": clean_content})
        task["steps"] = state.ordered_steps()
        task["output"] = clean_content
        task["summary"] = common.extract_summary(clean_content)
        task["model"] = state.model or model
        if state.session_id:
            task["session_id"] = state.session_id
        task["duration_ms"] = int(task.get("duration_ms") or 0) + int((time.monotonic() - started_mono) * 1000)

        with _SUBAGENT_RUNS_LOCK:
            was_deleted = sub_id in _DELETED_SUBAGENTS
            was_cancelled = rs.cancelled or (sub_id in _SUBAGENT_CANCEL_FLAGS)
        if was_deleted:
            rs.publish("error", {"subagent_id": sub_id, "status": "cancelled", "error": "任务已删除"})
            return
        if timed_out or was_cancelled or state.error_message or (rc not in (0, None)):
            if timed_out:
                st, st_txt, err = "failed", "执行超时", f"后台子任务超时（超过 {eff_timeout} 秒），已自动终止"
            elif was_cancelled:
                st, st_txt, err = "cancelled", "已取消", "已手动停止后台任务"
            else:
                st, st_txt, err = "failed", "执行失败", state.error_message or harness._clean_error_message(" ".join(stderr_lines[-3:]).strip()) or f"{hid} 退出码 {rc}"
            _finish_subagent(task, status=st, status_text=st_txt, error=err, rs=rs, notify=True, a2a_prefix="sub_fail" if st == "failed" else "")
            return
        if a2a_tid:
            try:
                import a2a as a2a_mod
                ex = a2a_mod.load_task(a2a_tid)
                if ex and ex.get("state") in ("completed", "failed", "cancelled"):
                    sync_from_a2a_task(sub_id, ex)
                    return
                if ex and ex.get("state") == "input_required":
                    _finish_subagent(task, status="input_required", status_text="等待补充输入", pending_question=str(ex.get("pending_question") or clean_content), rs=rs)
                    return
                p_tid, directive, dir_body = a2a_mod.parse_a2a_reply_directive(clean_content, expected_task_id=a2a_tid)
                if p_tid == a2a_tid and directive == "input_required":
                    _finish_subagent(task, status="input_required", status_text="等待补充输入", pending_question=dir_body or "需要你补充信息后继续。", rs=rs, a2a_prefix="sub_iq")
                    return
                if p_tid == a2a_tid and directive == "failed":
                    _finish_subagent(task, status="failed", status_text="执行失败", error=dir_body or "子任务主动上报失败", rs=rs, a2a_prefix="sub_dfail")
                    return
            except Exception:
                pass
        if _is_stale():
            return
        if not task["output"]:
            task["output"] = task["summary"] = "（后台任务已完成，无额外文本输出）"
        _finish_subagent(task, status="completed", status_text="已完成", rs=rs, notify=True, a2a_prefix="sub_done", a2a_text=task["output"])
    finally:
        done_ev.set()


def resume_subagent_with_answer(sub_id: str, *, answer_text: str, raw_answer: str = "", snapshot_provider: Callable[[], dict[str, Any] | None] | None = None) -> tuple[dict[str, Any] | None, str | None]:
    sid = (sub_id or "").strip()
    if (task := load_subagent(sid)) is None:
        return None, f"subagent_not_found:{sid}"
    if task.get("status") not in ("input_required", "running"):
        return None, f"subagent_not_waiting:{task.get('status')}"
    cfg = harness.load_config()
    hid = str(task.get("harness") or cfg["default_harness"])
    if not (binary := harness.resolve_binary(hid, (cfg["harnesses"].get(hid) or {}).get("binary", ""))):
        return None, f"本机未找到 {hid} 可执行文件"
    run_id = f"run_{sid}_{secrets.token_hex(3)}"
    task.update({"run_id": run_id, "status": "running", "status_text": "已收到补充输入，正在继续执行…", "pending_question": "", "error": ""})
    rs = harness.RunSession(run_id=run_id, thread_id=task.get("parent_thread_id") or sid)
    rs.publish("status", {"text": task["status_text"], "status": "running"})
    with _SUBAGENT_RUNS_LOCK:
        prior_done_ev = _SUBAGENT_PROC_DONE.get(sid)
        next_gen = _SUBAGENT_GEN.get(sid, 0) + 1
        _SUBAGENT_GEN[sid] = next_gen
        _prune_subagent_runs_unlocked()
        _SUBAGENT_CANCEL_FLAGS.discard(sid)
        _SUBAGENT_RUNS[sid] = rs
        _SUBAGENT_BACKENDS[sid] = str(task.get("backend") or "subprocess")
    _save_task(task)
    _sync_parent_thread(task)
    sys_prompt_arg = _build_subagent_system_instructions(str(task.get("role") or "后台研究助手"), str(task.get("permission_mode") or "read_only")) if hid == "claude" else ""

    def _worker() -> None:
        try:
            if prior_done_ev is not None:
                prior_done_ev.wait(timeout=8.0)
            latest = load_subagent(sid) or task
            resume_sid = str(latest.get("session_id") or task.get("session_id") or "")
            eff_prompt = answer_text if resume_sid else f"原任务目标：{task.get('goal') or ''}\n\n你此前输出/提问：\n{str(latest.get('output') or task.get('output') or '')[:1200]}\n\n{answer_text}"
            _execute_subprocess_turn(task=task, rs=rs, binary=binary, effective_prompt=eff_prompt, sys_prompt_arg=sys_prompt_arg, work_dir=aggregate.ROOT, resume_id=resume_sid, run_gen=next_gen)
        except Exception as exc:
            _finish_subagent(task, status="failed", status_text="内部错误", error=f"内部错误：{exc}", rs=rs)
        finally:
            with _SUBAGENT_RUNS_LOCK:
                _SUBAGENT_CANCEL_FLAGS.discard(sid)
                _prune_subagent_runs_unlocked()

    _ensure_worker_pool()
    try:
        _SUBAGENT_JOB_QUEUE.put_nowait(_worker)
    except queue.Full:
        return None, "后台子任务队列已满"
    return _summary_of(task), None


def spawn_subagent(
    *, goal: str, title: str = "", role: str = "后台研究助手", parent_thread_id: str | None = None,
    parent_message_id: str | None = None, harness_id: str | None = None, model_override: str | None = None,
    effort_override: str | None = None, permission_mode: str | None = None, max_permission_mode: str | None = None,
    timeout_sec: int | None = None, quote: Any = None, snapshot_provider: Callable[[], dict[str, Any] | None] | None = None,
    cwd: Path | None = None, attach_to_thread: bool = False, a2a_task_id: str = "", a2a_envelope: str = "",
    backend: str = "auto", sub_id_override: str = "",
) -> tuple[dict[str, Any] | None, str | None]:
    if not (clean_goal := (goal or "").strip()):
        return None, "请提供子 Agent 的任务目标"
    cfg = harness.load_config()
    hid = (harness_id or cfg["default_harness"]).strip().lower()
    if hid not in harness.SUPPORTED_HARNESSES:
        return None, f"不支持的本地 Harness：{hid}"
    hcfg = cfg["harnesses"][hid]
    if not hcfg.get("enabled", True):
        return None, f"本地 Harness「{hid}」当前已禁用"
    if not (binary := harness.resolve_binary(hid, hcfg.get("binary", ""))):
        return None, f"本机未找到 {hid} 可执行文件"
    pmode = (permission_mode or "read_only").strip().lower()
    pmode = pmode if pmode in harness.PERMISSION_MODES else "read_only"
    if max_permission_mode is not None:
        pmode = harness.cap_permission_mode(pmode, max_permission_mode)
    model = (model_override if model_override is not None else hcfg.get("model", "")).strip()
    effort = (effort_override if effort_override is not None else str(hcfg.get("effort") or "")).strip()
    eff_timeout, norm_quote = _normalize_timeout_sec(timeout_sec), harness.normalize_quote(quote)
    clean_role, clean_title = (role or "后台研究助手").strip()[:36] or "后台研究助手", _make_subagent_title(title, clean_goal)
    parent_tid, work_dir = (parent_thread_id or "").strip(), cwd or aggregate.ROOT

    req_backend = (backend or "auto").strip().lower()
    if not a2a_task_id and req_backend in ("auto", "herdr") and Path(binary).name in harness.SUPPORTED_HARNESSES:
        try:
            import a2a as a2a_mod
            import herdr_driver
            if herdr_driver.is_available():
                res = a2a_mod.a2a_send(
                    {"launch": True, "cwd": str(work_dir), "launcher": hid, "model": model, "effort": effort, "permission_mode": pmode, "title": clean_title, "role": clean_role, "text": clean_goal, "quote": norm_quote, "timeout_sec": eff_timeout, "attach_to_thread": attach_to_thread, "backend": req_backend},
                    caller_session_id=parent_tid, caller_permission_mode=max_permission_mode or pmode, snapshot_provider=snapshot_provider, require_message_id=False,
                )
                if res.get("ok") and res.get("subagent_id") and (sub := load_subagent(str(res["subagent_id"]))) is not None:
                    return _summary_of(sub), None
        except Exception:
            pass

    sub_id = sub_id_override if (sub_id_override and _SUBAGENT_ID_RE.match(sub_id_override)) else f"sub_{secrets.token_hex(6)}"
    task = _make_task_record(
        sub_id=sub_id, run_id=f"run_{sub_id}", parent_thread_id=parent_tid, parent_message_id=(parent_message_id or "").strip(),
        a2a_task_id=a2a_task_id, backend="subprocess", herdr_pane_id="", title=clean_title, goal=clean_goal, role=clean_role,
        quote=norm_quote, harness_id=hid, model=model, effort=effort, permission_mode=pmode, timeout_sec=eff_timeout,
        status="queued", status_text="排队启动中…", started_at=None,
    )
    rs = _attach_and_init_rs(task, attach_to_thread=attach_to_thread, init_status_text="排队等待后台执行槽位…")
    with _SUBAGENT_RUNS_LOCK:
        _prune_subagent_runs_unlocked()
        _SUBAGENT_CANCEL_FLAGS.discard(sub_id)
        _DELETED_SUBAGENTS.discard(sub_id)
        initial_gen = _SUBAGENT_GEN.get(sub_id, 0) + 1
        _SUBAGENT_GEN[sub_id] = initial_gen
        _SUBAGENT_RUNS[sub_id] = rs
        _SUBAGENT_BACKENDS[sub_id] = "subprocess"

    def _worker() -> None:
        try:
            with _SUBAGENT_RUNS_LOCK:
                pre_cancel = sub_id in _DELETED_SUBAGENTS or sub_id in _SUBAGENT_CANCEL_FLAGS or rs.cancelled
            if pre_cancel:
                _finish_subagent(task, status="cancelled", status_text="已取消", error="任务在启动前已取消", rs=rs)
                return
            task.update({"status": "running", "started_at": _now_iso(), "status_text": f"正在唤醒 {hid} 子 Agent…"})
            _save_task(task)
            _sync_parent_thread(task)
            rs.publish("status", {"text": task["status_text"], "status": "running"})
            snap = None
            if cfg.get("inject_context", True) and snapshot_provider is not None:
                try:
                    snap = snapshot_provider()
                except Exception:
                    pass
            sys_rules = _build_subagent_system_instructions(clean_role, pmode)
            use_claude_sys = hid == "claude"
            ctx_parts = [harness.build_context_preamble(snap, permission_mode=pmode, include_system_rules=False, compact=False, target_harness=hid).strip()]
            if not use_claude_sys:
                ctx_parts.append(f"<personos-subagent-protocol>\n{sys_rules}\n</personos-subagent-protocol>")
            try:
                import memory as memory_mod
                if past := memory_mod.build_subagent_outcomes_hint(clean_goal, domain=_infer_task_domain(task), limit=3):
                    ctx_parts.append(f"<personos-past-outcomes>\n近期相关后台任务经验（仅作参考，优先核实当前事实）：\n{past}\n</personos-past-outcomes>")
            except Exception:
                pass
            eff_prompt = "\n\n".join(p for p in ctx_parts if p) + "\n\n" + harness._attach_quote_instructions(a2a_envelope or clean_goal, norm_quote)
            _execute_subprocess_turn(task=task, rs=rs, binary=binary, effective_prompt=eff_prompt, sys_prompt_arg=sys_rules if use_claude_sys else "", work_dir=work_dir, run_gen=initial_gen)
        except Exception as exc:
            _finish_subagent(task, status="failed", status_text="内部错误", error=f"内部错误：{exc}", rs=rs)
        finally:
            with _SUBAGENT_RUNS_LOCK:
                _SUBAGENT_CANCEL_FLAGS.discard(sub_id)
                _prune_subagent_runs_unlocked()

    _ensure_worker_pool()
    try:
        _SUBAGENT_JOB_QUEUE.put_nowait(_worker)
    except queue.Full:
        with _SUBAGENT_RUNS_LOCK:
            _SUBAGENT_RUNS.pop(sub_id, None)
        delete_subagent(sub_id)
        return None, f"后台子任务队列已满（最多 {_MAX_PENDING_JOBS} 个排队任务）"
    return _summary_of(task), None
