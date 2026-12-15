#!/usr/bin/env python3
"""Lightweight proactive notification helper & loopback SSE event bus for PersonOS.

macOS notifications are published to the loopback-only SSE stream (`GET /api/notify/stream`)
consumed by native `PersonOS.app` (`UNUserNotificationCenter`). Legacy `osascript` popups
("Script Editor") are disabled by default and only used when explicitly opted in via
`PERSONOS_NOTIFY_OSASCRIPT_FALLBACK=1` outside test environments.
"""
from __future__ import annotations

from collections import deque
import hashlib
import json
import os
import re
import secrets
import shutil
import subprocess
import sys
import tempfile
import threading
import time
import urllib.parse
import urllib.request
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Iterator, Sequence

HUB_DIR = Path(__file__).resolve().parent
if str(HUB_DIR) not in sys.path:
    sys.path.insert(0, str(HUB_DIR))

import aggregate  # noqa: E402
import common  # noqa: E402

BARK_KEYCHAIN_SERVICE = "personos.notify.bark_url"
FEISHU_OPEN_ID_KEYCHAIN_SERVICE = "personos.notify.feishu_open_id"
LEVEL_TO_BARK = {"urgent": "timeSensitive", "normal": "active", "passive": "passive"}

_STATE_LOCK = threading.Lock()
_KEYCHAIN_CACHE: dict[str, tuple[float, str]] = {}
_IS_HUB_SERVER_PROCESS = False
_HUB_SERVER_PORT = 8790

_FENCED_CODE_RE = re.compile(r"```[\s\S]*?```")
_XML_BLOCK_RE = re.compile(r"<(?:personos-context|closeout)\b[^>]*>[\s\S]*?</(?:personos-context|closeout)>", re.IGNORECASE)
_MD_LINK_RE = re.compile(r"\[([^\]]+)\]\(([^)]+)\)")
_BARE_URL_RE = re.compile(r"(?:https?|file)://[^\s)\]'\"，。；：、]+", re.IGNORECASE)
_FILE_URL_RE = re.compile(r"file://[^\s)\]'\"，。；：、]+", re.IGNORECASE)
_UNIX_PATH_RE = re.compile(r"(?:~|/(?:Users|private|var|tmp|opt|etc|Volumes|Library))/[^\s)\]'\"，。；：、]+")
_REL_CODE_PATH_RE = re.compile(r"\b[A-Za-z0-9_.-]+/[A-Za-z0-9_./-]+\.(?:py|swift|json|md|env|plist|sh|js|ts|txt|csv|pdf)\b", re.IGNORECASE)
_LINE_PREFIX_RE = re.compile(r"^\s*(?:#{1,6}\s+|>+\s+|[-*•+]\s+|\d+\.\s+)")
_DIVIDER_LINE_RE = re.compile(r"^\s*[-_=*`~|]{3,}\s*$")
_WS_RE = re.compile(r"\s+")
_FEISHU_OPEN_ID_RE = re.compile(r"^ou_[A-Za-z0-9_-]{3,128}$")
_IDEM_KEY_CLEAN_RE = re.compile(r"[^A-Za-z0-9:_-]+")
_SECRET_ID_SCRUB_RE = re.compile(r"\b(?:ou_[A-Za-z0-9_-]{6,}|cli_[A-Za-z0-9_-]{6,})\b")

_SENSITIVE_PATTERNS: tuple[re.Pattern[str], ...] = (
    # Currency amounts & values
    re.compile(r"(?:¥|￥|\$|€|£|\b(?:USD|CNY|HKD|RMB)\b)\s*\d[\d,]*(?:\.\d+)?(?:\s*[万千百亿kKmMbB])?", re.IGNORECASE),
    re.compile(r"\d[\d,]*(?:\.\d+)?\s*(?:万元|亿元|美元|港币|港元|人民币|块钱|元|块)"),
    # Exact share counts, positions, costs, prices, balances, net assets
    re.compile(r"\d[\d,]*(?:\.\d+)?\s*(?:股|手|份)"),
    re.compile(r"(?:持仓|股数|持股|仓位金额|仓位数量|成本价|平均成本|持仓成本|成本|买入价|卖出价|成交价|均价|账户余额|可用余额|余额|总资产|总市值|市值|净值金额|净资产|现金余额|浮盈|浮亏|盈亏金额)\s*[:：=约是]?\s*[-+]?\s*(?:¥|￥|\$)?\s*\d"),
    # Secrets, tokens, passwords, private keys
    re.compile(r"Bearer\s+[A-Za-z0-9._~+/-]{8,}", re.IGNORECASE),
    re.compile(r"\b(?:pos_run_[0-9a-f]{8,}|sk-[A-Za-z0-9_-]{12,}|ghp_[A-Za-z0-9]{12,}|AIza[0-9A-Za-z_-]{16,}|xox[baprs]-[A-Za-z0-9-]{10,}|AKIA[0-9A-Z]{12,})\b"),
    re.compile(r"(?:password|passwd|pwd|api[_-]?key|access[_-]?token|refresh[_-]?token|bearer[_-]?token|token|secret|private[_-]?key|私钥|密钥|口令|密码)\s*(?:[:：=]|是|为)\s*\S+", re.IGNORECASE),
    re.compile(r"-----BEGIN [A-Z ]+PRIVATE KEY-----"),
    # Bank card / account numbers
    re.compile(r"(?<!\d)\d{16,19}(?!\d)"),
    re.compile(r"(?<!\d)(?:\d{4}[\s-]){3}\d{4,7}(?!\d)"),
)


