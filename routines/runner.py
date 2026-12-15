#!/usr/bin/env python3
"""Unified scheduler daemon & CLI runner for PersonOS routines."""
from __future__ import annotations

import argparse
import json
import sys
import traceback
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from typing import Any

PERSONOS_ROOT = Path(__file__).resolve().parent.parent
for _p in (PERSONOS_ROOT, PERSONOS_ROOT / "hub"):
    if str(_p) not in sys.path:
        sys.path.insert(0, str(_p))

from routines import scheduler, store  # noqa: E402
from routines.tasks import body_common, get_handler  # noqa: E402


def send_macos_notification(title: str, body: str) -> bool:
    try:
        import notify  # noqa: E402
        return bool(notify.send_macos_notification(title, body))
    except Exception:
        return False


def build_routines_status(
    now: datetime | None = None, config_path: Path | None = None, data_dir: Path | None = None,
    runs_dir: Path | None = None, host: str | None = None, recent_limit: int = 20,
) -> dict[str, Any]:
    """Compute complete status snapshot of all routines + run history (single list_runs scan per routine)."""
    local_now, cur_host = scheduler.to_local_dt(now), host or store.safe_hostname()
    cfg, host_state = store.load_config(config_path), store.load_host_state(data_dir, cur_host)
    eff_runs_dir = runs_dir or ((data_dir / "runs") if data_dir else store.RUNS_DIR)
    routines_out, all_runs, seen_rids, per_limit = [], [], set(), max(25, recent_limit)

    for r in cfg.get("routines") or []:
        rid = str(r.get("id") or "")
        if not rid:
            continue
        seen_rids.add(rid)
        runs_r = store.list_runs(routine_id=rid, limit=per_limit, runs_dir=eff_runs_dir)
        all_runs.extend(runs_r)
        completed_slots, last_ok = store.completed_slots_for(rid, host_state, eff_runs_dir, runs=runs_r[:25])
        ev = scheduler.evaluate_due(
            r, now=local_now, host=cur_host, completed_slots=completed_slots,
            last_attempt=((host_state.get("routines") or {}).get(rid) or {}).get("last_attempt"), last_success_at=last_ok,
        )
        runs_for_r = runs_r[:6]
        executor = str(r.get("executor") or ("ai" if rid == "memory_dream" else "script"))
        push_mode = str(r.get("push_mode") or ("asked" if rid == "memory_dream" else ("always" if r.get("notify", True) else "silent")))
        routines_out.append({
            "id": rid, "name": r.get("name") or rid, "description": r.get("description") or "",
            "domain": r.get("domain") or "body", "handler": r.get("handler") or rid,
            "executor": executor, "executor_label": "本机 AI" if executor == "ai" else "本机脚本 · 0 token",
            "push_mode": push_mode,
            "enabled": bool(r.get("enabled", True)), "schedule": r.get("schedule") or {},
            "schedule_label": ev.get("schedule_label"), "sync_before_run": bool(r.get("sync_before_run", True)),
            "notify": bool(r.get("notify", True)), "only_on_hosts": r.get("only_on_hosts") or [],
            "params": r.get("params") or {}, "due": bool(ev.get("due")), "due_reason": ev.get("reason"),
            "slot_key": ev.get("slot_key"), "prev_trigger": ev.get("prev_trigger"),
            "next_trigger": ev.get("next_trigger"), "next_in_seconds": ev.get("next_in_seconds"),
            "next_runs": ev.get("next_runs") or [],
            "skip_slot": ev.get("skip_slot"), "skipped_next": bool(ev.get("skipped_next")), "skipped_trigger": ev.get("skipped_trigger"),
            "last_success_at": last_ok.isoformat() if last_ok else None,
            "latest_run": runs_for_r[0] if runs_for_r else None, "recent_runs": runs_for_r,
        })

    if eff_runs_dir.exists():
        for d in sorted(eff_runs_dir.iterdir()):
            if d.is_dir() and d.name not in seen_rids:
                all_runs.extend(store.list_runs(routine_id=d.name, limit=recent_limit, runs_dir=eff_runs_dir))
    all_runs.sort(key=lambda x: str(x.get("finished_at") or x.get("started_at") or ""), reverse=True)

    nxt = min((r for r in routines_out if r["enabled"] and r.get("next_trigger")), key=lambda r: r["next_in_seconds"] if r.get("next_in_seconds") is not None else 10**9, default=None)
    return {
        "schema_version": 1, "generated_at": local_now.astimezone(timezone.utc).isoformat(), "host": cur_host,
        "total_count": len(routines_out), "enabled_count": sum(1 for r in routines_out if r["enabled"]),
        "due_count": sum(1 for r in routines_out if r["due"]),
        "error_count": sum(1 for r in routines_out if (r.get("latest_run") or {}).get("status") == "error"),
        "next_upcoming": {k: nxt[k] for k in ("id", "name", "next_trigger", "next_in_seconds", "schedule_label")} if nxt else None,
        "routines": routines_out, "recent_runs": all_runs[:recent_limit],
    }


