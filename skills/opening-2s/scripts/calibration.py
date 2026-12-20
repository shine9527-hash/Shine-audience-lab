"""Layer 3 Traffic-Pool Sensitivity & Layer 4 Fixed-Strength Residual Bias Calibration (v0.7.0).

Pure Python stdlib (zero third-party dependencies).
Honest scope & guarantees (P0-1, P0-3):
  1. Decomposes 3-stage audience scenario sensitivity (target_pool / breakout_wide / cold_broad)
     into (a) pure simulated-seat weighting, (b) default atomic-prior assumption, and
     (c) blended hybrid result. Uses max - min span, direction, and an absolute-risk guard
     so high-risk (e.g. 90/90/90) or reversed (e.g. 65/45/20) triplets are never mislabeled
     as "pool_resilient".
  2. Bias adjustment uses ONLY prior settled records available before the prediction
     (delta_cand = clamp((n / (n + kappa)) * mean(actual - raw_pred), -15, +15)).
     This is a fixed-strength residual shrinkage adjustment — it MAY perform worse on new
     videos! The gate activates only when n >= 3 and walk-forward replay MAE beats raw MAE.
     When gate is off, actual_applied_delta_pp is strictly 0.0 and adopted_pct == raw_pct.
     When clamped at [5.0, 95.0], actual_applied_delta_pp equals adopted_pct - raw_pct.
  3. Historical best/worst anchor lookup is a descriptive reference only (NOT a fitted
     pairwise preference model).
"""
from __future__ import annotations

import math
import statistics

DEFAULT_KAPPA = 3.0
MAX_SHIFT_PP = 15.0
CORE_STAGES = (
    ("target_pool", "精准垂类池 (80/15/5)"),
    ("breakout_wide", "破圈均衡池 (50/35/15)"),
    ("cold_broad", "冷启泛流量池 (20/35/45)"),
)


def _extract_pt(scenarios: dict[str, list[float]] | None, key: str) -> float | None:
    if not scenarios or key not in scenarios:
        return None
    v = scenarios[key]
    if isinstance(v, (list, tuple)) and len(v) >= 2:
        return float(v[1])
    if type(v) in (int, float):
        return float(v)
    return None


