#!/usr/bin/env python3
"""Local web studio & LAN mobile sync gateway for personos (single-pass state cache + ETag + pre-gzipped static)."""
from __future__ import annotations

import argparse
from collections import OrderedDict
from concurrent.futures import ThreadPoolExecutor
import gzip
import hashlib
import hmac
import json
import mimetypes
import os
import plistlib
import re
import secrets
import select
import shutil
import signal
import socket
import subprocess
import sys
import threading
import time
import urllib.error
import urllib.request
import webbrowser
from datetime import date, datetime, timedelta, timezone
from http import HTTPStatus
from http.cookies import SimpleCookie
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, quote, urlparse

HUB_DIR = Path(__file__).resolve().parent
PERSONOS_ROOT_DIR = HUB_DIR.parent
for _p in (str(HUB_DIR), str(PERSONOS_ROOT_DIR)):
    if _p not in sys.path:
        sys.path.insert(0, _p)

import aggregate  # noqa: E402
import a2a as a2a_engine  # noqa: E402
import body_service  # noqa: E402
import capabilities as capabilities_engine  # noqa: E402
import common  # noqa: E402
import company_cards  # noqa: E402
import doctor  # noqa: E402
import finance as finance_engine  # noqa: E402
import goals as goals_engine  # noqa: E402
import harness as harness_engine  # noqa: E402
import herdr_driver  # noqa: E402
import memory as memory_engine  # noqa: E402
import notify as notify_engine  # noqa: E402
import portfolio_bridge  # noqa: E402
import subagents as subagents_engine  # noqa: E402
from routines import runner as routine_runner  # noqa: E402
from routines import scheduler as routine_scheduler  # noqa: E402
from routines import store as routine_store  # noqa: E402

def _detect_git_sha() -> str:
    try:
        res = subprocess.run(
            ["git", "rev-parse", "--short", "HEAD"],
            cwd=str(PERSONOS_ROOT_DIR),
            capture_output=True, text=True, timeout=2, check=False,
        )
        return res.stdout.strip() if res.returncode == 0 else ""
    except Exception:
        return ""


def _env_float(name: str, default: float, *, lo: float = 0.0, hi: float = 600.0) -> float:
    raw = os.environ.get(name, "").strip()
    if not raw:
        return default
    try:
        val = float(raw)
        if lo <= val <= hi:
            return val
    except ValueError:
        pass
    return default


WEB_DIR = HUB_DIR / "web"
API_VERSION = "v1"
LAN_MODE = False
ACTIVE_PORT = 8790
BODY_SERVICE_URL = ""
BOOT_ID = f"boot_{secrets.token_hex(6)}"
STARTED_AT = common.now_iso()
GIT_SHA = _detect_git_sha()
STUDIO_SESSION_COOKIE = "personos_studio_session"
_inherited_studio_token = os.environ.pop("PERSONOS_STUDIO_SESSION_TOKEN", "").strip()
_STUDIO_SESSION_TOKEN = _inherited_studio_token if len(_inherited_studio_token) >= 32 else secrets.token_urlsafe(32)
FEED_DATA_DIR: Path | None = None
CASHFLOW_DATA_DIR: Path | None = None
ROUTINES_DATA_DIR: Path | None = None
DEFAULT_RELOAD_DRAIN_TIMEOUT_SEC = _env_float("PERSONOS_RELOAD_DRAIN_TIMEOUT_SEC", 120.0)
DEFAULT_SIGTERM_DRAIN_TIMEOUT_SEC = _env_float("PERSONOS_SIGTERM_DRAIN_TIMEOUT_SEC", 15.0)


class PersonOSHTTPServer(ThreadingHTTPServer):
    allow_reuse_address = True
    daemon_threads = True


