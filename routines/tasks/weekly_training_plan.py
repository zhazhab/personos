#!/usr/bin/env python3
"""Weekly Combined Training Plan routine handler (Cycling × Strength × Fueling)."""
from __future__ import annotations

import json
import subprocess
import sys
from datetime import date, timedelta
from pathlib import Path
from typing import Any

from .. import scheduler
from . import body_common as bc

_MANIFEST_KIND_CN = {"vo2": "VO₂max 30/15", "easy": "轻松 Z2", "seiler_4x8": "Seiler 4×8", "endurance": "纯 Z2 长骑", "deload_intensity": "减量 Seiler 2×8", "opener": "测前激活", "test": "CP20 复测（18m 热身）"}
_STRENGTH_KIND_BY_WD = {0: "deadlift", 1: "bench", 2: "squat", 4: "pull"}


def _assess_opening_posture(bundle: dict[str, Any], ref_date: date, target_mon: date, cyc_week: int, str_week: int) -> dict[str, Any]:
    snap, policy = bundle["snapshot"], bundle["policy"]
    sigs, cyc = (snap.get("readiness") or {}).get("signals") or {}, snap.get("cycling") or {}
    sth, rth = policy.get("strength_recovery_thresholds") or {}, policy.get("readiness_thresholds") or {}
    heavy_tss, poor_tss, heavy_hrs = float(sth.get("heavy_ride_tss", 250)), float(sth.get("heavy_ride_poor_tss", 320)), float(sth.get("heavy_ride_hours", 4.0))
    tsb_poor, acwr_poor = float(sth.get("tsb_poor", -25.0)), float(sth.get("acwr_poor", 1.5))

    evidence, caution_flags = [], 0
    lookback_end = min(ref_date, target_mon - timedelta(days=1))
    heavy_rides = sorted(
        ({**act, "date": d_iso} for offset in range(7) for d_iso in [(lookback_end - timedelta(days=offset)).isoformat()]
         for act in bc.merged_cycling_activities_for_day(bundle, d_iso)
         if float(act.get("tss") or 0) >= heavy_tss or float(act.get("duration_hours") or 0) >= heavy_hrs),
        key=lambda r: float(r.get("tss") or 0), reverse=True,
    )
    if heavy_rides:
        top = heavy_rides[0]
        tss, hrs, dec = float(top.get("tss") or 0), float(top.get("duration_hours") or 0), top.get("decoupling")
        severe = tss >= poor_tss or (tss >= heavy_tss and hrs >= 5.0)
        evidence.append(f"近 7 天{'高负荷长骑' if severe else '长骑负荷偏高'}：{top['date'][5:]} {hrs:.2f}h / {tss:.0f} TSS{f'，解耦 {float(dec):.1f}%' if dec is not None else ''}{'（触发下肢减载保护）' if severe else ''}")
        caution_flags += 2 if severe else 1

    hrv_base = (sigs.get("hrv") or {}).get("baseline_28d")
    latest_hrv = next(
        ((d_iso, float(v)) for lag in range(4) for d_iso in [(ref_date - timedelta(days=lag)).isoformat()]
         for h in [(bundle["days_by_date"].get(d_iso) or {}).get("health") or {}]
         for v in [h.get("hrv_sdnn_overnight") if h.get("hrv_sdnn_overnight") is not None else h.get("hrv_sdnn")] if v is not None),
        (None, None),
    )
    if latest_hrv[1] is not None and hrv_base:
        delta_pct = round((latest_hrv[1] - float(hrv_base)) / float(hrv_base) * 100.0, 1)
        if delta_pct <= float(rth.get("hrv_red_pct", -20.0)):
            evidence.append(f"最新夜间 HRV 红灯（{latest_hrv[0][5:]}）：{latest_hrv[1]:.1f} ms（较 28d 基线 {delta_pct:.1f}%）")
            caution_flags += 2
        elif delta_pct <= float(rth.get("hrv_amber_pct", -12.0)):
            evidence.append(f"最新夜间 HRV 偏低（{latest_hrv[0][5:]}）：{latest_hrv[1]:.1f} ms（较 28d 基线 {delta_pct:.1f}%）")
            caution_flags += 1

    tsb, acwr = cyc.get("tsb"), cyc.get("acwr")
    if tsb is not None and float(tsb) <= tsb_poor:
        evidence.append(f"骑行 TSB = {float(tsb):.1f} ≤ {tsb_poor:g}（深疲劳）")
        caution_flags += 2
    if acwr is not None and float(acwr) >= acwr_poor:
        evidence.append(f"骑行 ACWR = {float(acwr):.2f} ≥ {acwr_poor:g}（急性负荷偏高）")
        caution_flags += 1

    manifest_week = [s for s in (bundle.get("plan_manifest") or {}).get("sessions") or [] if s.get("week") == cyc_week]
    planned_names = [str(w.get("name") or "") for d in bc.week_dates_iso(target_mon) for w in bundle["planned_cycling_by_date"].get(d) or []]
    is_test_week = any(s.get("kind") == "test" for s in manifest_week) or any("CP20" in n or "复测" in n for n in planned_names)
    is_deload_week = is_test_week or str_week in (4, 8) or any("减量" in str(s.get("kind") or "") for s in manifest_week) or any("减量" in n for n in planned_names)

    if is_deload_week:
        posture, posture_label = ("deload_test", "减量 + CP20 复测周") if is_test_week else ("deload", "同步减量恢复周")
    elif caution_flags >= 2 or (snap.get("strength_recovery_signal") or {}).get("status") == "poor":
        posture, posture_label = "cautious_open", "谨慎开周 · 周一二控载"
    else:
        posture, posture_label = "normal_push", "正常推进 · 按方案 1 执行"
    if not evidence:
        evidence.append(f"近 7 天未触及过载红线（TSB {bc.fmt_signed(tsb, 1)} / ACWR {bc.fmt_num(acwr, 2)} / HRV {bc.fmt_num(latest_hrv[1], 1, ' ms')}）")
    return {
        "posture": posture, "posture_label": posture_label, "is_deload_week": is_deload_week, "is_test_week": is_test_week,
        "strength_recovery": "poor" if posture == "cautious_open" else (snap.get("strength_recovery_signal") or {}).get("status", "ok"),
        "evidence": evidence, "heavy_rides": heavy_rides,
    }