def build_traffic_drift(
    scenarios: dict[str, list[float]],
    *,
    seats_only_scenarios: dict[str, list[float]] | None = None,
    atomic_only_scenarios: dict[str, list[float]] | None = None,
    atomic_weight: float = 0.70,
    seats_weight: float = 0.30,
) -> dict:
    """Summarize 3-stage audience scenario sensitivity and decompose assumption vs seat spread."""
    target = float(scenarios["target_pool"][1])
    mid = float(scenarios["breakout_wide"][1])
    cold = float(scenarios["cold_broad"][1])
    vals = (target, mid, cold)

    span = round(max(vals) - min(vals), 1)
    cold_minus_target = round(cold - target, 1)
    if cold_minus_target >= 1.0:
        direction = "rising_to_cold"
    elif cold_minus_target <= -1.0:
        direction = "reversed_to_cold"
    else:
        direction = "flat"

    seats_pts: dict[str, float] | None = None
    seats_span: float | None = None
    seats_gap: float | None = None
    if seats_only_scenarios:
        seats_pts = {k: round(_extract_pt(seats_only_scenarios, k) or 0.0, 2) for k in scenarios if k in seats_only_scenarios}
        s_t = _extract_pt(seats_only_scenarios, "target_pool")
        s_m = _extract_pt(seats_only_scenarios, "breakout_wide")
        s_c = _extract_pt(seats_only_scenarios, "cold_broad")
        if s_t is not None and s_m is not None and s_c is not None:
            seats_span = round(max(s_t, s_m, s_c) - min(s_t, s_m, s_c), 2)
            seats_gap = round(s_c - s_t, 2)

    atomic_pts: dict[str, float] | None = None
    atomic_gap: float | None = None
    if atomic_only_scenarios:
        atomic_pts = {k: round(_extract_pt(atomic_only_scenarios, k) or 0.0, 2) for k in scenarios if k in atomic_only_scenarios}
        a_t = _extract_pt(atomic_only_scenarios, "target_pool")
        a_c = _extract_pt(atomic_only_scenarios, "cold_broad")
        if a_t is not None and a_c is not None:
            atomic_gap = round(a_c - a_t, 2)

    # Guard 1: Absolute high-risk across all scenarios (e.g. 90/90/90) is NEVER "resilient"
    if min(vals) >= 65.0 or (max(vals) >= 75.0 and min(vals) >= 55.0):
        profile = "high_risk_all_pools"
        summary = (
            f"全情景高风险（精准 {target:.1f}% / 破圈 {mid:.1f}% / 冷启 {cold:.1f}%，跨度 {span:.1f} 点）："
            "三种假设受众构成下跳出均偏高，不属于低风险稳健开头。"
        )
    # Guard 2: Reversed direction (e.g. 65/45/20 — core pool risk higher than cold pool!)
    elif cold_minus_target <= -1.0:
        profile = "reversed_drift"
        summary = (
            f"反向变化（精准 {target:.1f}% → 破圈 {mid:.1f}% → 冷启 {cold:.1f}%，冷启减精准 {cold_minus_target:+.1f} 点）："
            "当前设置下核心/熟悉受众流失高于陌生人（常见于同类疲劳假设）。"
        )
    # Guard 3: Prior-only drift (all simulated seats gave flat/identical risks!)
    elif seats_span is not None and seats_span < 0.5 and span >= 1.0:
        profile = "prior_only_drift"
        summary = (
            f"当前设置假定陌生人更易走，本片模拟席位未提供额外跨情景支持"
            f"（纯席位跨度 {seats_span:.1f} 点，混合后冷启减精准 {cold_minus_target:+.1f} 点几乎全部来自公式默认先验）。"
        )
    elif span >= 14.0:
        profile = "cold_fragile"
        summary = (
            f"跨情景落差较大（{cold_minus_target:+.1f} 点，精准 {target:.1f}% → 破圈 {mid:.1f}% → 冷启 {cold:.1f}%）："
            "属假设配比敏感度，不代表平台实际分发构成。"
        )
    elif span >= 8.0:
        profile = "moderate_drift"
        summary = (
            f"跨情景波动 {cold_minus_target:+.1f} 点（精准 {target:.1f}% → 破圈 {mid:.1f}% → 冷启 {cold:.1f}%）："
            "含模拟席位差异与默认先验假设，请在下方展开「为什么是这个数」核对分项。"
        )
    else:
        profile = "low_spread"
        summary = (
            f"跨情景差值较小（跨度 {span:.1f} 点，精准 {target:.1f}% → 冷启 {cold:.1f}%）："
            "仅表示三种配比下估算接近，不代表绝对低风险或真实平台表现。"
        )

    out = {
        "schema": "traffic-drift-v2",
        "stages": [
            {"id": sid, "label": lbl, "pct": round(float(scenarios[sid][1]), 1)}
            for sid, lbl in CORE_STAGES
        ],
        "span_max_minus_min_pp": span,
        "drift_span_pp": cold_minus_target,
        "direction": direction,
        "min_pct": round(min(vals), 1),
        "max_pct": round(max(vals), 1),
        "profile": profile,
        "summary": summary,
        "hybrid_points": {k: round(float(v[1]), 1) for k, v in scenarios.items()},
    }
    if seats_pts is not None:
        out["seats_only_points"] = seats_pts
        out["seats_only_span_pp"] = seats_span
        out["seats_only_cold_minus_target_pp"] = seats_gap
    if atomic_pts is not None:
        out["atomic_prior_points"] = atomic_pts
        out["atomic_prior_cold_minus_target_pp"] = atomic_gap
    if seats_gap is not None and atomic_gap is not None:
        dec = {
            "atomic_weight": round(atomic_weight, 3),
            "seats_weight": round(seats_weight, 3),
            "atomic_prior_contrib_pp": round(atomic_weight * atomic_gap, 2),
            "seats_only_contrib_pp": round(seats_weight * seats_gap, 2),
            "hybrid_cold_minus_target_pp": cold_minus_target,
        }
        out["decomposition"] = dec
        if abs(atomic_weight - 0.70) < 1e-6 and abs(seats_weight - 0.30) < 1e-6:
            out["decomposition_70_30"] = dec
    return out