def execute_routine(routine: dict[str, Any], *, acquire_lock: bool = True, **kwargs: Any) -> dict[str, Any]:
    if not acquire_lock:
        return _execute_routine_unlocked(routine, **kwargs)
    with store.host_lock(kwargs.get("data_dir"), kwargs.get("host")):
        return _execute_routine_unlocked(routine, **kwargs)


def _execute_routine_unlocked(
    routine: dict[str, Any], *, trigger: str = "manual", slot_key: str | None = None, counts_for_slot: bool = False,
    now: datetime | None = None, week_start: str | None = None, do_sync: bool | None = None, offline_only: bool = False,
    dry_run: bool = False, ignore_quiet_hours: bool = False, personos_root: Path | None = None,
    data_dir: Path | None = None, runs_dir: Path | None = None, host: str | None = None, quiet_cfg: dict[str, Any] | None = None,
) -> dict[str, Any]:
    root, cur_host, local_now = personos_root or PERSONOS_ROOT, host or store.safe_hostname(), scheduler.to_local_dt(now)
    started_iso = local_now.astimezone(timezone.utc).isoformat()
    rid, handler_name = str(routine["id"]), str(routine.get("handler") or routine["id"])
    handler = get_handler(handler_name)
    eff_runs_dir = runs_dir or ((data_dir / "runs") if data_dir else store.RUNS_DIR)
    eff_slot, params = slot_key or local_now.date().isoformat(), dict(routine.get("params") or {})
    want_sync = False if offline_only else (routine.get("sync_before_run", True) if do_sync is None else bool(do_sync))

    ref_date = local_now.date()
    if trigger == "scheduled" and slot_key:
        try:
            ref_date = date.fromisoformat(slot_key[:10])
        except ValueError:
            pass

    sync_info = (
        body_common.run_body_sync(root, sync_cycling=bool(params.get("sync_cycling", True)), sync_xunji=bool(params.get("sync_xunji", True)))
        if (handler is not None and want_sync and routine.get("domain") == "body") else None
    )
    host_state = store.load_host_state(data_dir, cur_host)
    r_state = dict((host_state.get("routines") or {}).get(rid) or {})
    prev_att = r_state.get("last_attempt") or {}
    attempts = int(prev_att.get("attempts") or 0) + 1 if (prev_att.get("slot_key") == eff_slot and prev_att.get("status") == "error") else 1

    try:
        if handler is None:
            raise ValueError(f"未注册的任务处理器：{handler_name}")
        result = handler({
            "personos_root": root, "routine": routine, "params": params, "ref_date": ref_date, "now": local_now,
            "week_start": week_start, "offline_only": offline_only, "sync_info": sync_info, "trigger": trigger,
            "runs_dir": eff_runs_dir,
        })
        finished_iso = datetime.now(timezone.utc).isoformat()
        rec: dict[str, Any] = {
            "status": "ok", "trigger": trigger, "slot_key": eff_slot, "counts_for_slot": bool(counts_for_slot or trigger == "scheduled"),
            "started_at": started_iso, "finished_at": finished_iso, "title": result.get("title") or routine.get("name") or rid,
            "grade": result.get("grade") or "ok", "grade_label": result.get("grade_label") or "已完成", "summary": result.get("summary") or "",
            "awaiting_confirmation": bool(result.get("awaiting_confirmation", False)), "period": result.get("period") or {},
            **({"confirmation": result["confirmation"]} if isinstance(result.get("confirmation"), dict) else {}),
            "kpis": result.get("kpis") or [], "highlights": result.get("highlights") or [], "warnings": result.get("warnings") or [],
            "actions": result.get("actions") or [], "apply_cmd": result.get("apply_cmd"), "coach_prompt": result.get("coach_prompt") or "", "sync_info": sync_info,
        }
        markdown = str(result.get("markdown") or f"# {rec['title']}\n\n{rec['summary']}\n")
        if dry_run:
            dry_out: dict[str, Any] = {**rec, "dry_run": True, "markdown": markdown}
            if result.get("chat_markdown"):
                dry_out["chat_markdown"] = result["chat_markdown"]
            if result.get("notify_body"):
                dry_out["notify_body"] = result["notify_body"]
            return dry_out

        persisted = store.persist_run(rid, rec, markdown, runs_dir=eff_runs_dir, host=cur_host)
        completed = list(r_state.get("completed_slots") or [])
        if rec["counts_for_slot"] and eff_slot not in completed:
            completed.append(eff_slot)
        r_state.update({"last_success_at": finished_iso, "last_run_id": persisted["run_id"], "completed_slots": completed[-24:]})
        if trigger == "scheduled":
            r_state["last_attempt"] = {"slot_key": eff_slot, "status": "ok", "attempts": attempts, "attempted_at": finished_iso}
        host_state.setdefault("routines", {})[rid] = r_state

        notified = deferred = False
        delivery_spec = result.get("delivery") if isinstance(result.get("delivery"), dict) else None
        if delivery_spec is not None:
            notified, deferred, delivery_report, extra_warnings = _deliver_routine_outputs(
                rid=rid,
                routine=routine,
                result=result,
                persisted=persisted,
                delivery=delivery_spec,
                trigger=trigger,
                eff_slot=eff_slot,
                local_now=local_now,
                started_iso=started_iso,
                ignore_quiet_hours=ignore_quiet_hours,
                quiet_cfg=quiet_cfg,
                host_state=host_state,
            )
            patch: dict[str, Any] = {"delivery": delivery_report, "notified": notified, "notification_deferred": deferred}
            if extra_warnings:
                patch["warnings"] = list(persisted.get("warnings") or []) + extra_warnings
            meta_file = eff_runs_dir / rid / f"{persisted['run_id']}.json"
            if meta_file.exists():
                persisted = store.update_run_record(meta_file, patch)
            else:
                persisted.update(patch)
        elif trigger == "scheduled" and bool(routine.get("notify", True)):
            n_title, n_body = str(result.get("notify_title") or f"PersonOS · {routine.get('name')}"), str(result.get("notify_body") or rec["summary"])
            if ignore_quiet_hours or not scheduler.is_quiet_hours(local_now, quiet_cfg):
                notified = send_macos_notification(n_title, n_body)
            else:
                pending = list(host_state.get("pending_notifications") or [])
                pending.append({"routine_id": rid, "title": n_title, "body": n_body, "created_at": started_iso})
                host_state["pending_notifications"] = pending[-5:]
                deferred = True
        store.save_host_state(host_state, data_dir, cur_host)
        persisted.update({"notified": notified, "notification_deferred": deferred})
        return persisted
    except Exception as exc:
        finished_iso, err_msg = datetime.now(timezone.utc).isoformat(), f"{type(exc).__name__}: {exc}"
        err_rec: dict[str, Any] = {
            "status": "error", "trigger": trigger, "slot_key": eff_slot, "counts_for_slot": False,
            "started_at": started_iso, "finished_at": finished_iso, "title": f"{routine.get('name') or rid}（执行失败）",
            "grade": "error", "grade_label": "执行失败", "summary": err_msg, "error": err_msg, "sync_info": sync_info,
        }
        err_md = f"# {err_rec['title']}\n\n- 触发方式：`{trigger}`\n- 错误：`{err_msg}`\n\n```text\n{traceback.format_exc()}\n```\n"
        if dry_run:
            return {**err_rec, "dry_run": True, "markdown": err_md}
        persisted = store.persist_run(rid, err_rec, err_md, runs_dir=eff_runs_dir, host=cur_host)
        if trigger == "scheduled":
            r_state["last_attempt"] = {"slot_key": eff_slot, "status": "error", "attempts": attempts, "attempted_at": finished_iso, "error": err_msg}
            host_state.setdefault("routines", {})[rid] = r_state
            store.save_host_state(host_state, data_dir, cur_host)
        return persisted


