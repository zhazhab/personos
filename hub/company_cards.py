#!/usr/bin/env python3
"""Structured parser for llm-wiki company business cards & owner payback cards (mtime-cached)."""
from __future__ import annotations

import re
import threading
from datetime import date
from pathlib import Path
from typing import Any
from urllib.parse import quote

VERDICT_LABELS = {"good_business": "好生意", "cannot_judge": "看不懂", "not_good_business": "不是好生意", "bad_business": "不是好生意"}
VERDICT_ORDER = {"good_business": 0, "cannot_judge": 1, "not_good_business": 2, "bad_business": 2}
INTEGRITY_LABELS = {"pass": "诚信正常", "ok": "诚信正常", "clean": "诚信正常", "concern": "治理/诚信需关注", "fail": "诚信否决", "veto": "诚信否决"}
VERDICT_STATUS_LABELS = {"user_confirmed": "已确认", "confirmed": "已确认", "draft": "草稿 · 待确认"}
EXCLUSION_LABELS = {"pass": "排除线通过", "fail": "触发排除线", "excluded": "触发排除线", "watch": "排除线观察", "insufficient_history": "历史数据不足", "partial": "部分受限"}

SECTOR_BY_SLUG = {
    "nvidia": "AI 与半导体", "taiwan-semiconductor-manufacturing": "AI 与半导体",
    "alphabet": "科技与平台", "apple": "科技与平台", "tencent-holdings": "科技与平台", "pdd-holdings": "科技与平台",
    "coca-cola": "消费与品牌", "kweichow-moutai": "消费与品牌", "pop-mart-international": "消费与品牌",
    "china-merchants-bank": "金融与综合", "berkshire-hathaway": "金融与综合", "cnooc-limited": "能源与资源",
}
SHORT_NAME_BY_SLUG = {
    "nvidia": "NVIDIA", "taiwan-semiconductor-manufacturing": "台积电", "alphabet": "Alphabet", "apple": "Apple",
    "tencent-holdings": "腾讯控股", "pdd-holdings": "拼多多", "coca-cola": "可口可乐", "kweichow-moutai": "贵州茅台",
    "pop-mart-international": "泡泡玛特", "china-merchants-bank": "招商银行", "berkshire-hathaway": "伯克希尔", "cnooc-limited": "中国海洋石油",
}

_RE_WIKI_ALIAS = re.compile(r"\[\[[^\]|]+\|([^\]]+)\]\]")
_RE_WIKI_PLAIN = re.compile(r"\[\[([^\]]+)\]\]")
_RE_EVIDENCE = re.compile(r"\s*证据：[^\n]+$")
_RE_SPACES = re.compile(r"[ \t]{2,}")
_RE_ITALIC = re.compile(r"(?<!\*)\*([^*]+)\*(?!\*)")
_RE_BULLET_BOLD = re.compile(r"^\*\*([^*]+)\*\*[：:]?\s*(.*)$")
_RE_FIVE_Q = re.compile(r"^\*\*(\d+)\.\s*([^*]+)\*\*\s*(.*)$")
_RE_TRIG_NUM = re.compile(r"^(\d+)\.\s+\*\*([^*]+)\*\*[：:]?\s*(.*)$")
_RE_LATEST_READ = re.compile(r"最新读数[：:]\s*([^\n]+)")
_RE_STRIP_READ = re.compile(r"\s*最新读数[：:][^\n]+")
_RE_ONE_LINER = re.compile(r"^一句话结论[：:]\s*")
_RE_DASH = re.compile(r"^-\s*")

_CARD_CACHE_LOCK = threading.Lock()
_CARD_CACHE: dict[tuple[str, bool], tuple[tuple[int, int, int, int], dict[str, Any]]] = {}


def clean_wikilinks(text: str) -> str:
    if not text:
        return ""
    s = _RE_WIKI_ALIAS.sub(r"\1", text)
    s = _RE_WIKI_PLAIN.sub(r"\1", s)
    s = _RE_EVIDENCE.sub("", s)
    return _RE_SPACES.sub(" ", s).strip()


def strip_md_emphasis(text: str) -> str:
    s = clean_wikilinks(text).replace("**", "").replace("__", "")
    return _RE_ITALIC.sub(r"\1", s).strip()


