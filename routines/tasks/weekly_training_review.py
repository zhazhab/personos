#!/usr/bin/env python3
"""Weekly Training Review routine handler (Cycling × Strength × Health × Concurrent Interference)."""
from __future__ import annotations

from datetime import date, timedelta
from pathlib import Path
from typing import Any

from .. import scheduler
from . import body_common as bc


def _summarize_intervals(act: dict[str, Any], intervals_by_id: dict[str, dict[str, Any]]) -> str:
    summary = (intervals_by_id.get(str(act.get("id") or "")) or {}).get("interval_summary") or []
    return " / ".join(str(x) for x in summary[:3]) if summary else "—"


def _extract_strength_week_details(bundle: dict[str, Any], week_mon: date, strength_week: int) -> dict[str, Any]:
    week_dates = bc.week_dates_iso(week_mon)
    planned = [s for s in bundle["strength_sessions"] if s.get("week") == strength_week]
    td_records = (bundle["training_data"].get("records") or {}) if isinstance(bundle["training_data"], dict) else {}
    actual_sessions = [{"date": d, **item} for d in week_dates for item in (bundle["days_by_date"].get(d) or {}).get("strength") or []]

    planned_comparisons, missing_rpe_lifts = [], []
    for ps in planned:
        rec, main_ex = td_records.get(ps["id"]), (ps.get("exercises") or [{}])[0]
        plan_desc = f"{main_ex.get('name', ps['title'])} {bc.fmt_kg(main_ex.get('weight'))} {main_ex.get('sets')}×{main_ex.get('reps')} @RPE {main_ex.get('rpe')}"
        actual_desc, max_rpe, completed = "未记录", None, False
        if isinstance(rec, dict):
            if ws := bc.main_work_sets(rec, main_ex.get("variant")):
                completed = True
                rpes = [s.get("rpe") for s in ws if s.get("rpe") is not None]
                max_rpe, last_rpe = (max(rpes) if rpes else None), ws[-1].get("rpe")
                if last_rpe is None:
                    missing_rpe_lifts.append(ps["title"])
                rpe_txt = f"末组 RPE {last_rpe:g}" if last_rpe is not None else "未填 RPE"
                actual_desc = f"{rec.get('date', '')[5:]} {bc.fmt_num(ws[-1].get('weight'), 1, 'kg')} × {'/'.join(str(s.get('reps')) for s in ws)}（{rpe_txt}）"
        else:
            kw = {"deadlift": "硬拉", "bench": "卧推", "squat": "深蹲"}.get(ps["kind"], ps["title"])
            if matched := next((s for s in actual_sessions if kw in str(s.get("title") or "") or any(kw in str(l) for l in s.get("lifts") or [])), None):
                completed, max_rpe = True, matched.get("max_rpe")
                if max_rpe is None:
                    missing_rpe_lifts.append(ps["title"])
                actual_desc = f"{matched['date'][5:]} 训记缓存：{matched.get('working_sets', 0)} 组 / {bc.fmt_num(matched.get('volume_kg'), 0, ' kg')}（最高 RPE {bc.fmt_num(max_rpe, 1)}）"
        planned_comparisons.append({"kind": ps["kind"], "title": ps["title"], "plan_date": ps["date"], "plan_desc": plan_desc, "actual_desc": actual_desc, "completed": completed, "max_rpe": max_rpe})

    return {
        "strength_week": strength_week, "planned_count": len(planned), "actual_sessions": actual_sessions, "actual_count": len(actual_sessions),
        "total_working_sets": sum(int(s.get("working_sets") or 0) for s in actual_sessions),
        "total_volume_kg": round(sum(float(s.get("volume_kg") or 0.0) for s in actual_sessions), 1),
        "lower_sessions": [s for s in actual_sessions if s.get("lower_body")],
        "friday_lower_violation": any(s.get("date") == week_dates[4] and s.get("lower_body") for s in actual_sessions),
        "planned_comparisons": planned_comparisons, "missing_rpe_lifts": missing_rpe_lifts, "latest_xunji_date": bundle.get("latest_xunji_date"),
    }