def _deliver_routine_outputs(
    *,
    rid: str,
    routine: dict[str, Any],
    result: dict[str, Any],
    persisted: dict[str, Any],
    delivery: dict[str, Any],
    trigger: str,
    eff_slot: str,
    local_now: datetime,
    started_iso: str,
    ignore_quiet_hours: bool,
    quiet_cfg: dict[str, Any] | None,
    host_state: dict[str, Any],
) -> tuple[bool, bool, dict[str, Any], list[str]]:
    """Execute proactive main-thread write + multi-channel notification without blocking on partial failures."""
    want_deliver = (trigger == "scheduled") or bool(delivery.get("on_manual"))
    if not want_deliver:
        return False, False, {"skipped": "trigger_not_enabled"}, []

    import notify  # noqa: E402

    suppressed = notify.is_test_or_suppressed_env()
    report: dict[str, Any] = {}
    extra_warnings: list[str] = []

    # 1. Idempotent proactive message into `chat_main`
    main_md = str(delivery.get("main_thread_markdown") or "").strip()
    dedup_key = str(delivery.get("dedup_key") or f"{rid}:{eff_slot}").strip()
    if main_md:
        if suppressed:
            report["main_thread"] = {"ok": True, "written": False, "skipped": "test_env", "dedup_key": dedup_key}
        else:
            try:
                import harness  # noqa: E402

                mt_res = harness.append_proactive_message_to_main_thread(
                    main_md,
                    dedup_key=dedup_key,
                    source=delivery.get("main_thread_source") if isinstance(delivery.get("main_thread_source"), dict) else None,
                    proactive_meta=delivery.get("proactive_meta") if isinstance(delivery.get("proactive_meta"), dict) else None,
                )
                report["main_thread"] = mt_res
                if not mt_res.get("ok") and mt_res.get("reason"):
                    extra_warnings.append(f"主对话写入失败：{mt_res['reason']}")
            except Exception as exc:
                err_txt = f"{type(exc).__name__}: {exc}"
                report["main_thread"] = {"ok": False, "written": False, "error": err_txt, "dedup_key": dedup_key}
                extra_warnings.append(f"主对话写入异常：{err_txt}")

    # 2. Multi-channel notifications (macOS native + optional Feishu bot)
    notified = False
    deferred = False
    if bool(routine.get("notify", True)):
        channels = tuple(str(c).strip() for c in (delivery.get("channels") or ("macos",)) if str(c).strip())
        n_title = str(delivery.get("macos_title") or result.get("notify_title") or f"PersonOS · {routine.get('name')}")
        n_body = str(delivery.get("macos_body") or result.get("notify_body") or persisted.get("summary") or "")
        f_title = str(delivery.get("feishu_title") or n_title)
        f_body = str(delivery.get("feishu_body") or main_md or n_body)
        deeplink = str(delivery.get("deeplink") or "personos://chat")
        category = str(delivery.get("category") or "chat")
        thread_id = str(delivery.get("thread_id") or "chat_main")

        eff_ignore_quiet = True if trigger == "manual" else ignore_quiet_hours
        if not eff_ignore_quiet and scheduler.is_quiet_hours(local_now, quiet_cfg):
            pending = list(host_state.get("pending_notifications") or [])
            pending.append({
                "routine_id": rid,
                "title": n_title,
                "body": n_body,
                "feishu_title": f_title,
                "feishu_body": f_body,
                "channels": list(channels),
                "deeplink": deeplink,
                "category": category,
                "thread_id": thread_id,
                "key": dedup_key,
                "created_at": started_iso,
            })
            host_state["pending_notifications"] = pending[-5:]
            deferred = True
            report["notify"] = {"ok": True, "sent": False, "deferred": True, "channels": []}
        else:
            dispatch_key = dedup_key if trigger == "scheduled" else f"{rid}:manual:{persisted.get('run_id') or started_iso}"
            cooldown_h = 24.0 if trigger == "scheduled" else 0.0
            try:
                d_res = notify.dispatch(
                    n_title,
                    n_body,
                    key=dispatch_key,
                    category=category,
                    level="normal",
                    deeplink=deeplink,
                    thread_id=thread_id,
                    cooldown_hours=cooldown_h,
                    ignore_quiet_hours=True,
                    dry_run=False,
                    channels=channels,
                    feishu_title=f_title,
                    feishu_body=f_body,
                )
            except Exception as exc:
                d_res = {"ok": False, "sent": False, "channels": [], "channel_errors": {"dispatch": f"{type(exc).__name__}: {exc}"}}
            sent_channels = list(d_res.get("channels") or [])
            notified = bool(sent_channels)
            chan_errors = dict(d_res.get("channel_errors") or {})
            chan_details = dict(d_res.get("channel_details") or {})
            notify_summary: dict[str, Any] = {
                "ok": bool(d_res.get("ok", True)),
                "sent": notified,
                "channels": sent_channels,
                "skipped": d_res.get("skipped"),
            }
            if chan_errors:
                notify_summary["channel_errors"] = chan_errors
            if isinstance(chan_details.get("feishu"), dict):
                f_det = chan_details["feishu"]
                notify_summary["feishu"] = {
                    k: f_det.get(k)
                    for k in ("ok", "message_id", "error", "skipped", "missing_scopes", "console_url", "error_code")
                    if f_det.get(k) not in (None, "", [])
                }
            report["notify"] = notify_summary

            if "feishu" in channels and "feishu" not in sent_channels:
                f_err = str(chan_errors.get("feishu") or "").strip()
                if f_err and f_err not in ("test_env", "dedup") and d_res.get("skipped") not in ("test_env", "dedup"):
                    extra_warnings.append(f"飞书推送失败：{f_err}")

    return notified, deferred, report, extra_warnings