def infer_sector(slug: str, meta: dict[str, Any], body: str) -> str:
    if exp := str(meta.get("sector") or meta.get("industry") or meta.get("category") or "").strip():
        return exp
    if slug in SECTOR_BY_SLUG:
        return SECTOR_BY_SLUG[slug]
    low = f"{slug} {meta.get('company') or ''} {body[:600]}".lower()
    for sector, kws in (
        ("AI 与半导体", ("半导体", "芯片", "晶圆", "gpu", "semiconductor", "foundry")),
        ("金融与综合", ("银行", "保险", "金融", "bank", "insurance", "financial")),
        ("消费与品牌", ("饮料", "白酒", "潮玩", "消费", "食品", "retail", "beverage")),
        ("能源与资源", ("石油", "能源", "煤炭", "油气", "oil", "energy")),
        ("科技与平台", ("云", "互联网", "社交", "电商", "搜索", "软件", "平台", "iphone")),
    ):
        if any(k in low for k in kws):
            return sector
    return "其他行业"


def _split_h2_sections(body: str) -> dict[str, str]:
    sections: dict[str, str] = {}
    key, buf = "_intro", []
    for line in body.splitlines():
        if line.startswith("## "):
            sections[key] = "\n".join(buf).strip()
            key, buf = line[3:].strip(), []
        else:
            buf.append(line)
    sections[key] = "\n".join(buf).strip()
    return sections


def _find_section(sections: dict[str, str], prefix: str) -> str:
    return next((v for k, v in sections.items() if k == prefix or k.startswith(prefix)), "")


def _parse_bullets(text: str) -> list[dict[str, str]]:
    items: list[dict[str, str]] = []
    cur: dict[str, str] | None = None
    for raw in text.splitlines():
        s = raw.strip()
        if not s:
            continue
        if s.startswith("- "):
            c = s[2:].strip()
            m = _RE_BULLET_BOLD.match(c)
            cur = {"title": strip_md_emphasis(m.group(1)).rstrip("：:"), "detail": strip_md_emphasis(m.group(2))} if m else {"title": "", "detail": strip_md_emphasis(c)}
            items.append(cur)
        elif cur is not None and not s.startswith("#"):
            cur["detail"] = (cur["detail"] + " " + strip_md_emphasis(s)).strip()
    return items


def _parse_exclusion_table(text: str) -> list[dict[str, Any]]:
    lines = [ln.strip() for ln in text.splitlines() if ln.strip().startswith("|")]
    rows: list[dict[str, Any]] = []
    for ln in lines[2:]:
        cells = [strip_md_emphasis(c.strip()) for c in ln.strip("|").split("|")]
        if len(cells) < 5:
            continue
        name, thr, ten_y, rec, vc = cells[:5]
        failed = any(k in vc for k in ("是", "排除", "触发", "未过")) and not any(k in vc for k in ("不触发", "未触发", "否"))
        warn = ("警示" in name or "观察" in vc or "留意" in vc) and vc not in ("不触发", "否", "无")
        rows.append({"name": name, "threshold": thr, "ten_year": ten_y, "recent": rec, "verdict": vc, "status": "fail" if failed else ("warn" if warn else "pass")})
    return rows


def _parse_five_questions(text: str) -> list[dict[str, str]]:
    items: list[dict[str, str]] = []
    cur: dict[str, str] | None = None
    for raw in text.splitlines():
        s = raw.strip()
        if not s:
            continue
        if m := _RE_FIVE_Q.match(s):
            cur = {"index": m.group(1), "question": strip_md_emphasis(m.group(2)).rstrip("？?") + "？", "answer": strip_md_emphasis(m.group(3))}
            items.append(cur)
        elif cur is not None and (cl := strip_md_emphasis(_RE_DASH.sub("• ", s))):
            cur["answer"] = (cur["answer"] + ("\n" if cur["answer"] else "") + cl).strip()
    for it in items:
        p0 = it["answer"].split("\n", 1)[0]
        it["summary"] = p0[:140] + ("…" if len(p0) > 140 else "")
    return items


