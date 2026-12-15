#!/usr/bin/env python3
"""PersonOS bridge to `domains/portfolio` (mtime-cached local export/SQLite + loopback daemon proxy)."""
from __future__ import annotations

import json
import math
import os
import socket
import sqlite3
import subprocess
import threading
import time
import urllib.error
import urllib.request
from datetime import date
from pathlib import Path
from typing import Any

import aggregate

MINIMUM_ANNUALIZATION_DAYS = 90
_DAEMON_LOCK = threading.Lock()
_DAEMON_PROC: subprocess.Popen[bytes] | None = None
_DAEMON_PROBE_CACHE: tuple[float, int, bool] | None = None
_SQLITE_CACHE_LOCK = threading.Lock()
_SQLITE_CACHE: dict[str, tuple[tuple[int, int, int, int], tuple[list[dict[str, Any]], list[dict[str, Any]], dict[str, list[tuple[str, float]]]]]] = {}


def _portfolio_project_dir() -> Path:
    return aggregate.ROOT / "domains" / "portfolio"


def _portfolio_app_support() -> Path:
    return Path.home() / "Library" / "Application Support" / "Portfolio"


def _portfolio_binary() -> Path | None:
    cand = _portfolio_app_support() / "bin" / "portfolio"
    return cand if (cand.is_file() and os.access(cand, os.X_OK)) else None


def _portfolio_port() -> int:
    data, err = aggregate.read_json_safe(_portfolio_app_support() / "config.json")
    if not err and isinstance(data, dict):
        try:
            p = int(data.get("port") or 8765)
            if 1024 <= p <= 65535:
                return p
        except (TypeError, ValueError):
            pass
    return 8765


def _daemon_base_url() -> str:
    return f"http://127.0.0.1:{_portfolio_port()}"


def _is_daemon_listening(timeout: float = 0.08, *, bypass_cache: bool = False) -> bool:
    global _DAEMON_PROBE_CACHE
    port, now_m = _portfolio_port(), time.monotonic()
    if not bypass_cache and _DAEMON_PROBE_CACHE and _DAEMON_PROBE_CACHE[1] == port and (now_m - _DAEMON_PROBE_CACHE[0]) < 5.0:
        return _DAEMON_PROBE_CACHE[2]
    try:
        with socket.create_connection(("127.0.0.1", port), timeout=timeout):
            ok = True
    except OSError:
        ok = False
    _DAEMON_PROBE_CACHE = (now_m, port, ok)
    return ok


def _ensure_daemon_running() -> tuple[bool, str | None]:
    global _DAEMON_PROC
    if _is_daemon_listening(bypass_cache=True):
        return True, None
    with _DAEMON_LOCK:
        if _is_daemon_listening(bypass_cache=True):
            return True, None
        binary, proj = _portfolio_binary(), _portfolio_project_dir()
        if binary is None:
            return False, "未找到本机 Portfolio 程序，无法执行写账本或更新行情操作"
        if not proj.is_dir():
            return False, "未找到 domains/portfolio 目录"
        try:
            _DAEMON_PROC = subprocess.Popen(
                [str(binary), "--project", str(proj), "serve", "--port", str(_portfolio_port())],
                cwd=str(proj), stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, start_new_session=True,
            )
        except Exception as exc:
            return False, f"启动本机 Portfolio 服务失败：{exc}"
        deadline = time.monotonic() + 4.0
        while time.monotonic() < deadline:
            if _is_daemon_listening(timeout=0.12, bypass_cache=True):
                return True, None
            if _DAEMON_PROC.poll() is not None:
                return False, f"本机 Portfolio 服务提前退出（code={_DAEMON_PROC.returncode}）"
            time.sleep(0.12)
        return False, "等待本机 Portfolio 服务启动超时"