def empirical_bayes_calibrate(
    raw_pred_pct: float,
    prior_pairs: list[tuple[float, float]],
    *,
    kappa: float = DEFAULT_KAPPA,
    max_shift_pp: float = MAX_SHIFT_PP,
    scope_key: str | None = None,
) -> dict:
    """Fixed-strength residual bias shrinkage using ONLY prior settled (raw_pred, actual) pairs.

    Honest contract:
      - Uses only prior records available before the prediction (may perform worse on new clips!).
      - Gate requires n >= 3 AND always-try walk-forward replay MAE strictly < raw MAE.
      - `actual_applied_delta_pp` is ALWAYS `round(adopted_pct - raw_pct, 2)` (0.0 when gate off,
        and exact clamped delta when hitting [5.0, 95.0] bounds).
    """
    raw_r = round(float(raw_pred_pct), 1)
    clean: list[tuple[float, float]] = []
    for p, y in prior_pairs:
        if type(p) in (int, float) and type(y) in (int, float) and math.isfinite(p) and math.isfinite(y):
            clean.append((float(p), float(y)))
    n = len(clean)
    if n == 0:
        return {
            "n_prior": 0,
            "kappa": kappa,
            "shrinkage_weight": 0.0,
            "mean_residual_pp": 0.0,
            "candidate_delta_pp": 0.0,
            "applied_delta_pp": 0.0,
            "actual_applied_delta_pp": 0.0,
            "raw_pct": raw_r,
            "calibrated_pct": raw_r,
            "adopted_pct": raw_r,
            "causal_raw_mae_pp": None,
            "causal_cal_mae_pp": None,
            "replay_steps": 0,
            "gate_active": False,
            "recommended_mode": "zero_shot",
            "scope_key": scope_key,
            "status_note": "尚无同配置已结算 AI 历史；回填满 3 条满 24–25h 真实记录后才评估偏差修正。",
        }

    residuals = [y - p for p, y in clean]
    mean_res = statistics.fmean(residuals)
    weight = n / (n + float(kappa))
    cand_delta = max(-max_shift_pp, min(max_shift_pp, weight * mean_res))
    cal_pct = round(max(5.0, min(95.0, raw_r + cand_delta)), 1)

    # Walk-forward replay on prior settled pairs (each step t uses only 0..t-1, always-try candidate)
    wf_raw_ae: list[float] = []
    wf_cal_ae: list[float] = []
    for t in range(1, n):
        hist_res = [clean[j][1] - clean[j][0] for j in range(t)]
        w_t = t / (t + float(kappa))
        d_t = max(-max_shift_pp, min(max_shift_pp, w_t * statistics.fmean(hist_res)))
        p_t, y_t = clean[t]
        cal_t = max(5.0, min(95.0, p_t + d_t))
        wf_raw_ae.append(abs(p_t - y_t))
        wf_cal_ae.append(abs(cal_t - y_t))

    raw_mae = round(statistics.fmean(wf_raw_ae), 2) if wf_raw_ae else None
    cal_mae = round(statistics.fmean(wf_cal_ae), 2) if wf_cal_ae else None
    gate_active = bool(n >= 3 and raw_mae is not None and cal_mae is not None and cal_mae < raw_mae - 1e-6)

    adopted_pct = cal_pct if gate_active else raw_r
    actual_delta = round(adopted_pct - raw_r, 2)

    if gate_active:
        note = (
            f"已基于 {n} 条同配置历史启用偏差修正（实际偏移 {actual_delta:+.1f} 点，收缩权重 {int(round(weight * 100))}%；"
            f"过去 {len(wf_raw_ae)} 次试算 MAE {raw_mae:.2f} → {cal_mae:.2f} 点；仅使用当时已知成绩，新片仍可能变差）。"
        )
    elif n < 3:
        note = (
            f"已收集 {n}/3 条同配置 AI 回流（候选试算偏移 {cand_delta:+.1f} 点，当前未采用，实际偏移 0.0 点）。"
        )
    else:
        note = (
            f"已有 {n} 条同配置回流，但过去 {len(wf_raw_ae)} 次试算中修正 MAE（{cal_mae:.2f}）未优于原值（{raw_mae:.2f}），"
            "门控关闭，当前实际偏移 0.0 点。"
        )

    return {
        "n_prior": n,
        "kappa": kappa,
        "shrinkage_weight": round(weight, 3),
        "mean_residual_pp": round(mean_res, 2),
        "candidate_delta_pp": round(cand_delta, 2),
        "applied_delta_pp": actual_delta,
        "actual_applied_delta_pp": actual_delta,
        "raw_pct": raw_r,
        "calibrated_pct": cal_pct,
        "adopted_pct": adopted_pct,
        "causal_raw_mae_pp": raw_mae,
        "causal_cal_mae_pp": cal_mae,
        "replay_steps": len(wf_raw_ae),
        "gate_active": gate_active,
        "recommended_mode": "calibrated" if gate_active else "zero_shot",
        "scope_key": scope_key,
        "status_note": note,
    }