def _parse_triggers(text: str) -> dict[str, list[dict[str, str]]]:
    premise: list[dict[str, str]] = []
    falsification: list[dict[str, str]] = []
    bucket, cur = premise, None

    def flush() -> None:
        nonlocal cur
        if cur is None:
            return
        detail = cur["detail"]
        if m := _RE_LATEST_READ.search(detail):
            cur["latest_reading"] = m.group(1).strip().rstrip("。")
            detail = _RE_STRIP_READ.sub("", detail).strip()
        cur["detail"] = detail
        bucket.append(cur)
        cur = None

    for raw in text.splitlines():
        s = raw.strip()
        if not s:
            continue
        if s.startswith("### "):
            flush()
            bucket = falsification if ("终局" in s or "证伪" in s) else premise
        elif m := _RE_TRIG_NUM.match(s):
            flush()
            cur = {"title": strip_md_emphasis(m.group(2)).rstrip("：:"), "detail": strip_md_emphasis(m.group(3)), "latest_reading": ""}
        elif cur is not None and (cl := strip_md_emphasis(_RE_DASH.sub("", s))):
            cur["detail"] = (cur["detail"] + "\n" + cl).strip()
    flush()
    return {"premise": premise, "falsification": falsification}


def parse_payback_summary(payback_path: Path, parse_frontmatter_fn) -> dict[str, Any] | None:
    if not payback_path.exists():
        return None
    try:
        meta, _ = parse_frontmatter_fn(payback_path.read_text(encoding="utf-8"))
    except OSError:
        return None
    if not isinstance(meta, dict):
        return None

    def _f(k: str) -> float | None:
        try:
            return float(meta[k]) if meta.get(k) not in (None, "") else None
        except (TypeError, ValueError):
            return None

    def _rng(lo: float | None, hi: float | None, sfx: str = "") -> str | None:
        if lo is None and hi is None:
            return None
        if lo is not None and hi is not None:
            return f"{lo:.1f}{sfx}" if abs(lo - hi) < 1e-6 else f"{lo:.1f}–{hi:.1f}{sfx}"
        return f"{(lo if lo is not None else hi):.1f}{sfx}"

    cur = str(meta.get("reporting_currency") or "").upper()
    unit_raw = str(meta.get("amount_unit") or "")
    unit_cn = {"billion": "十亿", "million": "百万"}.get(unit_raw.lower(), unit_raw)
    sfx = f" {unit_cn} {cur}".rstrip()
    g_lo, g_hi = _f("growth_low"), _f("growth_high")
    g_text = None
    if g_lo is not None or g_hi is not None:
        lp, hp = round((g_lo or 0.0) * 100, 1), round((g_hi or 0.0) * 100, 1)
        g_text = f"{lp:.0f}%–{hp:.0f}%" if abs(lp - hp) >= 0.5 else f"{lp:.0f}%"
    return {
        "as_of": str(meta.get("card_as_of") or meta.get("updated") or ""),
        "currency": cur, "unit": unit_cn, "pricing_security_id": str(meta.get("pricing_security_id") or ""),
        "neutral_cash_range": _rng(_f("neutral_owner_cash_low"), _f("neutral_owner_cash_high"), sfx),
        "stress_cash_range": _rng(_f("stress_owner_cash_low"), _f("stress_owner_cash_high"), sfx),
        "growth_10y_range": g_text,
    }


def extract_one_liner(body: str) -> str:
    for ln in body.splitlines():
        s = ln.strip()
        if s.startswith("**一句话结论"):
            return _RE_ONE_LINER.sub("", strip_md_emphasis(s))
    for ln in body.splitlines():
        s = ln.strip()
        if s and not s.startswith(("#", "相关页面")):
            return strip_md_emphasis(s)[:180]
    return ""