def _pack_proposal(mode: str, label: str, str_week: int, prop: dict[str, Any], extra_notes: list[str] | None = None, require_pending: bool = True) -> dict[str, Any]:
    cmd = f"cd domains/body-tracing && python3 skills/strength-next-week/scripts/next_week.py apply --week {str_week} --confirm"
    lifts = prop.get("lifts") or []
    changes = [f"{l.get('template')}：{c}" for l in lifts for c in (l.get("changes") or [])]
    status = prop.get("status")
    has_pending = status == "pending" and (bool(prop.get("upserts")) or bool(changes))
    return {
        "mode": mode, "mode_label": label, "week": str_week, "proposal": prop, "status": status,
        "lifts": lifts, "changes": changes, "stages": prop.get("stages") or [], "questions": prop.get("questions") or [],
        "blockers": prop.get("blockers") or [], "notes": (prop.get("notes") or []) + (extra_notes or []),
        "apply_cmd": cmd if (has_pending if require_pending else status == "pending") else None,
    }


def _run_strength_propose(bundle: dict[str, Any], str_week: int, ref_date: date, allow_subprocess: bool, offline_only: bool, posture_info: dict[str, Any]) -> dict[str, Any]:
    body_root: Path = bundle["body_root"]
    if not (1 <= str_week <= 12):
        return {
            "mode": "out_of_cycle", "mode_label": f"第 {str_week} 周已超出 12 周力量周期", "week": str_week, "proposal": None,
            "lifts": [], "blockers": [], "notes": [], "apply_cmd": None,
            "questions": [f"第 {str_week} 周超出当前 12 周课表，请按 strength/docs/12周完整课表.md 商定下一周期定重。"],
        }

    script = body_root / "skills" / "strength-next-week" / "scripts" / "next_week.py"
    proposal_path = body_root / "data" / "strength" / "next-week" / f"week-{str_week:02d}.json"
    propose_error: str | None = None
    if allow_subprocess and not offline_only and script.exists():
        cmd = [sys.executable, str(script), "propose", "--recovery", "auto", "--week", str(str_week), "--today", ref_date.isoformat()]
        try:
            proc = subprocess.run(cmd, cwd=str(body_root), capture_output=True, text=True, timeout=35, check=False)
            if proc.returncode == 0 and proposal_path.exists():
                return _pack_proposal("live_xunji_propose", "已联动训记生成精确模版草稿（未写回）", str_week, json.loads(proposal_path.read_text(encoding="utf-8")))
            lines = (proc.stderr or proc.stdout or "").strip().splitlines()
            propose_error = lines[-1] if lines else f"exit {proc.returncode}"
        except subprocess.TimeoutExpired:
            propose_error = "调用 next_week.py propose 超时（>35s）"
        except Exception as exc:
            propose_error = str(exc)

    existing = bc.read_json_safe(proposal_path)
    if isinstance(existing, dict) and existing.get("week") == str_week:
        return _pack_proposal("cached_proposal", "复用已同步的训记草案（离线/未重拉）", str_week, existing, [f"在线 propose 回退原因：{propose_error}"] if propose_error else [], require_pending=True)

    cur_sessions = [s for s in bundle["strength_sessions"] if s.get("week") == str_week]
    prev_sessions = {s["kind"]: s for s in bundle["strength_sessions"] if s.get("week") == str_week - 1}
    td_records = (bundle["training_data"].get("records") or {}) if isinstance(bundle["training_data"], dict) else {}
    rec_status, lifts, questions = posture_info["strength_recovery"], [], []
    notes = (
        [f"离线草案模式（未连训记 API：{propose_error}）；回个人 Mac 后可运行 `propose` 生成精确训记模版 diff。"] if propose_error
        else (["离线草案模式（跳过联网调用训记 API）；回个人 Mac 后可运行 `propose` 生成精确训记模版 diff。"] if offline_only else [])
    )

    for cs in cur_sessions:
        kind, ps = cs["kind"], prev_sessions.get(cs["kind"])
        prev_rec = td_records.get(ps["id"]) if ps else None
        main_ws = bc.main_work_sets(prev_rec)
        prev_w = main_ws[-1].get("weight") if main_ws else None
        prev_rpe = main_ws[-1].get("rpe") if main_ws else None
        last_summary = (
            f"{prev_rec.get('date', '')[5:]} {bc.fmt_num(prev_w, 1, 'kg')}×{len(main_ws)}组"
            + (f"（末组 RPE {prev_rpe:g}）" if prev_rpe is not None else "（未填 RPE）")
        ) if main_ws and isinstance(prev_rec, dict) else "本地无上周确认记录"

        items_out = []
        for ex in cs.get("exercises") or []:
            w, sets = ex.get("weight"), ex.get("sets")
            if cs.get("deload"):
                reason = "同步减量周：按课表降量保动作质量，严控 RPE ≤6"
            elif rec_status == "poor" and kind != "bench" and ex.get("role") == "main":
                w, reason = (prev_w, f"开周恢复信号偏低（poor），下肢主项冻结加重，维持 {bc.fmt_num(prev_w, 1, 'kg')}") if prev_w is not None else (w, "开周恢复信号偏低（poor），下肢主项不硬追加重（可维持上周重量或减 1 组）")
            elif ex.get("variant") == "leg_extension" and sets == 3 and rec_status != "ok":
                sets, reason = 2, "加组条件为周六长骑恢复正常，当前恢复未达标先做 2 组"
                questions.append("周六长骑后大腿恢复正常吗？恢复充分可将腿屈伸加至 3 组。")
            elif ex.get("role") == "main" and prev_w is None:
                reason = "未读到上周实绩，暂按 12 周课表基准预排（补同步训记后再确认定重）"
                questions.append(f"上周「{cs['title']}」实际重量与末组 RPE 是多少？")
            else:
                reason = "按 12 周课表标准推进（待个人 Mac 联网 propose 核对训记模版）"
            items_out.append({"name": ("回退 " if ex.get("role") == "backoff" else "") + str(ex.get("name") or ""), "weight": w, "sets": sets, "reps": ex.get("reps"), "rpe": ex.get("rpe"), "reason": reason})
        lifts.append({"kind": kind, "template": {"deadlift": "硬拉", "bench": "推", "squat": "蹲"}.get(kind, cs["title"]), "date": cs["date"], "transition": "减量" if cs.get("deload") else "常规推进", "items": items_out, "last": last_summary, "changes": []})

    return {
        "mode": "offline_draft", "mode_label": "本地规则推算草案（未连训记）", "week": str_week, "proposal": None,
        "lifts": lifts, "stages": [], "questions": list(dict.fromkeys(questions)), "blockers": [], "notes": notes, "status": "draft",
        "apply_cmd": f"cd domains/body-tracing && python3 skills/strength-next-week/scripts/next_week.py propose --recovery auto --week {str_week}",
    }


