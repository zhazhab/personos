#!/usr/bin/env python3
"""Shared lightweight infrastructure for PersonOS hub & routines (zero third-party deps)."""
from __future__ import annotations

import json
import os
import re
import socket
import tempfile
import threading
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable

_JSON_CACHE_LOCK = threading.Lock()
_JSON_CACHE: dict[str, tuple[int, int, Any]] = {}
_JSON_CACHE_MAX = 128

_HOST_CLEAN_RE = re.compile(r"[^a-z0-9_-]+")


def now_utc() -> datetime:
    return datetime.now(timezone.utc)


def now_iso() -> str:
    return now_utc().isoformat()


def safe_hostname() -> str:
    raw = socket.gethostname().split(".")[0].lower()
    return _HOST_CLEAN_RE.sub("-", raw).strip("-") or "local"


def is_icloud_dataless(path: Path) -> bool:
    """Detect cloud-evicted (dataless) iCloud files without triggering download."""
    try:
        st = path.lstat()
    except OSError:
        return False
    return path.is_file() and st.st_size > 0 and getattr(st, "st_blocks", 1) == 0


def parse_iso_dt(value: str | None) -> datetime | None:
    if not value or not isinstance(value, str):
        return None
    text = value.strip()
    if text.endswith("Z"):
        text = text[:-1] + "+00:00"
    try:
        dt = datetime.fromisoformat(text)
    except ValueError:
        try:
            dt = datetime.strptime(text[:10], "%Y-%m-%d").replace(tzinfo=timezone.utc)
        except ValueError:
            return None
    return (dt.replace(tzinfo=timezone.utc) if dt.tzinfo is None else dt).astimezone(timezone.utc)


def hours_since(dt: datetime | None, now: datetime) -> float | None:
    return round((now - dt).total_seconds() / 3600.0, 1) if dt is not None else None


def is_quiet_hours(local_dt: datetime, *, start_hm: tuple[int, int] = (23, 0), end_hm: tuple[int, int] = (7, 30)) -> bool:
    cur = local_dt.hour * 60 + local_dt.minute
    s = start_hm[0] * 60 + start_hm[1]
    e = end_hm[0] * 60 + end_hm[1]
    return (cur >= s or cur < e) if s > e else (s <= cur < e)


def normalize_timeout_sec(raw: Any, default: int = 0) -> int:
    if raw is None or isinstance(raw, bool):
        return default
    try:
        t = int(raw)
        return t if t >= 0 else default
    except (TypeError, ValueError):
        return default


def extract_summary(text: str, max_len: int = 280) -> str:
    """Extract first concise non-heading summary lines from Markdown output."""
    lines = [ln.strip() for ln in (text or "").splitlines() if ln.strip() and not ln.strip().startswith("```")]
    picked: list[str] = []
    for ln in lines:
        clean = re.sub(r"^#+\s*", "", ln).strip()
        if not clean:
            continue
        picked.append(clean)
        if sum(len(x) for x in picked) >= max_len or len(picked) >= 3:
            break
    joined = " ".join(picked).strip()
    return (joined[: max_len - 1] + "…") if len(joined) > max_len else joined


def write_atomic_text(target: Path, text: str) -> None:
    target.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(prefix=f".{target.name}.", suffix=".tmp", dir=str(target.parent))
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            fh.write(text)
        os.replace(tmp_name, target)
    except Exception:
        if os.path.exists(tmp_name):
            os.unlink(tmp_name)
        raise


def write_atomic_json(target: Path, payload: Any, *, indent: int | None = 2) -> None:
    text = json.dumps(payload, ensure_ascii=False, indent=indent) + "\n"
    write_atomic_text(target, text)


def read_json_stat_cached(path: Path) -> tuple[Any, str | None]:
    """Read & parse JSON with (mtime_ns, size) cache. Callers MUST treat result as read-only."""
    try:
        st = path.lstat()
    except OSError:
        return None, "missing"
    if path.is_file() and st.st_size > 0 and getattr(st, "st_blocks", 1) == 0:
        return None, "icloud_dataless"
    key = str(path)
    sig = (st.st_mtime_ns, st.st_size)
    with _JSON_CACHE_LOCK:
        hit = _JSON_CACHE.get(key)
        if hit is not None and hit[0] == sig[0] and hit[1] == sig[1]:
            return hit[2], None
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        return None, f"read_error: {exc}"
    with _JSON_CACHE_LOCK:
        if len(_JSON_CACHE) >= _JSON_CACHE_MAX:
            _JSON_CACHE.pop(next(iter(_JSON_CACHE)))
        _JSON_CACHE[key] = (sig[0], sig[1], data)
    return data, None