def _is_under_temp_data_dir() -> bool:
    try:
        data_resolved = aggregate.DATA_DIR.resolve()
        tmp_roots = {Path(tempfile.gettempdir()).resolve(), Path("/tmp").resolve()}
        return any(data_resolved == tr or tr in data_resolved.parents for tr in tmp_roots)
    except Exception:
        return False


def is_test_or_suppressed_env() -> bool:
    """Return True in unit tests, isolated ephemeral test Hubs, or when explicitly disabled."""
    flag = os.environ.get("PERSONOS_DISABLE_NOTIFICATIONS", "").strip().lower()
    if flag in ("1", "true", "yes", "on"):
        return True
    if flag in ("0", "false", "no", "off"):
        return False
    if "unittest" in sys.modules or "pytest" in sys.modules or os.environ.get("PYTEST_CURRENT_TEST"):
        return True
    return _is_under_temp_data_dir()


def osascript_fallback_enabled() -> bool:
    """Legacy osascript ('Script Editor') popup is disabled by default unless explicitly enabled."""
    return os.environ.get("PERSONOS_NOTIFY_OSASCRIPT_FALLBACK", "").strip().lower() in ("1", "true", "yes", "on")


def mark_server_process(port: int = 8790) -> None:
    """Mark this process as the active Hub server owning `/api/notify/stream`."""
    global _IS_HUB_SERVER_PROCESS, _HUB_SERVER_PORT
    _IS_HUB_SERVER_PROCESS = True
    _HUB_SERVER_PORT = int(port)


def has_sensitive_content(text: str) -> bool:
    if not text:
        return False
    return any(pat.search(text) for pat in _SENSITIVE_PATTERNS)


def sanitize_notification_preview(
    text: str,
    *,
    fallback: str = "回复已就绪，打开 PersonOS 查看详情",
    max_len: int = 96,
) -> str:
    """Strip Markdown, file paths/URLs, and sensitive financial/secret lines for OS notifications."""
    raw = (text or "").strip()
    if not raw:
        return fallback

    def _replace_md_link(match: re.Match[str]) -> str:
        label = (match.group(1) or "").strip()
        target = (match.group(2) or "").strip()
        if target.lower().startswith("file://") or target.startswith("/") or "/" in label:
            return "" if "/" in label else label
        return label

    cleaned = _FENCED_CODE_RE.sub(" ", raw)
    cleaned = _XML_BLOCK_RE.sub(" ", cleaned)
    cleaned = _MD_LINK_RE.sub(_replace_md_link, cleaned)
    cleaned = _BARE_URL_RE.sub("", cleaned)
    cleaned = _UNIX_PATH_RE.sub("", cleaned)
    cleaned = _REL_CODE_PATH_RE.sub("", cleaned)

    safe_lines: list[str] = []
    for raw_ln in cleaned.splitlines():
        ln = raw_ln.strip()
        if not ln or _DIVIDER_LINE_RE.match(ln):
            continue
        ln = _LINE_PREFIX_RE.sub("", ln)
        ln = ln.replace("|", " ")
        for tok in ("**", "__", "~~", "`", "*"):
            ln = ln.replace(tok, "")
        ln = _WS_RE.sub(" ", ln).strip()
        if not ln or has_sensitive_content(ln):
            continue
        safe_lines.append(ln)
        if len(safe_lines) >= 3 or sum(len(x) for x in safe_lines) >= max_len + 20:
            break

    joined = _WS_RE.sub(" ", " ".join(safe_lines)).strip()
    if not joined or has_sensitive_content(joined):
        return fallback
    if len(joined) > max_len and max_len > 1:
        return joined[: max_len - 1].rstrip() + "…"
    return joined


def _default_deeplink(category: str | None) -> str:
    cat = (category or "").strip().lower()
    if cat == "chat":
        return "personos://chat"
    if cat == "body":
        return "personos://body"
    if cat == "finance":
        return "personos://finance"
    if cat == "investing":
        return "personos://investing"
    if cat == "cashflow":
        return "personos://cashflow"
    if cat == "routines":
        return "personos://routines"
    return "personos://today"