def _cycling_day_plan(bundle: dict[str, Any], day_iso: str, wd: int, blueprint: list[dict[str, Any]]) -> tuple[str, str]:
    if planned := bundle["planned_cycling_by_date"].get(day_iso):
        parts = [
            f"{nm}（{round(float(dur) * 60)}m）" if (dur := w.get("duration_hours")) and "min" not in nm.lower() and "m" not in nm else nm
            for w in planned for nm in [str(w.get("name") or w.get("type") or "计划骑行")]
        ]
        return " + ".join(parts), "Intervals.icu"
    for s in (bundle.get("plan_manifest") or {}).get("sessions") or []:
        if str(s.get("date") or "")[:10] == day_iso:
            lbl = _MANIFEST_KIND_CN.get(str(s.get("kind") or ""), str(s.get("kind") or "骑行"))
            return (f"W{s.get('week')} {lbl}（{s['minutes']}m）" if s.get("minutes") else lbl), "路线图 Manifest"
    return str((blueprint[wd] if wd < len(blueprint) else {}).get("cycling") or "休息"), "方案 1 蓝图"


def _strength_day_summary(wd: int, strength_draft: dict[str, Any], blueprint: list[dict[str, Any]], is_test: bool) -> str:
    if not (kind := _STRENGTH_KIND_BY_WD.get(wd)):
        return "休息"
    if is_test and kind == "squat":
        return "取消深蹲（CP20 复测周保双腿）"
    if kind == "pull":
        return "拉背 / 上肢辅助（严禁练下肢）"
    lift = next((l for l in strength_draft.get("lifts") or [] if l.get("kind") == kind), None)
    if not lift or not lift.get("items"):
        return str((blueprint[wd] if wd < len(blueprint) else {}).get("strength") or "休息")
    m = lift["items"][0]
    w_txt = f"{bc.fmt_kg(m.get('weight'))} " if m.get("weight") is not None else ""
    extra = f" + {len(lift['items']) - 1}项辅助" if len(lift["items"]) > 1 else ""
    return f"{m['name']} {w_txt}{m['sets']}×{m['reps']} @RPE {m['rpe']}{extra}{'（减半/控载）' if is_test and kind == 'deadlift' else ''}"