def _http_json(path: str, *, method: str = "GET", payload: dict[str, Any] | None = None, timeout: float = 15.0) -> tuple[int, Any]:
    body = json.dumps(payload, ensure_ascii=False).encode("utf-8") if payload is not None else None
    headers = {"Accept": "application/json", **({"Content-Type": "application/json"} if body is not None else {})}
    req = urllib.request.Request(f"{_daemon_base_url()}{path}", data=body, method=method, headers=headers)
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            raw = resp.read().decode("utf-8", errors="replace")
            return int(resp.status), json.loads(raw) if raw.strip() else {}
    except urllib.error.HTTPError as exc:
        raw = exc.read().decode("utf-8", errors="replace")
        try:
            return int(exc.code), json.loads(raw)
        except Exception:
            return int(exc.code), {"error": raw.strip() or f"HTTP {exc.code}"}
    except Exception as exc:
        return 503, {"error": str(exc)}


def _select_best_device_dir(port_dir: Path) -> tuple[Path | None, dict[str, Any] | None]:
    chosen, data, err, _ = aggregate.select_latest_portfolio_export(port_dir)
    return (chosen.parent, data) if (not err and chosen is not None and data is not None) else (None, None)


def _read_sqlite_history_and_benchmarks(device_dir: Path) -> tuple[list[dict[str, Any]], list[dict[str, Any]], dict[str, list[tuple[str, float]]]]:
    db_path = device_dir / "cache.sqlite3"
    if not db_path.is_file():
        return [], [], {}
    wal_path = device_dir / "cache.sqlite3-wal"
    try:
        st, wst = db_path.stat(), (wal_path.stat() if wal_path.exists() else None)
        sig = (st.st_mtime_ns, st.st_size, wst.st_mtime_ns if wst else 0, wst.st_size if wst else 0)
    except OSError:
        sig = None
    key = str(db_path)
    if sig is not None:
        with _SQLITE_CACHE_LOCK:
            if (hit := _SQLITE_CACHE.get(key)) and hit[0] == sig:
                return hit[1]

    history: list[dict[str, Any]] = []
    benchmarks: list[dict[str, Any]] = []
    bm_quotes: dict[str, list[tuple[str, float]]] = {}
    try:
        con = sqlite3.connect(f"file:{db_path}?mode=ro", uri=True, timeout=2.0)
        try:
            for r in con.execute("SELECT valuation_date, total_value_cny, priced_holdings, total_holdings, complete, external_flow_cny FROM daily_valuations WHERE complete = 1 AND total_value_cny IS NOT NULL ORDER BY valuation_date ASC"):
                if r[1] is not None:
                    history.append({"valuationDate": str(r[0]), "totalValueCny": float(r[1]), "pricedHoldings": int(r[2] or 0), "totalHoldings": int(r[3] or 0), "complete": bool(r[4]), "externalFlowCny": float(r[5] or 0.0)})
            for r in con.execute("SELECT benchmark_id, name, ticker, currency FROM benchmarks ORDER BY sort_order ASC, name ASC"):
                benchmarks.append({"benchmarkId": str(r[0]), "name": str(r[1]), "ticker": str(r[2]), "currency": str(r[3])})
            for r in con.execute("SELECT benchmark_id, quote_date, close FROM benchmark_quotes WHERE close IS NOT NULL ORDER BY benchmark_id ASC, quote_date ASC"):
                if r[2] is not None:
                    bm_quotes.setdefault(str(r[0]), []).append((str(r[1]), float(r[2])))
        finally:
            con.close()
    except sqlite3.Error:
        pass
    res = (history, benchmarks, bm_quotes)
    if sig is not None:
        with _SQLITE_CACHE_LOCK:
            _SQLITE_CACHE[key] = (sig, res)
    return res


def _parse_date(val: str) -> date | None:
    try:
        return date.fromisoformat(str(val)[:10])
    except ValueError:
        return None


def _add_months(d: date, months: int) -> date:
    y, m = d.year + (d.month - 1 + months) // 12, (d.month - 1 + months) % 12 + 1
    for day in (d.day, 30, 29, 28):
        try:
            return date(y, m, day)
        except ValueError:
            continue
    return date(y, m, 28)