def _extract_week_health(bundle: dict[str, Any], week_mon: date) -> dict[str, Any]:
    days, week_dates, prev_dates = bundle["days_by_date"], bc.week_dates_iso(week_mon), bc.week_dates_iso(week_mon - timedelta(days=7))
    sigs = (bundle["snapshot"].get("readiness") or {}).get("signals") or {}
    hrv_base_28d, rhr_base_28d, temp_base_28d = ((sigs.get(k) or {}).get("baseline_28d") for k in ("hrv", "rhr", "wrist_temp"))
    week_h, prev_h = [(days.get(d) or {}).get("health") or {} for d in week_dates], [(days.get(d) or {}).get("health") or {} for d in prev_dates]

    daily_rows, sleep_valid, sleep_outliers, short_sleep_days, temp_spikes = [], [], [], [], []
    for i, (d, h) in enumerate(zip(week_dates, week_h)):
        slp, stages, hrv_ov = h.get("sleep_hours"), h.get("sleep_stages") or {}, h.get("hrv_sdnn_overnight")
        if slp is not None:
            slpf = float(slp)
            if slpf < 2.5:
                sleep_outliers.append((d, slpf))
            else:
                sleep_valid.append(slpf)
                if slpf < 6.0:
                    short_sleep_days.append((d, slpf))
        if (temp := h.get("wrist_temp_c")) is not None and temp_base_28d is not None and (float(temp) - float(temp_base_28d)) >= 0.4:
            temp_spikes.append((d, round(float(temp) - float(temp_base_28d), 2)))
        daily_rows.append({"date": d, "weekday": bc.WEEKDAY_CN[i], "sleep_hours": slp, "deep_hours": stages.get("deep_hours"), "rem_hours": stages.get("rem_hours"),
                           "hrv": hrv_ov if hrv_ov is not None else h.get("hrv_sdnn"), "hrv_is_overnight": hrv_ov is not None,
                           "rhr": h.get("resting_hr"), "weight_kg": h.get("weight_kg"), "tdee_kcal": h.get("tdee_kcal")})

    wt_vals = [h["weight_kg"] for h in week_h if h.get("weight_kg") is not None]
    avg_wt, prev_avg_wt = bc.mean_or_none(wt_vals, 2), bc.mean_or_none([h.get("weight_kg") for h in prev_h], 2)
    end_hrv = daily_rows[-1]["hrv"] if daily_rows else None
    return {
        "daily_rows": daily_rows, "sleep_avg_valid_h": bc.mean_or_none(sleep_valid, 2),
        "prev_sleep_avg_h": bc.mean_or_none([float(h["sleep_hours"]) for h in prev_h if h.get("sleep_hours") is not None and float(h["sleep_hours"]) >= 2.5], 2),
        "sleep_outliers": sleep_outliers, "short_sleep_days": short_sleep_days,
        "hrv_avg": bc.mean_or_none([r["hrv"] for r in daily_rows], 1), "hrv_base_28d": hrv_base_28d, "end_day_hrv": end_hrv,
        "end_hrv_delta_pct": round((float(end_hrv) - float(hrv_base_28d)) / float(hrv_base_28d) * 100.0, 1) if (end_hrv is not None and hrv_base_28d) else None,
        "rhr_avg": bc.mean_or_none([h.get("resting_hr") for h in week_h], 1), "rhr_base_28d": rhr_base_28d,
        "weight_avg_kg": avg_wt, "weight_samples": len(wt_vals),
        "weight_delta_wow_kg": round(avg_wt - prev_avg_wt, 2) if (avg_wt is not None and prev_avg_wt is not None) else None,
        "body_fat_avg_pct": bc.mean_or_none([h.get("body_fat_pct") for h in week_h], 1),
        "lean_mass_avg_kg": bc.mean_or_none([h.get("lean_mass_kg") for h in week_h], 2),
        "tdee_avg_kcal": bc.mean_or_none([h.get("tdee_kcal") for h in week_h], 0),
        "steps_avg": bc.mean_or_none([h.get("steps") for h in week_h], 0), "temp_spikes": temp_spikes,
    }