def _sanitize_stream_text(text: str, *, fallback: str, max_len: int) -> str:
    raw = str(text or "").strip()
    if not raw:
        return fallback
    needs_strict = (
        has_sensitive_content(raw)
        or "file://" in raw.lower()
        or "```" in raw
        or bool(_UNIX_PATH_RE.search(raw))
        or bool(_REL_CODE_PATH_RE.search(raw))
        or bool(_XML_BLOCK_RE.search(raw))
    )
    if needs_strict:
        return sanitize_notification_preview(raw, fallback=fallback, max_len=max_len)
    cleaned = _WS_RE.sub(" ", raw).strip()
    if len(cleaned) > max_len and max_len > 1:
        return cleaned[: max_len - 1].rstrip() + "…"
    return cleaned


class NotificationEventBus:
    """In-memory ring buffer & pub/sub stream for loopback `/api/notify/stream` SSE clients.

    Supports `Last-Event-ID` replay for both same-process disconnects (`<boot_id>:<seq>` or `<seq>`)
    and brief disconnects across Hub hot-upgrades (different `boot_id` replays recent buffered events;
    clients deduplicate by `dedup_key` / `event_id`).
    """

    def __init__(self, maxlen: int = 128) -> None:
        self._cond = threading.Condition()
        self._ring: deque[dict[str, Any]] = deque(maxlen=max(16, int(maxlen)))
        self._seq = 0
        self._closed = False
        self.boot_id = f"{int(time.time())}-{os.getpid()}-{secrets.token_hex(3)}"

    def latest_id(self) -> str:
        with self._cond:
            return f"{self.boot_id}:{self._seq}"

    def publish(
        self,
        title: str,
        body: str,
        subtitle: str = "",
        *,
        key: str = "",
        category: str = "system",
        level: str = "normal",
        deeplink: str | None = None,
        thread_id: str | None = None,
        subagent_id: str | None = None,
    ) -> dict[str, Any]:
        safe_title = _sanitize_stream_text(title, fallback="PersonOS 提醒", max_len=64)
        safe_body = _sanitize_stream_text(body, fallback="打开 PersonOS 查看详情", max_len=140)
        safe_sub = _sanitize_stream_text(subtitle, fallback="", max_len=64) if (subtitle or "").strip() else ""
        clean_key = (key or "").strip()
        if not clean_key:
            clean_key = f"notify:{hashlib.sha256(f'{safe_title}|{safe_body}'.encode('utf-8')).hexdigest()[:16]}"

        with self._cond:
            self._seq += 1
            ev_id = f"{self.boot_id}:{self._seq}"
            event: dict[str, Any] = {
                "id": ev_id,
                "seq": self._seq,
                "event_id": clean_key,
                "dedup_key": clean_key,
                "title": safe_title,
                "subtitle": safe_sub,
                "body": safe_body,
                "category": (category or "system").strip() or "system",
                "level": (level or "normal").strip() or "normal",
                "deeplink": (deeplink or "").strip() or _default_deeplink(category),
                "thread_id": (thread_id or "").strip() or None,
                "subagent_id": (subagent_id or "").strip() or None,
                "created_at": common.now_iso(),
                "_ts": time.time(),
            }
            self._ring.append(event)
            self._cond.notify_all()
            return self._public_view(event)

    @staticmethod
    def _public_view(ev: dict[str, Any]) -> dict[str, Any]:
        return {k: v for k, v in ev.items() if not k.startswith("_")}

    def _events_after_locked(self, after_id: str | None, *, hot_upgrade_window_sec: float = 600.0) -> list[dict[str, Any]]:
        if not after_id:
            return []
        raw = after_id.strip()
        if not raw:
            return []
        if raw == "0":
            return list(self._ring)
        prefix = f"{self.boot_id}:"
        if raw.startswith(prefix):
            try:
                after_seq = int(raw[len(prefix) :])
                return [e for e in self._ring if int(e["seq"]) > after_seq]
            except ValueError:
                return []
        if raw.isdigit():
            after_seq = int(raw)
            return [e for e in self._ring if int(e["seq"]) > after_seq]
        # Different boot_id (Hub hot-upgrade / restart): replay recent events in this process so none are lost.
        cutoff = time.time() - max(10.0, hot_upgrade_window_sec)
        return [e for e in self._ring if float(e.get("_ts") or 0.0) >= cutoff]

    def recent_events(self, *, after_id: str | None = None) -> list[dict[str, Any]]:
        with self._cond:
            rows = self._events_after_locked(after_id) if after_id is not None else list(self._ring)
            return [self._public_view(e) for e in rows]

    def subscribe(
        self,
        after_id: str | None = None,
        *,
        heartbeat_sec: float = 20.0,
        max_events: int | None = None,
        stop_event: threading.Event | None = None,
    ) -> Iterator[tuple[str, str, dict[str, Any]]]:
        hb = max(0.05, min(60.0, float(heartbeat_sec)))
        delivered = 0
        with self._cond:
            latest = f"{self.boot_id}:{self._seq}"
            replay = self._events_after_locked(after_id)
            cursor_seq = int(replay[-1]["seq"]) if replay else self._seq
            replay_public = [self._public_view(e) for e in replay]

        yield ("ready", latest, {"ok": True, "latest_id": latest, "boot_id": self.boot_id})

        for ev in replay_public:
            yield ("notification", str(ev["id"]), ev)
            delivered += 1
            if max_events is not None and delivered >= max_events:
                return

        while True:
            if stop_event is not None and stop_event.is_set():
                return
            with self._cond:
                if self._closed:
                    return
                pending = [self._public_view(e) for e in self._ring if int(e["seq"]) > cursor_seq]
                if not pending:
                    self._cond.wait(timeout=hb)
                    if self._closed or (stop_event is not None and stop_event.is_set()):
                        return
                    pending = [self._public_view(e) for e in self._ring if int(e["seq"]) > cursor_seq]
                if pending:
                    cursor_seq = int(pending[-1]["seq"])

            if not pending:
                yield ("ping", "", {})
                continue

            for ev in pending:
                yield ("notification", str(ev["id"]), ev)
                delivered += 1
                if max_events is not None and delivered >= max_events:
                    return

    def close(self) -> None:
        with self._cond:
            self._closed = True
            self._cond.notify_all()

    def reset(self) -> None:
        with self._cond:
            self._ring.clear()
            self._seq = 0
            self._closed = False
            self.boot_id = f"{int(time.time())}-{os.getpid()}-{secrets.token_hex(3)}"
            self._cond.notify_all()