def adaptive_component_blend(
    atomic_pct: float,
    seats_pct: float,
    prior_triples: list[tuple[float, float, float]],
    *,
    default_w_atomic: float = 0.70,
    kappa: float = 5.0,
    min_n: int = 5,
    min_gain_pp: float = 0.10,
) -> dict:
    """Level-2 gated component weighting between atomic_prior and seats_only.

    Uses strictly prior same-scope settled triples `(atomic_raw, seats_raw, actual)`.
    Evaluates a small fixed weight grid, shrinks the winner toward `default_w_atomic`,
    and activates ONLY when `n >= min_n` AND causal walk-forward replay MAE beats
    the fixed 70/30 default by at least `min_gain_pp`.
    """
    grid = (0.30, 0.50, 0.70, 0.85, 1.00)
    a_now, s_now = float(atomic_pct), float(seats_pct)
    def_blend = round(default_w_atomic * a_now + (1.0 - default_w_atomic) * s_now, 2)
    clean: list[tuple[float, float, float]] = []
    for a, s, y in prior_triples:
        if all(type(v) in (int, float) and math.isfinite(v) for v in (a, s, y)):
            clean.append((float(a), float(s), float(y)))
    n = len(clean)
    if n < min_n:
        return {
            "n_prior": n,
            "min_n": min_n,
            "gate_active": False,
            "w_atomic": round(default_w_atomic, 3),
            "w_seats": round(1.0 - default_w_atomic, 3),
            "default_pct": def_blend,
            "adopted_pct": def_blend,
            "wf_default_mae_pp": None,
            "wf_adapted_mae_pp": None,
            "status_note": f"组件权重自适应待机（{n}/{min_n} 条同配置三元组，当前保持 70/30）。",
        }

    def _fit_w(rows: list[tuple[float, float, float]]) -> float:
        m = len(rows)
        if m == 0:
            return default_w_atomic
        best_w = min(
            grid,
            key=lambda w: (
                statistics.fmean(abs(w * a + (1.0 - w) * s - y) for a, s, y in rows),
                abs(w - default_w_atomic),
            ),
        )
        return (m * best_w + kappa * default_w_atomic) / (m + kappa)

    wf_def: list[float] = []
    wf_adp: list[float] = []
    causal_blended_pairs: list[tuple[float, float]] = []
    for t in range(n):
        at, st, yt = clean[t]
        wt = _fit_w(clean[:t]) if t >= 2 else default_w_atomic
        p_adp = wt * at + (1.0 - wt) * st
        causal_blended_pairs.append((round(p_adp, 4), yt))
        if t >= 2:
            wf_def.append(abs(default_w_atomic * at + (1.0 - default_w_atomic) * st - yt))
            wf_adp.append(abs(p_adp - yt))
    def_mae_raw = statistics.fmean(wf_def) if wf_def else None
    adp_mae_raw = statistics.fmean(wf_adp) if wf_adp else None
    def_mae = round(def_mae_raw, 2) if def_mae_raw is not None else None
    adp_mae = round(adp_mae_raw, 2) if adp_mae_raw is not None else None
    w_cand = _fit_w(clean)
    gate_active = bool(def_mae_raw is not None and adp_mae_raw is not None and adp_mae_raw <= def_mae_raw - min_gain_pp)
    w_use = round(w_cand if gate_active else default_w_atomic, 3)
    w_seats = round(1.0 - w_use, 3)
    adopted = round(w_use * a_now + w_seats * s_now, 2)
    note = (
        f"已基于 {n} 条历史启用自适应权重（原子 {int(round(w_use*100))}% / 席位 {int(round(w_seats*100))}%；"
        f"回放 MAE {def_mae:.2f} → {adp_mae:.2f} 点）。"
        if gate_active
        else f"已有 {n} 条历史，但自适应权重回放 MAE（{adp_mae:.2f}）未达到工程阈值（需比 70/30 的 {def_mae:.2f} 至少低 {min_gain_pp:.2f} 点；仅对比 {len(wf_adp)} 个前推步），保持默认权重。"
    )
    return {
        "n_prior": n,
        "min_n": min_n,
        "gate_active": gate_active,
        "w_atomic": w_use,
        "w_seats": w_seats,
        "candidate_w_atomic": round(w_cand, 3),
        "default_pct": def_blend,
        "adopted_pct": adopted,
        "wf_default_mae_pp": def_mae,
        "wf_adapted_mae_pp": adp_mae,
        "causal_blended_pairs": causal_blended_pairs,
        "status_note": note,
    }