def parse_frontmatter(text: str) -> tuple[dict[str, Any], str]:
    """Parse lightweight YAML frontmatter without third-party dependencies."""
    if not text.startswith("---\n"):
        return {}, text
    end = text.find("\n---\n", 4)
    if end == -1:
        return {}, text
    meta: dict[str, Any] = {}
    list_key: str | None = None
    for line in text[4:end].splitlines():
        s = line.strip()
        if not s or s.startswith("#"):
            continue
        if line.startswith(("  - ", "- ")):
            if list_key is not None:
                meta.setdefault(list_key, []).append(line.split("- ", 1)[1].strip().strip("\"'"))
        elif ":" in line:
            k, rv = line.split(":", 1)
            k, v = k.strip(), rv.strip().strip("\"'")
            if v == "":
                meta[k] = []
                list_key = k
            else:
                meta[k] = v
                list_key = None
    return meta, text[end + 5 :]


class IndexedJsonStore:
    """Thread-safe directory store with atomic `<id>.json` records + bounded `index.json`."""

    def __init__(
        self,
        dir_fn: Callable[[], Path],
        id_re: re.Pattern[str],
        summarize: Callable[[dict[str, Any]], dict[str, Any]],
        *,
        max_items: int = 80,
        lock: threading.Lock | None = None,
        evict_filter: Callable[[dict[str, Any]], bool] | None = None,
    ) -> None:
        self.dir_fn = dir_fn
        self.id_re = id_re
        self.summarize = summarize
        self.max_items = max_items
        self.lock = lock or threading.Lock()
        self.evict_filter = evict_filter

    def index_path(self) -> Path:
        return self.dir_fn() / "index.json"

    def item_path(self, item_id: str) -> Path | None:
        return (self.dir_fn() / f"{item_id}.json") if self.id_re.match(item_id or "") else None

    def load_index_unlocked(self) -> list[dict[str, Any]]:
        p = self.index_path()
        if not p.exists():
            return []
        try:
            raw = json.loads(p.read_text(encoding="utf-8"))
            return [x for x in raw if isinstance(x, dict) and x.get("id")] if isinstance(raw, list) else []
        except Exception:
            return []

    def save_index_unlocked(self, entries: list[dict[str, Any]]) -> None:
        entries.sort(key=lambda x: str(x.get("updated_at") or x.get("created_at") or ""), reverse=True)
        if len(entries) > self.max_items:
            keep: list[dict[str, Any]] = []
            evict: list[dict[str, Any]] = []
            for e in entries:
                if len(keep) < self.max_items or (self.evict_filter and not self.evict_filter(e)):
                    keep.append(e)
                else:
                    evict.append(e)
            for stale in evict:
                tp = self.item_path(str(stale.get("id") or ""))
                if tp and tp.exists():
                    tp.unlink(missing_ok=True)
            entries = keep
        write_atomic_json(self.index_path(), entries)

    def load_raw(self, item_id: str) -> dict[str, Any] | None:
        tp = self.item_path(item_id)
        if not tp or not tp.exists():
            return None
        try:
            raw = json.loads(tp.read_text(encoding="utf-8"))
            return raw if isinstance(raw, dict) else None
        except Exception:
            return None

    def save_unlocked(self, item: dict[str, Any]) -> None:
        iid = str(item.get("id") or "")
        tp = self.item_path(iid)
        if not tp:
            return
        item["updated_at"] = now_iso()
        write_atomic_json(tp, item)
        entries = [e for e in self.load_index_unlocked() if e.get("id") != iid]
        entries.insert(0, self.summarize(item))
        self.save_index_unlocked(entries)

    def delete_unlocked(self, item_id: str) -> bool:
        tp = self.item_path(item_id)
        existed = False
        if tp and tp.exists():
            tp.unlink(missing_ok=True)
            existed = True
        entries = self.load_index_unlocked()
        kept = [e for e in entries if e.get("id") != item_id]
        if len(kept) != len(entries):
            existed = True
            self.save_index_unlocked(kept)
        return existed