def flush_pending_notifications(local_now: datetime, quiet_cfg: dict[str, Any] | None, data_dir: Path | None, host: str, *, max_age_hours: float = 24) -> int:
    if scheduler.is_quiet_hours(local_now, quiet_cfg):
        return 0
    state = store.load_host_state(data_dir, host)
    pending = state.get("pending_notifications") or []
    if not pending:
        return 0
    sent = 0
    for it in pending:
        if (c := scheduler.parse_iso_dt(it.get("created_at"))) is not None and local_now - c > timedelta(hours=max_age_hours):
            continue
        if isinstance(it.get("channels"), list) and it["channels"]:
            try:
                import notify  # noqa: E402

                res = notify.dispatch(
                    str(it.get("title") or "PersonOS"),
                    str(it.get("body") or ""),
                    key=str(it.get("key") or ""),
                    category=str(it.get("category") or "routines"),
                    deeplink=str(it.get("deeplink") or "personos://routines"),
                    thread_id=it.get("thread_id"),
                    ignore_quiet_hours=True,
                    channels=tuple(str(ch) for ch in it["channels"] if ch),
                    feishu_title=str(it.get("feishu_title") or it.get("title") or "PersonOS"),
                    feishu_body=str(it.get("feishu_body") or it.get("body") or ""),
                )
                if res.get("sent"):
                    sent += 1
            except Exception:
                pass
        elif send_macos_notification(str(it.get("title") or "PersonOS"), str(it.get("body") or "")):
            sent += 1
    state["pending_notifications"] = []
    store.save_host_state(state, data_dir, host)
    return sent