def build_pairwise_anchors(settled_rows: list[dict]) -> dict | None:
    """Descriptive best/worst historical reference from settled ledger (NOT a fitted pairwise model)."""
    valid = [
        r for r in settled_rows
        if isinstance(r, dict) and type(r.get("actual_2s_pct")) in (int, float)
    ]
    if len(valid) < 2:
        return None
    best = min(valid, key=lambda r: float(r["actual_2s_pct"]))
    worst = max(valid, key=lambda r: float(r["actual_2s_pct"]))
    median_actual = round(statistics.median(float(r["actual_2s_pct"]) for r in valid), 1)
    return {
        "n_settled": len(valid),
        "note": "仅作同系列历史最好/最差实测参照，未拟合成对偏好模型。",
        "series_median_actual_pct": median_actual,
        "best_anchor": {
            "card": best.get("card", "")[:12],
            "actual_2s_pct": round(float(best["actual_2s_pct"]), 1),
            "semantic_pct": best.get("semantic_pct"),
        },
        "worst_anchor": {
            "card": worst.get("card", "")[:12],
            "actual_2s_pct": round(float(worst["actual_2s_pct"]), 1),
            "semantic_pct": worst.get("semantic_pct"),
        },
    }


def progressive_validation_replay(
    records: list[dict],
    *,
    kappa: float = DEFAULT_KAPPA,
    max_shift_pp: float = MAX_SHIFT_PP,
    late_snapshot_simulated: bool = False,
) -> dict:
    """Delayed-feedback progressive validation (inspired by River, BSD-3-Clause; clean-room stdlib).

    Each record requires:
      - `id`: str
      - `locked_at`: ISO timestamp or comparable order key (prediction time)
      - `entered_at`: ISO timestamp or comparable order key (when true label arrived; None if still pending)
      - `raw_pred`: float (frozen zero-history prediction at lock time)
      - `actual`: float | None (native 2s jump, None if pending)
      - `recent5_at_lock`: optional float (frozen pre-publish recent-5 mean)
      - `raw_unshrunk`: optional float

    Strictly trains on records whose `entered_at < locked_at` (delayed feedback constraint).
    Freezes `(zero_shot, calibrated_candidate, adopted, recent5_at_lock)` simultaneously for every item.
    Historical replays using late snapshots are tagged separately (`late_snapshot_simulated=True`).
    """
    import datetime as _dt

    def _ts_key(val: object) -> tuple[int, float | str]:
        if isinstance(val, (int, float)) and not isinstance(val, bool) and math.isfinite(float(val)):
            return (0, float(val))
        s = str(val or "").strip()
        try:
            parsed = _dt.datetime.fromisoformat(s)
            if parsed.tzinfo is not None:
                return (1, parsed.astimezone(_dt.timezone.utc).timestamp())
            return (2, parsed.replace(tzinfo=_dt.timezone.utc).timestamp())
        except ValueError:
            return (3, s)

    domains: set[int] = set()
    for r in records:
        if r.get("locked_at") is not None:
            domains.add(_ts_key(r.get("locked_at"))[0])
        if r.get("entered_at") is not None:
            domains.add(_ts_key(r.get("entered_at"))[0])
    mixed_clocks = len(domains) > 1 or (3 in domains)
    inverted_ids: list[str] = []
    for r in records:
        ent = r.get("entered_at")
        if ent is not None and r.get("locked_at") is not None:
            ek = _ts_key(ent)
            lk = _ts_key(r.get("locked_at"))
            if ek[0] == lk[0] and ek < lk:
                inverted_ids.append(str(r.get("id") or ""))

    ordered = sorted(records, key=lambda r: (_ts_key(r.get("locked_at")), str(r.get("id") or "")))
    rows: list[dict] = []
    ae_raw: list[float] = []
    ae_adp: list[float] = []
    ae_cand: list[float] = []
    ae_r5_pairs: list[tuple[float, float]] = []
    gates_opened = 0

    for rec in ordered:
        rec_id = str(rec.get("id") or "")
        lock_t = str(rec.get("locked_at") or "")
        lock_k = _ts_key(rec.get("locked_at"))
        # Strict causal arrival filter: only outcomes ALREADY entered strictly before lock_t!
        avail: list[tuple[float, float]] = []
        avail_r5: list[tuple[tuple[int, float | str], float]] = []
        if not mixed_clocks:
            for prev in ordered:
                if prev is rec:
                    continue
                prev_id = str(prev.get("id") or "")
                if rec_id and prev_id and prev_id == rec_id:
                    continue
                ent = prev.get("entered_at")
                act = prev.get("actual")
                rp = prev.get("raw_pred")
                if ent is None or prev.get("locked_at") is None:
                    continue
                ent_k = _ts_key(ent)
                prev_lock_k = _ts_key(prev.get("locked_at"))
                if ent_k[0] != lock_k[0] or prev_lock_k[0] != lock_k[0]:
                    continue
                if ent_k < prev_lock_k:
                    continue
                if (
                    ent_k < lock_k
                    and type(act) in (int, float)
                    and type(rp) in (int, float)
                    and math.isfinite(float(act))
                    and math.isfinite(float(rp))
                ):
                    avail.append((float(rp), float(act)))
                    avail_r5.append((prev_lock_k, float(act)))
        raw_p = round(float(rec["raw_pred"]), 2)
        cal = empirical_bayes_calibrate(raw_p, avail, kappa=kappa, max_shift_pp=max_shift_pp)
        if cal["gate_active"]:
            gates_opened += 1
        r5 = rec.get("recent5_at_lock")
        if r5 is None and len(avail_r5) >= 5:
            avail_r5.sort(key=lambda x: x[0])
            r5 = round(statistics.fmean(v for _, v in avail_r5[-5:]), 2)
        y = rec.get("actual")
        y_ok = type(y) in (int, float) and math.isfinite(float(y))
        err_raw = round(abs(raw_p - float(y)), 3) if y_ok else None
        err_cand = round(abs(float(cal["calibrated_pct"]) - float(y)), 3) if y_ok else None
        err_adp = round(abs(float(cal["adopted_pct"]) - float(y)), 3) if y_ok else None
        if y_ok:
            ae_raw.append(abs(raw_p - float(y)))
            ae_cand.append(abs(float(cal["calibrated_pct"]) - float(y)))
            ae_adp.append(abs(float(cal["adopted_pct"]) - float(y)))
            if r5 is not None and type(r5) in (int, float) and math.isfinite(float(r5)):
                ae_r5_pairs.append((abs(float(cal["adopted_pct"]) - float(y)), abs(float(r5) - float(y))))
        rows.append({
            "id": str(rec.get("id") or ""),
            "locked_at": lock_t,
            "entered_at": rec.get("entered_at"),
            "n_available_at_lock": len(avail),
            "zero_shot_pct": raw_p,
            "calibrated_candidate_pct": cal["calibrated_pct"],
            "adopted_pct": cal["adopted_pct"],
            "gate_active": bool(cal["gate_active"]),
            "actual_applied_delta_pp": cal["actual_applied_delta_pp"],
            "recent5_at_lock_pct": round(float(r5), 2) if r5 is not None else None,
            "actual_pct": round(float(y), 2) if y_ok else None,
            "err_zero_shot_pp": err_raw,
            "err_candidate_pp": err_cand,
            "err_adopted_pp": err_adp,
        })

    if mixed_clocks:
        eval_mode = "invalid_mixed_clocks"
    elif inverted_ids:
        eval_mode = "invalid_inverted_timestamps"
    elif late_snapshot_simulated:
        eval_mode = "late_snapshot_simulated"
    else:
        eval_mode = "strict_delayed_arrival"

    return {
        "schema": "progressive-validation-v1",
        "evaluation_mode": eval_mode,
        "mixed_clocks_detected": mixed_clocks,
        "inverted_timestamp_ids": inverted_ids,
        "late_snapshot_simulated": bool(late_snapshot_simulated),
        "n_total": len(rows),
        "n_settled": len(ae_raw),
        "gates_opened": gates_opened,
        "zero_shot_mae_pp": round(statistics.fmean(ae_raw), 4) if ae_raw else None,
        "candidate_always_on_mae_pp": round(statistics.fmean(ae_cand), 4) if ae_cand else None,
        "adopted_gated_mae_pp": round(statistics.fmean(ae_adp), 4) if ae_adp else None,
        "recent5_comparable_n": len(ae_r5_pairs),
        "adopted_on_r5_mae_pp": round(statistics.fmean(a for a, _ in ae_r5_pairs), 4) if ae_r5_pairs else None,
        "recent5_mae_pp": round(statistics.fmean(b for _, b in ae_r5_pairs), 4) if ae_r5_pairs else None,
        "note": (
            "按发布时间模拟的晚期快照回放（单列，不等于严格 24–25h 实时延迟到账成绩）。"
            if late_snapshot_simulated
            else "严格渐进式延迟反馈验证：每条预测仅使用锁定时刻之前已到账的真实标签。"
        ),
        "rows": rows,
    }