class _ServerLifecycle:
    """Coordinates graceful draining, SSE reload notices, in-flight HTTP completion, and in-place execv."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._cond = threading.Condition(self._lock)
        self._server: ThreadingHTTPServer | None = None
        self._mode: str | None = None
        self._draining = False
        self._reason = ""
        self._deadline_mono = 0.0
        self._inflight_http = 0
        self._coordinator_started = False
        self._exec_requested = False

    def attach_server(self, srv: ThreadingHTTPServer | None) -> None:
        with self._lock:
            self._server = srv
            self._mode = None
            self._draining = False
            self._reason = ""
            self._deadline_mono = 0.0
            self._coordinator_started = False
            self._exec_requested = False
        harness_engine.set_draining(False)

    def is_draining(self) -> bool:
        with self._lock:
            return self._draining

    def should_exec_after_shutdown(self) -> bool:
        with self._lock:
            return self._exec_requested

    def enter_http(self) -> None:
        with self._lock:
            self._inflight_http += 1

    def exit_http(self) -> None:
        with self._lock:
            self._inflight_http = max(0, self._inflight_http - 1)
            if self._inflight_http == 0:
                self._cond.notify_all()

    def active_run_counts(self) -> tuple[int, int, int]:
        chat_runs = harness_engine.active_run_count()
        sub_runs = subagents_engine.active_subprocess_run_count()
        return chat_runs + sub_runs, chat_runs, sub_runs

    def health_payload(self) -> dict[str, Any]:
        total_runs, chat_runs, sub_runs = self.active_run_counts()
        return {
            "ok": True,
            "service": "personos-hub",
            "lan_enabled": LAN_MODE,
            "api_version": API_VERSION,
            "boot_id": BOOT_ID,
            "started_at": STARTED_AT,
            "git_sha": GIT_SHA,
            "draining": self.is_draining(),
            "active_runs": total_runs,
            "active_chat_runs": chat_runs,
            "active_subagent_runs": sub_runs,
            "queued_messages_count": harness_engine.queued_messages_count(),
            "pid": os.getpid(),
        }

    def initiate(self, mode: str, *, timeout_sec: float | None = None, reason: str = "api") -> dict[str, Any]:
        eff_mode = "reload" if mode == "reload" else "shutdown"
        default_t = DEFAULT_RELOAD_DRAIN_TIMEOUT_SEC if eff_mode == "reload" else DEFAULT_SIGTERM_DRAIN_TIMEOUT_SEC
        eff_timeout = max(0.0, min(600.0, default_t if timeout_sec is None else float(timeout_sec)))
        now_m = time.monotonic()
        should_broadcast = False
        should_spawn = False
        already_draining = False

        with self._lock:
            already_draining = self._draining
            if not self._draining:
                self._draining = True
                self._mode = eff_mode
                self._reason = reason
                self._deadline_mono = now_m + eff_timeout
                self._exec_requested = eff_mode == "reload"
                should_broadcast = True
            elif eff_mode == "shutdown":
                self._mode = "shutdown"
                self._reason = reason
                self._exec_requested = False
                self._deadline_mono = min(self._deadline_mono, now_m + eff_timeout)
            if self._server is not None and not self._coordinator_started:
                self._coordinator_started = True
                should_spawn = True

        harness_engine.set_draining(True)
        total_runs, chat_runs, sub_runs = self.active_run_counts()
        if should_broadcast:
            notice = {
                "boot_id": BOOT_ID,
                "draining": True,
                "mode": eff_mode,
                "reason": reason,
                "retry_after_ms": 500,
                "active_runs": total_runs,
            }
            harness_engine.notify_server_reloading(notice)
            subagents_engine.notify_server_reloading(notice)
        if should_spawn:
            threading.Thread(target=self._drain_and_shutdown, name="personos-reload-drain", daemon=True).start()
        return {
            "reloading": eff_mode == "reload",
            "shutting_down": eff_mode == "shutdown",
            "already_draining": already_draining,
            "boot_id": BOOT_ID,
            "started_at": STARTED_AT,
            "git_sha": GIT_SHA,
            "draining": True,
            "active_runs": total_runs,
            "active_chat_runs": chat_runs,
            "active_subagent_runs": sub_runs,
            "drain_timeout_sec": eff_timeout,
            "pid": os.getpid(),
        }

    def _drain_and_shutdown(self) -> None:
        while True:
            total_runs, _, _ = self.active_run_counts()
            if total_runs <= 0:
                break
            with self._lock:
                rem = self._deadline_mono - time.monotonic()
            if rem <= 0:
                print(f"[personos-hub] drain timeout reached with {total_runs} active run(s); cancelling gracefully.", file=sys.stderr, flush=True)
                chat_rs = harness_engine.cancel_active_runs_for_timeout()
                sub_rs = subagents_engine.cancel_active_subprocess_runs_for_timeout()
                wait_end = time.monotonic() + 3.0
                for rs in (*chat_rs, *sub_rs):
                    left = wait_end - time.monotonic()
                    if left <= 0:
                        break
                    rs.wait_done(timeout=left)
                break
            time.sleep(min(0.1, rem))

        harness_engine.close_streams_for_reload()
        subagents_engine.close_streams_for_reload()
        notify_engine.close_stream_subscribers()

        # Let /api/system/reload and finishing SSE `done` responses finish flushing
        http_deadline = time.monotonic() + 2.5
        with self._lock:
            while self._inflight_http > 0:
                left = http_deadline - time.monotonic()
                if left <= 0:
                    break
                self._cond.wait(timeout=min(0.1, left))
            srv = self._server
        time.sleep(0.05)
        if srv is not None:
            try:
                srv.shutdown()
            except Exception:
                pass


_LIFECYCLE = _ServerLifecycle()


def _build_execv_argv(raw_argv: list[str], active_port: int) -> list[str]:
    script = str(Path(raw_argv[0]).resolve()) if (raw_argv and Path(raw_argv[0]).exists()) else str(Path(__file__).resolve())
    args_out: list[str] = [sys.executable, script]
    i = 1
    saw_port = False
    while i < len(raw_argv):
        tok = raw_argv[i]
        if tok == "--open":
            i += 1
            continue
        if tok == "--port" and i + 1 < len(raw_argv):
            saw_port = True
            port_val = raw_argv[i + 1]
            args_out.extend(["--port", str(active_port) if port_val == "0" else port_val])
            i += 2
            continue
        if tok.startswith("--port="):
            saw_port = True
            port_val = tok.split("=", 1)[1]
            args_out.append(f"--port={active_port}" if port_val == "0" else tok)
            i += 1
            continue
        args_out.append(tok)
        i += 1
    if not saw_port and active_port != 8790:
        args_out.extend(["--port", str(active_port)])
    return args_out

parse_frontmatter = common.parse_frontmatter

_PORTFOLIO_DASH_CACHE: tuple[float, str | None] | None = None
_LAN_URL_CACHE: dict[int, tuple[float, dict[str, str | None]]] = {}
_TOKEN_CACHE: tuple[str, int, str] | None = None
_STATIC_CACHE_LOCK = threading.Lock()
_STATIC_CACHE: dict[str, tuple[int, int, bytes, bytes | None, str, str]] = {}
_STATE_CACHE_LOCK = threading.Lock()
_STATE_GEN = 0
_STATE_CACHE: dict[bool, tuple[tuple[Any, ...], dict[str, Any], bytes, bytes, str]] = {}

_TRIAGE_LOCK = threading.Lock()
_AGENT_ROUTINES_LOCK = threading.Lock()
_SYSTEM_SCHEDULES_LOCK = threading.Lock()
_SYSTEM_SCHEDULES_CACHE: tuple[float, list[dict[str, Any]]] | None = None
_FEED_REFRESH_LOCK = threading.Lock()
_IDEMPOTENCY_LOCK = threading.Lock()
_IDEMPOTENCY_CACHE: "OrderedDict[tuple[str, str], tuple[float, int, dict[str, Any]]]" = OrderedDict()

_WIKI_ALIAS_RE = re.compile(r"\[\[[^\]|]+\|([^\]]+)\]\]")
_WIKI_PLAIN_RE = re.compile(r"\[\[([^\]]+)\]\]")
_BOLD_TITLE_RE = re.compile(r"^\*\*([^*]+)\*\*[：:]?\s*(.*)$")
_DATE_IN_STR_RE = re.compile(r"20\d{2}-\d{2}-\d{2}")
_SLUG_SAFE_RE = re.compile(r"[^a-zA-Z0-9_-]")

READINESS_COPY = {
    "green": ("可上强度", "状态充沛，可以按计划上强度"),
    "amber": ("降强度", "轻度疲劳，今天降强度、控总量"),
    "red": ("以休息为主", "恢复受压，今天休息或只做极轻有氧"),
}
_ROUTINE_GOALS = {
    "daily_morning_brief": "每天 08:05 汇总今日日程与待办、训练准入与课表、蛋白/碳水/参考热量目标 → 推送主对话、Mac 通知与飞书机器人",
    "weekly_training_review": "汇总本周骑行功率、力量实绩与 Apple 健康恢复趋势 → 产出只读周复盘报告",
    "weekly_training_plan": "结合当前恢复信号与下周主课路线图 → 生成骑行×力量×补给只读草稿（确认后才写回）",
    "memory_dream": "扫描今日新增对话 → 提炼长期偏好候选草稿，提醒到期可证伪决策（绝不静默改写 USER.md）",
}

_LAUNCHD_META: dict[str, tuple[str, str]] = {
    "com.personos.hub": ("PersonOS 本机中枢服务", "持续运行本地 Web Studio 与 iPhone 局域网同步网关"),
    "com.personos.routines": ("定时任务巡检器", "每隔 15 分钟检查内置定时任务是否到点，支持 Mac 唤醒自动补跑"),
    "com.body-tracing.sync": ("身体与训练数据同步", "自动拉取 Intervals.icu 骑行功率、训记力量与 Apple 健康快照"),
    "com.personos.heartbeat": ("重要异常主动提醒", "按时巡检恢复红灯、账单异常与投资复核，只在有变动时发 macOS 通知"),
    "com.personos.ios-resign": ("iPhone 无线续签保活", "局域网检查并续签手机端 PersonOS App，防止 7 天签名过期"),
    "com.local.portfolio.refresh": ("资产持仓行情刷新", "刷新本地资产账本与最新市值快照"),
    "com.local.portfolio.cleanup": ("资产缓存清理", "清理过期的本地行情缓存与日志"),
}

_LAUNCHD_IGNORED_LABELS: frozenset[str] = frozenset({
    "com.personos.macapp",
    "com.personos.menubar",
    "com.local.portfolio.menubar",
    "com.local.portfolio.dashboard",
    "com.body-tracing.web",
})


def _sanitize_launchd_slug(label: str) -> str:
    raw = str(label or "").strip().lower()
    for prefix in ("com.local.", "com.", "org.", "io.", "net."):
        if raw.startswith(prefix):
            raw = raw[len(prefix):]
            break
    slug = re.sub(r"[^a-z0-9]+", "_", raw).strip("_")
    return slug or "background_service"


def _describe_launchd_service(label: str, plist: dict[str, Any]) -> tuple[str, str] | None:
    clean = str(label or "").strip()
    low = clean.lower()
    if not clean or low in _LAUNCHD_IGNORED_LABELS:
        return None
    has_schedule = bool(plist.get("StartCalendarInterval") is not None or (isinstance(plist.get("StartInterval"), (int, float)) and plist["StartInterval"] > 0))
    keep_alive = plist.get("KeepAlive") is True
    if str(plist.get("ProcessType") or "").strip().lower() == "interactive" and not (has_schedule or keep_alive):
        return None
    if clean in _LAUNCHD_META:
        return _LAUNCHD_META[clean]
    if low in _LAUNCHD_META:
        return _LAUNCHD_META[low]
    if not (has_schedule or keep_alive):
        return None

    if low.startswith("com.personos."):
        domain = "PersonOS "
    elif low.startswith("com.body-tracing."):
        domain = "身体训练"
    elif low.startswith("com.local.portfolio.") or low.startswith("com.portfolio."):
        domain = "资产账本"
    else:
        domain = "本机"

    tokens = set(re.split(r"[.\-_]+", low))
    if tokens & {"cashflow", "bill", "bills", "cmb"}:
        return ("账单数据后台同步", "由这台 Mac 按排期同步本地账单与消费记录")
    if tokens & {"feed", "rss"}:
        return ("精选内容定时拉取", "由这台 Mac 按排期更新关注领域的精选内容")
    if tokens & {"sync", "refresh", "fetch", "pull"}:
        return (f"{domain}后台同步", "由这台 Mac 按排期自动拉取最新数据")
    if tokens & {"cleanup", "clean", "prune", "gc"}:
        return (f"{domain}缓存清理", "定期清理过期的本地缓存与临时日志")
    if tokens & {"backup", "archive", "export"}:
        return (f"{domain}定时备份", "定期归档并备份本机数据")
    if tokens & {"heartbeat", "check", "monitor", "watch", "health"}:
        return (f"{domain}后台巡检", "定期检查本地服务与数据健康状态")
    if tokens & {"resign", "sign"}:
        return ("iPhone 无线续签保活", "定期检查并维持手机端签名有效")
    if keep_alive:
        return (f"{domain}后台服务", "由这台 Mac 持续运行的本地辅助服务")
    return (f"{domain}定时同步任务", "由这台 Mac 的系统定时服务自动执行")


def invalidate_state_cache() -> None:
    global _STATE_GEN
    with _STATE_CACHE_LOCK:
        _STATE_GEN += 1
        _STATE_CACHE.clear()


def days_until(date_str: str | None, today: date) -> int | None:
    if not date_str or not isinstance(date_str, str):
        return None
    try:
        return (date.fromisoformat(date_str[:10]) - today).days
    except ValueError:
        return None


def compute_fueling_targets(snapshot: dict[str, Any], policy: dict[str, Any], today_slot: dict[str, Any] | None) -> dict[str, Any]:
    weight = (snapshot.get("body_composition") or {}).get("weight_kg")
    fp = policy.get("fueling_policy") or {}
    cyc, st = (today_slot or {}).get("blueprint_cycling") or "", (today_slot or {}).get("blueprint_strength") or ""
    has_cyc, has_st = bool(cyc and "休息" not in cyc), bool(st and "休息" not in st)
    is_long = any(k in cyc for k in ("长骑", "180", "210"))
    if is_long or (has_cyc and has_st):
        tier, tier_label, carb_range = "heavy_double", "双练 / 长骑高消耗日", fp.get("heavy_double_carb_g_per_kg", [6.5, 8.0])
    elif has_cyc or has_st:
        tier, tier_label, carb_range = "moderate", "单课训练日", fp.get("moderate_carb_g_per_kg", [5.0, 6.0])
    else:
        tier, tier_label, carb_range = "rest", "休息 / 恢复日", fp.get("rest_carb_g_per_kg", [3.0, 4.0])
    prot_range = fp.get("protein_g_per_kg", [1.8, 2.2])
    wf = float(weight) if weight else None
    return {
        "tier": tier, "tier_label": tier_label, "weight_kg": round(wf, 1) if wf else None,
        "carb_g_per_kg": carb_range, "carb_g_range": [round(wf * carb_range[0]), round(wf * carb_range[1])] if wf else None,
        "protein_g_per_kg": prot_range, "protein_g_range": [round(wf * prot_range[0]), round(wf * prot_range[1])] if wf else None,
        "on_bike_g_per_h": fp.get("on_bike_carb_g_per_h_z2_long" if is_long else "on_bike_carb_g_per_h_hiit", [60, 90]),
        "is_long_ride": is_long,
    }


def present_readiness(raw: dict[str, Any] | None) -> dict[str, Any]:
    rd = dict(raw or {})
    lvl = str(rd.get("level") or "")
    label, headline = READINESS_COPY.get(lvl, ("待同步", "还没有今天的恢复数据"))
    rd.setdefault("label", label)
    rd.setdefault("headline", headline)
    rd.setdefault("tone", lvl if lvl in READINESS_COPY else "unknown")
    return rd


# ---------------- Domain Payload Loaders ----------------


def load_body_payload(now: datetime, *, snap: dict[str, Any] | None = None, snap_err: str | None = None) -> dict[str, Any]:
    body_dir = aggregate.ROOT / "domains" / "body-tracing"
    if snap is None and snap_err is None:
        snap, snap_err = aggregate.read_json_safe(body_dir / "data" / "unified" / "snapshot.json")
    if snap_err or snap is None:
        return {"available": False, "reason": snap_err or "missing"}
    policy = aggregate.read_json_safe(body_dir / "config" / "policy.json")[0] or {}
    daily_raw = aggregate.read_json_safe(body_dir / "data" / "unified" / "daily.json")[0] or {}
    days = daily_raw.get("days") or []

    series_60d = []
    for row in days[-60:]:
        if not isinstance(row, dict):
            continue
        h, c = row.get("health") or {}, row.get("cycling") or {}
        st = h.get("sleep_stages") or {}
        series_60d.append({
            "date": row.get("date"), "weekday": row.get("weekday"),
            "hrv_overnight": h.get("hrv_sdnn_overnight"), "hrv": h.get("hrv_sdnn"), "rhr": h.get("resting_hr"),
            "sleep_hours": h.get("sleep_hours"), "deep_hours": st.get("deep_hours"), "rem_hours": st.get("rem_hours"),
            "core_hours": st.get("core_hours"), "awake_hours": st.get("awake_hours"),
            "weight_kg": h.get("weight_kg"), "body_fat_pct": h.get("body_fat_pct"), "lean_mass_kg": h.get("lean_mass_kg"),
            "wrist_temp_c": h.get("wrist_temp_c"), "resp_rate": h.get("respiratory_rate"), "steps": h.get("steps"),
            "tdee_kcal": h.get("tdee_kcal"), "tss": c.get("tss") or 0, "ride_hours": c.get("duration_hours") or 0,
            "ctl": c.get("ctl"), "atl": c.get("atl"), "tsb": c.get("tsb"), "strength_count": len(row.get("strength") or []),
        })

    this_week = snap.get("this_week") or []
    fueling = compute_fueling_targets(snap, policy, next((d for d in this_week if d.get("is_today")), None))
    intake = dict(snap.get("intake") or {})
    today_iso = now.astimezone().date().isoformat()
    health = snap.get("health") or {}
    tdee_7d_avg = health.get("tdee_7d_avg")
    today_rec, ref_rec = None, None
    for rec in reversed(health.get("recent_30d") or []):
        if not isinstance(rec, dict) or rec.get("basal_kcal") is None or rec.get("active_kcal") is None:
            continue
        try:
            if float(rec["basal_kcal"]) <= 0 or float(rec["active_kcal"]) < 0:
                continue
        except (TypeError, ValueError):
            continue
        if str(rec.get("date") or "") == today_iso:
            today_rec = rec
            break
        if ref_rec is None:
            ref_rec = rec

    is_today = today_rec is not None
    erec = today_rec or ref_rec
    basal_k = round(float(erec["basal_kcal"]), 0) if erec else None
    active_k = round(float(erec["active_kcal"]), 0) if erec else None
    complete_burn = round(basal_k + active_k, 0) if (basal_k is not None and active_k is not None) else None
    ref_burn = complete_burn if complete_burn is not None else (round(float(tdee_7d_avg), 0) if tdee_7d_avg is not None else None)
    total_burn = complete_burn if is_today else ref_burn

    in_raw = intake.get("calories_kcal")
    in_logged = in_raw is not None and float(in_raw) > 0
    in_kcal = round(float(in_raw), 0) if in_logged else 0.0
    cur_wt = (snap.get("body_composition") or {}).get("weight_kg")
    target_deficit = 350.0 if (isinstance(cur_wt, (int, float)) and float(cur_wt) > 73.5) else 0.0

    cr, pr = fueling.get("carb_g_range"), fueling.get("protein_g_range")
    rec_prot = int(round((float(pr[0]) + float(pr[1])) / 2.0)) if (isinstance(pr, list) and len(pr) == 2) else int(intake.get("protein_goal_g") or 150)
    if isinstance(cr, list) and len(cr) == 2:
        rec_carbs = int(round(float(cr[1]))) if (is_today and active_k is not None and active_k >= 900) else (int(round(float(cr[0]))) if (is_today and active_k is not None and active_k < 350) else int(round((float(cr[0]) + float(cr[1])) / 2.0)))
    else:
        rec_carbs = int(intake.get("carbs_goal_g") or 0)
    fueling["recommended_carbs_g"], fueling["recommended_protein_g"] = rec_carbs, rec_prot
    if intake:
        cg = rec_carbs if rec_carbs > 0 else int(round(float(intake.get("carbs_goal_g") or 0)))
        intake["carbs_goal_g"] = cg
        if (rc := intake.get("carbs_g")) is not None:
            intake["carbs_g"] = round(float(rc), 1)
            intake["carbs_pct"] = round(min(100.0, (float(rc) / float(cg)) * 100.0), 1) if cg > 0 else None
        else:
            intake["carbs_g"], intake["carbs_pct"] = None, None

    target_in = round(max(1600.0, total_burn - target_deficit), 0) if total_burn is not None else None
    same_day = is_today and complete_burn is not None
    bal = round(in_kcal - complete_burn, 0) if (same_day and complete_burn is not None) else None
    rem = round(target_in - in_kcal, 0) if (same_day and target_in is not None) else None
    if total_burn is None:
        estatus = "同步 Apple 健康后自动计算今日热量消耗与推荐摄入"
    elif not same_day:
        rd = str((erec or {}).get("date") or "")[-5:]
        rtag = f"参考 {rd}" if rd else "参考 7 日均值"
        estatus = f"今日消耗待同步（{rtag} 约 {int(total_burn)} kcal）· " + (f"今日已记摄入 {int(in_kcal)} kcal" if in_logged else f"建议摄入约 {int(target_in or total_burn)} kcal")
    elif not in_logged:
        estatus = f"今日已消耗 {int(complete_burn or 0)} kcal，建议摄入约 {int(target_in or 0)} kcal"
    elif bal is not None and bal <= 0:
        estatus = f"当前热量缺口 {int(abs(bal))} kcal" + (f" · 距目标还可摄入约 {int(rem)} kcal" if (rem is not None and rem >= 0) else f"（已超出减脂目标约 {int(abs(rem or 0))} kcal）")
    else:
        estatus = f"当前热量盈余 {int(abs(bal or 0))} kcal（总消耗 {int(complete_burn or 0)} kcal）"

    briefs, bdir = [], body_dir / "data" / "research" / "briefs"
    if bdir.exists():
        for p in sorted(bdir.glob("*.md"), reverse=True)[:10]:
            if aggregate.is_icloud_dataless(p):
                continue
            head = p.stem
            try:
                head = next((ln[2:].strip() for ln in p.read_text(encoding="utf-8").splitlines()[:12] if ln.startswith("# ")), p.stem)
            except OSError:
                pass
            briefs.append({"date": p.stem, "title": head, "doc_path": f"data/research/briefs/{p.name}"})

    kb_changelog, kb_path = [], body_dir / "research" / "KNOWLEDGE_BASE.md"
    if kb_path.exists() and not aggregate.is_icloud_dataless(kb_path):
        try:
            in_log = False
            for ln in kb_path.read_text(encoding="utf-8").splitlines():
                if ln.startswith("## 5.") or "Changelog" in ln:
                    in_log = True
                elif in_log and ln.strip().startswith("- "):
                    kb_changelog.append(ln.strip()[2:].strip())
        except OSError:
            pass

    cyc, st = snap.get("cycling") or {}, snap.get("strength") or {}
    ride_keys = ("id", "date", "type", "name", "duration_hours", "distance_km", "tss", "avg_power", "normalized_power", "avg_hr", "max_hr", "avg_cadence", "avg_speed", "max_speed", "decoupling", "elevation_m")
    recent_rides = [{**{k: act.get(k) for k in ride_keys}, "ef": act.get("efficiency_factor")} for act in (cyc.get("recent_activities") or [])[:10]]
    return {
        "available": True, "generated_at": snap.get("generated_at"), "as_of_date": snap.get("as_of_date"),
        "readiness": present_readiness(snap.get("readiness")),
        "goals": goals_engine.build_goals(snapshot=snap, policy=policy, days=days, now=now),
        "strength_recovery_signal": snap.get("strength_recovery_signal") or {}, "body_composition": snap.get("body_composition") or {},
        "cycling": {**{k: cyc.get(k) for k in ("ftp", "eftp", "wkg", "w_prime_kj", "p_max", "ctl", "atl", "tsb", "acwr", "acwr_interpretation", "tss_7d", "tss_28d", "seiler_tid_28d", "durability", "efficiency_factor", "power_curves")}, "target_wkg": 4.0, "recent_activities": recent_rides},
        "strength": {**{k: st.get(k) for k in ("current_week", "current_phase", "phase_label", "completed_sessions_total", "recorded_sessions_total", "planned_sessions_total", "sessions_7d", "working_sets_7d")}, "latest_e1rm": st.get("latest_e1rm") or {}, "recent_sessions": (st.get("recent_sessions") or [])[:6], "this_week_plan": st.get("this_week_plan") or []},
        "health_meta": {k: health.get(k) for k in ("steps_7d_avg", "spo2_7d_avg", "tdee_7d_avg", "total_days")},
        "this_week": this_week, "intake": intake, "latest_strength_report": snap.get("latest_strength_report"), "fueling": fueling, "policy": policy, "series_60d": series_60d,
        "energy_today": {
            "date": (erec or {}).get("date") or today_iso, "is_today": is_today, "same_day_ready": same_day,
            "basal_kcal": basal_k, "active_kcal": active_k, "total_burn_kcal": total_burn,
            "reference_burn_date": None if is_today else (erec or {}).get("date"), "reference_burn_kcal": None if is_today else ref_burn,
            "intake_kcal": in_kcal if in_logged else None, "balance_kcal": bal, "target_deficit_kcal": target_deficit,
            "target_intake_kcal": target_in, "remaining_kcal": rem, "tdee_7d_avg": round(float(tdee_7d_avg), 0) if tdee_7d_avg is not None else None,
            "recommended_carbs_g": rec_carbs, "recommended_protein_g": rec_prot, "status_label": estatus,
        },
        "research_briefs": briefs, "kb_changelog": kb_changelog[-6:], "kb_doc_path": "research/KNOWLEDGE_BASE.md",
    }


def _detect_portfolio_dashboard_url() -> str | None:
    global _PORTFOLIO_DASH_CACHE
    now_m = time.monotonic()
    if _PORTFOLIO_DASH_CACHE and now_m - _PORTFOLIO_DASH_CACHE[0] < 15.0:
        return _PORTFOLIO_DASH_CACHE[1]
    port = portfolio_bridge._portfolio_port()
    url: str | None = None
    try:
        with socket.create_connection(("127.0.0.1", port), timeout=0.05):
            url = f"http://127.0.0.1:{port}/"
    except OSError:
        url = None
    _PORTFOLIO_DASH_CACHE = (now_m, url)
    return url


def load_portfolio_payload(now: datetime) -> dict[str, Any]:
    chosen, data, err, _ = aggregate.select_latest_portfolio_export(aggregate.ROOT / "domains" / "portfolio")
    if err or data is None or chosen is None:
        return {"available": False, "reason": "no_readable_exports", "dashboard_url": _detect_portfolio_dashboard_url()}
    raw_h = [h for h in ((data.get("portfolio") or {}).get("holdings") or []) if isinstance(h, dict)]
    total_mv = sum(max(0.0, float(h.get("marketValueCny") or 0.0)) for h in raw_h)
    holdings, cw, aw = [], {}, {}
    for h in raw_h:
        mv = max(0.0, float(h.get("marketValueCny") or 0.0))
        w = round((mv / total_mv) * 100.0, 2) if total_mv > 0 else 0.0
        cur, at = str(h.get("currency") or "OTHER"), str(h.get("assetType") or "equity")
        cw[cur], aw[at] = round(cw.get(cur, 0.0) + w, 2), round(aw.get(at, 0.0) + w, 2)
        holdings.append({**{k: h.get(k) for k in ("securityId", "name", "ticker", "exchange", "returnRate", "priceAsOf")}, "currency": cur, "assetType": at, "weightPct": w})
    holdings.sort(key=lambda x: x["weightPct"], reverse=True)
    led, mkt, val, prod, perf = (data.get(k) or {} for k in ("ledger", "market", "valuation", "producer", "performance"))
    pobj = data.get("portfolio") or {}
    return {
        "available": True, "privacy_mode": "ratios_only", "source": aggregate.rel_to_root(chosen),
        "generated_at": data.get("generatedAt"), "age_hours": aggregate.hours_since(aggregate.parse_iso_dt(data.get("generatedAt")), now),
        "stale": bool(data.get("stale", False)), "stale_reasons": data.get("staleReasons") or [],
        "producer": {"deviceId": prod.get("deviceId"), "deviceName": prod.get("deviceName")},
        "valuation": {**{k: val.get(k) for k in ("valuationDate", "complete", "pricedHoldings", "totalHoldings")}, "holdingsAsOf": pobj.get("holdingsAsOf"), "oldestPriceAsOf": pobj.get("asOf")},
        "ledger": {
            "syncComplete": led.get("syncComplete"), "eventCount": led.get("eventCount"), "contentHash": (led.get("contentHash") or "")[:12],
            "conflictsCount": len(led.get("conflicts") or []), "possibleDuplicatesCount": len(led.get("possibleDuplicates") or []),
            "marketConflictsCount": len(mkt.get("conflicts") or []), "observationCount": mkt.get("observationCount"),
        },
        "performance": {k: perf.get(k) for k in ("sinceInception", "year", "month", "annualized", "annualizedStatus", "calendarDays")},
        "holdings": holdings,
        "currency_mix": [{"label": k, "weightPct": v} for k, v in sorted(cw.items(), key=lambda kv: kv[1], reverse=True)],
        "asset_type_mix": [{"label": k, "weightPct": v} for k, v in sorted(aw.items(), key=lambda kv: kv[1], reverse=True)],
        "devices": [{"deviceId": d.get("deviceId"), "deviceName": d.get("deviceName"), "lastSeenAt": d.get("lastSeenAt") or d.get("updatedAt"), "eventCount": d.get("eventCount")} for d in (data.get("devices") or []) if isinstance(d, dict)],
        "dashboard_url": _detect_portfolio_dashboard_url(),
    }


def _collect_held_identifiers(portfolio: dict[str, Any] | None) -> set[str]:
    src = list(portfolio.get("holdings") or []) if (isinstance(portfolio, dict) and isinstance(portfolio.get("holdings"), list)) else []
    if not src and portfolio is None:
        try:
            st, live = portfolio_bridge.get_dashboard()
            if st == 200 and isinstance(live, dict):
                pf = live.get("portfolio") if isinstance(live.get("portfolio"), dict) else live
                src = list(pf.get("holdings") or []) if isinstance(pf, dict) else []
        except Exception:
            pass
    return {v for h in src if isinstance(h, dict) for k in ("ticker", "name", "securityId") if (v := str(h.get(k) or "").strip().lower())}


def load_company_detail(slug: str, now: datetime | None = None, portfolio: dict[str, Any] | None = None) -> dict[str, Any] | None:
    clean = _SLUG_SAFE_RE.sub("", (slug or "").strip())
    wiki_dir = aggregate.ROOT / "domains" / "llm-wiki"
    cp = wiki_dir / "20-wiki" / "investing" / "companies" / clean / "index.md"
    if not clean or not cp.exists() or aggregate.is_icloud_dataless(cp):
        return None
    try:
        return company_cards.parse_company_card(cp, wiki_dir=wiki_dir, today=(now or common.now_utc()).astimezone().date(), parse_frontmatter_fn=parse_frontmatter, days_until_fn=days_until, held_identifiers=_collect_held_identifiers(portfolio), include_full=True)
    except OSError:
        return None


def load_investing_payload(now: datetime, portfolio: dict[str, Any] | None = None) -> dict[str, Any]:
    wiki_dir = aggregate.ROOT / "domains" / "llm-wiki"
    if not wiki_dir.exists():
        return {"available": False, "reason": "missing"}
    today, held_ids, companies = now.astimezone().date(), _collect_held_identifiers(portfolio), []
    cdir = wiki_dir / "20-wiki" / "investing" / "companies"
    if cdir.exists():
        for cp in sorted(cdir.glob("*/index.md")):
            if not aggregate.is_icloud_dataless(cp):
                try:
                    companies.append(company_cards.parse_company_card(cp, wiki_dir=wiki_dir, today=today, parse_frontmatter_fn=parse_frontmatter, days_until_fn=days_until, held_identifiers=held_ids, include_full=False))
                except OSError:
                    continue
    companies.sort(key=lambda c: (c.get("verdict_order", 9), 0 if c.get("is_held") else 1, c["days_to_review"] if c.get("days_to_review") is not None else 9999, c.get("display_name") or c["company"]))

    cpath = wiki_dir / "20-wiki" / "investing" / "decisions" / "chat-conclusions.md"
    pending, conclusions, c_updated = [], [], None
    if cpath.exists() and not aggregate.is_icloud_dataless(cpath):
        meta, body = parse_frontmatter(cpath.read_text(encoding="utf-8"))
        c_updated, sec, cur = meta.get("updated"), None, None
        for ln in body.splitlines():
            if ln.startswith("## 待决定与待跟踪"):
                sec = "pending"
            elif ln.startswith("## 已沉淀结论"):
                sec = "settled"
            elif ln.startswith("## "):
                sec = None
            elif sec == "pending" and (s := ln.strip()).startswith("- "):
                cl = _WIKI_PLAIN_RE.sub(r"\1", _WIKI_ALIAS_RE.sub(r"\1", s[2:].strip()))
                m = _BOLD_TITLE_RE.match(cl)
                pending.append({"title": m.group(1), "detail": m.group(2)} if m else {"title": "待跟踪", "detail": cl.replace("**", "")})
            elif sec == "settled":
                if ln.startswith("### "):
                    if cur:
                        conclusions.append(cur)
                    cur = {"heading": ln[4:].strip(), "lines": []}
                elif cur is not None and ln.strip():
                    cur["lines"].append(_WIKI_PLAIN_RE.sub(r"\1", _WIKI_ALIAS_RE.sub(r"\1", ln.strip())))
        if cur:
            conclusions.append(cur)

    inbox, idir = [], wiki_dir / "00-inbox"
    if idir.exists():
        for p in sorted(idir.glob("*.md")):
            if not p.name.startswith(".") and not aggregate.is_icloud_dataless(p):
                try:
                    st = p.stat()
                    inbox.append({"name": p.name, "doc_path": f"00-inbox/{p.name}", "lines": len(p.read_text(encoding="utf-8").splitlines()), "modified": datetime.fromtimestamp(st.st_mtime, tz=timezone.utc).isoformat()})
                except OSError:
                    continue

    vc: dict[str, int] = {}
    sc: dict[str, int] = {}
    for c in companies:
        vc[c["verdict"]] = vc.get(c["verdict"], 0) + 1
        s = c.get("sector") or "其他行业"
        sc[s] = sc.get(s, 0) + 1
    return {
        "available": True, "companies": companies, "verdict_counts": vc, "sector_counts": sc, "sectors": sorted(sc),
        "pending_items": pending, "recent_conclusions": conclusions[:8], "conclusions_updated": c_updated,
        "conclusions_doc_path": "20-wiki/investing/decisions/chat-conclusions.md", "inbox_files": inbox,
        "obsidian_home_uri": "obsidian://open?vault=llm-wiki&file=Home.md",
    }


def load_system_payload(brief: dict[str, Any], *, routines_status: dict[str, Any] | None = None) -> dict[str, Any]:
    checks = [{"level": lvl, "message": msg} for lvl, msg in doctor.collect_system_checks(brief, routines_status=routines_status)]
    errors = sum(1 for c in checks if c["level"] == "error")
    warns = sum(1 for c in checks if c["level"] == "warn")
    reg = aggregate.read_json_safe(aggregate.REGISTRY_PATH)[0] or {}
    return {
        "root": str(aggregate.ROOT), "host": brief.get("producer_host"), "ok": errors == 0,
        "error_count": errors, "warning_count": warns, "ok_count": sum(1 for c in checks if c["level"] == "ok"),
        "checks": checks, "domains": reg.get("domains") or [],
    }


def _cashflow_data_dir() -> Path:
    if CASHFLOW_DATA_DIR is not None:
        return Path(CASHFLOW_DATA_DIR)
    return Path(v).expanduser() if (v := os.environ.get("PERSONOS_CASHFLOW_DATA_DIR", "").strip()) else (aggregate.ROOT / "domains" / "cashflow" / "data")


def _select_cashflow_snapshot() -> tuple[Path | None, dict[str, Any] | None, str | None]:
    chosen, snap, err, _ = aggregate.select_latest_cashflow_snapshot(
        aggregate.ROOT / "domains" / "cashflow",
        data_dir=_cashflow_data_dir(),
    )
    return chosen, snap, err


def load_cashflow_payload(now: datetime, *, snap: dict[str, Any] | None = None, snap_err: str | None = None) -> dict[str, Any]:
    if snap is None and snap_err is None:
        _, snap, snap_err = _select_cashflow_snapshot()
    if snap_err or snap is None:
        return {"available": False, "reason": snap_err or "missing", "readme_doc_path": "README.md"}
    dismissed = finance_engine.load_dismissed_alert_ids()
    raw_alerts = snap.get("alerts") or []
    vis_alerts = [
        a for a in raw_alerts
        if str(a.get("id") or "") not in dismissed
        and f"fin-alert-{a.get('id') or a.get('title') or ''}" not in dismissed
    ]
    raw_subs = snap.get("subscriptions") or []
    vis_subs: list[dict[str, Any]] = []
    for s in raw_subs:
        if not isinstance(s, dict):
            continue
        svc = str(s.get("service") or "").strip().lower()
        sid = str(s.get("id") or "").strip()
        if str(s.get("status") or "") == "billing_problem" and (f"fin-billing-{svc}" in dismissed or (sid and sid in dismissed)):
            vis_subs.append({**s, "status": "active"})
        else:
            vis_subs.append(s)
    summary = dict(snap.get("summary") or {})
    summary["high_alert_count"] = sum(1 for a in vis_alerts if a.get("severity") == "high")
    summary["at_risk_subscriptions_count"] = sum(1 for s in vis_subs if s.get("status") == "billing_problem")
    return {
        "available": True, "generated_at": snap.get("generated_at"), "as_of_date": snap.get("as_of_date"),
        "age_hours": aggregate.hours_since(aggregate.parse_iso_dt(snap.get("generated_at")), now),
        "summary": summary,
        **{k: snap.get(k) or {} for k in ("sources", "analytics", "transfers", "accounts_overview")},
        "alerts": vis_alerts,
        "subscriptions": vis_subs,
        **{k: snap.get(k) or [] for k in ("category_breakdown", "months_series", "recent_transactions")},
        "readme_doc_path": "README.md",
    }


def load_finance_payload(now: datetime, *, cashflow_snap: dict[str, Any] | None = None, include_exact: bool = True) -> dict[str, Any]:
    return finance_engine.build_finance_overview(
        now=now,
        cashflow_data_dir=_cashflow_data_dir(),
        cashflow_snap=cashflow_snap,
        include_exact=include_exact,
    )


def _run_domain_cli(script: Path, cwd: Path, args: list[str], *, stdin_json: dict[str, Any] | None = None, env: dict[str, str] | None = None, timeout: float = 60.0) -> tuple[bool, dict[str, Any], str]:
    if not script.exists():
        return False, {}, f"{script.name} 不存在"
    try:
        res = subprocess.run([sys.executable, str(script), *args], input=json.dumps(stdin_json, ensure_ascii=False) if stdin_json is not None else None, cwd=str(cwd), env=env, capture_output=True, text=True, timeout=timeout)
    except subprocess.TimeoutExpired:
        return False, {}, "执行超时，请稍后重试"
    except Exception as exc:
        return False, {}, str(exc)
    raw = (res.stdout or "").strip()
    try:
        parsed = json.loads(raw) if raw else {}
    except json.JSONDecodeError:
        parsed = {}
    if res.returncode != 0:
        return False, parsed if isinstance(parsed, dict) else {}, str((parsed.get("error") if isinstance(parsed, dict) else "") or res.stderr or raw or "执行失败").strip()[:240]
    return True, parsed if isinstance(parsed, dict) else {}, raw


def _run_cashflow_cli(args: list[str], *, stdin_json: dict[str, Any] | None = None, timeout: float = 60.0) -> tuple[bool, dict[str, Any], str]:
    cf_dir = aggregate.ROOT / "domains" / "cashflow"
    env = {**os.environ, "PERSONOS_CASHFLOW_DATA_DIR": str(_cashflow_data_dir())}
    return _run_domain_cli(cf_dir / "core" / "engine.py", cf_dir, args, stdin_json=stdin_json, env=env, timeout=timeout)


def ingest_cashflow_event(payload: dict[str, Any]) -> tuple[bool, dict[str, Any]]:
    if not isinstance(payload, dict) or (not payload.get("raw_sms") and not payload.get("sms") and payload.get("amount") is None):
        return False, {"error": "请提供 raw_sms 或 amount 字段"}
    ok, parsed, err = _run_cashflow_cli(["--ingest-event"], stdin_json=payload)
    if not ok or not parsed.get("ok"):
        return False, {"error": str(parsed.get("error") or err or "入账失败")}
    if not parsed.get("rebuilt"):
        return False, {"error": parsed.get("rebuild_error") or "事件已保存但快照重建失败，可重试重建", "id": parsed.get("id"), "saved": True}
    invalidate_state_cache()
    return True, {"ok": True, "id": parsed.get("id"), "deduplicated": bool(parsed.get("deduplicated")), "message": "已去重跳过重复入账" if parsed.get("deduplicated") else "已自动入账并更新分析"}


def upsert_finance_account(payload: dict[str, Any]) -> tuple[bool, dict[str, Any]]:
    if not isinstance(payload, dict):
        return False, {"error": "请提供有效的账户参数"}
    ok, parsed, err = _run_cashflow_cli(["--upsert-account"], stdin_json=payload)
    if not ok or not parsed.get("ok"):
        return False, {"error": str(parsed.get("error") or err or "保存账户失败")}
    invalidate_state_cache()
    return True, parsed


def record_finance_balance(payload: dict[str, Any]) -> tuple[bool, dict[str, Any]]:
    if not isinstance(payload, dict):
        return False, {"error": "请提供有效的余额参数"}
    ok, parsed, err = _run_cashflow_cli(["--record-balance"], stdin_json=payload)
    if not ok or not parsed.get("ok"):
        return False, {"error": str(parsed.get("error") or err or "校准余额失败")}
    invalidate_state_cache()
    return True, parsed


def upsert_finance_balance_or_account(payload: dict[str, Any]) -> tuple[bool, dict[str, Any]]:
    if not isinstance(payload, dict):
        return False, {"error": "请提供有效的财务余额参数"}
    has_create_fields = bool(str(payload.get("name") or "").strip() and str(payload.get("type") or "").strip())
    if has_create_fields or not str(payload.get("account_id") or "").strip():
        return upsert_finance_account(payload)
    return record_finance_balance(payload)


def query_cashflow_transactions(*, month: str = "", category: str = "", q: str = "", limit: int = 120, min_amount: float | None = None) -> dict[str, Any]:
    cf_data = _cashflow_data_dir()
    chosen, snap, _ = _select_cashflow_snapshot()
    txns: list[dict[str, Any]] | None = None
    for idx_path in [x for x in ((chosen.parent / "transactions_index.json") if chosen else None, cf_data / "transactions_index.json") if x is not None]:
        data, err = aggregate.read_json_safe(idx_path)
        if not err and isinstance(data, dict) and isinstance(data.get("transactions"), list):
            txns = data["transactions"]
            break
    if txns is None:
        txns = list((snap or {}).get("recent_transactions") or [])
    res = capabilities_engine.filter_cashflow_transactions(txns, month=month, category=category, q=q, limit=limit, min_amount=min_amount, compact=False)
    return {"ok": True, **{k: res[k] for k in ("month", "category", "q", "total_matched", "net_spend_cny", "transactions")}}


def rebuild_cashflow_snapshot() -> tuple[bool, dict[str, Any]]:
    ok, _, out = _run_cashflow_cli([])
    if not ok:
        return False, {"error": out or "重建失败"}
    invalidate_state_cache()
    return True, {"ok": True, "message": (out or "账单分析已更新")[:240]}


def _feed_data_dir() -> Path:
    if FEED_DATA_DIR is not None:
        return Path(FEED_DATA_DIR)
    return Path(v) if (v := os.environ.get("PERSONOS_FEED_DATA_DIR", "").strip()) else (aggregate.ROOT / "domains" / "feed" / "data")


def load_feed_payload(now: datetime, *, snap: dict[str, Any] | None = None, snap_err: str | None = None) -> dict[str, Any]:
    if snap is None and snap_err is None:
        snap, snap_err = aggregate.read_json_safe(_feed_data_dir() / "snapshot.json")
    if snap_err or not isinstance(snap, dict):
        return {"available": False, "reason": snap_err or "missing", "topics": [], "highlights": [], "items": [], "saved_items": [], "sources": [], "summary": {}}
    items = (snap.get("items") or [])[:160]
    summary = {**dict(snap.get("summary") or {}), "returned_count": len(items)}
    return {
        "available": True, "generated_at": snap.get("generated_at"), "as_of_date": snap.get("as_of_date"),
        "age_hours": aggregate.hours_since(aggregate.parse_iso_dt(snap.get("generated_at")), now),
        "topics": snap.get("topics") or [], "summary": summary, "highlights": (snap.get("highlights") or [])[:12],
        "items": items, "saved_items": (snap.get("saved_items") or [])[:100], "sources": snap.get("sources") or [],
    }


def _run_feed_cli(args: list[str], *, stdin_json: dict[str, Any] | None = None, timeout: float = 45.0) -> tuple[bool, dict[str, Any]]:
    feed_dir = aggregate.ROOT / "domains" / "feed"
    env = {**os.environ, "PERSONOS_FEED_DATA_DIR": str(_feed_data_dir())}
    ok, parsed, err = _run_domain_cli(feed_dir / "core" / "fetcher.py", feed_dir, args, stdin_json=stdin_json, env=env, timeout=timeout)
    if not ok or not parsed.get("ok"):
        return False, {"error": str(parsed.get("error") or err or "操作失败")}
    invalidate_state_cache()
    return True, parsed


def refresh_feed_snapshot() -> tuple[bool, dict[str, Any]]:
    if not _FEED_REFRESH_LOCK.acquire(blocking=False):
        return False, {"error": "正在拉取最新内容，请稍候"}
    try:
        return _run_feed_cli(["--timeout", "8", "--deadline", "30"], timeout=45.0)
    finally:
        _FEED_REFRESH_LOCK.release()


def run_feed_action(item_id: str, action: str) -> tuple[bool, dict[str, Any]]:
    act = (action or "").strip().lower()
    if act not in ("save", "unsave", "dismiss", "restore", "read", "restore_all"):
        return False, {"error": "无效的内容操作"}
    return _run_feed_cli(["--action", act, "--id", (item_id or "").strip()], timeout=15.0)


def run_feed_source_manage(payload: dict[str, Any]) -> tuple[bool, dict[str, Any]]:
    return _run_feed_cli(["--manage-source"], stdin_json=payload, timeout=15.0) if isinstance(payload, dict) else (False, {"error": "invalid_payload"})


# ---------------- Triage, Calendar & Routines ----------------


def _triage_state_path() -> Path:
    return aggregate.DATA_DIR / "triage_state.json"


def _load_triage_state_unlocked() -> dict[str, Any]:
    data, err = aggregate.read_json_safe(_triage_state_path())
    return {"resolved": dict(data.get("resolved") or {}), "snoozed": dict(data.get("snoozed") or {})} if (not err and isinstance(data, dict)) else {"resolved": {}, "snoozed": {}}


def apply_triage_action(item_id: str, action: str, days: int = 3) -> dict[str, Any]:
    tid, act, now = (item_id or "").strip(), (action or "").strip().lower(), common.now_utc()
    with _TRIAGE_LOCK:
        st = _load_triage_state_unlocked()
        if act == "restore_all":
            st["resolved"], st["snoozed"] = {}, {}
        elif act == "done" and tid:
            st["resolved"][tid] = {"at": now.isoformat()}
            st["snoozed"].pop(tid, None)
        elif act == "snooze" and tid:
            st["snoozed"][tid] = {"until": (now + timedelta(days=max(1, min(int(days or 3), 30)))).isoformat(), "at": now.isoformat()}
            st["resolved"].pop(tid, None)
        elif act == "restore" and tid:
            st["resolved"].pop(tid, None)
            st["snoozed"].pop(tid, None)
        else:
            return {"ok": False, "error": "无效的待处理操作"}
        aggregate.write_atomic(_triage_state_path(), st)
        invalidate_state_cache()
        return {"ok": True, "state_counts": {"resolved": len(st["resolved"]), "snoozed": len(st["snoozed"])}}


def _filter_triage_items(items: list[dict[str, Any]], now: datetime) -> tuple[list[dict[str, Any]], int]:
    with _TRIAGE_LOCK:
        st = _load_triage_state_unlocked()
    visible, archived = [], 0
    for it in items:
        tid = str(it.get("id") or "")
        if tid in st["resolved"]:
            archived += 1
        elif isinstance(sn := st["snoozed"].get(tid), dict) and (udt := aggregate.parse_iso_dt(sn.get("until"))) and udt > now:
            archived += 1
        else:
            visible.append(it)
    return visible, archived


def _calendar_state_path() -> Path:
    return aggregate.DATA_DIR / "calendar_today.json"


def save_calendar_payload(payload: dict[str, Any]) -> dict[str, Any]:
    now = common.now_utc()
    events = [
        {"id": str(ev.get("id") or hashlib.sha1(f"{t}|{ev.get('start')}".encode()).hexdigest()[:12]), "title": t[:80], "start": str(ev.get("start") or ""), "end": str(ev.get("end") or ""), "all_day": bool(ev.get("all_day", False)), "calendar": str(ev.get("calendar") or "")[:32], "location": str(ev.get("location") or "")[:64], "is_today": bool(ev.get("is_today", False))}
        for ev in (payload.get("events") if isinstance(payload.get("events"), list) else [])[:40]
        if isinstance(ev, dict) and (t := str(ev.get("title") or "").strip())
    ]
    reminders = [
        {"id": str(r.get("id") or hashlib.sha1(f"{t}|{r.get('due')}".encode()).hexdigest()[:12]), "title": t[:80], "due": str(r.get("due") or ""), "list": str(r.get("list") or "")[:32], "priority": int(r.get("priority") or 0), "overdue": bool(r.get("overdue", False)), "is_today": bool(r.get("is_today", False))}
        for r in (payload.get("reminders") if isinstance(payload.get("reminders"), list) else [])[:40]
        if isinstance(r, dict) and (t := str(r.get("title") or "").strip())
    ]
    aggregate.write_atomic(_calendar_state_path(), {"synced_at": now.isoformat(), "source": str(payload.get("source") or "ios_eventkit"), "events": events, "reminders": reminders})
    invalidate_state_cache()
    return {"ok": True, "events_count": len(events), "reminders_count": len(reminders)}


def load_calendar_payload(now: datetime) -> dict[str, Any]:
    data, err = aggregate.read_json_safe(_calendar_state_path())
    if err or not isinstance(data, dict):
        return {"available": False, "synced_at": None, "events": [], "reminders": []}
    now_loc = now.astimezone()
    today_loc, today_start = now_loc.date(), now_loc.replace(hour=0, minute=0, second=0, microsecond=0)
    live_ev, live_rem = [], []
    for raw in data.get("events") or []:
        if not isinstance(raw, dict):
            continue
        ev = dict(raw)
        if (sdt := aggregate.parse_iso_dt(ev.get("start"))) is not None:
            sl = sdt.astimezone(now_loc.tzinfo)
            edt = aggregate.parse_iso_dt(ev.get("end"))
            el = edt.astimezone(now_loc.tzinfo) if edt is not None else sl
            if el < today_start:
                continue
            ev["start"], ev["local_time"], ev["local_date"] = sl.isoformat(), ("全天" if ev.get("all_day") else sl.strftime("%H:%M")), sl.date().isoformat()
            if edt is not None:
                ev["end"] = el.isoformat()
            ev["is_today"] = (sl.date() <= today_loc <= el.date()) if ev.get("all_day") else (sl.date() == today_loc)
        live_ev.append(ev)
    for raw in data.get("reminders") or []:
        if not isinstance(raw, dict):
            continue
        rem = dict(raw)
        if (ddt := aggregate.parse_iso_dt(rem.get("due"))) is not None:
            dl = ddt.astimezone(now_loc.tzinfo)
            rem.update(due=dl.isoformat(), local_due_date=dl.date().isoformat(), is_today=(dl.date() == today_loc), overdue=(dl < now_loc))
        else:
            rem.update(is_today=False, overdue=False)
        live_rem.append(rem)
    return {"available": True, "synced_at": data.get("synced_at"), "age_hours": aggregate.hours_since(aggregate.parse_iso_dt(data.get("synced_at")), now), "events": live_ev, "reminders": live_rem}


def _agent_routines_path() -> Path:
    return aggregate.DATA_DIR / "agent_routines.json"


def _load_agent_routines_unlocked() -> list[dict[str, Any]]:
    data, err = aggregate.read_json_safe(_agent_routines_path())
    return [dict(x) for x in data["tasks"] if isinstance(x, dict)] if (not err and isinstance(data, dict) and isinstance(data.get("tasks"), list)) else []


def _load_agent_routines() -> list[dict[str, Any]]:
    with _AGENT_ROUTINES_LOCK:
        return _load_agent_routines_unlocked()


def _agent_schedule_to_standard(raw_sched: Any) -> dict[str, Any]:
    sched = dict(raw_sched) if isinstance(raw_sched, dict) else {}
    kind = str(sched.get("kind") or sched.get("type") or "manual").strip().lower()
    if kind in ("once", "daily", "weekdays", "weekly", "interval_hours", "manual"):
        out: dict[str, Any] = {"kind": kind}
        if kind == "manual":
            return out
        if kind == "once":
            out["run_at"] = str(sched.get("run_at") or "").strip()
            if sched.get("catch_up_hours") is not None:
                out["catch_up_hours"] = sched["catch_up_hours"]
            return out
        if kind == "interval_hours":
            out["every_hours"] = sched.get("every_hours", 24)
            return out
        hh, mm = sched.get("hour"), sched.get("minute")
        if hh is None or mm is None:
            raw_t = str(sched.get("time") or ("20:00" if kind == "weekly" else ("08:30" if kind == "weekdays" else "09:00")))
            try:
                parts = raw_t.split(":")
                hh, mm = int(parts[0]), int(parts[1]) if len(parts) > 1 else 0
            except Exception:
                hh, mm = (20, 0) if kind == "weekly" else ((8, 30) if kind == "weekdays" else (9, 0))
        out["hour"], out["minute"] = int(hh), int(mm)
        if kind == "weekly":
            out["weekday"] = int(sched.get("weekday", 6))
        out["catch_up_hours"] = sched.get("catch_up_hours", 36 if kind == "weekly" else 6)
        return out
    return {"kind": "manual"}


def _evaluate_agent_routine(task: dict[str, Any], now: datetime) -> dict[str, Any]:
    std_sched = _agent_schedule_to_standard(task.get("schedule"))
    last_ok = aggregate.parse_iso_dt(task.get("last_success_at"))
    completed = {str(s) for s in (task.get("completed_slots") or []) if s}
    return routine_scheduler.evaluate_due(
        {"id": task.get("id"), "enabled": bool(task.get("enabled", True)), "schedule": std_sched, "skip_slot": task.get("skip_slot")},
        now=now, completed_slots=completed, last_success_at=last_ok,
    )


def _agent_routine_is_due(task: dict[str, Any], now: datetime) -> bool:
    return bool(_evaluate_agent_routine(task, now).get("due"))


def run_agent_routine(task_id: str, *, trigger: str = "manual", slot_key: str | None = None) -> tuple[bool, dict[str, Any]]:
    tid, now_iso = (task_id or "").strip(), common.now_iso()
    target = next((t for t in _load_agent_routines() if t.get("id") == tid), None)
    if target is None:
        return False, {"error": f"unknown_agent_routine: {tid}"}
    push_mode = str(target.get("push_mode") or "asked").strip().lower()
    base_prompt = str(target.get("prompt") or target.get("goal") or "").strip()
    if push_mode == "asked":
        full_prompt = base_prompt + "\n\n（推送策略：有变动、异常或需确认事项时给出简明结论与下一步动作；若一切正常无须打扰，首行注明「无需打扰」并一句话说明核查结果。）"
    elif push_mode == "silent":
        full_prompt = base_prompt + "\n\n（静默记录模式：输出简明结论存入运行记录即可，不打扰用户。）"
    else:
        full_prompt = base_prompt
    sub, err = subagents_engine.spawn_subagent(
        goal=full_prompt, title=f"定时任务 · {target.get('name') or tid}",
        role="定时任务助手", permission_mode="read_only", max_permission_mode="read_only",
        snapshot_provider=lambda: build_mobile_snapshot(write_brief=False), cwd=aggregate.ROOT, attach_to_thread=False, backend="auto",
    )
    if err or sub is None:
        return False, {"error": err or "派发定时任务失败"}
    std_sched = _agent_schedule_to_standard(target.get("schedule"))
    rec = {
        "run_id": sub.get("id"), "subagent_id": sub.get("id"), "status": "running",
        "trigger": trigger, "slot_key": slot_key, "started_at": now_iso,
        "summary": f"已派发本机 AI 后台执行（{sub.get('harness') or 'auto'}）",
    }
    with _AGENT_ROUTINES_LOCK:
        tasks = _load_agent_routines_unlocked()
        for t in tasks:
            if t.get("id") == tid:
                done = list(t.get("completed_slots") or [])
                if trigger == "scheduled" and slot_key and slot_key not in done:
                    done.append(slot_key)
                t.update(last_success_at=now_iso, latest_run=rec, completed_slots=done[-24:], updated_at=now_iso)
                if trigger == "scheduled" and std_sched.get("kind") == "once":
                    t["enabled"] = False
                break
        aggregate.write_atomic(_agent_routines_path(), {"updated_at": now_iso, "tasks": tasks})
    invalidate_state_cache()
    return True, {"ok": True, "id": tid, "subagent": sub, "run": rec}


def run_due_agent_routines(now: datetime | None = None) -> int:
    now_dt = now or common.now_utc()
    ran = 0
    for c in _load_agent_routines():
        tid = str(c.get("id") or "")
        if not tid:
            continue
        lr = c.get("latest_run") if isinstance(c.get("latest_run"), dict) else None
        if lr and lr.get("status") == "running":
            sdt = aggregate.parse_iso_dt(lr.get("started_at"))
            if sdt is not None and (now_dt - sdt).total_seconds() < 1800:
                continue
        ev = _evaluate_agent_routine(c, now_dt)
        if ev.get("due"):
            ok, _ = run_agent_routine(tid, trigger="scheduled", slot_key=ev.get("slot_key"))
            if ok:
                ran += 1
    return ran


def skip_routine(routine_id: str, *, clear: bool = False, now: datetime | None = None) -> tuple[bool, dict[str, Any]]:
    rid = (routine_id or "").strip()
    if not rid:
        return False, {"error": "missing_routine_id"}
    now_dt = routine_scheduler.to_local_dt(now or common.now_utc())
    rdir = aggregate.ROOT / "routines"
    cfg_path, data_dir = rdir / "config.json", _routines_data_dir()
    cfg = routine_store.load_config(cfg_path)
    builtin = next((r for r in cfg.get("routines") or [] if r.get("id") == rid), None)
    if builtin is not None:
        if clear:
            upd, err = routine_store.update_routine_config(rid, {"skip_slot": None}, config_path=cfg_path)
            if err or upd is None:
                return False, {"error": err or "取消跳过失败"}
            invalidate_state_cache()
            return True, {"ok": True, "id": rid, "skipped": False, "skip_slot": None}
        host_state = routine_store.load_host_state(data_dir)
        done_slots, last_ok = routine_store.completed_slots_for(rid, host_state, data_dir / "runs")
        ev = routine_scheduler.evaluate_due(builtin, now=now_dt, completed_slots=done_slots, last_success_at=last_ok, skip_slot="")
        kind = (builtin.get("schedule") or {}).get("kind")
        if ev.get("due") and ev.get("slot_key"):
            target_slot = str(ev["slot_key"])
        elif ev.get("next_trigger"):
            nxt_dt = routine_scheduler.parse_iso_dt(ev["next_trigger"])
            target_slot = routine_scheduler.slot_key_for_trigger(kind, nxt_dt) if nxt_dt else ""
        else:
            return False, {"error": "该任务没有待执行的排期，无法跳过"}
        upd, err = routine_store.update_routine_config(rid, {"skip_slot": target_slot}, config_path=cfg_path)
        if err or upd is None:
            return False, {"error": err or "跳过失败"}
        invalidate_state_cache()
        return True, {"ok": True, "id": rid, "skipped": True, "skip_slot": target_slot}

    with _AGENT_ROUTINES_LOCK:
        tasks = _load_agent_routines_unlocked()
        target = next((t for t in tasks if t.get("id") == rid), None)
        if target is None:
            return False, {"error": f"未找到定时任务：{rid}"}
        now_iso = common.now_iso()
        if clear:
            target.pop("skip_slot", None)
            target["updated_at"] = now_iso
            aggregate.write_atomic(_agent_routines_path(), {"updated_at": now_iso, "tasks": tasks})
            invalidate_state_cache()
            return True, {"ok": True, "id": rid, "skipped": False, "skip_slot": None}
        std_sched = _agent_schedule_to_standard(target.get("schedule"))
        ev = routine_scheduler.evaluate_due(
            {"id": rid, "enabled": True, "schedule": std_sched, "skip_slot": ""},
            now=now_dt, completed_slots={str(s) for s in (target.get("completed_slots") or []) if s},
            last_success_at=aggregate.parse_iso_dt(target.get("last_success_at")),
        )
        if ev.get("due") and ev.get("slot_key"):
            target_slot = str(ev["slot_key"])
        elif ev.get("next_trigger"):
            nxt_dt = routine_scheduler.parse_iso_dt(ev["next_trigger"])
            target_slot = routine_scheduler.slot_key_for_trigger(std_sched.get("kind"), nxt_dt) if nxt_dt else ""
        else:
            return False, {"error": "该任务没有待执行的排期，无法跳过"}
        target["skip_slot"] = target_slot
        target["updated_at"] = now_iso
        aggregate.write_atomic(_agent_routines_path(), {"updated_at": now_iso, "tasks": tasks})
        invalidate_state_cache()
        return True, {"ok": True, "id": rid, "skipped": True, "skip_slot": target_slot}


_ROUTINE_CONFIRM_LOCK = threading.Lock()


def _routines_data_dir() -> Path:
    if ROUTINES_DATA_DIR is not None:
        return ROUTINES_DATA_DIR
    env = os.environ.get("PERSONOS_ROUTINES_DATA_DIR", "").strip()
    return Path(env) if env else (aggregate.ROOT / "routines" / "data")


def _extract_xunji_changes(prop: dict[str, Any] | None) -> list[str]:
    if not isinstance(prop, dict):
        return []
    out: list[str] = []
    for lift in prop.get("lifts") or []:
        if not isinstance(lift, dict):
            continue
        tpl = str(lift.get("template") or lift.get("kind") or "").strip()
        for ch in lift.get("changes") or []:
            txt = str(ch or "").strip()
            if txt:
                out.append(f"{tpl}：{txt}" if tpl else txt)
    return out[:12]


def _resolve_routine_confirmation(
    routine_id: str, run: dict[str, Any] | None, *, body_root: Path | None = None
) -> dict[str, Any] | None:
    if not isinstance(run, dict):
        return None
    rid = str(routine_id or run.get("routine_id") or "").strip()
    stored = run.get("confirmation") if isinstance(run.get("confirmation"), dict) else {}
    if rid != "weekly_training_plan":
        if not stored and not run.get("awaiting_confirmation"):
            return None
        return {
            "kind": str(stored.get("kind") or rid or "routine"),
            "strength_week": stored.get("strength_week"),
            "proposal_status": str(stored.get("proposal_status") or "plan_only"),
            "has_xunji_changes": False,
            "xunji_changes": [],
            "blockers": [str(b) for b in (stored.get("blockers") or []) if b][:6],
            "action_label": str(stored.get("action_label") or "确认草稿"),
            "status_note": str(stored.get("status_note") or "确认后清除待办提醒"),
        }

    str_week_raw = (run.get("period") or {}).get("strength_week") or stored.get("strength_week") or 0
    try:
        str_week = int(str_week_raw)
    except (TypeError, ValueError):
        str_week = 0

    eff_body_root = body_root or (aggregate.ROOT / "domains" / "body-tracing")
    live_prop: dict[str, Any] | None = None
    if 1 <= str_week <= 12:
        prop_path = eff_body_root / "data" / "strength" / "next-week" / f"week-{str_week:02d}.json"
        if prop_path.exists():
            raw_prop, _ = common.read_json_stat_cached(prop_path)
            if isinstance(raw_prop, dict) and raw_prop.get("week") == str_week:
                live_prop = raw_prop

    if live_prop is not None:
        proposal_status = str(live_prop.get("status") or "unknown")
        changes = _extract_xunji_changes(live_prop)
        blockers = [str(b) for b in (live_prop.get("blockers") or []) if b][:6]
        has_xunji_changes = proposal_status == "pending" and (bool(live_prop.get("upserts")) or bool(changes))
    else:
        proposal_status = str(stored.get("proposal_status") or "plan_only")
        changes = [str(c) for c in (stored.get("xunji_changes") or []) if c][:12]
        blockers = [str(b) for b in (stored.get("blockers") or []) if b][:6]
        has_xunji_changes = bool(stored.get("has_xunji_changes")) and proposal_status == "pending"

    wk_txt = f"第 {str_week} 周" if str_week > 0 else "本周"
    if has_xunji_changes:
        action_label = "确认并同步训记"
        status_note = f"将同步更新训记{wk_txt}模版（{len(changes)} 项调整）" if changes else f"将同步更新训记{wk_txt}模版"
    elif proposal_status == "blocked":
        action_label = "存在阻塞项"
        status_note = f"训记{wk_txt}存在阻塞项，需先处理后再写回"
    elif proposal_status == "no_change":
        action_label = "确认计划"
        status_note = f"训记{wk_txt}模版已与课表一致，确认即可定稿"
    elif proposal_status == "applied":
        action_label = "确认计划"
        status_note = f"训记{wk_txt}模版此前已同步，确认即可定稿"
    else:
        action_label = "确认计划"
        status_note = f"确认{wk_txt}联合课表定稿（不写回外部平台）"

    return {
        "kind": "weekly_training_plan",
        "strength_week": str_week or None,
        "proposal_status": proposal_status,
        "has_xunji_changes": has_xunji_changes,
        "xunji_changes": changes,
        "blockers": blockers,
        "action_label": action_label,
        "status_note": status_note,
    }


def confirm_routine_draft(
    routine_id: str,
    run_id: str | None = None,
    *,
    action: str = "confirm",
    apply_xunji: bool = True,
    runs_dir: Path | None = None,
    body_root: Path | None = None,
) -> tuple[bool, dict[str, Any]]:
    rid = str(routine_id or "").strip()
    act = str(action or "confirm").strip().lower()
    if not rid:
        return False, {"error": "缺少任务 id"}
    if act not in ("confirm", "dismiss"):
        return False, {"error": f"不支持的确认操作：{act}"}

    eff_runs_dir = runs_dir or (_routines_data_dir() / "runs")
    eff_body_root = body_root or (aggregate.ROOT / "domains" / "body-tracing")

    with _ROUTINE_CONFIRM_LOCK:
        meta_path, rec = routine_store.find_run_record(rid, run_id, runs_dir=eff_runs_dir)
        if meta_path is None or rec is None:
            return False, {"error": "未找到对应的定时任务草稿"}
        if not rec.get("awaiting_confirmation") and rec.get("confirmed_at"):
            return True, {
                "ok": True,
                "already_confirmed": True,
                "routine_id": rid,
                "run_id": rec.get("run_id"),
                "confirmation_status": rec.get("confirmation_status") or "confirmed",
                "applied_xunji": False,
                "message": str(rec.get("confirmation_note") or "该草稿此前已确认"),
            }

        now_iso = common.now_iso()
        if act == "dismiss":
            note = "已忽略本次草稿"
            updated = routine_store.update_run_record(
                meta_path,
                {
                    "awaiting_confirmation": False,
                    "confirmation_status": "dismissed",
                    "confirmed_at": now_iso,
                    "confirmation_note": note,
                },
            )
            invalidate_state_cache()
            return True, {
                "ok": True,
                "routine_id": rid,
                "run_id": updated.get("run_id"),
                "confirmation_status": "dismissed",
                "applied_xunji": False,
                "message": note,
            }

        applied_xunji = False
        apply_output = ""
        if rid == "weekly_training_plan":
            conf = _resolve_routine_confirmation(rid, rec, body_root=eff_body_root) or {}
            str_week = int(conf.get("strength_week") or 0)
            p_status = str(conf.get("proposal_status") or "plan_only")
            if apply_xunji and p_status == "blocked":
                blk = "；".join((conf.get("blockers") or [])[:3]) or "请检查力量方案阻塞项"
                return False, {"error": f"训记模版存在阻塞项，暂无法写回：{blk}"}

            if apply_xunji and conf.get("has_xunji_changes"):
                if not (1 <= str_week <= 12):
                    return False, {"error": f"无效的力量周次：{str_week}"}
                script = (eff_body_root / "skills" / "strength-next-week" / "scripts" / "next_week.py").resolve()
                if not script.is_file() or eff_body_root.resolve() not in script.parents:
                    return False, {"error": "未找到训记写回脚本（next_week.py）"}
                try:
                    proc = subprocess.run(
                        [sys.executable, str(script), "apply", "--week", str(str_week), "--confirm"],
                        cwd=str(eff_body_root),
                        capture_output=True,
                        text=True,
                        timeout=45,
                        check=False,
                    )
                except subprocess.TimeoutExpired:
                    return False, {"error": "同步训记超时（>45s），请稍后重试"}
                except OSError as exc:
                    return False, {"error": f"调用训记写回脚本失败：{exc}"}
                if proc.returncode != 0:
                    lines = (proc.stderr or proc.stdout or "").strip().splitlines()
                    detail = lines[-1] if lines else f"exit {proc.returncode}"
                    return False, {"error": f"同步训记失败：{detail}"}
                applied_xunji = True
                apply_output = (proc.stdout or "").strip()[:1200]
                c_status = "applied"
                note = f"已确认并同步训记第 {str_week} 周模版"
            elif p_status == "no_change":
                c_status = "confirmed_no_change"
                note = "已确认本周计划（训记模版已一致，无需写回）"
            elif p_status == "applied":
                c_status = "confirmed_already_applied"
                note = "已确认本周计划（训记模版此前已同步）"
            elif not apply_xunji:
                c_status = "confirmed_plan_only"
                note = "已确认本周计划（未写回训记）"
            else:
                c_status = "confirmed"
                note = "已确认本周训练计划"
        else:
            c_status = "confirmed"
            note = "已确认草稿"

        patch: dict[str, Any] = {
            "awaiting_confirmation": False,
            "confirmation_status": c_status,
            "confirmed_at": now_iso,
            "confirmation_note": note,
        }
        if apply_output:
            patch["apply_output"] = apply_output
        updated = routine_store.update_run_record(meta_path, patch)
        invalidate_state_cache()
        return True, {
            "ok": True,
            "routine_id": rid,
            "run_id": updated.get("run_id"),
            "confirmation_status": c_status,
            "applied_xunji": applied_xunji,
            "message": note,
        }


def upsert_agent_routine(payload: dict[str, Any]) -> tuple[bool, dict[str, Any]]:
    action, now_iso = str(payload.get("action") or "save").strip().lower(), common.now_iso()
    if action in ("skip", "skip_next", "clear_skip"):
        return skip_routine(str(payload.get("id") or ""), clear=(action == "clear_skip"))
    with _AGENT_ROUTINES_LOCK:
        tasks = _load_agent_routines_unlocked()
        if action == "delete":
            tid = str(payload.get("id") or "").strip()
            kept = [t for t in tasks if t.get("id") != tid]
            if len(kept) == len(tasks):
                return False, {"error": "未找到要删除的定时任务"}
            aggregate.write_atomic(_agent_routines_path(), {"updated_at": now_iso, "tasks": kept})
            invalidate_state_cache()
            return True, {"ok": True, "id": tid, "deleted": True}
        if action == "toggle":
            tid = str(payload.get("id") or "").strip()
            for t in tasks:
                if t.get("id") == tid:
                    t["enabled"], t["updated_at"] = bool(payload.get("enabled", not t.get("enabled", True))), now_iso
                    aggregate.write_atomic(_agent_routines_path(), {"updated_at": now_iso, "tasks": tasks})
                    invalidate_state_cache()
                    return True, {"ok": True, "task": t}
            return False, {"error": "未找到该定时任务"}
        name, prompt = str(payload.get("name") or "").strip()[:48], str(payload.get("prompt") or payload.get("goal") or "").strip()[:600]
        if not name or not prompt:
            return False, {"error": "请填写任务名称和具体要做什么"}
        raw_sched = dict(payload["schedule"]) if isinstance(payload.get("schedule"), dict) else {}
        cadence = str(payload.get("kind") or payload.get("cadence") or raw_sched.get("kind") or raw_sched.get("type") or "weekly").strip().lower()
        merged_sched: dict[str, Any] = {**raw_sched, "kind": cadence, "type": cadence}
        for k in ("weekday", "hour", "minute", "every_hours", "run_at", "time", "catch_up_hours"):
            if payload.get(k) is not None and payload.get(k) != "":
                merged_sched[k] = payload[k]
        std_sched = _agent_schedule_to_standard(merged_sched)
        ok, err = routine_scheduler.validate_schedule(std_sched)
        if not ok:
            return False, {"error": err or "排期格式无效"}
        if std_sched.get("kind") in ("weekly", "daily", "weekdays"):
            std_sched["time"] = f"{int(std_sched['hour']):02d}:{int(std_sched['minute']):02d}"
        std_sched["type"] = std_sched["kind"]
        push_mode = str(payload.get("push_mode") or "asked").strip().lower()
        if push_mode not in ("asked", "always", "silent"):
            push_mode = "asked"
        sched_lbl = str(payload.get("schedule_label") or "").strip() or routine_scheduler.format_schedule_cn(std_sched)
        tid = str(payload.get("id") or f"agent_{hashlib.sha1(f'{name}|{now_iso}'.encode()).hexdigest()[:8]}")
        entry: dict[str, Any] = {
            "id": tid, "name": name, "description": prompt, "goal": prompt, "prompt": prompt,
            "domain": str(payload.get("domain") or "agent"), "kind": "agent_prompt",
            "executor": "ai", "executor_label": "本机 AI", "push_mode": push_mode,
            "enabled": bool(payload.get("enabled", True)),
            "schedule": std_sched, "schedule_label": sched_lbl, "updated_at": now_iso,
        }
        for idx, t in enumerate(tasks):
            if t.get("id") == tid:
                entry.update(last_success_at=t.get("last_success_at"), latest_run=t.get("latest_run"), completed_slots=t.get("completed_slots") or [])
                if _agent_schedule_to_standard(t.get("schedule")) == _agent_schedule_to_standard(std_sched) and t.get("skip_slot"):
                    entry["skip_slot"] = t["skip_slot"]
                tasks[idx] = entry
                break
        else:
            tasks.append(entry)
        aggregate.write_atomic(_agent_routines_path(), {"updated_at": now_iso, "tasks": tasks})
        invalidate_state_cache()
        ev = _evaluate_agent_routine(entry, common.now_utc())
        return True, {"ok": True, "task": {**entry, "next_trigger": ev.get("next_trigger"), "next_in_seconds": ev.get("next_in_seconds"), "next_runs": ev.get("next_runs") or []}}


def _next_launchd_calendar_dt(entries: list[dict[str, Any]], local_now: datetime) -> datetime | None:
    best: datetime | None = None
    for e in entries:
        if not isinstance(e, dict):
            continue
        hour = int(e["Hour"]) if "Hour" in e and e["Hour"] is not None else None
        minute = int(e.get("Minute") or 0)
        wd_raw = e.get("Weekday")
        py_wd = ((int(wd_raw) - 1) % 7) if wd_raw is not None else None
        day_raw = int(e["Day"]) if e.get("Day") is not None else None
        for offset in range(0, 35):
            d = local_now.date() + timedelta(days=offset)
            if py_wd is not None and d.weekday() != py_wd:
                continue
            if day_raw is not None and d.day != day_raw:
                continue
            hours = [hour] if hour is not None else list(range(24))
            for h in hours:
                if not (0 <= h <= 23 and 0 <= minute <= 59):
                    continue
                cand = datetime(d.year, d.month, d.day, h, minute, tzinfo=local_now.tzinfo)
                if cand > local_now:
                    if best is None or cand < best:
                        best = cand
                    break
            else:
                continue
            break
    return best


def _format_launchd_schedule(plist: dict[str, Any]) -> tuple[str, list[dict[str, Any]]]:
    cal = plist.get("StartCalendarInterval")
    if cal is not None:
        entries = [cal] if isinstance(cal, dict) else ([x for x in cal if isinstance(x, dict)] if isinstance(cal, list) else [])
        daily_times: list[str] = []
        all_daily = bool(entries) and all(("Weekday" not in e and "Day" not in e and "Hour" in e) for e in entries)
        if all_daily:
            for e in entries:
                tstr = f"{int(e['Hour']):02d}:{int(e.get('Minute') or 0):02d}"
                if tstr not in daily_times:
                    daily_times.append(tstr)
            daily_times.sort()
            if len(daily_times) <= 3:
                return f"每天 {' / '.join(daily_times)}", entries
            return f"每天 {len(daily_times)} 次（{daily_times[0]}–{daily_times[-1]}）", entries
        if len(entries) == 1 and entries[0].get("Weekday") is not None and "Hour" in entries[0]:
            py_wd = (int(entries[0]["Weekday"]) - 1) % 7
            return f"每{routine_scheduler.WEEKDAY_CN[py_wd]} {int(entries[0]['Hour']):02d}:{int(entries[0].get('Minute') or 0):02d}", entries
        return f"按日历排期（{len(entries)} 个时段）", entries
    si = plist.get("StartInterval")
    if isinstance(si, (int, float)) and si > 0:
        sec = int(si)
        if sec % 3600 == 0:
            return f"每 {sec // 3600} 小时", []
        if sec % 60 == 0:
            return f"每 {sec // 60} 分钟", []
        return f"每 {sec} 秒", []
    if plist.get("KeepAlive") is True:
        return "常驻后台运行", []
    return "按系统触发", []


def _load_system_schedules(now: datetime, *, agents_dir: Path | None = None) -> list[dict[str, Any]]:
    global _SYSTEM_SCHEDULES_CACHE
    use_cache = agents_dir is None
    now_mono = time.monotonic()
    if use_cache:
        with _SYSTEM_SCHEDULES_LOCK:
            if _SYSTEM_SCHEDULES_CACHE is not None and (now_mono - _SYSTEM_SCHEDULES_CACHE[0]) < 60.0:
                return _SYSTEM_SCHEDULES_CACHE[1]
    base = agents_dir if agents_dir is not None else (Path.home() / "Library" / "LaunchAgents")
    local_now = routine_scheduler.to_local_dt(now)
    items: list[dict[str, Any]] = []
    if base.exists():
        patterns = ("com.personos.*.plist", "com.body-tracing.*.plist", "com.local.portfolio.*.plist")
        seen: set[str] = set()
        for pat in patterns:
            for pf in sorted(base.glob(pat)):
                if pf.name in seen:
                    continue
                seen.add(pf.name)
                try:
                    data = plistlib.loads(pf.read_bytes())
                except Exception:
                    continue
                if not isinstance(data, dict) or data.get("Disabled") is True:
                    continue
                raw_label = str(data.get("Label") or pf.stem)
                desc = _describe_launchd_service(raw_label, data)
                if desc is None:
                    continue
                name, what = desc
                slug = _sanitize_launchd_slug(raw_label)
                sched_lbl, cal_entries = _format_launchd_schedule(data)
                nxt_dt = _next_launchd_calendar_dt(cal_entries, local_now) if cal_entries else None
                items.append({
                    "label": slug,
                    "name": name,
                    "what": what,
                    "schedule_label": sched_lbl,
                    "next_trigger": nxt_dt.isoformat() if nxt_dt is not None else None,
                    "next_in_seconds": max(0, int((nxt_dt - local_now).total_seconds())) if nxt_dt is not None else None,
                    "keep_alive": data.get("KeepAlive") is True,
                })
    items.sort(key=lambda x: (1 if x["keep_alive"] else 0, x["next_in_seconds"] if x["next_in_seconds"] is not None else 10**9, x["label"]))
    if use_cache:
        with _SYSTEM_SCHEDULES_LOCK:
            _SYSTEM_SCHEDULES_CACHE = (now_mono, items)
    return items


def load_routines_payload(now: datetime) -> dict[str, Any]:
    rdir = aggregate.ROOT / "routines"
    cfg_path, data_dir = rdir / "config.json", _routines_data_dir()
    local_now = routine_scheduler.to_local_dt(now)
    base: dict[str, Any] = {"enabled_count": 0, "due_count": 0, "error_count": 0, "total_count": 0, "next_upcoming": None, "routines": [], "recent_runs": []}
    if cfg_path.exists():
        try:
            base = routine_runner.build_routines_status(now=local_now, config_path=cfg_path, data_dir=data_dir, runs_dir=data_dir / "runs")
        except Exception as exc:
            return {"available": False, "reason": str(exc), "routines": [], "recent_runs": []}
    enriched: list[dict[str, Any]] = []
    for r in base.get("routines") or []:
        rid = str(r.get("id") or "")
        lr_raw = r.get("latest_run")
        lr = dict(lr_raw) if isinstance(lr_raw, dict) else None
        if lr is not None:
            conf = _resolve_routine_confirmation(rid, lr)
            if conf is not None:
                lr["confirmation"] = conf
        enriched.append({
            **r,
            "kind": "builtin",
            "latest_run": lr,
            "goal": _ROUTINE_GOALS.get(rid) or str(r.get("description") or ""),
            "ask_ai_prompt": str((lr or {}).get("coach_prompt") or f"请结合最近一次「{r.get('name')}」的结果给我下一步可执行建议。"),
        })
    for custom in _load_agent_routines():
        lr = dict(custom["latest_run"]) if isinstance(custom.get("latest_run"), dict) else None
        if lr and lr.get("subagent_id"):
            try:
                if isinstance(ls := subagents_engine.load_subagent(str(lr["subagent_id"])), dict):
                    st = str(ls.get("status") or lr.get("status") or "ok")
                    lr["status"] = "ok" if st == "completed" else st
                    if ls.get("summary"):
                        lr["summary"] = str(ls["summary"])[:220]
                    if ls.get("finished_at"):
                        lr["finished_at"] = ls["finished_at"]
            except Exception:
                pass
        ev = _evaluate_agent_routine(custom, local_now)
        std_sched = _agent_schedule_to_standard(custom.get("schedule"))
        enriched.append({
            **custom,
            "kind": "agent_prompt",
            "executor": "ai",
            "executor_label": "本机 AI",
            "push_mode": str(custom.get("push_mode") or "asked"),
            "schedule": {**std_sched, "type": std_sched.get("kind"), **({"time": f"{int(std_sched['hour']):02d}:{int(std_sched['minute']):02d}"} if "hour" in std_sched else {})},
            "schedule_label": ev.get("schedule_label") or custom.get("schedule_label") or "手动触发",
            "due": bool(ev.get("due")),
            "due_reason": ev.get("reason"),
            "slot_key": ev.get("slot_key"),
            "next_trigger": ev.get("next_trigger"),
            "next_in_seconds": ev.get("next_in_seconds"),
            "next_runs": ev.get("next_runs") or [],
            "skip_slot": ev.get("skip_slot"),
            "skipped_next": bool(ev.get("skipped_next")),
            "skipped_trigger": ev.get("skipped_trigger"),
            "sync_before_run": False,
            "latest_run": lr,
            "ask_ai_prompt": custom.get("prompt") or custom.get("goal") or "",
        })

    timeline: list[dict[str, Any]] = []
    for r in enriched:
        if not r.get("enabled"):
            continue
        ts = r.get("next_trigger") or ((r.get("next_runs") or [None])[0])
        dt = routine_scheduler.parse_iso_dt(ts)
        if dt is None:
            continue
        dt_loc = dt.astimezone(local_now.tzinfo)
        timeline.append({
            "id": r["id"],
            "name": r["name"],
            "trigger_at": dt_loc.isoformat(),
            "in_seconds": max(0, int((dt_loc - local_now).total_seconds())),
            "executor": r.get("executor") or "script",
            "executor_label": r.get("executor_label") or "本机脚本 · 0 token",
            "push_mode": r.get("push_mode") or "always",
            "schedule_label": r.get("schedule_label") or "",
            "kind": r.get("kind") or "builtin",
        })
    timeline.sort(key=lambda x: (x["trigger_at"], x["name"]))
    upcoming_timeline = timeline[:8]

    nxt = min(
        (r for r in enriched if r.get("enabled") and r.get("next_trigger")),
        key=lambda r: r["next_in_seconds"] if r.get("next_in_seconds") is not None else 10**9,
        default=None,
    )
    base["routines"] = enriched
    base["total_count"] = len(enriched)
    base["enabled_count"] = sum(1 for r in enriched if r.get("enabled"))
    base["due_count"] = sum(1 for r in enriched if r.get("enabled") and r.get("due"))
    base["next_upcoming"] = {k: nxt.get(k) for k in ("id", "name", "next_trigger", "next_in_seconds", "schedule_label")} if nxt else None
    base["upcoming_timeline"] = upcoming_timeline
    base["system_schedules"] = _load_system_schedules(local_now)
    return {"available": True, **base}


def _triage_id(*parts: Any) -> str:
    return hashlib.sha1("|".join(str(p) for p in parts).encode("utf-8")).hexdigest()[:16]


def _doc_ref(domain: str, path: str, title: str, tag: str) -> dict[str, Any]:
    return {"doc": {"domain": domain, "path": path, "title": title}, "action_doc": f"{domain}|{path}|{title}|{tag}"}


def build_triage_queue(body: dict[str, Any], portfolio: dict[str, Any], investing: dict[str, Any], cashflow: dict[str, Any], routines: dict[str, Any] | None = None, memory: dict[str, Any] | None = None) -> list[dict[str, Any]]:
    items: list[dict[str, Any]] = []
    cf_labels = {"billing_problem": "更新支付方式", "cmb_due_date": "确认还款余额", "upcoming_renewal": "确认是否续费", "budget_overrun": "核对超支明细", "category_overrun": "核对分类超支", "setup_hint": "查看接入方式"}
    for a in cashflow.get("alerts") or []:
        kind, sev = str(a.get("kind") or ""), a.get("severity") or "info"
        if kind not in cf_labels or a.get("actionable") is False or (kind != "setup_hint" and sev not in ("high", "medium")):
            continue
        act_lbl, tstr, dstr = str(a.get("action_text") or cf_labels[kind]), str(a.get("title") or ""), str(a.get("detail") or "")
        dm = _DATE_IN_STR_RE.search(dstr)
        items.append({
            "id": _triage_id("cashflow", a["id"]) if a.get("id") else _triage_id("cashflow", kind, tstr),
            "kind": f"cashflow_{kind}", "severity": sev, "domain": "cashflow", "domain_label": "账单",
            "title": tstr, "detail": dstr, "action_label": act_lbl,
            "action_prompt": f"请帮我处理账单待办「{tstr}」（{dstr}），给出核对清单与具体处理步骤。" if kind in ("budget_overrun", "category_overrun", "upcoming_renewal", "billing_problem") else f"请帮我确认「{tstr}」（{dstr}）的还款/账单细节。",
            "reminder_title": f"{tstr} · {act_lbl}", "reminder_due_date": dm.group(0) if dm else None,
            "can_ai_handle": True, "can_remind": True, "action_lens": "cashflow",
        })

    rd = present_readiness(body.get("readiness"))
    if rd.get("level") == "red":
        items.append({"id": _triage_id("readiness", body.get("as_of_date"), "red"), "kind": "readiness", "severity": "high", "domain": "body", "domain_label": "恢复", "title": rd["headline"], "detail": "；".join((rd.get("reasons") or [])[:2]), "action_label": "调整今日训练", "action_prompt": "今天恢复红灯，帮我结合今日安排和最近负荷重新调整今天与明天的骑行/力量课表。", "reminder_title": "今日恢复红灯：改为轻恢复或休息", "can_ai_handle": True, "can_remind": True, "action_lens": "body"})

    for c in investing.get("companies") or []:
        d = c.get("days_to_review")
        if d is not None and d <= 7:
            comp = str(c.get("display_name") or c.get("company") or "")
            d_txt = f"还有 {int(d)} 天复核" if d > 0 else ("今天到期复核" if d == 0 else f"复核已逾期 {abs(int(d))} 天")
            items.append({"id": _triage_id("review", c.get("company") or comp, c.get("next_review")), "kind": "review", "severity": "high" if d < 0 else "medium", "domain": "investing", "domain_label": "投资复核", "company_slug": c.get("slug"), "title": f"{comp} {d_txt}", "detail": f"计划 {c.get('next_review')} 复核 · 现行结论「{c.get('verdict_label')}」", "action_label": "让 AI 复核", "action_prompt": f"请帮我复核 {comp} 的生意卡，对照前提破位线和终局证伪线核对最新公开进展，看结论和复核日是否需要更新。", "reminder_title": f"复核 {comp} 生意卡", "reminder_due_date": c.get("next_review") or None, "can_ai_handle": True, "can_remind": True, "action_lens": "investing", **_doc_ref("wiki", str(c.get("doc_path") or ""), comp, "BUSINESS CARD")})

    led = portfolio.get("ledger") or {}
    n_led, n_dup = int(led.get("conflictsCount") or 0), int(led.get("possibleDuplicatesCount") or 0)
    if n_led or n_dup:
        parts = ([f"账本冲突 {n_led} 处"] if n_led else []) + ([f"疑似重复成交 {n_dup} 笔"] if n_dup else [])
        items.append({"id": _triage_id("ledger", n_led, n_dup), "kind": "ledger", "severity": "high" if n_led else "medium", "domain": "portfolio", "domain_label": "资产账本", "title": "需手动裁决：" + "、".join(parts), "detail": "在投资页选择保留正确版本或作废重复录入。", "action_label": "去投资页裁决", "action_lens": "investing"})

    now_utc = common.now_utc()
    mem = memory or {}
    for r in (routines or {}).get("routines") or []:
        rid = str(r.get("id") or "")
        latest = r.get("latest_run") or {}
        if latest.get("status") == "error":
            items.append({"id": _triage_id("routine_error", rid, latest.get("run_id")), "kind": "routine_error", "severity": "high", "domain": "routines", "domain_label": "定时任务", "title": f"{r.get('name')}运行失败", "detail": str(latest.get("summary") or "打开查看失败原因并重试"), "action_label": "查看并重试", "action_lens": "routines"})
        elif latest.get("awaiting_confirmation") and latest.get("doc_path"):
            if rid == "memory_dream":
                continue
            age_h = aggregate.hours_since(aggregate.parse_iso_dt(latest.get("finished_at")), now_utc)
            if age_h is not None and age_h <= 72:
                title = str(latest.get("title") or r.get("name"))
                dom_lbl = "训练计划" if rid == "weekly_training_plan" else ("记忆沉淀" if rid == "memory_dream" else "定时任务")
                conf = latest.get("confirmation") if isinstance(latest.get("confirmation"), dict) else None
                detail_txt = str((conf or {}).get("status_note") or latest.get("summary") or "只读草稿，确认后再写回外部平台")
                items.append({
                    "id": _triage_id("routine_draft", latest.get("run_id") or latest["doc_path"]),
                    "kind": "routine_draft",
                    "severity": "medium",
                    "domain": "routines",
                    "domain_label": dom_lbl,
                    "routine_id": rid,
                    "run_id": latest.get("run_id"),
                    "confirmation": conf,
                    "title": f"{title} 待你确认",
                    "detail": detail_txt,
                    "action_label": "让 AI 审阅定稿",
                    "action_prompt": str(latest.get("coach_prompt") or f"请带我过一遍「{title}」草稿，给出可直接确认的最终版本。"),
                    "reminder_title": f"确认并执行 {title}",
                    "can_ai_handle": True,
                    "can_remind": True,
                    "action_lens": "routines",
                    **_doc_ref("routines", latest["doc_path"], title, "ROUTINE DRAFT"),
                })

    for dec in (mem.get("due_decisions") or [])[:3]:
        days = dec.get("days_to_review")
        dstr = f"已逾期 {abs(days)} 天" if isinstance(days, int) and days < 0 else "今日到期"
        crit = ((dec.get("falsification_criteria") or [""])[0] or "")[:72]
        items.append({"id": _triage_id("decision_due", dec.get("id"), dec.get("review_date")), "kind": "decision_due", "severity": "medium", "domain": dec.get("domain") or "general", "domain_label": "决策复盘", "decision_id": dec.get("id"), "title": f"决策待复盘：{dec.get('title')}（{dstr}）", "detail": f"证伪条件：{crit}" if crit else f"计划 {dec.get('review_date')} 对照实测数据复盘", "action_label": "让 AI 对照数据复盘", "action_prompt": f"请帮我复盘到期决策「{dec.get('title')}」（ID: {dec.get('id')}），拉取最新真实数据对照证伪条件给出结论。", "reminder_title": f"复盘决策：{dec.get('title')}", "reminder_due_date": dec.get("review_date") or None, "can_ai_handle": True, "can_remind": True, "action_lens": "system"})
    if isinstance(pd := mem.get("pending_draft"), dict) and pd.get("status") == "pending":
        hl = "；".join((pd.get("highlights") or [])[:2])
        items.append({"id": _triage_id("memory_draft", pd.get("draft_id")), "kind": "memory_draft", "severity": "info", "domain": "memory", "domain_label": "长期记忆", "draft_id": pd.get("draft_id"), "title": "新提炼的个人偏好草稿待确认", "detail": hl or f"来自最近 {pd.get('evidence_count', 0)} 条对话，一键确认后合并入本地偏好", "action_label": "审阅确认", "action_prompt": "请列出最新的个人偏好候选草稿，帮我逐条确认哪些应该保留。", "can_ai_handle": True, "can_remind": False, "action_lens": "system"})

    rank = {"high": 0, "medium": 1, "info": 2}
    items.sort(key=lambda x: rank.get(x["severity"], 9))
    return items


def _state_fingerprint() -> tuple[Any, ...]:
    root, dd, md, cf_dir = aggregate.ROOT, aggregate.DATA_DIR, memory_engine.memory_dir(), _cashflow_data_dir()
    cf_dev_snaps = sorted(cf_dir.glob("devices/*/snapshot.json"))
    watched: list[Path] = [
        aggregate.REGISTRY_PATH,
        root / "domains" / "body-tracing" / "data" / "unified" / "snapshot.json",
        root / "domains" / "body-tracing" / "data" / "unified" / "daily.json",
        root / "domains" / "body-tracing" / "data" / "strength" / "next-week",
        cf_dir / "snapshot.json",
        cf_dir / "accounts",
        *cf_dev_snaps,
        _feed_data_dir() / "snapshot.json",
        dd / "triage_state.json",
        dd / "finance_alerts_state.json",
        dd / "calendar_today.json",
        dd / "agent_routines.json",
        root / "routines" / "config.json",
        md / "preferences.md",
        md / "decisions.json",
        md / "dream_draft.json",
        root / "domains" / "llm-wiki" / "20-wiki" / "investing" / "decisions" / "chat-conclusions.md",
    ]
    stats = []
    for p in watched:
        try:
            st = p.stat()
            stats.append((str(p), st.st_mtime_ns, st.st_size))
        except OSError:
            stats.append((str(p), 0, 0))
    return (_STATE_GEN, str(root), str(_feed_data_dir()), str(cf_dir), LAN_MODE, date.today().isoformat(), tuple(stats))


def build_state_payload(write_brief: bool = False) -> dict[str, Any]:
    """Single-pass, stat-fingerprinted cross-domain state builder (5x faster cold, >100x cached)."""
    fp = None if write_brief else _state_fingerprint()
    if fp is not None:
        with _STATE_CACHE_LOCK:
            if (hit := _STATE_CACHE.get(False)) and hit[0] == fp:
                return hit[1]

    now = common.now_utc()
    body_snap, body_err = aggregate.read_json_safe(aggregate.ROOT / "domains" / "body-tracing" / "data" / "unified" / "snapshot.json")
    cf_src, cf_snap, cf_err = _select_cashflow_snapshot()
    feed_snap, feed_err = aggregate.read_json_safe(_feed_data_dir() / "snapshot.json")

    body = load_body_payload(now, snap=body_snap, snap_err=body_err)
    portfolio = load_portfolio_payload(now)
    investing = load_investing_payload(now, portfolio=portfolio)
    cashflow = load_cashflow_payload(now, snap=cf_snap, snap_err=cf_err)
    finance = load_finance_payload(now, cashflow_snap=cf_snap, include_exact=False)
    routines = load_routines_payload(now)
    calendar = load_calendar_payload(now)
    feed = load_feed_payload(now, snap=feed_snap, snap_err=feed_err)
    mem_summary = memory_engine.build_memory_summary()

    brief = aggregate.build_brief(
        now=now,
        preloaded={"body_snap": body_snap, "body_goals": body.get("goals"), "cashflow_snap": cf_snap, "cashflow_source": cf_src, "feed_snap": feed_snap},
    )
    if write_brief:
        aggregate.write_atomic(aggregate.DATA_DIR / f"brief--{brief['producer_host']}.json", brief)

    raw_triage = build_triage_queue(body, portfolio, investing, cashflow, routines=routines, memory=mem_summary)
    vis_triage, arch_cnt = _filter_triage_items(raw_triage, now)
    payload = {
        "schema_version": 1, "generated_at": now.isoformat(), "host": brief["producer_host"],
        "overall_status": brief["status"], "overall_issues": brief.get("issues") or [],
        "triage_queue": vis_triage[:8], "triage_archived_count": arch_cnt,
        "calendar": calendar, "feed": feed, "body": body, "portfolio": portfolio,
        "investing": investing, "cashflow": cashflow, "finance": finance, "routines": routines, "memory": mem_summary,
        "system": load_system_payload(brief, routines_status=routines if routines.get("available") else None),
    }
    if fp is not None:
        raw = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        gz = gzip.compress(raw, compresslevel=1)
        etag = '"' + hashlib.sha1(raw).hexdigest()[:20] + '"'
        with _STATE_CACHE_LOCK:
            _STATE_CACHE[False] = (fp, payload, raw, gz, etag)
    return payload


def _compact_routine_run(run: dict[str, Any] | None, *, include_detail: bool = False) -> dict[str, Any] | None:
    if not isinstance(run, dict):
        return None
    out = {
        k: run.get(k)
        for k in (
            "run_id", "routine_id", "status", "trigger", "title", "grade", "grade_label",
            "summary", "finished_at", "doc_path", "awaiting_confirmation",
            "confirmed_at", "confirmation_status", "confirmation_note",
        )
    }
    if isinstance(run.get("confirmation"), dict):
        out["confirmation"] = run["confirmation"]
    if include_detail:
        out.update(kpis=(run.get("kpis") or [])[:4], warnings=(run.get("warnings") or [])[:4], actions=(run.get("actions") or [])[:4], coach_prompt=run.get("coach_prompt"))
    return out


def build_mobile_snapshot(write_brief: bool = False) -> dict[str, Any]:
    fp = None if write_brief else _state_fingerprint()
    if fp is not None:
        with _STATE_CACHE_LOCK:
            if (hit := _STATE_CACHE.get(True)) and hit[0] == fp:
                return hit[1]
    full = dict(build_state_payload(write_brief=write_brief))
    _, cf_snap, _ = _select_cashflow_snapshot()
    full["finance"] = load_finance_payload(common.now_utc(), cashflow_snap=cf_snap, include_exact=True)
    body = dict(full.get("body") or {})
    if isinstance(body.get("series_60d"), list):
        body["series_30d"] = body.pop("series_60d")[-30:]
    body.pop("policy", None)
    full["body"] = body
    raw_rt = full.get("routines") or {}
    if isinstance(raw_rt, dict) and raw_rt.get("available"):
        rk = (
            "id", "name", "description", "goal", "kind", "executor", "executor_label", "push_mode",
            "ask_ai_prompt", "domain", "enabled", "schedule", "schedule_label", "sync_before_run",
            "next_trigger", "next_in_seconds", "next_runs", "skip_slot", "skipped_next", "skipped_trigger",
            "due", "due_reason", "last_success_at",
        )
        full["routines"] = {
            "available": True, **{k: raw_rt.get(k, 0) for k in ("enabled_count", "due_count", "error_count")},
            "next_upcoming": raw_rt.get("next_upcoming"),
            "upcoming_timeline": (raw_rt.get("upcoming_timeline") or [])[:8],
            "system_schedules": raw_rt.get("system_schedules") or [],
            "routines": [{**{k: r.get(k) for k in rk}, "latest_run": _compact_routine_run(r.get("latest_run"), include_detail=True)} for r in raw_rt.get("routines") or []],
            "recent_runs": [x for run in (raw_rt.get("recent_runs") or [])[:12] if (x := _compact_routine_run(run)) is not None],
        }
    full["api_version"], full["transport_mode"] = API_VERSION, ("lan" if LAN_MODE else "loopback")
    if LAN_MODE:
        full["endpoints"] = detect_lan_urls(ACTIVE_PORT)
    if fp is not None:
        raw = json.dumps(full, ensure_ascii=False).encode("utf-8")
        gz = gzip.compress(raw, compresslevel=1)
        etag = '"' + hashlib.sha1(raw).hexdigest()[:20] + '"'
        with _STATE_CACHE_LOCK:
            _STATE_CACHE[True] = (fp, full, raw, gz, etag)
    return full


def _get_cached_state_bytes(*, mobile: bool) -> tuple[bytes, bytes, str]:
    (build_mobile_snapshot if mobile else build_state_payload)(write_brief=False)
    with _STATE_CACHE_LOCK:
        if hit := _STATE_CACHE.get(mobile):
            return hit[2], hit[3], hit[4]
    payload = (build_mobile_snapshot if mobile else build_state_payload)(write_brief=False)
    raw = json.dumps(payload, ensure_ascii=False).encode("utf-8")
    return raw, gzip.compress(raw, compresslevel=1), '"' + hashlib.sha1(raw).hexdigest()[:20] + '"'


def read_allowed_doc(domain: str, rel_path: str) -> tuple[dict[str, Any] | None, str | None]:
    if not rel_path or ".." in Path(rel_path).parts:
        return None, "invalid_path"
    rules: dict[str, tuple[Path, tuple[str, ...], bool]] = {
        "wiki": (aggregate.ROOT / "domains" / "llm-wiki", ("20-wiki/", "00-inbox/"), False),
        "body": (aggregate.ROOT / "domains" / "body-tracing", ("research/", "data/research/briefs/"), False),
        "cashflow": (aggregate.ROOT / "domains" / "cashflow", ("README.md",), True),
        "profile": (aggregate.ROOT / "profile", ("USER.md", "USER.example.md", "README.md"), True),
        "routines": (aggregate.ROOT / "routines", ("README.md", "data/runs/"), False),
        "memory": (memory_engine.memory_dir(), ("preferences.md",), True),
    }
    if domain not in rules:
        return None, "unknown_domain"
    base_dir, allowed, exact_only = rules[domain]
    if exact_only:
        if rel_path not in allowed:
            return None, "forbidden_prefix"
    elif not (rel_path in allowed or any(rel_path.startswith(p) for p in allowed if p.endswith("/"))):
        return None, "forbidden_prefix"
    base = base_dir.resolve()
    if domain == "routines" and rel_path.startswith("data/runs/") and (ROUTINES_DATA_DIR is not None or os.environ.get("PERSONOS_ROUTINES_DATA_DIR", "").strip()):
        base = _routines_data_dir().resolve()
        target = (base / rel_path[len("data/"):]).resolve()
    else:
        target = (base / rel_path).resolve()
        if domain == "profile" and rel_path == "USER.md" and not target.is_file():
            fallback = (base / "USER.example.md").resolve()
            if fallback.is_file():
                target = fallback
    try:
        target.relative_to(base)
    except ValueError:
        return None, "path_escape"
    if not target.is_file() or target.suffix.lower() != ".md":
        return None, "not_found"
    if aggregate.is_icloud_dataless(target):
        return None, "icloud_dataless"
    meta, body = parse_frontmatter(target.read_text(encoding="utf-8"))
    return {"domain": domain, "path": rel_path, "meta": meta, "markdown": body, "obsidian_uri": f"obsidian://open?vault=llm-wiki&file={quote(rel_path)}" if domain == "wiki" else None}, None


# ---------------- Auth, Networking, Idempotency & Body Bridge ----------------


def mobile_token_path() -> Path:
    return aggregate.DATA_DIR / ".mobile_token"


def _body_mobile_token_path() -> Path:
    return aggregate.ROOT / "domains" / "body-tracing" / "data" / "health" / ".mobile_token"


def get_or_create_mobile_token() -> str:
    global _TOKEN_CACHE
    path = mobile_token_path()
    try:
        st = path.stat()
        if _TOKEN_CACHE and _TOKEN_CACHE[0] == str(path) and _TOKEN_CACHE[1] == st.st_mtime_ns:
            return _TOKEN_CACHE[2]
        tok = path.read_text(encoding="utf-8").strip()
        if len(tok) >= 32:
            _TOKEN_CACHE = (str(path), st.st_mtime_ns, tok)
            return tok
    except OSError:
        pass
    path.parent.mkdir(parents=True, exist_ok=True)
    legacy = _body_mobile_token_path()
    tok = ""
    if legacy.exists():
        try:
            lt = legacy.read_text(encoding="utf-8").strip()
            if len(lt) >= 32:
                tok = lt
        except OSError:
            pass
    tok = tok or secrets.token_hex(32)
    path.write_text(tok + "\n", encoding="utf-8")
    os.chmod(path, 0o600)
    try:
        _TOKEN_CACHE = (str(path), path.stat().st_mtime_ns, tok)
    except OSError:
        pass
    return tok


def _detect_tailscale_serve_url(port: int) -> str | None:
    ts_bin = shutil.which("tailscale") or next((c for c in ("/usr/local/bin/tailscale", "/opt/homebrew/bin/tailscale", "/Applications/Tailscale.app/Contents/MacOS/Tailscale") if os.path.isfile(c) and os.access(c, os.X_OK)), None)
    if not ts_bin:
        return None
    try:
        out = subprocess.run([ts_bin, "serve", "status", "--json"], capture_output=True, text=True, timeout=2, check=False)
        web = (json.loads(out.stdout) if (out.returncode == 0 and out.stdout.strip()) else {}).get("Web")
        if isinstance(web, dict):
            toks = (f"127.0.0.1:{port}", f"localhost:{port}")
            for hp, cfg in web.items():
                for route, hcfg in ((cfg or {}).get("Handlers") or {}).items():
                    if route in ("/api/v1", "/") and any(t in str((hcfg or {}).get("Proxy") or "") for t in toks):
                        return f"https://{str(hp).removesuffix(':443')}"
    except Exception:
        pass
    return None


def _detect_lan_urls_uncached(port: int) -> dict[str, str | None]:
    def _run_cmd(cmd: list[str]) -> str:
        try:
            r = subprocess.run(cmd, capture_output=True, text=True, timeout=2, check=False)
            return r.stdout.strip() if r.returncode == 0 else ""
        except Exception:
            return ""

    with ThreadPoolExecutor(max_workers=4) as ex:
        f_host = ex.submit(_run_cmd, ["scutil", "--get", "LocalHostName"])
        f_en0 = ex.submit(_run_cmd, ["ipconfig", "getifaddr", "en0"])
        f_en1 = ex.submit(_run_cmd, ["ipconfig", "getifaddr", "en1"])
        f_ts = ex.submit(_detect_tailscale_serve_url, port)
        hn, ip0, ip1, ts = f_host.result(), f_en0.result(), f_en1.result(), f_ts.result()
    lan_ip = f"http://{ip0 or ip1}:{port}" if (ip0 or ip1) else None
    if not lan_ip:
        try:
            ip = socket.gethostbyname(socket.gethostname())
            if ip and not ip.startswith("127."):
                lan_ip = f"http://{ip}:{port}"
        except Exception:
            pass
    return {"bonjour_url": f"http://{hn}.local:{port}" if hn else None, "lan_ip_url": lan_ip, "tailscale_url": ts}


def detect_lan_urls(port: int) -> dict[str, str | None]:
    if (hit := _LAN_URL_CACHE.get(port)) and time.monotonic() - hit[0] < 300.0:
        return hit[1]
    res = _detect_lan_urls_uncached(port)
    _LAN_URL_CACHE[port] = (time.monotonic(), res)
    return res


def idempotency_lookup(path: str, key: str) -> tuple[int, dict[str, Any]] | None:
    now = time.monotonic()
    with _IDEMPOTENCY_LOCK:
        while _IDEMPOTENCY_CACHE and now - next(iter(_IDEMPOTENCY_CACHE.values()))[0] > 86400:
            _IDEMPOTENCY_CACHE.popitem(last=False)
        hit = _IDEMPOTENCY_CACHE.get((path, key))
        return (hit[1], hit[2]) if hit else None


def idempotency_store(path: str, key: str, status: int, payload: dict[str, Any]) -> None:
    with _IDEMPOTENCY_LOCK:
        _IDEMPOTENCY_CACHE[(path, key)] = (time.monotonic(), status, payload)
        _IDEMPOTENCY_CACHE.move_to_end((path, key))
        while len(_IDEMPOTENCY_CACHE) > 512:
            _IDEMPOTENCY_CACHE.popitem(last=False)


def proxy_body_mobile(subpath: str, method: str = "GET", raw_body: bytes | None = None, *, source: str = "ios_companion") -> tuple[int, dict[str, Any]]:
    ext = (BODY_SERVICE_URL or "").strip()
    if not ext:
        st, res = body_service.dispatch(subpath, method=method, raw_body=raw_body, source=source)
        if method.upper() == "POST" and 200 <= st < 300:
            invalidate_state_cache()
        return st, res
    tp = _body_mobile_token_path()
    if not tp.exists():
        return HTTPStatus.BAD_GATEWAY, {"error": "Body Tracing 本地服务尚未初始化同步 Token"}
    req = urllib.request.Request(ext.rstrip("/") + subpath, data=raw_body, method=method, headers={"Authorization": f"Bearer {tp.read_text(encoding='utf-8').strip()}", **({"Content-Type": "application/json"} if raw_body is not None else {})})
    try:
        with urllib.request.urlopen(req, timeout=30) as resp:
            p = json.loads(resp.read().decode("utf-8"))
            if method.upper() == "POST":
                invalidate_state_cache()
            return resp.status, p if isinstance(p, dict) else {"ok": True, "data": p}
    except urllib.error.HTTPError as exc:
        try:
            eb = json.loads(exc.read().decode("utf-8"))
            if isinstance(eb, dict):
                return exc.code, eb
        except Exception:
            pass
        return exc.code, {"error": f"Body 服务返回 HTTP {exc.code}"}
    except Exception:
        return HTTPStatus.BAD_GATEWAY, {"error": f"Body Tracing 外部服务 ({ext}) 暂不可用"}


# ---------------- Unified HTTP Request Handler ----------------


class PersonOSHandler(BaseHTTPRequestHandler):
    _PROXY_HEADERS = ("X-Forwarded-For", "X-Forwarded-Host", "X-Forwarded-Proto", "Forwarded", "X-Real-IP", "CF-Connecting-IP", "Tailscale-User-Login")
    _PORTFOLIO_POSTS = {"/refresh": "/api/refresh", "/transactions": "/api/transactions", "/sells": "/api/sells", "/grants": "/api/grants", "/conflicts/resolve": "/api/conflicts/resolve", "/events/void": "/api/events/void"}
    _BODY_POST_PROXY = {"/body/health/push": "/api/mobile/health/push", "/body/checkin": "/api/mobile/checkin", "/body/intake": "/api/mobile/intake", "/body/foods": "/api/mobile/foods"}

    def log_message(self, format: str, *args: Any) -> None:  # noqa: A002
        return

    def _accepts_gzip(self) -> bool:
        return "gzip" in (self.headers.get("Accept-Encoding") or "").lower()

    def _send_bytes(self, body: bytes, ctype: str, *, status: int = HTTPStatus.OK, gzipped: bool = False, cache_control: str = "no-store", etag: str | None = None, extra_headers: list[tuple[str, str]] | None = None) -> None:
        self.send_response(status)
        self.send_header("Content-Type", ctype)
        if gzipped:
            self.send_header("Content-Encoding", "gzip")
        self.send_header("Vary", "Accept-Encoding")
        self.send_header("Content-Length", str(len(body)))
        if etag:
            self.send_header("ETag", etag)
        self.send_header("Cache-Control", cache_control)
        self.send_header("X-Content-Type-Options", "nosniff")
        for k, v in extra_headers or ():
            self.send_header(k, v)
        self.end_headers()
        self.wfile.write(body)

    def send_json(self, payload: dict[str, Any] | list[Any], status: int = HTTPStatus.OK, *, extra_headers: list[tuple[str, str]] | None = None) -> None:
        raw = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        gz = len(raw) > 1024 and self._accepts_gzip()
        self._send_bytes(gzip.compress(raw, compresslevel=1) if gz else raw, "application/json; charset=utf-8", status=status, gzipped=gz, extra_headers=extra_headers)

    def _send_draining_503(self, detail: str = "服务端正在热升级，请稍候自动重试") -> None:
        self.send_json(
            {"ok": False, "draining": True, "boot_id": BOOT_ID, "retry_after_ms": 800, "error": detail},
            status=HTTPStatus.SERVICE_UNAVAILABLE,
            extra_headers=[("Retry-After", "1")],
        )

    def _send_cached_state(self, *, mobile: bool) -> None:
        raw, gz, etag = _get_cached_state_bytes(mobile=mobile)
        if etag in (self.headers.get("If-None-Match") or ""):
            self.send_response(HTTPStatus.NOT_MODIFIED)
            self.send_header("ETag", etag)
            self.send_header("Cache-Control", "no-cache")
            self.end_headers()
            return
        use_gz = len(raw) > 1024 and self._accepts_gzip()
        self._send_bytes(gz if use_gz else raw, "application/json; charset=utf-8", gzipped=use_gz, cache_control="no-cache", etag=etag)

    def send_static(self, rel_path: str) -> None:
        clean = "index.html" if rel_path in ("", "/") else rel_path.lstrip("/")
        target = (WEB_DIR / clean).resolve()
        try:
            target.relative_to(WEB_DIR.resolve())
        except ValueError:
            self.send_error(HTTPStatus.FORBIDDEN)
            return
        try:
            st = target.stat()
            if not target.is_file():
                self.send_error(HTTPStatus.NOT_FOUND)
                return
        except OSError:
            self.send_error(HTTPStatus.NOT_FOUND)
            return
        key = str(target)
        with _STATIC_CACHE_LOCK:
            hit = _STATIC_CACHE.get(key)
        if hit and hit[0] == st.st_mtime_ns and hit[1] == st.st_size:
            raw, gz, etag, ctype = hit[2], hit[3], hit[4], hit[5]
        else:
            raw = target.read_bytes()
            ctype = mimetypes.guess_type(key)[0] or "application/octet-stream"
            etag = '"' + hashlib.sha1(raw).hexdigest()[:20] + '"'
            gz = gzip.compress(raw, compresslevel=6) if (len(raw) > 1024 and ctype.startswith(("text/", "application/javascript"))) else None
            with _STATIC_CACHE_LOCK:
                _STATIC_CACHE[key] = (st.st_mtime_ns, st.st_size, raw, gz, etag, ctype)

        need_cookie = clean == "index.html" and self.allowed_local_host() and not self.has_studio_session_cookie()
        if (not need_cookie) and etag in (self.headers.get("If-None-Match") or ""):
            self.send_response(HTTPStatus.NOT_MODIFIED)
            self.send_header("ETag", etag)
            self.send_header("Cache-Control", "no-cache")
            self.end_headers()
            return
        use_gz = gz is not None and self._accepts_gzip()
        extra = [("Set-Cookie", f"{STUDIO_SESSION_COOKIE}={_STUDIO_SESSION_TOKEN}; HttpOnly; SameSite=Strict; Path=/")] if need_cookie else None
        self._send_bytes(gz if use_gz else raw, f"{ctype}; charset=utf-8", gzipped=use_gz, cache_control="no-cache", etag=etag, extra_headers=extra)

    def is_loopback_client(self) -> bool:
        return (self.client_address[0] if self.client_address else "") in ("127.0.0.1", "::1", "::ffff:127.0.0.1")

    def allowed_local_host(self) -> bool:
        if not self.is_loopback_client() or any(self.headers.get(h) for h in self._PROXY_HEADERS):
            return False
        port = self.server.server_port
        return (self.headers.get("Host") or "").strip().lower() in ("", f"127.0.0.1:{port}", f"localhost:{port}", f"[::1]:{port}")

    def same_origin_post(self) -> bool:
        port = self.server.server_port
        origin = (self.headers.get("Origin") or "").strip().lower()
        site = (self.headers.get("Sec-Fetch-Site") or "").strip().lower()
        return (not origin or origin in {f"http://127.0.0.1:{port}", f"http://localhost:{port}", f"http://[::1]:{port}"}) and (not site or site in ("same-origin", "none"))

    def authorized_mobile(self) -> bool:
        auth = self.headers.get("Authorization") or ""
        return auth.startswith("Bearer ") and bool(p := auth[7:].strip()) and hmac.compare_digest(p, get_or_create_mobile_token())

    def has_studio_session_cookie(self) -> bool:
        raw = self.headers.get("Cookie") or ""
        if not raw:
            return False
        jar = SimpleCookie()
        try:
            jar.load(raw)
        except Exception:
            return False
        m = jar.get(STUDIO_SESSION_COOKIE)
        return bool(m and m.value.strip()) and hmac.compare_digest(m.value.strip(), _STUDIO_SESSION_TOKEN)

    def authorized_studio_portfolio(self) -> bool:
        return self.authorized_mobile() or (self.allowed_local_host() and self.has_studio_session_cookie())

    def _read_json_bytes_and_dict(self, max_bytes: int = 5_000_000, *, allow_empty: bool = False) -> tuple[bytes | None, dict[str, Any] | None, str | None]:
        ctype = (self.headers.get("Content-Type") or "").split(";")[0].strip().lower()
        if ctype != "application/json":
            return None, None, "仅接受 application/json"
        try:
            size = int(self.headers.get("Content-Length", "0"))
        except ValueError:
            return None, None, "Content-Length 无效"
        if size == 0 and allow_empty:
            return b"", {}, None
        if size < 1 or size > max_bytes:
            return None, None, "请求体大小超出限制"
        raw = self.rfile.read(size)
        try:
            parsed = json.loads(raw.decode("utf-8"))
        except Exception:
            return None, None, "JSON 解析失败"
        return (raw, parsed, None) if isinstance(parsed, dict) else (None, None, "请求体必须是 JSON 对象")

    def _read_json_dict(self, max_bytes: int = 512_000, *, allow_empty: bool = False) -> dict[str, Any] | None:
        _, payload, err = self._read_json_bytes_and_dict(max_bytes=max_bytes, allow_empty=allow_empty)
        if err or payload is None:
            self.send_json({"ok": False, "error": err or "invalid_request"}, status=HTTPStatus.BAD_REQUEST)
            return None
        return payload

    def _reply_with_state(self, body: dict[str, Any], *, mobile: bool, write_brief: bool = False, status: int = HTTPStatus.OK) -> None:
        invalidate_state_cache()
        key = "snapshot" if mobile else "state"
        val = build_mobile_snapshot(write_brief=write_brief) if mobile else build_state_payload(write_brief=write_brief)
        self.send_json({**body, key: val}, status=status)

    def _stream_run_session(self, rs: Any, *, after_seq: int = 0) -> None:
        self.send_response(HTTPStatus.OK)
        for k, v in (("Content-Type", "text/event-stream; charset=utf-8"), ("Cache-Control", "no-cache, no-store"), ("Connection", "close"), ("X-Accel-Buffering", "no"), ("X-Content-Type-Options", "nosniff")):
            self.send_header(k, v)
        self.end_headers()
        self.close_connection = True
        try:
            self.wfile.write(b": open\n\n")
            self.wfile.flush()
            for seq, ev_name, ev_data in rs.subscribe(after_seq=after_seq):
                self.wfile.write(b": ping\n\n" if ev_name == "ping" else f"id: {seq}\nevent: {ev_name}\ndata: {json.dumps(ev_data, ensure_ascii=False)}\n\n".encode("utf-8"))
                self.wfile.flush()
        except (BrokenPipeError, ConnectionResetError, OSError):
            pass

    def _stream_notifications(self, parsed: Any) -> None:
        qs = parse_qs(parsed.query)
        after_id = (self.headers.get("Last-Event-ID") or (qs.get("after_id") or [""])[0]).strip() or None
        raw_hb = (qs.get("heartbeat") or [""])[0].strip()
        try:
            heartbeat_sec = float(raw_hb) if raw_hb else 20.0
        except ValueError:
            heartbeat_sec = 20.0
        raw_max = (qs.get("max_events") or [""])[0].strip()
        try:
            max_events = int(raw_max) if raw_max else None
        except ValueError:
            max_events = None
        self.send_response(HTTPStatus.OK)
        for k, v in (("Content-Type", "text/event-stream; charset=utf-8"), ("Cache-Control", "no-cache, no-store"), ("Connection", "close"), ("X-Accel-Buffering", "no"), ("X-Content-Type-Options", "nosniff")):
            self.send_header(k, v)
        self.end_headers()
        self.close_connection = True
        try:
            self.wfile.write(b": open\n\n")
            self.wfile.flush()
            for ev_name, ev_id, ev_data in notify_engine.subscribe_events(after_id=after_id, heartbeat_sec=heartbeat_sec, max_events=max_events):
                if ev_name == "ping":
                    self.wfile.write(b": ping\n\n")
                else:
                    frame = f"id: {ev_id}\nevent: {ev_name}\ndata: {json.dumps(ev_data, ensure_ascii=False)}\n\n"
                    self.wfile.write(frame.encode("utf-8"))
                self.wfile.flush()
        except (BrokenPipeError, ConnectionResetError, OSError):
            pass

    def _qint(self, qs: dict[str, list[str]], key: str, default: int) -> int:
        try:
            return int((qs.get(key) or [str(default)])[0])
        except ValueError:
            return default

    def _qbool(self, qs: dict[str, list[str]], key: str, default: str = "0") -> bool:
        return (qs.get(key) or [default])[0] in ("1", "true", "yes")

    # -------- Sub-routers: Agent, A2A, Memory, Portfolio --------

    def _handle_agent_get(self, sub: str, parsed: Any) -> bool:
        qs = parse_qs(parsed.query)
        if sub == "/config":
            self.send_json(harness_engine.build_config_payload(force_probe=self._qbool(qs, "refresh")))
        elif sub == "/main":
            self.send_json(harness_engine.load_main_thread())
        elif sub == "/threads":
            self.send_json({"threads": harness_engine.list_threads(limit=self._qint(qs, "limit", 30))})
        elif sub == "/thread":
            tid = (qs.get("id") or [""])[0].strip()
            if not tid:
                self.send_json({"error": "missing_thread_id"}, status=HTTPStatus.BAD_REQUEST)
            elif tid.lower() == "main":
                self.send_json(harness_engine.load_main_thread())
            elif (th := harness_engine.load_thread(tid)) is None:
                self.send_json({"error": "thread_not_found"}, status=HTTPStatus.NOT_FOUND)
            else:
                self.send_json(th)
        elif sub == "/thread/archive":
            res, err = harness_engine.load_thread_archive((qs.get("id") or [""])[0].strip() or None, before_id=(qs.get("before_id") or [""])[0].strip(), limit=self._qint(qs, "limit", 40))
            self.send_json(res if (res and not err) else {"ok": False, "error": err or "invalid_thread_id"}, status=HTTPStatus.OK if (res and not err) else HTTPStatus.BAD_REQUEST)
        elif sub in ("/events", "/subagent/events"):
            is_sub = sub == "/subagent/events"
            ident = (qs.get("id" if is_sub else "run_id") or [""])[0].strip()
            if not ident:
                self.send_json({"error": "missing_subagent_id" if is_sub else "missing_run_id"}, status=HTTPStatus.BAD_REQUEST)
            elif (rs := subagents_engine.get_subagent_run(ident) if is_sub else harness_engine.get_run_session(ident)) is None:
                self.send_json({"error": "subagent_run_not_found" if is_sub else "run_not_found"}, status=HTTPStatus.NOT_FOUND)
            else:
                raw_after = (qs.get("after") or [self.headers.get("Last-Event-ID") or "0"])[0]
                try:
                    after_seq = max(0, int(raw_after))
                except ValueError:
                    after_seq = 0
                self._stream_run_session(rs, after_seq=after_seq)
        elif sub == "/subagents":
            items = subagents_engine.list_subagents(thread_id=(qs.get("thread_id") or [""])[0].strip() or None, limit=self._qint(qs, "limit", 30))
            self.send_json({"subagents": items, "running_count": sum(1 for x in items if x.get("status") in ("queued", "running", "input_required")), "herdr": herdr_driver.status()})
        elif sub == "/subagent":
            sid = (qs.get("id") or [""])[0].strip()
            if not sid:
                self.send_json({"error": "missing_subagent_id"}, status=HTTPStatus.BAD_REQUEST)
            elif (task := subagents_engine.load_subagent(sid)) is None:
                self.send_json({"error": "subagent_not_found"}, status=HTTPStatus.NOT_FOUND)
            else:
                self.send_json(task)
        elif sub == "/upload":
            raw, mime = harness_engine.load_uploaded_image((qs.get("id") or [""])[0].strip())
            if raw is None or mime is None:
                self.send_error(HTTPStatus.NOT_FOUND)
            else:
                self._send_bytes(raw, mime, cache_control="private, max-age=3600")
        else:
            return False
        return True

    def _submit_chat_payload(self, payload: dict[str, Any], *, force_mode: str | None = None) -> tuple[Any, dict[str, Any] | None, str | None]:
        mo, eo = payload.get("model"), payload.get("effort")
        return harness_engine.submit_chat_turn(
            prompt=str(payload.get("prompt") or ""), thread_id=str(payload.get("thread_id") or "").strip() or None,
            harness_id=str(payload.get("harness") or "").strip() or None, permission_mode=str(payload.get("permission_mode") or "").strip() or None,
            model_override=str(mo) if mo is not None else None, effort_override=str(eo) if eo is not None else None,
            images=payload.get("images"), quote=payload.get("quote"),
            mode=force_mode or str(payload.get("mode") or ("queue" if payload.get("queue_if_busy", True) else "interrupt")).strip().lower(),
            client_request_id=str(payload.get("client_request_id") or self.headers.get("Idempotency-Key") or "").strip()[:128] or None,
            snapshot_provider=lambda: build_mobile_snapshot(write_brief=False), cwd=aggregate.ROOT,
        )

    def _handle_agent_post(self, sub: str) -> bool:
        allowed = {"/config", "/test", "/chat", "/compact", "/main/new", "/queue", "/queue/cancel", "/queue/steer", "/cancel", "/thread/delete", "/card/confirm", "/subagents/spawn", "/subagents/answer", "/subagents/cancel", "/subagents/delete"}
        if sub not in allowed:
            return False
        payload = self._read_json_dict(max_bytes=14_000_000 if sub in ("/chat", "/queue") else 512_000)
        if payload is None:
            return True
        snap_fn = lambda: build_mobile_snapshot(write_brief=False)

        if sub == "/chat":
            rs, queued_info, err = self._submit_chat_payload(payload)
            if err:
                self.send_json({"ok": False, "error": err}, status=HTTPStatus.BAD_REQUEST)
            elif queued_info is not None:
                out_q = {**queued_info, "boot_id": BOOT_ID} if queued_info.get("draining") else queued_info
                self.send_json(out_q)
            elif rs is None:
                self.send_json({"ok": False, "error": "无法启动对话"}, status=HTTPStatus.BAD_REQUEST)
            elif not payload.get("stream", True):
                meta, done_p, err_p = {}, None, None
                for _, ev, ed in rs.subscribe(after_seq=0):
                    if ev == "meta":
                        meta = ed
                    elif ev == "done":
                        done_p = ed
                    elif ev == "error":
                        err_p = ed
                self.send_json({"ok": False, **meta, **err_p} if err_p is not None else {"ok": True, **meta, **(done_p or {})}, status=HTTPStatus.BAD_GATEWAY if err_p is not None else HTTPStatus.OK)
            else:
                self._stream_run_session(rs, after_seq=0)
        elif sub == "/queue":
            rs, queued_info, err = self._submit_chat_payload(payload, force_mode="queue")
            if err:
                self.send_json({"ok": False, "error": err}, status=HTTPStatus.BAD_REQUEST)
            elif queued_info is not None:
                out_q = {**queued_info, "boot_id": BOOT_ID} if queued_info.get("draining") else queued_info
                self.send_json(out_q)
            else:
                self.send_json({"ok": True, "queued": False, "run_id": rs.run_id, "thread_id": rs.thread_id, "queued_messages": harness_engine.get_queued_messages(rs.thread_id)})
        elif sub == "/config":
            updated, err = harness_engine.save_config(payload)
            if err or updated is None:
                self.send_json({"error": err or "save_failed"}, status=HTTPStatus.BAD_REQUEST)
            else:
                rh = payload.get("harnesses")
                need_f = any(isinstance(v, dict) and "binary" in v for v in rh.values()) if isinstance(rh, dict) else False
                self.send_json({"ok": True, **harness_engine.build_config_payload(force_probe=need_f)})
        elif sub == "/test":
            res = harness_engine.test_harness(str(payload.get("harness") or "").strip(), model_override=str(payload["model"]) if payload.get("model") is not None else None)
            self.send_json(res, status=HTTPStatus.OK if res.get("ok") else HTTPStatus.BAD_GATEWAY)
        elif sub == "/cancel":
            rid = str(payload.get("run_id") or "").strip()
            self.send_json({"ok": harness_engine.cancel_run(rid, clear_queue=bool(payload.get("clear_queue", False))), "run_id": rid})
        elif sub == "/compact":
            if _LIFECYCLE.is_draining():
                self._send_draining_503()
                return True
            res, err = harness_engine.compact_thread(str(payload.get("thread_id") or "").strip() or None, reason=str(payload.get("reason") or "manual").strip() or "manual", force=bool(payload.get("force", False)))
            self.send_json(res if (res and not err) else {"ok": False, "error": err or "整理上下文失败"}, status=HTTPStatus.OK if (res and not err) else (HTTPStatus.CONFLICT if "正在生成" in (err or "") else HTTPStatus.BAD_REQUEST))
        elif sub == "/main/new":
            if _LIFECYCLE.is_draining():
                self._send_draining_503()
                return True
            res, err = harness_engine.start_new_main_chat(carry_summary=bool(payload.get("carry_summary", True)), thread_id=str(payload.get("thread_id") or "").strip() or None, client_request_id=str(payload.get("client_request_id") or self.headers.get("Idempotency-Key") or "").strip()[:128] or None)
            self.send_json(res if (res and not err) else {"ok": False, "error": err or "开启新主对话失败"}, status=HTTPStatus.OK if (res and not err) else (HTTPStatus.CONFLICT if "正在生成" in (err or "") else HTTPStatus.BAD_REQUEST))
        elif sub == "/queue/cancel":
            tid, qid = harness_engine.resolve_thread_id(str(payload.get("thread_id") or "")), str(payload.get("queue_id") or "").strip()
            ok, rem = harness_engine.cancel_queued_message(tid, qid)
            self.send_json({"ok": ok, "thread_id": tid, "queue_id": qid, "queued_messages": rem})
        elif sub == "/queue/steer":
            if _LIFECYCLE.is_draining():
                self._send_draining_503()
                return True
            res, err = harness_engine.steer_queued_message(harness_engine.resolve_thread_id(str(payload.get("thread_id") or "")), str(payload.get("queue_id") or "").strip(), snapshot_provider=snap_fn, cwd=aggregate.ROOT)
            self.send_json(res if (res and not err) else {"ok": False, "error": err or "插队失败"}, status=HTTPStatus.OK if (res and not err) else HTTPStatus.BAD_REQUEST)
        elif sub == "/subagents/spawn":
            if _LIFECYCLE.is_draining() and not herdr_driver.is_available():
                self._send_draining_503()
                return True
            raw_pt = str(payload.get("thread_id") or "").strip()
            is_main = (not raw_pt) or raw_pt.lower() == "main" or raw_pt == harness_engine.MAIN_THREAD_ID
            pt = harness_engine.resolve_thread_id(raw_pt)
            cfg_pm = str(harness_engine.load_config().get("permission_mode") or "read_only")
            th = harness_engine.load_thread(pt)
            max_pm = harness_engine.cap_permission_mode(str(th.get("permission_mode") or "read_only"), cfg_pm) if th is not None else (cfg_pm if is_main else "read_only")
            mo, eo = payload.get("model"), payload.get("effort")
            task, err = subagents_engine.spawn_subagent(
                goal=str(payload.get("goal") or payload.get("prompt") or ""), title=str(payload.get("title") or ""), role=str(payload.get("role") or "后台研究助手"),
                parent_thread_id=pt, harness_id=str(payload.get("harness") or "").strip() or None, model_override=str(mo) if mo is not None else None, effort_override=str(eo) if eo is not None else None,
                permission_mode=str(payload.get("permission_mode") or "read_only").strip() or "read_only", max_permission_mode=max_pm, timeout_sec=payload.get("timeout_sec"),
                quote=payload.get("quote"), snapshot_provider=snap_fn, cwd=aggregate.ROOT, attach_to_thread=bool(payload.get("attach_to_thread", True)), backend=str(payload.get("backend") or "auto"),
            )
            self.send_json({"ok": True, "subagent": task, "thread_id": task.get("parent_thread_id") or ""} if (task and not err) else {"ok": False, "error": err or "派发子任务失败"}, status=HTTPStatus.OK if (task and not err) else HTTPStatus.BAD_REQUEST)
        elif sub == "/subagents/answer":
            sid, ans = str(payload.get("id") or payload.get("subagent_id") or "").strip(), str(payload.get("answer") or payload.get("text") or "").strip()
            if not ans:
                self.send_json({"ok": False, "error": "请输入补充回复内容"}, status=HTTPStatus.BAD_REQUEST)
            else:
                sub_doc = subagents_engine.load_subagent(sid) if sid else None
                a2a_tid = str(payload.get("task_id") or (sub_doc or {}).get("a2a_task_id") or "").strip()
                if a2a_tid:
                    res = a2a_engine.a2a_send({"task_id": a2a_tid, "message_id": str(payload.get("message_id") or f"ui_ans_{secrets.token_hex(5)}"), "text": ans}, caller_session_id=str((sub_doc or {}).get("parent_thread_id") or "owner"), snapshot_provider=snap_fn, require_message_id=False, owner_ui=True)
                    self.send_json(res, status=HTTPStatus.OK if res.get("ok") else HTTPStatus.BAD_REQUEST)
                elif sub_doc is not None:
                    rsub, rerr = subagents_engine.resume_subagent_with_answer(sid, answer_text=ans, raw_answer=ans, snapshot_provider=snap_fn)
                    self.send_json({"ok": True, "subagent": rsub} if (rsub and not rerr) else {"ok": False, "error": rerr or "回复子任务失败"}, status=HTTPStatus.OK if (rsub and not rerr) else HTTPStatus.BAD_REQUEST)
                else:
                    self.send_json({"ok": False, "error": "未找到对应的子任务或 A2A 任务"}, status=HTTPStatus.NOT_FOUND)
        elif sub == "/subagents/cancel":
            sid = str(payload.get("id") or "").strip()
            self.send_json({"ok": subagents_engine.cancel_subagent(sid), "id": sid})
        elif sub == "/subagents/delete":
            sid = str(payload.get("id") or "").strip()
            ok = subagents_engine.delete_subagent(sid)
            self.send_json({"ok": ok, "id": sid}, status=HTTPStatus.OK if ok else HTTPStatus.NOT_FOUND)
        elif sub == "/thread/delete":
            tid = str(payload.get("id") or "").strip()
            if not tid:
                self.send_json({"error": "missing_thread_id"}, status=HTTPStatus.BAD_REQUEST)
            else:
                ok = harness_engine.delete_thread(tid)
                self.send_json({"ok": ok, "id": tid}, status=HTTPStatus.OK if ok else HTTPStatus.NOT_FOUND)
        elif sub == "/card/confirm":
            tid, cid = harness_engine.resolve_thread_id(str(payload.get("thread_id") or "")), str(payload.get("card_id") or "").strip()
            sel = payload.get("selected_option")
            self.send_json({"ok": harness_engine.mark_card_confirmed(tid, cid, selected_option=str(sel) if sel is not None else None), "thread_id": tid, "card_id": cid})
        return True

    def _handle_a2a_get(self, sub: str, parsed: Any) -> bool:
        qs = parse_qs(parsed.query)
        if sub == "/sessions":
            self.send_json(a2a_engine.a2a_sessions(presets=self._qbool(qs, "presets"), caller_session_id=(qs.get("caller_session_id") or [""])[0].strip(), include_self=self._qbool(qs, "include_self", "1"), owner_ui=True))
        elif sub == "/tasks":
            tasks = a2a_engine.list_tasks(caller_session_id=(qs.get("caller_session_id") or [""])[0].strip(), parent_session_id=(qs.get("parent_session_id") or [""])[0].strip(), state=(qs.get("state") or [""])[0].strip(), limit=self._qint(qs, "limit", 30), owner_ui=True)
            self.send_json({"ok": True, "tasks": tasks, "herdr": herdr_driver.status()})
        elif sub == "/task":
            tid = (qs.get("id") or qs.get("task_id") or [""])[0].strip()
            if not tid:
                self.send_json({"ok": False, "error": "missing_task_id"}, status=HTTPStatus.BAD_REQUEST)
            else:
                res = a2a_engine.a2a_get(task_id=tid, owner_ui=True)
                self.send_json(res, status=HTTPStatus.OK if res.get("ok") else HTTPStatus.NOT_FOUND)
        elif sub == "/read":
            res = a2a_engine.a2a_read(session_id=(qs.get("session_id") or [""])[0].strip(), turns=self._qint(qs, "turns", 2), machine_id=(qs.get("machine_id") or [""])[0].strip() or None, owner_ui=True)
            self.send_json(res, status=HTTPStatus.OK if res.get("ok") else HTTPStatus.NOT_FOUND)
        elif sub == "/herdr/status":
            st = herdr_driver.status(force=self._qbool(qs, "refresh"))
            self.send_json({"ok": True, "herdr": st, "agents": herdr_driver.list_agents() if st.get("available") else []})
        else:
            return False
        return True

    def _handle_a2a_post(self, sub: str) -> bool:
        if sub not in ("/send", "/report", "/cancel", "/tool"):
            return False
        payload = self._read_json_dict(max_bytes=512_000)
        if payload is None:
            return True
        snap_fn = lambda: build_mobile_snapshot(write_brief=False)
        if sub == "/tool":
            tname, targs = str(payload.get("tool") or "").strip(), payload.get("args") if isinstance(payload.get("args"), dict) else {}
            auth = (self.headers.get("Authorization") or "").strip()
            tok_rec, is_owner = None, False
            if auth.startswith("Bearer "):
                prov = auth[7:].strip()
                tok_rec = a2a_engine.verify_run_token(prov)
                if tok_rec is None:
                    if prov and hmac.compare_digest(prov, get_or_create_mobile_token()):
                        is_owner = True
                    else:
                        self.send_json({"ok": False, "error": "invalid_tool_token"}, status=HTTPStatus.UNAUTHORIZED)
                        return True
            if tok_rec is not None:
                res = a2a_engine.dispatch_tool(tname, targs, token_record=tok_rec, owner_ui=False, snapshot_provider=snap_fn)
            elif is_owner:
                res = a2a_engine.dispatch_tool(tname, targs, caller_session_id=str(payload.get("caller_session_id") or "").strip(), caller_permission_mode=str(payload.get("caller_permission_mode") or harness_engine.load_config().get("permission_mode") or "read_only").strip(), owner_ui=True, snapshot_provider=snap_fn)
            else:
                raw_sid, safe_sid = str(payload.get("caller_session_id") or "").strip(), ""
                if raw_sid.startswith("herdr:") and not herdr_driver.is_managed_target(raw_sid):
                    if (ag := herdr_driver.get_agent(raw_sid)) and not ag.get("managed"):
                        safe_sid = ag["session_id"]
                res = a2a_engine.dispatch_tool(tname, targs, caller_session_id=safe_sid, caller_permission_mode="read_only", owner_ui=False, snapshot_provider=snap_fn)
        elif sub == "/send":
            res = a2a_engine.a2a_send(payload, caller_session_id=str(payload.get("caller_session_id") or payload.get("sender_session_id") or "").strip(), caller_permission_mode=str(payload.get("caller_permission_mode") or harness_engine.load_config().get("permission_mode") or "read_only").strip(), snapshot_provider=snap_fn, require_message_id=bool(payload.get("require_message_id", False)), owner_ui=True)
        elif sub == "/report":
            res = a2a_engine.a2a_report(task_id=str(payload.get("task_id") or ""), status=str(payload.get("status") or ""), message_id=str(payload.get("message_id") or f"rep_{secrets.token_hex(5)}"), text=str(payload.get("text") or ""), caller_session_id=str(payload.get("caller_session_id") or ""), owner_ui=True)
        else:
            res = a2a_engine.a2a_cancel(task_id=str(payload.get("task_id") or payload.get("id") or ""), reason=str(payload.get("reason") or ""), caller_session_id=str(payload.get("caller_session_id") or ""), owner_ui=True)
        self.send_json(res, status=HTTPStatus.OK if res.get("ok") else HTTPStatus.BAD_REQUEST)
        return True

    def _handle_memory_get(self, sub: str, parsed: Any) -> bool:
        qs = parse_qs(parsed.query)
        dom, pb = (qs.get("domain") or [""])[0].strip() or None, self._qbool(qs, "price_blind")
        if sub in ("", "/", "/summary"):
            self.send_json(memory_engine.build_memory_summary())
        elif sub == "/search":
            res = memory_engine.search_memory((qs.get("q") or qs.get("query") or [""])[0].strip(), domain=dom, price_blind=pb, limit=self._qint(qs, "limit", 8))
            self.send_json(res, status=HTTPStatus.OK if res.get("ok") else HTTPStatus.BAD_REQUEST)
        elif sub == "/decisions":
            self.send_json({"ok": True, "decisions": memory_engine.list_decisions(domain=dom, status=(qs.get("status") or [""])[0].strip() or None, due_only=self._qbool(qs, "due_only"), price_blind=pb, limit=100)})
        elif sub == "/theory":
            self.send_json({"ok": True, "topics": memory_engine.list_theory_topics(domain=dom, price_blind=pb)})
        else:
            return False
        return True

    def _handle_memory_post(self, sub: str) -> bool:
        if sub not in {"/preferences", "/decisions/create", "/decisions/review", "/decisions/delete", "/dream", "/dream/run", "/dream/confirm", "/dream/dismiss", "/dream/discard"}:
            return False
        payload = self._read_json_dict(max_bytes=256_000)
        if payload is None:
            return True
        invalidate_state_cache()
        if sub == "/preferences":
            body = str(payload["body"] if "body" in payload else (payload.get("preferences_text") or ""))
            try:
                em = float(payload["expected_mtime"]) if payload.get("expected_mtime") is not None else None
            except (TypeError, ValueError):
                em = None
            res, err = memory_engine.save_confirmed_preferences(body, expected_mtime=em, expected_version=str(payload.get("expected_version") or "").strip() or None)
            if err or res is None:
                self.send_json({"ok": False, "error": err or "save_preferences_failed"}, status=HTTPStatus.CONFLICT if "conflict" in (err or "") else HTTPStatus.BAD_REQUEST)
            else:
                self.send_json({**res, "memory": memory_engine.build_memory_summary()})
        elif sub == "/decisions/create":
            dec, err = memory_engine.create_decision(payload)
            self.send_json({"ok": True, "decision": dec, "memory": memory_engine.build_memory_summary()} if (dec and not err) else {"ok": False, "error": err or "create_failed"}, status=HTTPStatus.OK if (dec and not err) else HTTPStatus.BAD_REQUEST)
        elif sub == "/decisions/review":
            snap = build_mobile_snapshot(write_brief=False) if payload.get("attach_snapshot", True) else None
            dec, err = memory_engine.review_decision(str(payload.get("id") or payload.get("decision_id") or "").strip(), status=str(payload.get("status") or "").strip(), outcome_note=str(payload.get("outcome_note") or payload.get("note") or "").strip(), new_review_date=str(payload.get("new_review_date") or "").strip() or None, snapshot=snap)
            self.send_json({"ok": True, "decision": dec, "memory": memory_engine.build_memory_summary()} if (dec and not err) else {"ok": False, "error": err or "review_failed"}, status=HTTPStatus.OK if (dec and not err) else HTTPStatus.BAD_REQUEST)
        elif sub == "/decisions/delete":
            did = str(payload.get("id") or payload.get("decision_id") or "").strip()
            ok = memory_engine.delete_decision(did)
            self.send_json({"ok": ok, "id": did, "memory": memory_engine.build_memory_summary()}, status=HTTPStatus.OK if ok else HTTPStatus.NOT_FOUND)
        elif sub in ("/dream", "/dream/run"):
            res = memory_engine.run_memory_dream(offline=bool(payload.get("offline", False)), harness_id=str(payload.get("harness") or "").strip() or None, force=bool(payload.get("force", False)))
            self.send_json({**res, "memory": memory_engine.build_memory_summary()})
        elif sub == "/dream/confirm":
            ed = payload.get("body") if "body" in payload else None
            res, err = memory_engine.confirm_memory_draft(draft_id=str(payload.get("draft_id") or "").strip() or None, edited_body=str(ed) if ed is not None else None)
            if err or res is None:
                self.send_json({"ok": False, "error": err or "confirm_failed"}, status=HTTPStatus.CONFLICT if any(k in (err or "") for k in ("conflict", "mismatch")) else HTTPStatus.BAD_REQUEST)
            else:
                self.send_json({**res, "memory": memory_engine.build_memory_summary()})
        else:
            res = memory_engine.dismiss_memory_draft(draft_id=str(payload.get("draft_id") or "").strip() or None)
            self.send_json({**res, "memory": memory_engine.build_memory_summary()}, status=HTTPStatus.OK if res.get("ok") else HTTPStatus.BAD_REQUEST)
        return True

    def _handle_routine_run(self, *, mobile: bool) -> None:
        payload = self._read_json_dict(max_bytes=64_000)
        if payload is None:
            return
        rid = str(payload.get("id") or "").strip()
        if not rid:
            self.send_json({"error": "missing_routine_id"}, status=HTTPStatus.BAD_REQUEST)
            return
        do_sync = bool(payload["sync"]) if payload.get("sync") is not None else None
        offline, ws = bool(payload.get("offline", False)), payload.get("week_start") or None
        if ws is not None:
            try:
                date.fromisoformat(str(ws))
                ws = str(ws)
            except ValueError:
                self.send_json({"error": "week_start 必须是 YYYY-MM-DD"}, status=HTTPStatus.BAD_REQUEST)
                return
        rdir = aggregate.ROOT / "routines"
        data_dir = _routines_data_dir()
        cfg_path, runs_dir = rdir / "config.json", data_dir / "runs"

        def reply(ok: bool, res: dict[str, Any], status: int = HTTPStatus.OK) -> None:
            out_res = (_compact_routine_run(res, include_detail=True) if rid != "__due__" else {"executed_count": res.get("executed_count", 0), "skipped_count": res.get("skipped_count", 0)}) if mobile else res
            self._reply_with_state({"ok": ok, "result": out_res}, mobile=mobile, status=status)

        if rid == "__due__":
            res = routine_runner.run_due_routines(do_sync=do_sync, offline_only=offline, personos_root=aggregate.ROOT, config_path=cfg_path, data_dir=data_dir, runs_dir=runs_dir)
            if res.get("locked"):
                self.send_json({"error": res.get("detail") or "routine_busy"}, status=HTTPStatus.CONFLICT)
                return
            ran = run_due_agent_routines(common.now_utc())
            if ran:
                res["executed_count"] = int(res.get("executed_count") or 0) + ran
            reply(True, res)
            return
        if any(t.get("id") == rid for t in _load_agent_routines()):
            ok_a, res_a = run_agent_routine(rid)
            if not ok_a:
                self.send_json({"error": res_a.get("error") or "执行自动任务失败"}, status=HTTPStatus.BAD_REQUEST)
            else:
                reply(True, res_a)
            return
        cfg = routine_store.load_config(cfg_path)
        target = next((r for r in cfg.get("routines") or [] if r.get("id") == rid), None)
        if target is None:
            self.send_json({"error": f"unknown_routine: {rid}"}, status=HTTPStatus.NOT_FOUND)
            return
        try:
            res = routine_runner.execute_routine(target, trigger="manual", week_start=ws, do_sync=do_sync, offline_only=offline, personos_root=aggregate.ROOT, data_dir=data_dir, runs_dir=runs_dir, quiet_cfg=cfg.get("quiet_hours"))
        except routine_store.RoutineLockBusy as exc:
            self.send_json({"error": str(exc)}, status=HTTPStatus.CONFLICT)
            return
        reply(res.get("status") == "ok", res, status=HTTPStatus.OK if res.get("status") == "ok" else HTTPStatus.INTERNAL_SERVER_ERROR)

    # -------- Unified GET / POST Dispatch (/api/v1/* & /api/*) --------

    def do_GET(self) -> None:
        _LIFECYCLE.enter_http()
        try:
            self._dispatch_get()
        finally:
            _LIFECYCLE.exit_http()

    def _dispatch_get(self) -> None:
        parsed = urlparse(self.path)
        path, qs = parsed.path, parse_qs(parsed.query)
        mobile = path.startswith("/api/v1/")
        if mobile:
            if not self.authorized_mobile():
                self.send_json({"error": "未授权：请检查 Bearer Token"}, status=HTTPStatus.UNAUTHORIZED)
                return
            rel = path[len("/api/v1") :]
        else:
            if not self.allowed_local_host():
                self.send_json({"error": "仅支持本机访问；手机端请使用 Bearer Token 访问 /api/v1/*"}, status=HTTPStatus.FORBIDDEN)
                return
            if not path.startswith("/api/"):
                self.send_static(path)
                return
            rel = path[len("/api") :]

        if mobile and rel == "/ping":
            total_runs, _, _ = _LIFECYCLE.active_run_counts()
            self.send_json({
                "ok": True, "service": "personos-hub", "api_version": API_VERSION,
                "boot_id": BOOT_ID, "started_at": STARTED_AT, "git_sha": GIT_SHA,
                "draining": _LIFECYCLE.is_draining(), "active_runs": total_runs,
                "transport_mode": "lan" if LAN_MODE else "loopback", "host": aggregate.safe_hostname(),
                "server_time": common.now_iso(), "endpoints": detect_lan_urls(self.server.server_port) if LAN_MODE else {},
                "capabilities": ["snapshot", "doc_reader", "body_health_push", "body_checkin", "body_intake", "ride_telemetry", "power_curves", "routines", "finance", "agent_chat", "agent_queue", "agent_subagents", "agent_quote", "a2a", "herdr_orchestration", "memory_dream", "decision_ledger", "local_harness", "hot_reload"],
            })
        elif (mobile and rel == "/snapshot") or (not mobile and rel == "/state"):
            self._send_cached_state(mobile=mobile)
        elif not mobile and rel == "/health":
            self.send_json(_LIFECYCLE.health_payload())
        elif not mobile and rel == "/notify/stream":
            self._stream_notifications(parsed)
        elif not mobile and rel == "/pairing":
            urls = detect_lan_urls(self.server.server_port)
            self.send_json({"lan_enabled": LAN_MODE, "api_version": API_VERSION, "port": self.server.server_port, "host": aggregate.safe_hostname(), "bonjour_url": urls["bonjour_url"], "lan_ip_url": urls["lan_ip_url"], "tailscale_url": urls.get("tailscale_url"), "token": get_or_create_mobile_token()})
        elif rel == "/doc":
            doc, err = read_allowed_doc((qs.get("domain") or [""])[0], (qs.get("path") or [""])[0])
            self.send_json(doc if (doc and not err) else {"error": err or "unavailable"}, status=HTTPStatus.OK if (doc and not err) else HTTPStatus.NOT_FOUND)
        elif rel == "/body/activity":
            aid = (qs.get("id") or [""])[0].strip()
            if not aid:
                self.send_json({"error": "missing_activity_id"}, status=HTTPStatus.BAD_REQUEST)
            else:
                st, p = proxy_body_mobile(f"/api/mobile/cycling/activity?id={quote(aid)}&refresh={quote((qs.get('refresh') or ['0'])[0])}", method="GET")
                self.send_json(p, status=st)
        elif rel == "/body/power-curves":
            st, p = proxy_body_mobile(f"/api/mobile/cycling/power-curves?refresh={quote((qs.get('refresh') or ['0'])[0])}", method="GET")
            self.send_json(p, status=st)
        elif rel == "/body/intake":
            st, p = proxy_body_mobile("/api/mobile/intake", method="GET")
            self.send_json(p, status=st)
        elif rel == "/body/foods":
            st, p = proxy_body_mobile("/api/mobile/foods" + (f"?{parsed.query}" if parsed.query else ""), method="GET")
            self.send_json(p, status=st)
        elif rel == "/cashflow/transactions":
            raw_min = (qs.get("min_amount") or [""])[0].strip()
            try:
                min_amt: float | None = float(raw_min) if raw_min else None
            except ValueError:
                min_amt = None
            self.send_json(query_cashflow_transactions(month=(qs.get("month") or [""])[0], category=(qs.get("category") or [""])[0], q=(qs.get("q") or [""])[0], limit=self._qint(qs, "limit", 120), min_amount=min_amt))
        elif rel == "/investing/company":
            slug = (qs.get("slug") or [""])[0].strip()
            if not slug:
                self.send_json({"error": "missing_slug"}, status=HTTPStatus.BAD_REQUEST)
            else:
                now = common.now_utc()
                det = load_company_detail(slug, now=now, portfolio=load_portfolio_payload(now))
                self.send_json({"ok": True, "company": det} if det is not None else {"error": "company_not_found"}, status=HTTPStatus.OK if det is not None else HTTPStatus.NOT_FOUND)
        elif rel == "/feed":
            self.send_json(load_feed_payload(common.now_utc()))
        elif rel == "/capabilities":
            self.send_json(capabilities_engine.build_capabilities_manifest())
        elif rel == "/finance/overview":
            if not mobile and not self.authorized_studio_portfolio():
                self.send_json({"error": "未授权：请刷新 PersonOS Studio 页面或使用有效 Bearer Token 访问财务总览"}, status=HTTPStatus.UNAUTHORIZED)
                return
            self.send_json(load_finance_payload(common.now_utc(), include_exact=True))
        elif rel.startswith("/portfolio/"):
            if not mobile and not self.authorized_studio_portfolio():
                self.send_json({"error": "未授权：请刷新 PersonOS Studio 页面或使用有效 Bearer Token 访问完整持仓数据"}, status=HTTPStatus.UNAUTHORIZED)
                return
            sub = rel[len("/portfolio") :]
            if sub in ("/dashboard", ""):
                st, p = portfolio_bridge.get_dashboard()
                self.send_json(p, status=st)
            elif sub == "/comparison":
                st, p = portfolio_bridge.get_comparison([s.strip() for s in (qs.get("ids") or [""])[0].split(",") if s.strip()])
                self.send_json(p, status=st)
            else:
                self.send_json({"error": "not_found"}, status=HTTPStatus.NOT_FOUND)
        elif rel.startswith("/agent/") and self._handle_agent_get(rel[len("/agent") :], parsed):
            return
        elif rel.startswith("/a2a/") and self._handle_a2a_get(rel[len("/a2a") :], parsed):
            return
        elif (rel == "/memory" or rel.startswith("/memory/")) and self._handle_memory_get(rel[len("/memory") :], parsed):
            return
        else:
            self.send_json({"error": "not_found"}, status=HTTPStatus.NOT_FOUND)

    def _handle_system_reload_post(self) -> None:
        if not self.is_loopback_client() or not self.allowed_local_host() or not self.same_origin_post():
            self.send_json({"ok": False, "error": "仅限本机回环触发热升级"}, status=HTTPStatus.FORBIDDEN)
            return
        payload: dict[str, Any] = {}
        raw_len = (self.headers.get("Content-Length") or "0").strip()
        try:
            content_len = int(raw_len) if raw_len else 0
        except ValueError:
            self.send_json({"ok": False, "error": "Content-Length 无效"}, status=HTTPStatus.BAD_REQUEST)
            return
        if content_len > 0:
            parsed = self._read_json_dict(max_bytes=16_000, allow_empty=True)
            if parsed is None:
                return
            payload = parsed
        timeout_sec: float | None = None
        if payload.get("timeout_sec") is not None and not isinstance(payload.get("timeout_sec"), bool):
            try:
                timeout_sec = float(payload["timeout_sec"])
            except (TypeError, ValueError):
                self.send_json({"ok": False, "error": "timeout_sec 必须是数字"}, status=HTTPStatus.BAD_REQUEST)
                return
        reason = str(payload.get("reason") or "api").strip()[:64] or "api"
        res = _LIFECYCLE.initiate("reload", timeout_sec=timeout_sec, reason=reason)
        self.send_json({"ok": True, **res})

    def do_POST(self) -> None:
        _LIFECYCLE.enter_http()
        try:
            self._dispatch_post()
        finally:
            _LIFECYCLE.exit_http()

    def _dispatch_post(self) -> None:
        path = urlparse(self.path).path
        mobile = path.startswith("/api/v1/")
        if mobile:
            if not self.authorized_mobile():
                self.send_json({"error": "未授权：请检查 Bearer Token"}, status=HTTPStatus.UNAUTHORIZED)
                return
            rel = path[len("/api/v1") :]
        else:
            if not self.allowed_local_host() or not self.same_origin_post():
                self.send_json({"error": "仅支持本机同源访问"}, status=HTTPStatus.FORBIDDEN)
                return
            if not path.startswith("/api/"):
                self.send_json({"error": "not_found"}, status=HTTPStatus.NOT_FOUND)
                return
            rel = path[len("/api") :]

        if not mobile and rel == "/system/reload":
            self._handle_system_reload_post()
            return
        if rel == "/refresh":
            invalidate_state_cache()
            self.send_json(build_mobile_snapshot(write_brief=True) if mobile else build_state_payload(write_brief=True))
        elif not mobile and rel == "/notify/publish":
            if (p := self._read_json_dict(max_bytes=32_000)) is not None:
                title = str(p.get("title") or "").strip()
                body = str(p.get("body") or "").strip()
                if not title and not body:
                    self.send_json({"ok": False, "error": "missing_notification_content"}, status=HTTPStatus.BAD_REQUEST)
                else:
                    ev = notify_engine.publish_notification_event(
                        title or "PersonOS 提醒",
                        body,
                        subtitle=str(p.get("subtitle") or ""),
                        key=str(p.get("key") or ""),
                        category=str(p.get("category") or "system"),
                        level=str(p.get("level") or "normal"),
                        deeplink=str(p.get("deeplink") or "").strip() or None,
                        thread_id=str(p.get("thread_id") or "").strip() or None,
                        subagent_id=str(p.get("subagent_id") or "").strip() or None,
                    )
                    self.send_json({"ok": True, "event": ev})
        elif rel == "/routines/update":
            if (p := self._read_json_dict(max_bytes=64_000)) is None:
                return
            rid = str(p.get("id") or "").strip()
            if not rid:
                self.send_json({"error": "missing_routine_id"}, status=HTTPStatus.BAD_REQUEST)
                return
            upd, err = routine_store.update_routine_config(rid, p, config_path=aggregate.ROOT / "routines" / "config.json")
            if err or upd is None:
                self.send_json({"error": err or "update_failed"}, status=HTTPStatus.BAD_REQUEST)
            elif mobile:
                self._reply_with_state({"ok": True, "routine": upd}, mobile=True)
            else:
                invalidate_state_cache()
                self.send_json({"ok": True, "routine": upd, "routines": load_routines_payload(common.now_utc())})
        elif rel == "/routines/run":
            self._handle_routine_run(mobile=mobile)
        elif rel == "/routines/skip":
            if (p := self._read_json_dict(max_bytes=16_000)) is not None:
                ok, res = skip_routine(str(p.get("id") or ""), clear=bool(p.get("clear", False)))
                self._reply_with_state(res, mobile=mobile) if ok else self.send_json({"ok": False, "error": res.get("error") or "跳过操作失败"}, status=HTTPStatus.BAD_REQUEST)
        elif rel == "/routines/confirm":
            if (p := self._read_json_dict(max_bytes=16_000)) is not None:
                rid = str(p.get("id") or p.get("routine_id") or "").strip()
                run_id = str(p.get("run_id") or "").strip() or None
                action = str(p.get("action") or "confirm").strip().lower()
                apply_xunji = bool(p.get("apply_xunji", True))
                ok, res = confirm_routine_draft(rid, run_id, action=action, apply_xunji=apply_xunji)
                self._reply_with_state(res, mobile=mobile, write_brief=True) if ok else self.send_json({"ok": False, "error": res.get("error") or "确认操作失败"}, status=HTTPStatus.BAD_REQUEST)
        elif rel == "/routines/prompt_task":
            if (p := self._read_json_dict(max_bytes=64_000)) is not None:
                ok, res = upsert_agent_routine(p)
                self._reply_with_state(res, mobile=mobile) if ok else self.send_json({"ok": False, "error": res.get("error") or "保存失败"}, status=HTTPStatus.BAD_REQUEST)
        elif rel == "/finance/accounts":
            if not mobile and not self.authorized_studio_portfolio():
                self.send_json({"error": "未授权：请刷新 PersonOS Studio 页面或使用有效 Bearer Token 管理财务账户"}, status=HTTPStatus.UNAUTHORIZED)
                return
            if (p := self._read_json_dict(max_bytes=64_000)) is not None:
                ok, res = upsert_finance_account(p)
                if ok:
                    fin = load_finance_payload(common.now_utc(), include_exact=True)
                    self._reply_with_state({**res, "finance": fin}, mobile=mobile, write_brief=True)
                else:
                    self.send_json({"ok": False, "error": res.get("error") or "保存账户失败"}, status=HTTPStatus.BAD_REQUEST)
        elif rel == "/finance/balance":
            if not mobile and not self.authorized_studio_portfolio():
                self.send_json({"error": "未授权：请刷新 PersonOS Studio 页面或使用有效 Bearer Token 校准账户余额"}, status=HTTPStatus.UNAUTHORIZED)
                return
            if (p := self._read_json_dict(max_bytes=64_000)) is not None:
                ok, res = record_finance_balance(p)
                if ok:
                    fin = load_finance_payload(common.now_utc(), include_exact=True)
                    self._reply_with_state({**res, "finance": fin}, mobile=mobile, write_brief=True)
                else:
                    err_msg = str(res.get("error") or "校准余额失败")
                    st = HTTPStatus.NOT_FOUND if "account_not_found" in err_msg else HTTPStatus.BAD_REQUEST
                    self.send_json({"ok": False, "error": err_msg}, status=st)
        elif rel == "/finance/attention/action":
            if not mobile and not self.authorized_studio_portfolio():
                self.send_json({"error": "未授权：请刷新 PersonOS Studio 页面或使用有效 Bearer Token 处理财务提醒"}, status=HTTPStatus.UNAUTHORIZED)
                return
            if (p := self._read_json_dict(max_bytes=16_000)) is not None:
                aid = str(p.get("id") or "").strip()
                act = str(p.get("action") or "dismiss").strip().lower()
                extra = [str(x).strip() for x in (p.get("extra_ids") or []) if str(x).strip()] if isinstance(p.get("extra_ids"), list) else []
                ok, res = finance_engine.update_dismissed_alert_ids(aid, act, extra_ids=extra)
                if ok:
                    invalidate_state_cache()
                    fin = load_finance_payload(common.now_utc(), include_exact=True)
                    self._reply_with_state({**res, "finance": fin}, mobile=mobile, write_brief=True)
                else:
                    self.send_json({"ok": False, "error": res.get("error") or "处理提醒失败"}, status=HTTPStatus.BAD_REQUEST)
        elif rel == "/cashflow/rebuild":
            ok, res = rebuild_cashflow_snapshot()
            self._reply_with_state({"ok": True, "message": res.get("message") or ""}, mobile=mobile, write_brief=True) if ok else self.send_json({"ok": False, "error": res.get("error") or "重建账单失败"}, status=HTTPStatus.INTERNAL_SERVER_ERROR)
        elif rel == "/cashflow/event":
            if (p := self._read_json_dict(max_bytes=64_000)) is not None:
                ok, res = ingest_cashflow_event(p)
                self._reply_with_state(res, mobile=mobile, write_brief=True) if ok else self.send_json({"ok": False, "error": res.get("error") or "入账失败"}, status=HTTPStatus.BAD_REQUEST)
        elif rel == "/triage/action":
            if (p := self._read_json_dict(max_bytes=32_000)) is not None:
                res = apply_triage_action(str(p.get("id") or ""), str(p.get("action") or ""), days=int(p.get("days") or 3))
                self._reply_with_state(res, mobile=mobile) if res.get("ok") else self.send_json(res, status=HTTPStatus.BAD_REQUEST)
        elif rel == "/calendar/sync":
            if (p := self._read_json_dict(max_bytes=256_000)) is not None:
                self._reply_with_state(save_calendar_payload(p), mobile=mobile)
        elif rel == "/feed/refresh":
            ok, res = refresh_feed_snapshot()
            self._reply_with_state({**res, "feed": load_feed_payload(common.now_utc())}, mobile=mobile) if ok else self.send_json({"ok": False, "error": res.get("error") or "刷新失败"}, status=HTTPStatus.BAD_REQUEST)
        elif rel == "/feed/action":
            if (p := self._read_json_dict(max_bytes=16_000)) is not None:
                ok, res = run_feed_action(str(p.get("id") or ""), str(p.get("action") or ""))
                self._reply_with_state(res, mobile=mobile) if ok else self.send_json({"ok": False, "error": res.get("error") or "操作失败"}, status=HTTPStatus.BAD_REQUEST)
        elif rel == "/feed/source":
            if (p := self._read_json_dict(max_bytes=32_000)) is not None:
                ok, res = run_feed_source_manage(p)
                self._reply_with_state(res, mobile=mobile) if ok else self.send_json({"ok": False, "error": res.get("error") or "源管理失败"}, status=HTTPStatus.BAD_REQUEST)
        elif rel in self._BODY_POST_PROXY and (mobile or rel in ("/body/intake", "/body/foods")):
            raw, _, err = self._read_json_bytes_and_dict(max_bytes=5_000_000 if mobile else 64_000)
            if err or raw is None:
                self.send_json({"error": err or "invalid_request"}, status=HTTPStatus.BAD_REQUEST)
                return
            idem = (self.headers.get("Idempotency-Key") or "").strip() if mobile else ""
            if len(idem) > 128:
                self.send_json({"error": "Idempotency-Key 过长"}, status=HTTPStatus.BAD_REQUEST)
                return
            if idem and (cached := idempotency_lookup(path, idem)) is not None:
                self.send_json({**cached[1], "snapshot": build_mobile_snapshot(write_brief=False), "idempotent_replay": True}, status=cached[0])
                return
            st, res = proxy_body_mobile(self._BODY_POST_PROXY[rel], method="POST", raw_body=raw, source="ios_companion" if mobile else "web")
            if 200 <= st < 300:
                if idem:
                    idempotency_store(path, idem, st, dict(res))
                if mobile or rel == "/body/intake":
                    self._reply_with_state(res, mobile=mobile, write_brief=True, status=st)
                    return
            self.send_json(res, status=st)
        elif rel == "/finance/overview":
            if not mobile and not self.authorized_studio_portfolio():
                self.send_json({"error": "未授权：请刷新 PersonOS Studio 页面或使用有效 Bearer Token 访问财务总览"}, status=HTTPStatus.UNAUTHORIZED)
                return
            self.send_json(load_finance_payload(common.now_utc(), include_exact=True))
        elif rel.startswith("/portfolio/"):
            if not mobile and not self.authorized_studio_portfolio():
                self.send_json({"error": "未授权：请刷新 PersonOS Studio 页面或使用有效 Bearer Token 执行交易操作"}, status=HTTPStatus.UNAUTHORIZED)
                return
            target = self._PORTFOLIO_POSTS.get(rel[len("/portfolio") :])
            if not target:
                self.send_json({"error": "not_found"}, status=HTTPStatus.NOT_FOUND)
                return
            if (p := self._read_json_dict(max_bytes=128_000, allow_empty=True)) is None:
                return
            st, res = portfolio_bridge.proxy_action(target, p)
            invalidate_state_cache()
            self.send_json(res, status=st)
        elif rel.startswith("/agent/") and self._handle_agent_post(rel[len("/agent") :]):
            return
        elif rel.startswith("/a2a/") and self._handle_a2a_post(rel[len("/a2a") :]):
            return
        elif rel.startswith("/memory/") and self._handle_memory_post(rel[len("/memory") :]):
            return
        else:
            self.send_json({"error": "not_found"}, status=HTTPStatus.NOT_FOUND)


def main(argv: list[str] | None = None) -> int:
    global LAN_MODE, ACTIVE_PORT, BODY_SERVICE_URL
    parser = argparse.ArgumentParser(description="Run local PersonOS unified web studio & LAN mobile sync gateway.")
    parser.add_argument("--port", type=int, default=8790)
    parser.add_argument("--lan", action="store_true")
    parser.add_argument("--body-url", default="")
    parser.add_argument("--open", action="store_true")
    args = parser.parse_args(argv)
    LAN_MODE, BODY_SERVICE_URL = bool(args.lan), args.body_url
    srv = PersonOSHTTPServer(("0.0.0.0" if LAN_MODE else "127.0.0.1", int(args.port)), PersonOSHandler)
    ACTIVE_PORT = srv.server_port
    os.environ["PERSONOS_HUB_PORT"], os.environ["PERSONOS_HUB_URL"] = str(ACTIVE_PORT), f"http://127.0.0.1:{ACTIVE_PORT}"
    notify_engine.mark_server_process(ACTIVE_PORT)
    _LIFECYCLE.attach_server(srv)
    url = f"http://127.0.0.1:{ACTIVE_PORT}/"
    lan_note = ""
    if LAN_MODE:
        urls, tok = detect_lan_urls(ACTIVE_PORT), get_or_create_mobile_token()
        lan_note = f"\nPersonOS iOS 局域网同步网关已启用（仅 /api/v1/* + Bearer Token 开放，Web 看板仅限本机）：\n  Bonjour: {urls['bonjour_url'] or '—'}\n  LAN IP:  {urls['lan_ip_url'] or '—'}\n  Token:   {mobile_token_path()}（长度 {len(tok)} 位）"
    print(f"PersonOS Studio running at {url} ({'LAN /api/v1 + loopback UI' if LAN_MODE else 'read-only loopback'}, boot_id={BOOT_ID}, pid={os.getpid()}){lan_note}", flush=True)
    for fn in (a2a_engine.reconcile_on_startup, subagents_engine.reconcile_on_startup, harness_engine.reconcile_on_startup):
        try:
            fn()
        except Exception:
            pass
    harness_engine.prewarm_default_harness()
    try:
        rec = harness_engine.recover_pending_queues_on_startup(
            snapshot_provider=lambda: build_mobile_snapshot(write_brief=False),
            cwd=aggregate.ROOT,
        )
        if rec.get("loaded", 0) > 0:
            print(f"[personos-hub] recovered pending queue: {rec}", flush=True)
    except Exception:
        pass

    sig_r, sig_w = os.pipe()
    os.set_blocking(sig_r, False)
    os.set_blocking(sig_w, False)
    sig_stop = threading.Event()
    int_count = [0]

    def _signal_handler(signum: int, _frame: Any) -> None:
        if signum == signal.SIGINT:
            int_count[0] += 1
            if int_count[0] >= 2:
                raise KeyboardInterrupt()
        try:
            os.write(sig_w, bytes([signum & 0xFF]))
        except OSError:
            pass

    def _signal_watcher() -> None:
        while not sig_stop.is_set():
            try:
                ready, _, _ = select.select([sig_r], [], [], 0.5)
            except (OSError, ValueError):
                break
            if not ready:
                continue
            try:
                data = os.read(sig_r, 32)
            except OSError:
                break
            if not data:
                break
            for b in data:
                if b in (signal.SIGHUP, signal.SIGUSR1):
                    _LIFECYCLE.initiate("reload", reason=f"signal:{b}")
                elif b in (signal.SIGTERM, signal.SIGINT):
                    _LIFECYCLE.initiate("shutdown", reason=f"signal:{b}")

    if threading.current_thread() is threading.main_thread():
        for sig_num in (signal.SIGHUP, signal.SIGUSR1, signal.SIGTERM, signal.SIGINT):
            try:
                signal.signal(sig_num, _signal_handler)
            except (OSError, ValueError):
                pass
        threading.Thread(target=_signal_watcher, name="personos-signal-watcher", daemon=True).start()

    if os.environ.get("PERSONOS_DISABLE_IDLE_DREAM", "").strip().lower() not in ("1", "true", "yes"):
        def _idle_dream_loop() -> None:
            while not _LIFECYCLE.is_draining():
                time.sleep(300.0)
                if _LIFECYCLE.is_draining():
                    break
                try:
                    memory_engine.maybe_run_idle_memory_dream()
                except Exception:
                    pass
        threading.Thread(target=_idle_dream_loop, name="personos-idle-dream", daemon=True).start()
    if os.environ.get("PERSONOS_DISABLE_BG_SCHEDULER", "").strip().lower() not in ("1", "true", "yes"):
        def _agent_routines_loop() -> None:
            while not _LIFECYCLE.is_draining():
                time.sleep(60.0)
                if _LIFECYCLE.is_draining():
                    break
                try:
                    run_due_agent_routines()
                except Exception:
                    pass
        threading.Thread(target=_agent_routines_loop, name="personos-agent-scheduler", daemon=True).start()
    if args.open:
        webbrowser.open(url)
    try:
        srv.serve_forever()
    except KeyboardInterrupt:
        print("\nShutting down PersonOS Studio.", flush=True)
    finally:
        sig_stop.set()
        notify_engine.close_stream_subscribers()
        srv.server_close()
        for fd in (sig_r, sig_w):
            try:
                os.close(fd)
            except OSError:
                pass
        harness_engine.close_all_warm_sessions()

    if _LIFECYCLE.should_exec_after_shutdown():
        exec_argv = _build_execv_argv(sys.argv if argv is None else [sys.argv[0], *argv], ACTIVE_PORT)
        print(f"Hot-reloading PersonOS Hub in-place (pid={os.getpid()}, old_boot_id={BOOT_ID})...", flush=True)
        sys.stdout.flush()
        sys.stderr.flush()
        os.environ["PERSONOS_STUDIO_SESSION_TOKEN"] = _STUDIO_SESSION_TOKEN
        os.execv(exec_argv[0], exec_argv)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