_EVENT_BUS = NotificationEventBus(maxlen=128)


def get_event_bus() -> NotificationEventBus:
    return _EVENT_BUS


def publish_notification_event(
    title: str,
    body: str,
    subtitle: str = "",
    *,
    key: str = "",
    category: str = "system",
    level: str = "normal",
    deeplink: str | None = None,
    thread_id: str | None = None,
    subagent_id: str | None = None,
) -> dict[str, Any]:
    return _EVENT_BUS.publish(
        title,
        body,
        subtitle=subtitle,
        key=key,
        category=category,
        level=level,
        deeplink=deeplink,
        thread_id=thread_id,
        subagent_id=subagent_id,
    )


def subscribe_events(
    after_id: str | None = None,
    *,
    heartbeat_sec: float = 20.0,
    max_events: int | None = None,
    stop_event: threading.Event | None = None,
) -> Iterator[tuple[str, str, dict[str, Any]]]:
    return _EVENT_BUS.subscribe(
        after_id=after_id,
        heartbeat_sec=heartbeat_sec,
        max_events=max_events,
        stop_event=stop_event,
    )


def close_stream_subscribers() -> None:
    _EVENT_BUS.close()


def _forward_event_to_local_hub(event: dict[str, Any]) -> bool:
    """When called from an external CLI process (routines/heartbeat), forward to local Hub's SSE bus."""
    if _IS_HUB_SERVER_PROCESS:
        return False
    if "unittest" in sys.modules or "pytest" in sys.modules or os.environ.get("PYTEST_CURRENT_TEST"):
        return False
    if _is_under_temp_data_dir():
        return False
    base = (os.environ.get("PERSONOS_HUB_URL") or f"http://127.0.0.1:{_HUB_SERVER_PORT}").rstrip("/")
    parsed = urllib.parse.urlparse(base)
    if (parsed.hostname or "").lower() not in ("127.0.0.1", "localhost", "::1"):
        return False
    payload = {
        "title": event.get("title") or "",
        "subtitle": event.get("subtitle") or "",
        "body": event.get("body") or "",
        "key": event.get("dedup_key") or "",
        "category": event.get("category") or "system",
        "level": event.get("level") or "normal",
        "deeplink": event.get("deeplink") or "",
        "thread_id": event.get("thread_id"),
        "subagent_id": event.get("subagent_id"),
    }
    req = urllib.request.Request(
        f"{base}/api/notify/publish",
        data=json.dumps(payload, ensure_ascii=False).encode("utf-8"),
        headers={"Content-Type": "application/json; charset=utf-8"},
        method="POST",
    )
    try:
        with urllib.request.urlopen(req, timeout=1.5) as resp:
            return 200 <= resp.status < 300
    except Exception:
        return False