def _day_guardrail(wd: int, posture: str, is_test: bool, cyc_text: str) -> str:
    rules = {
        0: "⚠️ 周末高负荷/低 HRV：硬拉减半（1–2 组）或维持重量，优先补觉" if posture == "cautious_open" else ("复测周减量：硬拉减半留足余力" if is_test else "留 RIR 2–3，不力竭；保护周二晚间 VO₂max"),
        1: "⚠️ 晨起 RHR ≥+5 bpm 或热身腿沉则改 60m 轻松 Z2，不硬顶" if posture == "cautious_open" else "22:00 开骑 ≤65m，23:10 前完课留 60m 降温入睡",
        2: "不练深蹲，晚间轻松 Z2 保持腿感" if is_test else "深蹲锁定周三（距周六长骑 66–70h），末组 RPE ≤7",
        3: "测前轻激活，不攒疲劳；周五适当加碳水蓄糖" if is_test else "若周六已定户外大爬坡/强团骑，本课直接改 65–75m 轻松 Z2",
        4: "严禁下肢训练；只做拉背/上肢；为周六长骑/复测蓄糖",
        5: "🎯 18m 标准热身协议 + 测前 2–3h 早餐 ~100g 碳水；测试后更新 FTP" if (is_test or "CP20" in cyc_text) else "前晚睡眠 <6.0h 不开 ≥3h 长骑；骑中 85–100g/h 碳水 + 骑前后称重",
    }
    return rules.get(wd, "完整恢复日；周日晚自动复盘并生成下下周草案")


def _fmt_fuel(f: dict[str, Any]) -> str:
    txt = f"CHO {f['carb_g'][0]}–{f['carb_g'][1]}g / PRO {f['protein_g'][0]}–{f['protein_g'][1]}g" if (f.get("carb_g") and f.get("protein_g")) else f"{f['tier_label']}（无体重数据，未换算克数）"
    return txt + (f"（骑中 {f['on_bike_g_per_h'][0]}–{f['on_bike_g_per_h'][1]}g/h）" if f.get("on_bike_g_per_h") else "")