def _parse_card_static(card_path: Path, parse_frontmatter_fn, include_full: bool) -> dict[str, Any]:
    payback_path = card_path.parent / "owner-payback-card.md"
    try:
        st_c = card_path.stat()
        st_p = payback_path.stat() if payback_path.exists() else None
        sig = (st_c.st_mtime_ns, st_c.st_size, st_p.st_mtime_ns if st_p else 0, st_p.st_size if st_p else 0)
    except OSError:
        sig = None
    cache_key = (str(card_path), include_full)
    if sig is not None:
        with _CARD_CACHE_LOCK:
            hit = _CARD_CACHE.get(cache_key)
            if hit is not None and hit[0] == sig:
                return hit[1]

    meta, body = parse_frontmatter_fn(card_path.read_text(encoding="utf-8"))
    slug = card_path.parent.name
    verdict = str(meta.get("verdict") or "unknown")
    rel_doc = f"20-wiki/investing/companies/{slug}/index.md"
    payback = parse_payback_summary(payback_path, parse_frontmatter_fn) if payback_path.exists() else None
    payback_rel = f"20-wiki/investing/companies/{slug}/owner-payback-card.md" if payback_path.exists() else None
    company_name = str(meta.get("company") or slug)
    display_name = SHORT_NAME_BY_SLUG.get(slug) or company_name
    excl_raw, integ_raw, vs_raw = str(meta.get("exclusion_result") or ""), str(meta.get("integrity_flag") or ""), str(meta.get("verdict_status") or "").strip()
    sections = _split_h2_sections(body)
    excl_rows = _parse_exclusion_table(_find_section(sections, "排除线"))
    triggers = _parse_triggers(_find_section(sections, "什么证据会改变判断"))
    pricing_sec_id = str((payback or {}).get("pricing_security_id") or "").strip()
    sec_ticker = pricing_sec_id.split("--")[1].strip().upper() if "--" in pricing_sec_id and len(pricing_sec_id.split("--")) >= 2 else ""

    summary: dict[str, Any] = {
        "slug": slug, "company": company_name, "display_name": display_name, "sector": infer_sector(slug, meta, body),
        "ticker": sec_ticker, "pricing_security_id": pricing_sec_id,
        "verdict": verdict, "verdict_label": VERDICT_LABELS.get(verdict, verdict), "verdict_order": VERDICT_ORDER.get(verdict, 9),
        "verdict_status": vs_raw, "verdict_status_label": VERDICT_STATUS_LABELS.get(vs_raw, vs_raw),
        "exclusion_result": excl_raw, "exclusion_label": EXCLUSION_LABELS.get(excl_raw, excl_raw or "未评估"),
        "integrity_flag": integ_raw, "integrity_label": INTEGRITY_LABELS.get(integ_raw, integ_raw or "正常"),
        "integrity_is_alert": integ_raw in ("concern", "fail", "veto"),
        "data_through": str(meta.get("data_through") or ""), "updated": str(meta.get("updated") or ""),
        "next_review": str(meta.get("next_review") or ""), "one_liner": extract_one_liner(body),
        "doc_path": rel_doc, "payback_doc_path": payback_rel, "has_payback_card": payback_rel is not None,
        "premise_count": len(triggers["premise"]), "falsification_count": len(triggers["falsification"]),
        "exclusion_pass_count": sum(1 for r in excl_rows if r["status"] == "pass"), "exclusion_total_count": len(excl_rows),
        "obsidian_uri": f"obsidian://open?vault=llm-wiki&file={quote(rel_doc)}",
    }
    if include_full:
        mgmt_sec = _find_section(sections, "管理层与股东")
        mgmt_intro = []
        for ln in mgmt_sec.splitlines():
            if ln.strip().startswith("- "):
                break
            if ln.strip():
                mgmt_intro.append(strip_md_emphasis(ln.strip()))
        summary.update({
            "payback": payback, "exclusion_rows": excl_rows, "triggers": triggers,
            "bad_business_check": _parse_bullets(_find_section(sections, "苦生意反证")),
            "business_breakdown": _parse_bullets(_find_section(sections, "整体与业务拆解")),
            "five_questions": _parse_five_questions(_find_section(sections, "五个问题")),
            "contradictions": _parse_bullets(_find_section(sections, "数字和故事矛盾吗")),
            "bear_case": strip_md_emphasis(_find_section(sections, "最强反方")),
            "management_summary": " ".join(mgmt_intro).strip(), "management_points": _parse_bullets(mgmt_sec),
        })
    if sig is not None:
        with _CARD_CACHE_LOCK:
            _CARD_CACHE[cache_key] = (sig, summary)
    return summary


def parse_company_card(
    card_path: Path,
    *,
    wiki_dir: Path,
    today: date,
    parse_frontmatter_fn,
    days_until_fn,
    held_identifiers: set[str] | None = None,
    include_full: bool = False,
) -> dict[str, Any]:
    del wiki_dir
    base = _parse_card_static(card_path, parse_frontmatter_fn, include_full)
    is_held = False
    if held_identifiers:
        cands = {base["slug"].lower(), base["company"].lower(), base["display_name"].lower()}
        if sec_id := base["pricing_security_id"].lower():
            cands.add(sec_id)
            if "--" in sec_id and len(sec_id.split("--")) >= 2:
                cands.add(sec_id.split("--")[1])
        is_held = any(c and c in held_identifiers for c in cands)
    return {**base, "is_held": is_held, "days_to_review": days_until_fn(base["next_review"], today)}