def is_quiet_hours(local_dt: datetime | None = None, quiet_cfg: dict[str, Any] | None = None) -> bool:
    dt = (local_dt or common.now_utc()).astimezone() if (local_dt is None or local_dt.tzinfo) else local_dt
    cfg = quiet_cfg or {}
    if cfg.get("enabled") is False:
        return False
    sh, sm = (int(x) for x in str(cfg.get("start") or "23:00").split(":"))
    eh, em = (int(x) for x in str(cfg.get("end") or "07:30").split(":"))
    return common.is_quiet_hours(dt, start_hm=(sh, sm), end_hm=(eh, em))


def read_keychain_secret(service: str, env_var: str | None = None) -> str:
    if env_var and (v := os.environ.get(env_var, "").strip()):
        return v
    now_m = time.monotonic()
    hit = _KEYCHAIN_CACHE.get(service)
    if hit and (now_m - hit[0]) < 30.0:
        return hit[1]
    if sys.platform != "darwin" or not shutil.which("security"):
        return ""
    try:
        out = subprocess.check_output(
            ["security", "find-generic-password", "-s", service, "-w"],
            stderr=subprocess.DEVNULL, text=True, timeout=3,
        ).strip()
    except Exception:
        out = ""
    _KEYCHAIN_CACHE[service] = (now_m, out)
    return out


def _send_osascript_notification(title: str, body: str, subtitle: str = "") -> bool:
    """Opt-in legacy fallback ONLY when PERSONOS_NOTIFY_OSASCRIPT_FALLBACK=1 outside test env."""
    if is_test_or_suppressed_env() or not osascript_fallback_enabled():
        return False
    if sys.platform != "darwin" or not shutil.which("osascript"):
        return False
    esc = lambda s: str(s or "").replace("\\", "\\\\").replace('"', '\\"').replace("\n", " ")[:240]
    sub = f' subtitle "{esc(subtitle)}"' if subtitle else ""
    try:
        subprocess.run(
            ["osascript", "-e", f'display notification "{esc(body)}" with title "{esc(title)}"{sub}'],
            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=5, check=False,
        )
        return True
    except Exception:
        return False


def send_macos_notification(
    title: str,
    body: str,
    subtitle: str = "",
    *,
    key: str = "",
    category: str = "system",
    level: str = "normal",
    deeplink: str | None = None,
    thread_id: str | None = None,
    subagent_id: str | None = None,
) -> bool:
    """Publish a macOS notification to `/api/notify/stream` (never runs osascript by default)."""
    if is_test_or_suppressed_env():
        return False
    event = publish_notification_event(
        title,
        body,
        subtitle=subtitle,
        key=key,
        category=category,
        level=level,
        deeplink=deeplink,
        thread_id=thread_id,
        subagent_id=subagent_id,
    )
    if not _IS_HUB_SERVER_PROCESS:
        _forward_event_to_local_hub(event)
    if osascript_fallback_enabled():
        _send_osascript_notification(event["title"], event["body"], subtitle=event.get("subtitle") or "")
    return True


def send_bark(title: str, body: str, *, level: str = "normal", group: str = "PersonOS", url: str | None = None) -> bool:
    base = read_keychain_secret(BARK_KEYCHAIN_SERVICE, "PERSONOS_BARK_URL").rstrip("/")
    if not base:
        return False
    payload: dict[str, Any] = {
        "title": title[:120],
        "body": body[:400],
        "group": group,
        "level": LEVEL_TO_BARK.get(level, "active"),
    }
    if url:
        payload["url"] = url
    req = urllib.request.Request(
        base, data=json.dumps(payload, ensure_ascii=False).encode("utf-8"),
        headers={"Content-Type": "application/json; charset=utf-8"}, method="POST",
    )
    try:
        with urllib.request.urlopen(req, timeout=5) as resp:
            return 200 <= resp.status < 300
    except Exception:
        return False


def resolve_lark_cli_bin() -> str:
    """Locate local `lark-cli` binary (works even under minimal LaunchAgent PATH)."""
    env_bin = os.environ.get("PERSONOS_LARK_CLI_BIN", "").strip()
    if env_bin and Path(env_bin).is_file():
        return env_bin
    if found := shutil.which("lark-cli"):
        return found
    for cand in (
        "/opt/homebrew/bin/lark-cli",
        "/usr/local/bin/lark-cli",
        str(Path.home() / ".local" / "bin" / "lark-cli"),
    ):
        if Path(cand).is_file():
            return cand
    return ""


def _lark_cli_env() -> dict[str, str]:
    env = dict(os.environ)
    env["LARKSUITE_CLI_NO_UPDATE_NOTIFIER"] = "1"
    env["LARKSUITE_CLI_NO_SKILLS_NOTIFIER"] = "1"
    cur_path = env.get("PATH") or ""
    extra = [p for p in ("/opt/homebrew/bin", "/usr/local/bin", str(Path.home() / ".local" / "bin")) if p not in cur_path.split(os.pathsep)]
    if extra:
        env["PATH"] = os.pathsep.join([*extra, cur_path]) if cur_path else os.pathsep.join(extra)
    return env