def run(context: dict[str, Any]) -> dict[str, Any]:
    personos_root, ref_date, params, sync_info = Path(context["personos_root"]), context["ref_date"], context.get("params") or {}, context.get("sync_info")
    target_mon, target_sun = scheduler.resolve_plan_week(ref_date, mode=str(params.get("target_week_mode") or "auto"), explicit_week_start=context.get("week_start"))
    bundle = bc.load_body_bundle(personos_root)
    snap, policy = bundle["snapshot"], bundle["policy"]
    blueprint, cyc_snap = policy.get("weekly_blueprint") or bc.DEFAULT_WEEKLY_BLUEPRINT, snap.get("cycling") or {}
    cyc_week, str_week, str_phase_label = bc.week_meta(bundle, target_mon)

    ftp, weight_kg = cyc_snap.get("ftp") or None, bc.latest_weight_kg(bundle)
    ftp_txt, weight_txt = (f"{ftp} W" if ftp else "— W（快照缺 FTP）"), (f"{weight_kg:.1f} kg" if weight_kg else "—（无称重记录）")
    posture_info = _assess_opening_posture(bundle, ref_date, target_mon, cyc_week, str_week)
    strength_draft = _run_strength_propose(bundle, str_week, ref_date, bool(params.get("run_strength_propose", True)), bool(context.get("offline_only", False)), posture_info)

    schedule_rows, cycling_sources = [], set()
    for i, d_iso in enumerate(bc.week_dates_iso(target_mon)):
        cyc_text, cyc_src = _cycling_day_plan(bundle, d_iso, i, blueprint)
        cycling_sources.add(cyc_src)
        str_text = _strength_day_summary(i, strength_draft, blueprint, posture_info["is_test_week"])
        schedule_rows.append({"date": d_iso, "day_cn": bc.WEEKDAY_CN[i], "strength": str_text, "cycling": cyc_text, "cycling_source": cyc_src,
                              "fueling": bc.compute_day_fueling(weight_kg, policy, cyc_text, str_text),
                              "guardrail": _day_guardrail(i, posture_info["posture"], posture_info["is_test_week"], cyc_text)})

    manifest, block_hint = bundle.get("plan_manifest") or {}, None
    if manifest.get("through"):
        try:
            end_d = date.fromisoformat(str(manifest["through"])[:10])
            if (end_d - target_sun).days <= 7:
                next_mon, next_w = (end_d + timedelta(days=1)).isoformat(), bc.cycling_week_number(end_d + timedelta(days=1), bundle["cycling_week1_monday"])
                gen_rel = f"data/cycling/{bundle['manifest_dir'].name}/generate_workouts.py" if bundle.get("manifest_dir") else "data/cycling/<generated-*>/generate_workouts.py"
                block_hint = f"当前骑行 Block（`{manifest.get('block')}`，至 `{manifest['through']}`）即将收官；CP20 复测出新 FTP 后可预览生成下一周期（Block A `ceiling`，从 `{next_mon}` W{next_w} 起）：\n`cd domains/body-tracing && python3 {gen_rel} --block ceiling --ftp <新FTP> --start {next_mon} --start-week {next_w} --no-preview`"
        except ValueError:
            pass

    confirmations = (["本周命中高压开周信号：是否确认周一硬拉减半/维持重量、周二 VO₂max 视热身腿感灵活改 Z2？"] if posture_info["posture"] == "cautious_open" else []) + (
        ["周六 CP20 复测安排是否不变？（测前 2–3h 早餐 ~100g 碳水，复测后可一键更新 FTP 并规划下周期）"]
        if posture_info["is_test_week"]
        else ["周六是否有计划户外长爬坡或强团骑？（若有，周四 Seiler 4×8 直接改为 65–75m 轻松 Z2）"]
    )
    confirmations += [q for q in strength_draft.get("questions") or [] if q not in confirmations]
    if strength_draft.get("status") == "pending" and strength_draft.get("apply_cmd"):
        confirmations.append("确认无误后在 PersonOS 点「确认并同步训记」，或手动执行下方写回命令。")
    elif strength_draft.get("status") == "no_change":
        confirmations.append("训记模版当前已与本周处方一致，确认计划即可定稿（无需写回训记）。")
    elif strength_draft.get("mode") == "offline_draft" and strength_draft.get("apply_cmd"):
        confirmations.append(f"回到个人 Mac 联网后执行一次 propose 生成精确训记 diff：`{strength_draft['apply_cmd']}`")

    changes: list[str] = []
    if strength_draft.get("lifts"):
        lift_rows = [[l.get("template") if idx == 0 else "", l.get("transition", "") if idx == 0 else "", f"{it['name']} {(bc.fmt_kg(it.get('weight')) + ' ') if it.get('weight') is not None else ''}{it['sets']}×{it['reps']} RPE {it['rpe']}", it.get("reason", "")] for l in strength_draft["lifts"] for idx, it in enumerate(l.get("items") or [])]
        changes = [f"{l.get('template')}：{c}" for l in strength_draft["lifts"] for c in l.get("changes") or []]
        str_body = (
            bc.md_table(["模版", "课表安排", "处方", "定重依据"], lift_rows)
            + bc.md_sub("上周力量实绩对照", [bc.md_kv(str(l.get("template")), l.get("last") or "未读到上周记录") for l in strength_draft["lifts"] if l.get("kind") != "pull"])
            + bc.md_sub("训记模版待写回改动（Diff）", bc.md_bullets(changes))
            + bc.md_sub("推拉辅助本周档位", bc.md_bullets(strength_draft.get("stages") or []))
        )
    else:
        str_body = ["- 当前周次无自动生成的力量主项处方。"]
    str_body += bc.md_sub("⚠️ 阻塞项（需先处理才能写入训记）", bc.md_bullets(strength_draft.get("blockers") or [])) + bc.md_sub("力量模块读取说明", bc.md_bullets(strength_draft.get("notes") or []))

    rth = policy.get("readiness_thresholds") or {}
    zone_rows = [[zn, rel, f"**{w}**"] for zn, rel, w in bc.ftp_zones(ftp)] or [["—", "快照缺少 FTP，未换算目标功率", "—"]]
    sec4_body = bc.md_table(["分区 / 课型", "相对强度", "目标功率"], zone_rows) + bc.md_sub("动态降级硬规则（来自 `config/policy.json`）", [
        bc.md_kv("RHR 警戒", f"晨起静息心率 ≥ 28d 均值 `+{rth.get('rhr_red_bpm', 5.0):g} bpm` → 高强度骑行改 45–60m Z2 或休息；下肢力量不加重。"),
        bc.md_kv("睡眠警戒", f"前晚睡眠 `< {rth.get('sleep_red_hours', 6.0):g} h` → 硬课降级 Z2，不启动 ≥3h 长骑。"),
        bc.md_kv("HRV / 腕温警戒", f"夜间 HRV ≤ `{rth.get('hrv_red_pct', -20.0):g}%` 或腕温 ≥ `+{rth.get('wrist_temp_amber_c', 0.4):g}°C` → 触发 `MODIFY / REST`。"),
        bc.md_kv("减脂护肌铁律", "热量缺口仅从非训练餐主食/油脂控出，**严禁削减骑行前/中/后碳水与每日 1.8–2.2 g/kg 蛋白**。"),
    ]) + bc.md_sub("下周期路线图衔接提示", [f"- {block_hint}"] if block_hint else [])

    coach_prompt = (
        f"请审阅我的下周联合训练计划草稿（{target_mon.isoformat()}–{target_sun.isoformat()}，骑行 W{cyc_week} / 力量第 {str_week} 周）：\n"
        f"- 开周定调：{posture_info['posture_label']}（依据：{'；'.join(posture_info['evidence'])}）\n"
        f"- 骑行基准：FTP {ftp_txt}（{bc.fmt_num(cyc_snap.get('wkg'), 2)} W/kg），TSB {bc.fmt_signed(cyc_snap.get('tsb'), 1)}，ACWR {bc.fmt_num(cyc_snap.get('acwr'), 2)}\n"
        f"- 力量方案模式：{strength_draft['mode_label']}\n- 待确认问题：{'；'.join(confirmations[:3])}\n"
        "请帮我检查周内高强度课与下肢力量的间距、确认是否需要微调具体重量/瓦数，确认后再告诉我最终执行命令。"
    )
    lines = [
        f"# 下周联合训练计划草稿 · {target_mon.isoformat()} 至 {target_sun.isoformat()}（骑行 W{cyc_week} / 力量第 {str_week} 周）", "",
        f"> **开周定调**：`{posture_info['posture_label']}` ｜ **力量阶段**：{str_phase_label}（{strength_draft['mode_label']}）｜ **安全声明**：只读草稿，尚未写回训记或 Intervals.icu",
        *bc.sync_quote_line(sync_info, f" ｜ **骑行排期源**：{' / '.join(sorted(cycling_sources))}"),
        *bc.md_section("一、开周恢复基线与定调依据", [*bc.md_bullets(posture_info["evidence"]), bc.md_kv("当前基线", f"FTP `{ftp_txt}`（{bc.fmt_num(cyc_snap.get('wkg'), 2)} W/kg）｜ 体重参考 `{weight_txt}` ｜ CTL `{bc.fmt_num(cyc_snap.get('ctl'), 1)}` / ATL `{bc.fmt_num(cyc_snap.get('atl'), 1)}` / TSB `{bc.fmt_signed(cyc_snap.get('tsb'), 1)}` / ACWR `{bc.fmt_num(cyc_snap.get('acwr'), 2)}`")]),
        *bc.md_section("二、周一至周日「骑行 × 力量 × 每日补给」联合课表", bc.md_table(["日期", "午间力量（方案 1）", "晚间 / 上午骑行", "每日碳水 / 蛋白目标", "跨项目防护与调控要点"], [[f"**{r['date'][5:]}（{r['day_cn']}）**", r["strength"], r["cycling"], _fmt_fuel(r["fueling"]), r["guardrail"]] for r in schedule_rows])),
        *bc.md_section(f"三、力量训练第 {str_week} 周定重明细（{strength_draft['mode_label']}）", str_body),
        *bc.md_section(f"四、骑行功率靶区（FTP = {ftp_txt}）与红黄灯动态调控", sec4_body),
        *bc.md_section("五、待你确认事项与安全写回命令", bc.md_bullets(confirmations, ordered=True) + (["", *bc.md_code(strength_draft["apply_cmd"], "sh")] if strength_draft.get("apply_cmd") else [])),
        *bc.md_section("六、AI 教练微调上下文（可直接复制）", bc.md_code(coach_prompt)), "",
    ]
    summary_line = f"目标 W{cyc_week} / 力量第 {str_week} 周（{target_mon.isoformat()[5:]}起）· 定调「{posture_info['posture_label']}」· {strength_draft['mode_label']}"
    proposal_status = str(strength_draft.get("status") or ("draft" if strength_draft.get("mode") == "offline_draft" else "unknown"))
    has_xunji_changes = proposal_status == "pending" and (bool((strength_draft.get("proposal") or {}).get("upserts")) or bool(changes))
    return {
        "title": f"下周联合训练计划（{target_mon.isoformat()[5:]}–{target_sun.isoformat()[5:]} · W{cyc_week}/力量W{str_week}）",
        "grade": "caution" if posture_info["posture"] == "cautious_open" else "strong",
        "grade_label": posture_info["posture_label"], "summary": summary_line, "awaiting_confirmation": True,
        "period": {"start": target_mon.isoformat(), "end": target_sun.isoformat(), "cycling_week": cyc_week, "strength_week": str_week},
        "confirmation": {
            "kind": "weekly_training_plan",
            "strength_week": str_week,
            "proposal_status": proposal_status,
            "has_xunji_changes": has_xunji_changes,
            "xunji_changes": changes[:12],
            "blockers": list(strength_draft.get("blockers") or [])[:6],
        },
        "kpis": [
            {"label": "开周定调", "value": posture_info["posture_label"], "sub": f"力量恢复{bc.recovery_label(posture_info['strength_recovery'])}"},
            {"label": "骑行周期", "value": f"W{cyc_week}", "sub": f"FTP {ftp_txt}"},
            {"label": "力量周期", "value": f"第 {str_week} 周", "sub": str_phase_label},
            {"label": "待确认项", "value": f"{len(confirmations)} 项", "sub": "草稿未写回外部平台"},
        ],
        "highlights": [f"{r['day_cn']}：{r['strength']} ｜ {r['cycling']}" for r in schedule_rows[:6]],
        "warnings": posture_info["evidence"][:3] + (["快照缺少 FTP：本次未换算功率靶区"] if not ftp else []) + (["没有可用的称重记录：本次未换算每日碳水/蛋白克数"] if not weight_kg else []),
        "actions": confirmations[:4], "apply_cmd": strength_draft.get("apply_cmd"), "coach_prompt": coach_prompt, "markdown": "\n".join(lines),
        "notify_title": f"PersonOS · 下周训练计划草稿（W{cyc_week}/力量W{str_week}）", "notify_body": f"{posture_info['posture_label']}，打开 PersonOS 审阅确认。",
    }