def run(context: dict[str, Any]) -> dict[str, Any]:
    personos_root, ref_date, sync_info = Path(context["personos_root"]), context["ref_date"], context.get("sync_info")
    week_mon, week_sun = scheduler.resolve_review_week(ref_date, context.get("week_start"))
    week_dates, prev_dates = bc.week_dates_iso(week_mon), bc.week_dates_iso(week_mon - timedelta(days=7))
    bundle = bc.load_body_bundle(personos_root)
    snap, policy = bundle["snapshot"], bundle["policy"]
    cyc_week, str_week, str_phase_label = bc.week_meta(bundle, week_mon)

    # 1. Cycling aggregation
    week_rides = [{"date_iso": d, "weekday": bc.WEEKDAY_CN[i], **act} for i, d in enumerate(week_dates) for act in bc.merged_cycling_activities_for_day(bundle, d)]
    prev_srcs = [a for d in prev_dates for a in (bc.merged_cycling_activities_for_day(bundle, d) or [((bundle["days_by_date"].get(d) or {}).get("cycling") or {})])]
    prev_week_tss, prev_week_hours = sum(float(a.get("tss") or 0) for a in prev_srcs), sum(float(a.get("duration_hours") or 0) for a in prev_srcs)
    total_tss, total_hours, total_km, total_elev = (
        round(sum(float(a.get(k) or 0) for a in week_rides), d) for k, d in (("tss", 1), ("duration_hours", 2), ("distance_km", 1), ("elevation_m", 0))
    )

    manifest = bundle.get("plan_manifest") or {}
    planned_min = (manifest.get("weekly_minutes") or {}).get(str(cyc_week))
    planned_hours = round(float(planned_min) / 60.0, 2) if planned_min is not None else None
    manifest_week_sessions = [s for s in manifest.get("sessions") or [] if s.get("week") == cyc_week]

    pmc, cyc_snap = bundle["pmc_by_date"], snap.get("cycling") or {}
    pmc_end, pmc_start = next((pmc[d] for d in reversed(week_dates) if d in pmc), None), next((pmc[d] for d in week_dates if d in pmc), None)
    ctl_end, atl_end, tsb_end = ((pmc_end or {}).get(k) if pmc_end else cyc_snap.get(k) for k in ("ctl", "atl", "tsb"))
    ctl_delta = round(float(ctl_end) - float(pmc_start["ctl"]), 1) if (ctl_end is not None and pmc_start and pmc_start.get("ctl") is not None) else (round(float(cyc_snap["ramp_rate"]), 1) if cyc_snap.get("ramp_rate") is not None else None)
    acwr, ftp, wkg, seiler = cyc_snap.get("acwr"), cyc_snap.get("ftp"), cyc_snap.get("wkg"), cyc_snap.get("seiler_tid_28d") or {}

    sth = policy.get("strength_recovery_thresholds") or {}
    heavy_th, poor_th = float(sth.get("heavy_ride_tss", 250)), float(sth.get("heavy_ride_poor_tss", 320))
    biggest_ride = max(week_rides, key=lambda r: float(r.get("tss") or 0), default=None)
    high_drift = [r for r in week_rides if r.get("decoupling") is not None and float(r["decoupling"]) >= 5.0 and float(r.get("duration_hours") or 0) >= 1.2]

    # 2. Strength, Health & Concurrent Interference
    st, hl = _extract_strength_week_details(bundle, week_mon, str_week), _extract_week_health(bundle, week_mon)
    ct = snap.get("concurrent_trace") or {}
    interference = [ev for ev in ct.get("lower_body_interference") or [] if str(ev.get("date") or "")[:10] in set(week_dates)]
    cut_prot, milestones = ct.get("cut_protection") or {}, bc.extract_upcoming_milestones(bundle, ref_date)

    # 3. Verdict, Highlights, Risks & Actions
    highlights, risks, actions = [], [], []
    if week_rides:
        comp = f"（计划 {planned_hours:.1f}h，达成 {round(total_hours / planned_hours * 100)}%）" if planned_hours else ""
        highlights.append(f"骑行完成 **{len(week_rides)} 课 / {total_hours:.2f}h / {total_tss:.0f} TSS**{comp}，总爬升 {total_elev:.0f} m。")
    else:
        risks.append("本周未读到骑行记录（请核对 Intervals.icu 同步是否正常或本周为纯休整周）。")
    if seiler.get("classification"):
        highlights.append(f"28 天强度分布维持 **{bc.intensity_label(seiler['classification'])}**（Z1 {bc.fmt_num(seiler.get('z1_pct'), 0)}% / Z2 {bc.fmt_num(seiler.get('z2_pct'), 0)}% / Z3 {bc.fmt_num(seiler.get('z3_pct'), 0)}%，PI={bc.fmt_num(seiler.get('polarization_index'), 2)}）。")
    if st["actual_count"] > 0:
        highlights.append(f"力量记录 **{st['actual_count']} 课 / {st['total_working_sets']} 组有效组 / {st['total_volume_kg']:.0f} kg 总容量**。")
    else:
        risks.append(f"本周未读到力量训练记录（本地训记缓存最新至 `{st['latest_xunji_date'] or '未知'}`），请确认是否尚未在个人 Mac 同步训记或本周暂停力量。")
        actions.append("在个人 Mac 运行一次 `python3 domains/body-tracing/core/sync_all.py` 拉取上周训记并在主项补齐末组 RPE，再定下周力量重量。")
    if biggest_ride and float(biggest_ride.get("tss") or 0) >= heavy_th:
        btss, bdur, bdec = float(biggest_ride.get("tss") or 0), float(biggest_ride.get("duration_hours") or 0), biggest_ride.get("decoupling")
        risks.append(f"{biggest_ride['date_iso'][5:]}（{biggest_ride['weekday']}）出现{'高负荷超载' if btss >= poor_th else '大负荷长骑'}：**{bdur:.2f}h / {btss:.0f} TSS**{f'，解耦 **{float(bdec):.1f}%**' if bdec is not None else ''}。")
        actions.append(f"受 {biggest_ride['date_iso'][5:]} {btss:.0f} TSS 长骑累积疲劳影响，**下周一午间硬拉建议减半或冻结加重**，周二 VO₂max 热身若腿沉直接降级为 60m Z2。")
    if high_drift:
        r0 = high_drift[0]
        risks.append(f"长课有氧解耦偏高：{r0['date_iso'][5:]}「{r0.get('name')}」解耦 **{float(r0['decoupling']):.1f}%**（>5%），提示后程供能补给或前序下肢疲劳仍需控制。")
    if hl["end_hrv_delta_pct"] is not None and hl["end_hrv_delta_pct"] <= -20.0:
        risks.append(f"周日（{week_sun.isoformat()[5:]}）夜间 HRV 跌至 **{hl['end_day_hrv']:.1f} ms**（较 28 天均值 **{hl['end_hrv_delta_pct']:.1f}%**），处于红灯疲劳区。")
        actions.append("下周开周前 48h 优先保证 ≥7.5h 睡眠与碳水补给，待夜间 HRV 回到 28d 均值 -12% 以内再上高强度。")
    if hl["sleep_avg_valid_h"] is not None:
        if hl["sleep_avg_valid_h"] >= 7.5:
            highlights.append(f"有效日均睡眠 **{hl['sleep_avg_valid_h']:.2f}h**，已达 ≥7.5h 恢复目标。")
        elif hl["sleep_avg_valid_h"] < 7.0:
            risks.append(f"有效日均睡眠仅 **{hl['sleep_avg_valid_h']:.2f}h**（目标 ≥7.5h），晚间骑行仍需严格卡在 ≤65m 并留足 60m 睡前降温窗。")
            actions.append("下周工作日 22:00 骑行严格不加时，确保 23:15 前完课降温，把周均睡眠拉回 ≥7.5h。")
    if hl["sleep_outliers"]:
        risks.append(f"检测到异常短睡眠记录（<2.5h，疑似未完整佩戴手表）：{'、'.join(f'{d[5:]}({h:.2f}h)' for d, h in hl['sleep_outliers'])}，计算有效均长时已自动剔除。")
    if st["friday_lower_violation"]:
        risks.append("本周五出现了下肢力量记录，违反「周五不练腿、给周六长骑留 66–70h 恢复」约束。")
        actions.append("下周务必把深蹲锁定在周三午间，周五只做拉背/上肢。")
    if st["missing_rpe_lifts"]:
        actions.append(f"补记上周主项末组 RPE（缺失：{'、'.join(st['missing_rpe_lifts'])}），确保下周力量定重准确。")
    if hl["weight_samples"] < 3:
        actions.append(f"本周仅记录 {hl['weight_samples']} 次体重（规范 ≥3 次/周），下周保持晨起排空后称重跟踪周均值。")
    elif cut_prot.get("status") == "watch_lean_mass":
        risks.append(f"30 天瘦体重变化 {bc.fmt_signed(cut_prot.get('lean_mass_delta_30d_kg'), 2, ' kg')} 触发护肌预警，请勿削减训练餐碳水与蛋白。")
    if milestones and milestones[0]["days_left"] >= 0:
        m0 = milestones[0]
        actions.append(f"里程碑提醒：距 **{m0['label']}（{m0['date']}）** 还有 **{m0['days_left']} 天**，提前卡准减量周与睡眠节律。")
    if not actions:
        actions.append("本周负荷与恢复整体平衡，下周按方案 1 正常推进并继续盯紧睡眠 ≥7.5h 与长骑 85–100 g/h 碳水补给。")

    grade, grade_label = (
        ("caution", "高压需恢复") if (len(risks) >= 3 or (hl["end_hrv_delta_pct"] is not None and hl["end_hrv_delta_pct"] <= -20.0))
        else (("watch", "稳步推进 · 局部关注") if risks else ("strong", "节奏理想"))
    )

    # 4. Render Markdown report
    overview_rows = [
        ["**骑行总负荷**", f"**{len(week_rides)} 课 · {total_hours:.2f}h · {total_tss:.0f} TSS**", f"上上周 {prev_week_hours:.2f}h / {prev_week_tss:.0f} TSS" + (f"；计划 {planned_hours:.2f}h" if planned_hours else ""), f"距离 {total_km:.1f} km · 爬升 {total_elev:.0f} m"],
        ["**骑行体能 / 疲劳**", f"**CTL {bc.fmt_num(ctl_end, 1)} / ATL {bc.fmt_num(atl_end, 1)} / TSB {bc.fmt_signed(tsb_end, 1)}**", f"ACWR `{bc.fmt_num(acwr, 2)}`（{bc.acwr_label(cyc_snap.get('acwr_interpretation'))}）", f"周内 CTL 变化 {bc.fmt_signed(ctl_delta, 1)}；FTP **{ftp or '—'} W**（{bc.fmt_num(wkg, 2)} W/kg）"],
        ["**力量完成度**", f"**{st['actual_count']} 课 · {st['total_working_sets']} 组 · {st['total_volume_kg']:.0f} kg**", f"计划主项 {st['planned_count']} 课", f"训记最新缓存 `{st['latest_xunji_date'] or '—'}`"],
        ["**睡眠与自律神经**", f"**有效均睡 {bc.fmt_num(hl['sleep_avg_valid_h'], 2, 'h')} · 周均 HRV {bc.fmt_num(hl['hrv_avg'], 1, ' ms')}**", f"28d 基线 HRV {bc.fmt_num(hl['hrv_base_28d'], 1)} / RHR {bc.fmt_num(hl['rhr_base_28d'], 1)}", f"周日 HRV {bc.fmt_num(hl['end_day_hrv'], 1, ' ms')}（{bc.fmt_signed(hl['end_hrv_delta_pct'], 1, '%')}）；周均 RHR {bc.fmt_num(hl['rhr_avg'], 1, ' bpm')}"],
        ["**体成分与减脂护肌**", f"**周均体重 {bc.fmt_num(hl['weight_avg_kg'], 2, ' kg')}**（{hl['weight_samples']} 次称重）", f"目标 `{policy.get('target_weight_kg') or '—'} kg`", f"环比上周 {bc.fmt_signed(hl['weight_delta_wow_kg'], 2, ' kg')}；30d 瘦体重 {bc.fmt_signed(cut_prot.get('lean_mass_delta_30d_kg'), 2, ' kg')}"],
    ]
    ride_rows = [
        [f"{r['date_iso'][5:]}（{r['weekday']}）", r.get("name") or r.get("type"), bc.fmt_num(r.get("duration_hours"), 2, "h"), bc.fmt_num(r.get("tss"), 0),
         f"{bc.fmt_num(r.get('normalized_power'), 0)}/{bc.fmt_num(r.get('avg_power'), 0)}W", bc.fmt_num(r.get("avg_hr"), 0),
         bc.fmt_num(r.get("efficiency_factor") or r.get("ef"), 2),
         f"**{float(r['decoupling']):.1f}%**" if (r.get("decoupling") is not None and float(r["decoupling"]) >= 5.0) else bc.fmt_num(r.get("decoupling"), 1, "%"),
         bc.fmt_num(r.get("avg_cadence"), 0), _summarize_intervals(r, bundle["intervals_by_id"])]
        for r in week_rides
    ]
    sec2_body = (
        bc.md_table(["日期", "课程", "时长", "TSS", "NP / AvgP", "AvgHR", "EF", "解耦", "踏频", "主间歇摘要"], ride_rows, ["---", "---", "---:", "---:", "---", "---:", "---:", "---:", "---:", "---"])
        if ride_rows else ["- 本周无骑行活动记录。"]
    ) + (["", bc.md_kv(f"对照 W{cyc_week} 计划课表", f"计划 {len(manifest_week_sessions)} 课（总计 {planned_min} min），实际完成 {len(week_rides)} 课（{round(total_hours * 60)} min）。")] if manifest_week_sessions else [])

    e1rm = (snap.get("strength") or {}).get("latest_e1rm") or {}
    sec3_body = (
        bc.md_table(["主项", "计划日期", "课表处方", "本周实际执行"], [[r["title"], r["plan_date"][5:], r["plan_desc"], r["actual_desc"]] for r in st["planned_comparisons"]])
        if st["planned_comparisons"] else ["- 当前周次不在 12 周力量课表范围内。"]
    ) + (["", bc.md_kv("当前三大项估算 e1RM", " ｜ ".join(f"{k} `{bc.fmt_num(v.get('e1rm'), 1, ' kg')}`（{v.get('date', '')[5:]} {bc.fmt_num(v.get('weight'), 1)}kg×{v.get('reps')} @RPE {bc.fmt_num(v.get('rpe'), 1)}）" for k, v in e1rm.items()))] if e1rm else [])

    daily_rows_tbl = [
        [
            f"{dr['date'][5:]}（{dr['weekday']}）",
            bc.fmt_num(dr["sleep_hours"], 2, "h") + (f" ({bc.fmt_num(dr['deep_hours'], 1)}/{bc.fmt_num(dr['rem_hours'], 1)})" if (dr["deep_hours"] is not None or dr["rem_hours"] is not None) else "") + (" ⚠️" if dr["sleep_hours"] is not None and float(dr["sleep_hours"]) < 2.5 else ""),
            bc.fmt_num(dr["hrv"], 1), bc.fmt_num(dr["rhr"], 0), bc.fmt_num(dr["weight_kg"], 1, "kg"), bc.fmt_num(dr["tdee_kcal"], 0),
            "；".join([f"🚴 {r.get('name') or '骑行'}({bc.fmt_num(r.get('tss'), 0)} TSS)" for r in bc.merged_cycling_activities_for_day(bundle, dr["date"])] + [f"🏋️ {s.get('title') or '力量'}({s.get('working_sets', 0)}组)" for s in (bundle["days_by_date"].get(dr["date"]) or {}).get("strength") or []]) or "休息",
        ]
        for dr in hl["daily_rows"]
    ]
    sec4_body = bc.md_table(["日期", "睡眠（深/REM）", "HRV (ms)", "RHR", "体重", "TDEE", "当日训练"], daily_rows_tbl, ["---", "---", "---", "---", "---", "---:", "---"]) + bc.md_sub(
        "本周下肢力量 → 48h 骑行与 HRV 并发干扰追踪",
        [f"- **{ev.get('date', '')[5:]} {ev.get('title')}**（{bc.fmt_num(ev.get('volume_kg'), 0, ' kg')}，最高 RPE {bc.fmt_num(ev.get('max_rpe'), 1)}） → 次日 HRV `{bc.fmt_signed(ev.get('next_day_hrv_change_pct'), 1, '%')}`；后续："
         + ("；".join(f"+{r.get('day_offset')}d {r.get('name')}（{bc.fmt_num(r.get('tss'), 0)} TSS，解耦 {bc.fmt_num(r.get('decoupling'), 1, '%')}）" for r in ev.get("next_48h_rides") or []) or "48h 内无骑行")
         for ev in interference],
    )

    goal_progress = bc.load_goal_progress(personos_root, bundle, week_sun)
    goal_lines = [
        f"- **{it['title']}** {it['value_text']} / {it['target_text']}：{it['summary']}" + (f"（{extra}）" if (extra := "；".join(x for x in (it.get("detail"), it.get("nudge")) if x)) else "")
        for it in (goal_progress or {}).get("items") or []
    ]
    sec5_body = [*bc.md_sub("亮点", bc.md_bullets(highlights)), *bc.md_sub("风险与需修正项", bc.md_bullets(risks)), *bc.md_sub("长期目标进度", goal_lines), *bc.md_sub("下周优先动作", bc.md_bullets(actions, ordered=True))][1:]

    coach_prompt = (
        f"请结合以下我刚结束的一周（{week_mon.isoformat()}–{week_sun.isoformat()}，骑行 W{cyc_week} / 力量第 {str_week} 周）客观数据，按 body-tracing/SKILL.md 帮我做进一步诊断和微调：\n"
        f"- 骑行：{len(week_rides)} 课 / {total_hours:.2f}h / {total_tss:.0f} TSS（CTL {bc.fmt_num(ctl_end, 1)}, ATL {bc.fmt_num(atl_end, 1)}, TSB {bc.fmt_signed(tsb_end, 1)}, ACWR {bc.fmt_num(acwr, 2)}, FTP {ftp or '—'}W / {bc.fmt_num(wkg, 2)} W/kg）\n"
        f"- 力量：本周实录 {st['actual_count']} 课 / {st['total_working_sets']} 组（训记缓存至 {st['latest_xunji_date'] or '未知'}）\n"
        f"- 恢复：有效均睡 {bc.fmt_num(hl['sleep_avg_valid_h'], 2, 'h')}，周均 HRV {bc.fmt_num(hl['hrv_avg'], 1)} ms（周日 {bc.fmt_num(hl['end_day_hrv'], 1)} ms / {bc.fmt_signed(hl['end_hrv_delta_pct'], 1, '%')}），周均 RHR {bc.fmt_num(hl['rhr_avg'], 1)} bpm，周均体重 {bc.fmt_num(hl['weight_avg_kg'], 2)} kg\n"
        f"- 主要风险：{'；'.join(risks) if risks else '无显著红灯'}\n" + (f"- 长期目标：{goal_progress['headline']}\n" if goal_progress else "")
        + "请问：下周我最应该优先调整哪一节课或哪项恢复策略？"
    )
    lines = [
        f"# 每周运动表现复盘 · {week_mon.isoformat()} 至 {week_sun.isoformat()}（骑行 W{cyc_week} / 力量第 {str_week} 周）", "",
        f"> **综合评定**：`{grade_label}` ｜ **阶段**：{str_phase_label} ｜ **数据截止**：`{snap.get('as_of_date') or '未知'}`（健康滞后 `{((snap.get('readiness') or {}).get('data_lag_days'))}` 天）",
        *bc.sync_quote_line(sync_info),
        *bc.md_section("一、核心指标一屏总览", bc.md_table(["维度", "本周实绩", "对照 / 基线", "说明"], overview_rows)),
        *bc.md_section("二、骑行逐课明细与质量评估（Intervals.icu）", sec2_body),
        *bc.md_section(f"三、力量训练完成度（第 {str_week} 周 · {str_phase_label}）", sec3_body),
        *bc.md_section("四、逐日恢复节奏与骑行×力量并发干扰", sec4_body),
        *bc.md_section("五、本周复盘结论与下周重点动作", sec5_body),
        *bc.md_section("六、AI 教练深聊上下文（可直接复制）", bc.md_code(coach_prompt)), "",
    ]
    summary_line = f"骑行 {len(week_rides)} 课/{total_hours:.1f}h/{total_tss:.0f} TSS · 力量 {st['actual_count']} 课 · 有效均睡 {bc.fmt_num(hl['sleep_avg_valid_h'], 2, 'h')} · 评定「{grade_label}」"
    return {
        "title": f"每周运动复盘（{week_mon.isoformat()[5:]}–{week_sun.isoformat()[5:]} · W{cyc_week}）",
        "grade": grade, "grade_label": grade_label, "summary": summary_line,
        "period": {"start": week_mon.isoformat(), "end": week_sun.isoformat(), "cycling_week": cyc_week, "strength_week": str_week},
        "kpis": [
            {"label": "骑行负荷", "value": f"{total_tss:.0f} TSS", "sub": f"{len(week_rides)} 课 · {total_hours:.1f}h"},
            {"label": "力量实录", "value": f"{st['actual_count']} 课", "sub": f"{st['total_working_sets']} 组有效组"},
            {"label": "有效均睡", "value": bc.fmt_num(hl["sleep_avg_valid_h"], 2, "h"), "sub": "目标 ≥7.5h"},
            {"label": "期末 HRV", "value": bc.fmt_num(hl["end_day_hrv"], 1, " ms"), "sub": bc.fmt_signed(hl["end_hrv_delta_pct"], 1, "% vs 28d")},
        ],
        "highlights": highlights[:3], "warnings": risks[:4], "actions": actions[:4],
        "coach_prompt": coach_prompt, "markdown": "\n".join(lines),
        "notify_title": f"PersonOS · 每周运动复盘（W{cyc_week}）", "notify_body": summary_line,
    }