def _extract_json_dict(raw: str) -> dict[str, Any] | None:
    text = (raw or "").strip()
    if not text:
        return None
    try:
        obj = json.loads(text)
        if isinstance(obj, dict):
            return obj
    except json.JSONDecodeError:
        pass
    start = text.find("{")
    end = text.rfind("}")
    if start >= 0 and end > start:
        try:
            obj = json.loads(text[start : end + 1])
            if isinstance(obj, dict):
                return obj
        except json.JSONDecodeError:
            pass
    return None


def _valid_open_id(val: Any) -> str:
    s = str(val or "").strip()
    return s if _FEISHU_OPEN_ID_RE.match(s) else ""


def parse_feishu_open_id(raw_output: str) -> str:
    """Extract current user's `openId` from `lark-cli auth status --json` output."""
    obj = _extract_json_dict(raw_output)
    if not isinstance(obj, dict):
        return ""
    candidates: list[Any] = []
    for root in (obj, obj.get("data") if isinstance(obj.get("data"), dict) else None):
        if not isinstance(root, dict):
            continue
        ident = root.get("identities") if isinstance(root.get("identities"), dict) else {}
        for user_obj in (ident.get("user"), root.get("user")):
            if isinstance(user_obj, dict):
                candidates.extend((user_obj.get("openId"), user_obj.get("open_id")))
        candidates.extend((root.get("openId"), root.get("open_id")))
    for cand in candidates:
        if valid := _valid_open_id(cand):
            return valid
    return ""


def resolve_feishu_open_id(*, lark_bin: str | None = None, timeout_sec: float = 5.0) -> str:
    """Resolve target Feishu user `open_id` at runtime without hardcoding.

    Priority:
      1. Env var `PERSONOS_FEISHU_OPEN_ID`
      2. macOS Keychain service `personos.notify.feishu_open_id`
      3. `lark-cli auth status --json` (`identities.user.openId` / `user.openId`)
    """
    if env_uid := _valid_open_id(os.environ.get("PERSONOS_FEISHU_OPEN_ID", "")):
        return env_uid
    if kc_uid := _valid_open_id(read_keychain_secret(FEISHU_OPEN_ID_KEYCHAIN_SERVICE)):
        return kc_uid
    bin_path = lark_bin if lark_bin is not None else resolve_lark_cli_bin()
    if not bin_path:
        return ""
    try:
        proc = subprocess.run(
            [bin_path, "auth", "status", "--json"],
            env=_lark_cli_env(),
            capture_output=True,
            text=True,
            timeout=timeout_sec,
            check=False,
        )
    except Exception:
        return ""
    return parse_feishu_open_id(proc.stdout or "") or parse_feishu_open_id(proc.stderr or "")


def _normalize_feishu_idempotency_key(key: str) -> str:
    raw = str(key or "").strip()
    if not raw:
        return ""
    cleaned = _IDEM_KEY_CLEAN_RE.sub("_", raw).strip("_")
    if cleaned and len(cleaned) <= 50 and cleaned.isascii():
        return cleaned
    return f"pos_{hashlib.sha256(raw.encode('utf-8')).hexdigest()[:32]}"


def sanitize_feishu_message(title: str, body: str, *, max_len: int = 3500) -> tuple[str, str, bool]:
    """Sanitize title & multi-line markdown body for Feishu DM (drops sensitive lines & local paths)."""
    safe_title = _sanitize_stream_text(title, fallback="PersonOS 提醒", max_len=80) if (title or "").strip() else ""
    raw = str(body or "").strip()
    if not raw:
        return safe_title, "", False

    def _replace_md_link(match: re.Match[str]) -> str:
        label = (match.group(1) or "").strip()
        target = (match.group(2) or "").strip()
        if target.lower().startswith("file://") or target.startswith("/"):
            return "" if "/" in label else label
        return match.group(0)

    cleaned = _XML_BLOCK_RE.sub("", raw)
    cleaned = _MD_LINK_RE.sub(_replace_md_link, cleaned)
    cleaned = _FILE_URL_RE.sub("", cleaned)
    cleaned = _UNIX_PATH_RE.sub("", cleaned)
    cleaned = _REL_CODE_PATH_RE.sub("", cleaned)

    redacted = False
    safe_lines: list[str] = []
    prev_blank = True
    for raw_ln in cleaned.splitlines():
        ln = raw_ln.rstrip()
        stripped = ln.strip()
        if not stripped:
            if not prev_blank:
                safe_lines.append("")
                prev_blank = True
            continue
        if has_sensitive_content(stripped):
            redacted = True
            continue
        safe_lines.append(stripped)
        prev_blank = False

    joined = "\n".join(safe_lines).strip()
    if not joined or has_sensitive_content(joined):
        return safe_title, "", True
    if len(joined) > max_len and max_len > 1:
        joined = joined[: max_len - 1].rstrip() + "…"
    return safe_title, joined, redacted