def _comparison_performance(points: list[dict[str, Any]]) -> dict[str, Any]:
    first_d = _parse_date(points[0]["date"]) or date.today()
    last_d = _parse_date(points[-1]["date"]) or first_d
    f0, f1 = float(points[0]["normalized"]), float(points[-1]["normalized"])
    factor = (f1 / f0) if f0 > 0 else 1.0
    days = (last_d - first_d).days
    ann: float | None = None
    if days <= 0:
        ann_status = "insufficientHistory"
    elif days < MINIMUM_ANNUALIZATION_DAYS:
        ann_status = "shortHistory"
    elif not math.isfinite(factor) or factor < 0:
        ann_status = "unavailable"
    else:
        val = -100.0 if factor == 0.0 else (math.pow(factor, 365.2425 / float(days)) - 1.0) * 100.0
        if math.isfinite(val):
            ann, ann_status = round(val, 4), ("available" if last_d >= _add_months(first_d, 12) else "estimated")
        else:
            ann_status = "unavailable"
    return {"cumulativeReturn": round((factor - 1.0) * 100.0, 4), "annualized": ann, "annualizedStatus": ann_status, "calendarDays": days, "minimumAnnualizationDays": MINIMUM_ANNUALIZATION_DAYS}


def _time_weighted_index(history: list[dict[str, Any]]) -> list[tuple[str, float]] | None:
    if not history:
        return None
    factor, pts = 1.0, [(str(history[0]["valuationDate"]), 100.0)]
    for prev, cur in zip(history, history[1:]):
        pv = float(prev.get("totalValueCny") or 0.0)
        caf = float(cur.get("totalValueCny") or 0.0) - float(cur.get("externalFlowCny") or 0.0)
        if pv <= 0.0 or caf < 0.0:
            return None
        factor *= caf / pv
        pts.append((str(cur["valuationDate"]), factor * 100.0))
    return pts


def _align_benchmark(history: list[dict[str, Any]], quotes: list[tuple[str, float]]) -> list[tuple[str, float]]:
    qi, latest, aligned = 0, None, []
    for val in history:
        vd = str(val["valuationDate"])
        while qi < len(quotes) and quotes[qi][0] <= vd:
            latest = quotes[qi]
            qi += 1
        if latest is None:
            continue
        qd, vdt = _parse_date(latest[0]), _parse_date(vd)
        if qd and vdt:
            age, wd = (vdt - qd).days, vdt.weekday()
            if age == 0 or (wd == 5 and age == 1) or (wd == 6 and age == 2):
                aligned.append((vd, latest[1]))
    return aligned


def get_dashboard() -> tuple[int, dict[str, Any]]:
    if _is_daemon_listening():
        status, body = _http_json("/api/portfolio", method="GET", timeout=5.0)
        if 200 <= status < 300 and isinstance(body, dict) and body.get("portfolio"):
            return 200, {**body, "source": "daemon", "daemonRunning": True, "canWrite": True}

    device_dir, export = _select_best_device_dir(_portfolio_project_dir())
    if device_dir is None or export is None:
        return 404, {"error": "未找到可读的 Portfolio 导出数据"}

    history, benchmarks, _ = _read_sqlite_history_and_benchmarks(device_dir)
    portfolio_obj = dict(export.get("portfolio") or {})
    holdings = [h for h in (portfolio_obj.get("holdings") or []) if isinstance(h, dict)]
    total_mv = float(portfolio_obj.get("totalValueCny") or 0.0)
    if total_mv <= 0:
        total_mv = sum(max(0.0, float(h.get("marketValueCny") or 0.0)) for h in holdings)
        portfolio_obj["totalValueCny"] = round(total_mv, 2)
    portfolio_obj["holdings"] = [
        {**h, "weightPct": round((mv / total_mv) * 100.0, 2) if (total_mv > 0 and (mv := float(h.get("marketValueCny") or 0.0)) > 0) else 0.0}
        for h in holdings
    ]
    stale_reasons = export.get("staleReasons") or []
    return 200, {
        "generatedAt": export.get("generatedAt"), "portfolio": portfolio_obj,
        "performance": export.get("performance") or {}, "history": history, "benchmarks": benchmarks,
        "sync": {
            "producer": export.get("producer"), "ledger": export.get("ledger") or {}, "market": export.get("market") or {},
            "devices": export.get("devices") or [], "stale": bool(export.get("stale", False)),
            "staleReasons": stale_reasons, "readOnly": "read_only_unsupported_data" in stale_reasons,
        },
        "source": "local_cache", "daemonRunning": False, "canWrite": _portfolio_binary() is not None,
    }