def run_due_routines(
    *, now: datetime | None = None, do_sync: bool | None = None, offline_only: bool = False, dry_run: bool = False,
    ignore_quiet_hours: bool = False, personos_root: Path | None = None, config_path: Path | None = None,
    data_dir: Path | None = None, runs_dir: Path | None = None, host: str | None = None,
) -> dict[str, Any]:
    local_now, cur_host = scheduler.to_local_dt(now), host or store.safe_hostname()
    try:
        with store.host_lock(data_dir, cur_host):
            cfg = store.load_config(config_path)
            quiet_cfg = cfg.get("quiet_hours") or {}
            flushed = 0 if dry_run else flush_pending_notifications(local_now, quiet_cfg, data_dir, cur_host)
            status = build_routines_status(now=local_now, config_path=config_path, data_dir=data_dir, runs_dir=runs_dir, host=cur_host)
            raw_by_id = {r["id"]: r for r in cfg.get("routines") or [] if r.get("id")}
            executed, skipped, synced_body_once = [], [], False
            for r_meta in status["routines"]:
                rid = r_meta["id"]
                if not r_meta["due"]:
                    skipped.append({"id": rid, "reason": r_meta["due_reason"]})
                    continue
                if (raw := raw_by_id.get(rid)) is None:
                    continue
                eff_sync = False if (do_sync is None and raw.get("domain") == "body" and synced_body_once) else do_sync
                res = execute_routine(
                    raw, acquire_lock=False, trigger="scheduled", slot_key=r_meta["slot_key"], counts_for_slot=True,
                    now=local_now, do_sync=eff_sync, offline_only=offline_only, dry_run=dry_run, ignore_quiet_hours=ignore_quiet_hours,
                    personos_root=personos_root, data_dir=data_dir, runs_dir=runs_dir, host=cur_host, quiet_cfg=quiet_cfg,
                )
                if raw.get("domain") == "body" and (res.get("sync_info") or {}).get("attempted"):
                    synced_body_once = True
                executed.append(res)
            return {"host": cur_host, "checked_at": local_now.isoformat(), "executed_count": len(executed), "executed": executed, "skipped": skipped, "notifications_flushed": flushed}
    except store.RoutineLockBusy as exc:
        return {"host": cur_host, "checked_at": local_now.isoformat(), "executed_count": 0, "executed": [], "skipped": [], "locked": True, "detail": str(exc)}


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(description="PersonOS scheduled routines runner.")
    m = p.add_mutually_exclusive_group(required=True)
    m.add_argument("--due", action="store_true", help="Check schedule and run due / catch-up routines.")
    m.add_argument("--run", metavar="ROUTINE_ID", help="Run a specific routine immediately.")
    m.add_argument("--list", action="store_true", help="List configured routines and next trigger times.")
    m.add_argument("--status", action="store_true", help="Show full routines status.")
    p.add_argument("--no-sync", action="store_true", help="Skip pre-run domain sync.")
    p.add_argument("--offline", action="store_true", help="Offline mode: skip sync and live API calls.")
    p.add_argument("--dry-run", action="store_true", help="Print output without persisting or notifying.")
    p.add_argument("--week-start", metavar="YYYY-MM-DD", help="Explicit target Monday for --run.")
    p.add_argument("--ignore-quiet-hours", action="store_true", help="Allow macOS notifications during quiet hours.")
    p.add_argument("--json", action="store_true", help="Output JSON.")
    args, do_sync = p.parse_args(argv), None
    do_sync = False if args.no_sync else None

    if args.list or args.status:
        st = build_routines_status()
        if args.json:
            print(json.dumps(st, ensure_ascii=False, indent=2))
            return 0
        print(f"PersonOS Routines · host={st['host']} · enabled={st['enabled_count']}/{st['total_count']} · due={st['due_count']}")
        for r in st["routines"]:
            lr = r.get("latest_run") or {}
            due_tag = f" [DUE: {r['due_reason']}]" if r["due"] else ""
            nxt_txt = str(r.get("next_trigger") or "—")[:16]
            print(f"  [{'ON ' if r['enabled'] else 'OFF'}] {r['id']} ({r['name']}) · {r['schedule_label']} · 下次 {nxt_txt}{due_tag}")
            print(f"        最近运行：{lr.get('finished_at') or '从未运行'} · {lr.get('summary') or '—'}")
        return 0

    if args.due:
        out = run_due_routines(do_sync=do_sync, offline_only=args.offline, dry_run=args.dry_run, ignore_quiet_hours=args.ignore_quiet_hours)
        if args.json:
            print(json.dumps(out, ensure_ascii=False, indent=2))
        elif out.get("locked"):
            print(f"routines due check skipped: {out.get('detail')}")
        else:
            print(f"routines due check ok: host={out['host']} executed={out['executed_count']} skipped={len(out['skipped'])}")
            for it in out["executed"]:
                print(f"  -> {it.get('routine_id')}: {it.get('status')} | {it.get('summary')}")
        return 0 if all(x.get("status") == "ok" for x in out["executed"]) else 1

    cfg = store.load_config()
    if (target := next((r for r in cfg.get("routines") or [] if r.get("id") == args.run), None)) is None:
        print(f"error: unknown routine id '{args.run}'", file=sys.stderr)
        return 2
    try:
        res = execute_routine(target, trigger="manual", week_start=args.week_start, do_sync=do_sync, offline_only=args.offline, dry_run=args.dry_run, ignore_quiet_hours=args.ignore_quiet_hours, quiet_cfg=cfg.get("quiet_hours"))
    except store.RoutineLockBusy as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 3
    if args.json:
        print(json.dumps(res, ensure_ascii=False, indent=2))
    elif args.dry_run:
        print(res.get("markdown") or "")
    else:
        print(f"[{res.get('status')}] {res.get('title')}\n  摘要：{res.get('summary')}" + (f"\n  报告：routines/{res['doc_path']}" if res.get("doc_path") else ""))
    return 0 if res.get("status") == "ok" else 1


if __name__ == "__main__":
    raise SystemExit(main())