def build_feishu_send_cmd(
    open_id: str,
    text: str,
    *,
    lark_bin: str = "lark-cli",
    use_markdown: bool = True,
    idempotency_key: str = "",
) -> list[str]:
    """Build standard `lark-cli im +messages-send --as bot` argv."""
    cmd = [
        lark_bin,
        "im",
        "+messages-send",
        "--as",
        "bot",
        "--user-id",
        open_id,
        "--markdown" if use_markdown else "--text",
        text,
        "--format",
        "json",
    ]
    if idem := _normalize_feishu_idempotency_key(idempotency_key):
        cmd.extend(["--idempotency-key", idem])
    return cmd


def _parse_lark_cli_send_result(returncode: int, stdout: str, stderr: str) -> dict[str, Any]:
    """Evaluate `lark-cli` JSON output contract (`ok == true` / exit 0, never `code == 0`)."""
    out_obj = _extract_json_dict(stdout)
    if returncode == 0 and (out_obj is None or out_obj.get("ok") is not False):
        data = out_obj.get("data") if isinstance(out_obj, dict) and isinstance(out_obj.get("data"), dict) else (out_obj if isinstance(out_obj, dict) else {})
        msg_id = str(data.get("message_id") or "")
        return {"ok": True, "channel": "feishu", "message_id": msg_id}

    err_env = _extract_json_dict(stderr) or out_obj or {}
    err_obj = err_env.get("error") if isinstance(err_env.get("error"), dict) else {}
    raw_msg = str(err_obj.get("message") or err_env.get("message") or "").strip()
    subtype = str(err_obj.get("subtype") or "").strip().lower()
    err_code = err_obj.get("code")
    missing_scopes = [str(s).strip() for s in (err_obj.get("missing_scopes") or []) if str(s).strip()]
    raw_console = str(err_obj.get("console_url") or err_env.get("console_url") or "").strip()
    console_url = raw_console if raw_console.startswith(("https://", "http://")) else ""
    combined_raw = f"{raw_msg} {stderr} {stdout}".lower()

    if missing_scopes or subtype == "missing_scope" or "im:message:send_as_bot" in combined_raw or "99991672" in combined_raw:
        scopes_txt = "、".join(missing_scopes) if missing_scopes else "im:message:send_as_bot"
        readable = f"飞书机器人缺少发消息权限（{scopes_txt}），请前往飞书开发者后台开通机器人权限并发布新版本"
    elif "availability" in combined_raw or "not in" in combined_raw or "visible" in combined_raw:
        readable = "飞书机器人无法向当前用户发私信，请确认应用可用范围包含本人且已启用机器人能力"
    else:
        fallback_line = next((ln.strip() for ln in (stderr or stdout or "").splitlines() if ln.strip()), f"exit {returncode}")
        clean_detail = _SECRET_ID_SCRUB_RE.sub("[redacted]", raw_msg or fallback_line)
        clean_detail = sanitize_notification_preview(clean_detail, fallback=f"lark-cli exit {returncode}", max_len=140)
        readable = f"飞书发送失败：{clean_detail}"

    res: dict[str, Any] = {"ok": False, "channel": "feishu", "error": readable}
    if missing_scopes:
        res["missing_scopes"] = missing_scopes
    if console_url:
        res["console_url"] = console_url
    if err_code is not None:
        res["error_code"] = err_code
    return res