def get_comparison(ids: list[str]) -> tuple[int, Any]:
    clean_ids = [s.strip() for s in ids if s and s.strip()][:5]
    if _is_daemon_listening():
        qs = f"?ids={','.join(clean_ids)}" if clean_ids else ""
        status, body = _http_json(f"/api/comparison{qs}", method="GET", timeout=5.0)
        if 200 <= status < 300 and isinstance(body, list):
            return 200, body

    device_dir, _ = _select_best_device_dir(_portfolio_project_dir())
    if device_dir is None:
        return 200, []
    history, benchmarks, bm_quotes = _read_sqlite_history_and_benchmarks(device_dir)
    if not history:
        return 200, []

    bm_meta = {b["benchmarkId"]: b for b in benchmarks}
    aligned_bms: list[tuple[str, str, list[tuple[str, float]]]] = []
    for bid in clean_ids:
        if (meta := bm_meta.get(bid)) and (quotes := bm_quotes.get(bid)):
            aligned = _align_benchmark(history, quotes)
            if not aligned:
                return 200, []
            aligned_bms.append((bid, meta["name"], aligned))

    c_start = max([history[0]["valuationDate"], *(pts[0][0] for _, _, pts in aligned_bms)])
    c_end = min([history[-1]["valuationDate"], *(pts[-1][0] for _, _, pts in aligned_bms)])
    if c_start > c_end:
        return 200, []
    p_start = next((i for i, h in enumerate(history) if h["valuationDate"] >= c_start), None)
    p_end = next((i for i in range(len(history) - 1, -1, -1) if history[i]["valuationDate"] <= c_end), None)
    if p_start is None or p_end is None or p_start > p_end:
        return 200, []
    twr = _time_weighted_index(history[p_start : p_end + 1])
    if not twr:
        return 200, []

    port_pts = [{"date": d, "normalized": round(v, 4)} for d, v in twr]
    result: list[dict[str, Any]] = [{"seriesId": "portfolio", "name": "我的资产", "performance": _comparison_performance(port_pts), "points": port_pts}]
    for bid, name, pts in aligned_bms:
        sliced = [(d, v) for d, v in pts if c_start <= d <= c_end]
        if not sliced or sliced[0][1] <= 0:
            return 200, []
        base = sliced[0][1]
        norm_pts = [{"date": d, "normalized": round((v / base) * 100.0, 4)} for d, v in sliced]
        result.append({"seriesId": bid, "name": name, "performance": _comparison_performance(norm_pts), "points": norm_pts})
    return 200, result


def proxy_action(subpath: str, payload: dict[str, Any] | None = None, *, timeout: float = 45.0) -> tuple[int, Any]:
    if subpath not in {"/api/refresh", "/api/transactions", "/api/sells", "/api/grants", "/api/conflicts/resolve", "/api/events/void"}:
        return 404, {"error": f"不支持的 Portfolio 操作：{subpath}"}
    ok, err = _ensure_daemon_running()
    if not ok:
        if subpath == "/api/refresh" and (binary := _portfolio_binary()) is not None:
            try:
                res = subprocess.run([str(binary), "--project", str(_portfolio_project_dir()), "refresh"], cwd=str(_portfolio_project_dir()), capture_output=True, text=True, timeout=60)
                if res.returncode == 0:
                    _, dash = get_dashboard()
                    return 200, {"ok": True, "errors": [], "dashboard": dash}
                return 500, {"error": (res.stderr or res.stdout or "行情刷新失败").strip()[:240]}
            except Exception as exc:
                return 500, {"error": f"行情刷新异常：{exc}"}
        return 503, {"error": err or "本机 Portfolio 服务暂不可用"}
    return _http_json(subpath, method="POST", payload=payload if payload is not None else {}, timeout=timeout)