def send_feishu(
    title: str,
    body: str,
    *,
    key: str = "",
    open_id: str | None = None,
    use_markdown: bool = True,
    dry_run: bool = False,
    timeout_sec: float = 15.0,
) -> dict[str, Any]:
    """Send a Feishu bot direct message via local `lark-cli im +messages-send --as bot`."""
    if dry_run:
        return {"ok": False, "channel": "feishu", "dry_run": True}
    if is_test_or_suppressed_env():
        return {"ok": False, "channel": "feishu", "skipped": "test_env"}

    safe_title, safe_body, _ = sanitize_feishu_message(title, body)
    if not safe_body:
        return {"ok": False, "channel": "feishu", "error": "消息包含敏感内容或正文为空，已拦截飞书发送"}

    first_line = safe_body.splitlines()[0].strip("*# ") if safe_body else ""
    if safe_title and safe_title not in first_line:
        payload_text = f"**{safe_title}**\n\n{safe_body}" if use_markdown else f"{safe_title}\n\n{safe_body}"
    else:
        payload_text = safe_body

    lark_bin = resolve_lark_cli_bin()
    if not lark_bin:
        return {"ok": False, "channel": "feishu", "error": "本机未找到 lark-cli，无法发送飞书通知"}

    target_uid = _valid_open_id(open_id) if open_id else resolve_feishu_open_id(lark_bin=lark_bin)
    if not target_uid:
        return {
            "ok": False,
            "channel": "feishu",
            "error": "未获取到飞书用户 open_id（可配置 PERSONOS_FEISHU_OPEN_ID、钥匙串 personos.notify.feishu_open_id 或运行 lark-cli auth status）",
        }

    cmd = build_feishu_send_cmd(
        target_uid,
        payload_text,
        lark_bin=lark_bin,
        use_markdown=use_markdown,
        idempotency_key=key,
    )
    try:
        proc = subprocess.run(
            cmd,
            env=_lark_cli_env(),
            capture_output=True,
            text=True,
            timeout=timeout_sec,
            check=False,
        )
    except subprocess.TimeoutExpired:
        return {"ok": False, "channel": "feishu", "error": f"飞书发送超时（>{timeout_sec:g}s）"}
    except OSError as exc:
        return {"ok": False, "channel": "feishu", "error": f"调用 lark-cli 失败：{exc}"}
    return _parse_lark_cli_send_result(proc.returncode, proc.stdout or "", proc.stderr or "")


def _state_path() -> Path:
    return aggregate.DATA_DIR / f"notify_state--{aggregate.safe_hostname()}.json"


def dispatch(
    title: str,
    body: str,
    *,
    key: str = "",
    category: str = "system",
    level: str = "normal",
    deeplink: str | None = None,
    thread_id: str | None = None,
    subagent_id: str | None = None,
    cooldown_hours: float = 24.0,
    ignore_quiet_hours: bool = False,
    dry_run: bool = False,
    channels: Sequence[str] | None = None,
    feishu_title: str | None = None,
    feishu_body: str | None = None,
    **_: Any,
) -> dict[str, Any]:
    """Send a deduplicated notification to configured local/push channels."""
    now = common.now_utc()
    fp_src = key if key else f"{title}|{body}"
    fp = hashlib.sha256(fp_src.encode("utf-8")).hexdigest()[:16]
    if not ignore_quiet_hours and level != "urgent" and is_quiet_hours(now):
        return {"ok": True, "sent": False, "skipped": "quiet_hours", "fp": fp}

    sp = _state_path()
    with _STATE_LOCK:
        seen: dict[str, str] = {}
        if sp.exists():
            try:
                loaded = json.loads(sp.read_text(encoding="utf-8"))
                if isinstance(loaded, dict) and isinstance(loaded.get("seen"), dict):
                    seen = loaded["seen"]
            except Exception:
                pass
        if cooldown_hours > 0 and (prev := seen.get(fp)) and (pdt := common.parse_iso_dt(prev)) and (now - pdt) < timedelta(hours=cooldown_hours):
            return {"ok": True, "sent": False, "skipped": "dedup", "fp": fp}
        if dry_run:
            return {"ok": True, "sent": False, "dry_run": True, "fp": fp}
        if is_test_or_suppressed_env():
            return {"ok": True, "sent": False, "skipped": "test_env", "fp": fp}

        allowed = tuple(channels) if channels is not None else ("bark", "macos")
        sent_channels: list[str] = []
        channel_errors: dict[str, str] = {}
        channel_details: dict[str, Any] = {}
        if "bark" in allowed and send_bark(title, body, level=level, group=f"PersonOS · {category}", url=deeplink):
            sent_channels.append("bark")
        if "macos" in allowed and send_macos_notification(
            title,
            body,
            key=key or f"notify:{fp}",
            category=category,
            level=level,
            deeplink=deeplink,
            thread_id=thread_id,
            subagent_id=subagent_id,
        ):
            sent_channels.append("macos")
        if "feishu" in allowed:
            f_res = send_feishu(
                feishu_title if feishu_title is not None else title,
                feishu_body if feishu_body is not None else body,
                key=key or f"notify:{fp}",
            )
            channel_details["feishu"] = f_res
            if f_res.get("ok"):
                sent_channels.append("feishu")
            else:
                channel_errors["feishu"] = str(f_res.get("error") or f_res.get("skipped") or "飞书发送失败")
        if sent_channels and cooldown_hours > 0:
            seen[fp] = now.isoformat()
            pruned = {k: v for k, v in seen.items() if (dt := common.parse_iso_dt(v)) and (now - dt) < timedelta(days=7)}
            common.write_atomic_json(sp, {"updated_at": now.isoformat(), "seen": pruned})
        result: dict[str, Any] = {"ok": True, "sent": bool(sent_channels), "channels": sent_channels, "fp": fp, "thread_id": thread_id}
        if channel_errors:
            result["channel_errors"] = channel_errors
        if channel_details:
            result["channel_details"] = channel_details
        return result
