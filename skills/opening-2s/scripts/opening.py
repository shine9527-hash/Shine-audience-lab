"""Local Douyin 2s estimator. Zero network in default mode."""
import argparse
import datetime as dt
import json
import math
import os
from pathlib import Path
import re
import secrets
import sqlite3
import statistics
import sys

_SCRIPT_DIR = str(Path(__file__).resolve().parent)
if _SCRIPT_DIR not in sys.path:
    # Ensure Windows Python embeddable runtimes (python3xx._pth / isolated mode) can import sibling modules
    sys.path.insert(0, _SCRIPT_DIR)

import baseline5 as b5
import calibration as cal_mod
from estimate import calibration, estimate
from media import digest, inspect_opening, source_hash
from version import VERSION

ROOT = Path(__file__).resolve().parent
PARAMS = (ROOT / "weights.json").read_bytes().replace(b"\r\n", b"\n")
MODEL = "local-v1-" + digest(PARAMS + b"".join(
    (ROOT / n).read_bytes().replace(b"\r\n", b"\n")
    for n in ("media.py", "estimate.py", "opening.py", "baseline5.py")))[:16]
WEIGHTS = json.loads(PARAMS)
WARNING = "实验预估，源自单个关系动画账号。跨账号精度未知。仅本机自报，数据库未加密，不能证明投放效果。"
VALID_REVOKE_REASONS = ("unpublished", "replaced_cut", "discarded")


def _valid_pct(val, label="百分数"):
    if type(val) not in (int, float) or not math.isfinite(val) or not (0.0 <= float(val) <= 100.0):
        raise ValueError(f"{label}须为 0 到 100 之间的有限数字")
    return round(float(val), 1)


def timestamp(text):
    t = dt.datetime.fromisoformat(text)
    if t.tzinfo is None:
        raise ValueError("时刻须含时区，如 +08:00")
    return t.astimezone(dt.timezone.utc)


def compact(obj):
    return json.dumps(obj, sort_keys=True, ensure_ascii=False, allow_nan=False, separators=(",", ":"))


def archive(conn, kind, data):
    payload = compact(data)
    token = digest(payload.encode())
    conn.execute("INSERT INTO log VALUES (?,?,?)", (token, kind, payload))
    return token


def _ensure_aux_tables(conn):
    conn.execute(
        "CREATE TABLE IF NOT EXISTS private_notes("
        "card TEXT PRIMARY KEY, series TEXT NOT NULL, hypothesis TEXT NOT NULL, updated_at TEXT NOT NULL)"
    )
    conn.execute(
        "CREATE TABLE IF NOT EXISTS first_guesses("
        "series TEXT NOT NULL, opening TEXT NOT NULL, has_guess INTEGER NOT NULL, "
        "guess REAL, locked_at TEXT NOT NULL, PRIMARY KEY(series, opening))"
    )
    conn.execute(
        "CREATE TABLE IF NOT EXISTS previews("
        "ticket TEXT PRIMARY KEY, series TEXT NOT NULL, source TEXT NOT NULL, opening TEXT NOT NULL, "
        "model TEXT NOT NULL, has_semantic INTEGER NOT NULL, created_at TEXT NOT NULL, "
        "payload TEXT NOT NULL, used_card TEXT)"
    )


def history_full(conn):
    cards, outcomes, revocations = {}, {}, {}
    for key, kind, saved in conn.execute("SELECT key,kind,payload FROM log ORDER BY rowid"):
        if digest(saved.encode()) != key:
            raise ValueError("本地记录逐条摘要校验失败")
        obj = json.loads(saved)
        if obj.get("kind") != kind:
            raise ValueError("本地记录类型不符")
        if kind == "prediction":
            cards[key] = obj
        elif kind == "result" and obj["card"] in cards and obj["card"] not in outcomes and obj["card"] not in revocations:
            outcomes[obj["card"]] = obj
        elif kind == "revocation" and obj["card"] in cards and obj["card"] not in outcomes and obj["card"] not in revocations:
            revocations[obj["card"]] = obj
        else:
            raise ValueError("缺少原始卡或记录重复")
    return cards, outcomes, revocations


def history(conn):
    cards, outcomes, _ = history_full(conn)
    return cards, outcomes


def _card_has_valid_model(c) -> bool:
    return isinstance(c, dict) and isinstance(c.get("model"), str) and bool(c["model"].strip())


def _eligible_outcome_items(cards, outcomes, series, now):
    """Return eligible (key, card, outcome) for current model ordered by publish time (P1-4)."""
    items = []
    for key, outcome in outcomes.items():
        c = cards[key]
        if (
            _card_has_valid_model(c)
            and c.get("series") == series
            and c.get("model") == MODEL
            and timestamp(outcome["captured"]) <= now
            and timestamp(outcome["entered"]) <= now
        ):
            items.append((key, c, outcome))
    items.sort(key=lambda it: (timestamp(it[2]["published"]), timestamp(it[2]["entered"]), it[0]))
    return items


def pool(cards, outcomes, series, now):
    return [(c, o["actual"]) for _, c, o in _eligible_outcome_items(cards, outcomes, series, now)]


def _recent5_settled_mean(cards, outcomes, series, now):
    """Arithmetic mean of the 5 most recent settled records ordered by publish time (all model versions in series)."""
    items = []
    for key, outcome in outcomes.items():
        c = cards[key]
        if (
            _card_has_valid_model(c)
            and c.get("series") == series
            and timestamp(outcome["captured"]) <= now
            and timestamp(outcome["entered"]) <= now
        ):
            items.append((timestamp(outcome["published"]), outcome["actual"]))
    if len(items) < 5:
        return None
    items.sort(key=lambda pair: pair[0], reverse=True)
    return round(statistics.fmean(y for _, y in items[:5]), 3)


def _freeze_baseline5(cards, outcomes, series, now, complete_release_history=False, release_registry=None):
    if release_registry is not None:
        reg = release_registry
    else:
        reg = []
        for key, outcome in outcomes.items():
            c = cards[key]
            if c["series"] != series:
                continue
            reg.append(
                dict(
                    series=series,
                    post=outcome["post"],
                    opening=c["opening"],
                    published=outcome["published"],
                    captured=outcome["captured"],
                    entered=outcome["entered"],
                    jump=outcome["actual"],
                    verified_native_organic_same_cut=True,
                )
            )
    return b5.freeze(reg, series, now.isoformat(), complete=bool(complete_release_history))


def _official_pct(card):
    """Single immutable official contesting forecast value for a card (P0-1)."""
    ofc = card.get("official_forecast") if isinstance(card.get("official_forecast"), dict) else None
    if ofc and ofc.get("official_pct") is not None:
        return float(ofc["official_pct"])
    return float(card["primary"])


def summarize(pairs):
    if not pairs:
        return None

    def error(k):
        return statistics.mean(abs(c[k] - y) for c, y in pairs)

    off_mae = statistics.mean(abs(_official_pct(c) - y) for c, y in pairs)
    loc_mae = error("primary")
    return {
        "raw": round(error("raw"), 4),
        "candidate": round(error("candidate"), 4),
        "median": round(error("median"), 4),
        "primary": round(off_mae, 4),
        "official": round(off_mae, 4),
        "local_primary": round(loc_mae, 4),
    }


def choose(pairs):
    # Compare frozen, paired, out-of-time forecasts only (ordered by publish time).
    recent = [p for p in pairs if p[0]["median"] is not None][-5:]
    e = summarize(recent)
    return "candidate" if len(recent) == 5 and e["candidate"] < min(e["raw"], e["median"]) else "raw"


def _resolve_first_guess(conn, series, opening_hash, requested_guess, now):
    """P0-A2: Freeze the first-reveal guess (or explicit None) per (series, opening)."""
    if series == "sample":
        return requested_guess, None, False
    _ensure_aux_tables(conn)
    row = conn.execute(
        "SELECT has_guess, guess FROM first_guesses WHERE series=? AND opening=?",
        (series, opening_hash),
    ).fetchone()
    if row is None:
        conn.execute(
            "INSERT INTO first_guesses(series, opening, has_guess, guess, locked_at) VALUES (?,?,?,?,?)",
            (series, opening_hash, 1 if requested_guess is not None else 0, requested_guess, now.isoformat()),
        )
        return requested_guess, None, False
    frozen_has, frozen_val = bool(row[0]), row[1]
    official = frozen_val if frozen_has else None
    practice = None
    if requested_guess is not None and requested_guess != official:
        practice = requested_guess
    return official, practice, True


def _validate_predict_preconditions(cards, obs, revs, series, evidence, preview=False, supersede=None):
    superseded_card = None
    if supersede:
        if preview:
            raise ValueError("预览模式不可执行改版换卡")
        old = cards.get(supersede)
        if not old or old["series"] != series:
            raise ValueError("要替换的旧卡不存在或不属于当前系列")
        if supersede in obs:
            raise ValueError("已结算的旧卡不可改版替换")
        if supersede in revs:
            raise ValueError("旧卡已撤销，无需重复替换")
        superseded_card = supersede

    if not preview:
        for k, c in cards.items():
            if k in revs or k == superseded_card:
                continue
            if c["source"] == evidence["source"] or c["opening"] == evidence["opening"]:
                raise ValueError("同文件或同开头已登记，禁止重复计分。如需改版请先撤销旧卡或使用改版换卡。原卡 " + k)
    return superseded_card


def _validate_semantic_contract(sem):
    """Verify semantic record consistency before persisting or locking an official ticket (37-A)."""
    if not isinstance(sem, dict):
        return
    smode = str(sem.get("scalar_mode") or "").strip()
    agg = str(sem.get("aggregation_source") or "").strip()
    if smode in ("atomic_shrunk", "atomic_raw"):
        if agg and not agg.startswith(("visionreward_atomic_shrunk", "visionreward_atomic_raw", "decision_atomic_")):
            raise ValueError(f"语义记录契约冲突：scalar_mode={smode} 但 aggregation_source={agg}")
        sw = sem.get("seats_scalar_weight")
        if sw is not None and float(sw) != 0.0:
            raise ValueError(f"语义记录契约冲突：{smode} 模式下 seats_scalar_weight 必须为 0，收到 {sw}")
    if agg.startswith(("visionreward_atomic_shrunk", "decision_atomic_shrunk")):
        anc_applied = bool((sem.get("anchor_grading") or {}).get("applied")) if isinstance(sem.get("anchor_grading"), dict) else False
        pct = sem.get("semantic_pct")
        if (not anc_applied) and pct is not None:
            fv = float(pct)
            if not (30.0 <= fv <= 40.0):
                raise ValueError(f"语义记录契约冲突：冷启收缩主票 {fv}% 超出 [30.0, 40.0] 范围")


def _clean_semantic_record(semantic, evidence):
    if not isinstance(semantic, dict):
        return None
    if semantic.get("source") != evidence["source"] or semantic.get("opening") != evidence["opening"]:
        raise ValueError("语义挑战者与当前母片不匹配")
    _validate_semantic_contract(semantic)
    rk_raw = semantic.get("recognized_known_work")
    rk_val = rk_raw if isinstance(rk_raw, bool) else None
    rec_checked = semantic.get("recognition_checked")
    rec_checked_val = rec_checked if isinstance(rec_checked, bool) else isinstance(rk_raw, bool)
    return dict(
        provider=semantic.get("provider", "gemini"),
        input_modality=semantic.get("input_modality", "video_audio_and_6_frames"),
        model=semantic.get("model"),
        requested_model=semantic.get("requested_model", semantic.get("model")),
        model_version=semantic.get("model_version"),
        preprocessing=semantic.get("preprocessing"),
        config_hash=semantic.get("config_hash"),
        calibration_scope_hash=semantic.get("calibration_scope_hash"),
        anchor_grading=semantic.get("anchor_grading") if isinstance(semantic.get("anchor_grading"), dict) else None,
        unanchored_semantic_pct=semantic.get("unanchored_semantic_pct"),
        use_dual_anchors=bool(semantic.get("use_dual_anchors")),
        anchor_count=int(semantic.get("anchor_count") or 0),
        memory_used=bool(semantic.get("memory_used")),
        memory_policy=semantic.get("memory_policy"),
        memory_digest=semantic.get("memory_digest"),
        memory_summary=str(semantic.get("memory_summary") or ""),
        decision_scorer_used=bool(semantic.get("decision_scorer_used")),
        scorer_provenance=semantic.get("scorer_provenance") if isinstance(semantic.get("scorer_provenance"), dict) else None,
        generator_provenance=semantic.get("generator_provenance") if isinstance(semantic.get("generator_provenance"), dict) else None,
        opening_media_sha256=semantic.get("opening_media_sha256"),
        request_manifest_sha256=semantic.get("request_manifest_sha256"),
        semantic_pct=_valid_pct(semantic.get("semantic_pct"), "语义估值"),
        semantic_band=semantic.get("semantic_band"),
        recognized_known_work=rk_val,
        recognition_checked=rec_checked_val,
        confidence=semantic.get("confidence"),
        viewer_impulse=semantic.get("viewer_impulse") or "",
        reading_differs=bool(semantic.get("reading_differs")),
        audience_preset=semantic.get("audience_preset", "target_pool"),
        audience_label=semantic.get("audience_label", ""),
        aggregation_source=semantic.get("aggregation_source", ""),
        protocol=semantic.get("protocol", "single_pass"),
        protocol_label=semantic.get("protocol_label", ""),
        seat_scale_mode=semantic.get("seat_scale_mode"),
        scalar_mode=semantic.get("scalar_mode"),
        seats_scalar_weight=semantic.get("seats_scalar_weight"),
        atomic_raw_pct=semantic.get("atomic_raw_pct"),
        atomic_shrunk_pct=semantic.get("atomic_shrunk_pct"),
        atomic_raw_scenario_points=semantic.get("atomic_raw_scenario_points") if isinstance(semantic.get("atomic_raw_scenario_points"), dict) else None,
        atomic_shrunk_scenario_points=semantic.get("atomic_shrunk_scenario_points") if isinstance(semantic.get("atomic_shrunk_scenario_points"), dict) else None,
        shrink_clipped=bool(semantic.get("shrink_clipped")) if semantic.get("shrink_clipped") is not None else False,
        band_is_confidence_interval=False,
        request_options=semantic.get("request_options") if isinstance(semantic.get("request_options"), dict) else None,
        provenance=semantic.get("provenance") if isinstance(semantic.get("provenance"), dict) else None,
        api_calls_count=int(semantic.get("api_calls_count") or 1),
        seats_generated=bool(semantic.get("seats_generated", bool(semantic.get("viewer_seats")))),
        seat_count=int(semantic.get("seat_count", len(semantic.get("viewer_seats") or []))),
        scenario_points=semantic.get("scenario_points") if isinstance(semantic.get("scenario_points"), dict) else {},
        unanchored_scenario_points=semantic.get("unanchored_scenario_points") if isinstance(semantic.get("unanchored_scenario_points"), dict) else None,
        scenarios=semantic.get("scenarios") if isinstance(semantic.get("scenarios"), dict) else {},
        traffic_drift=semantic.get("traffic_drift") if isinstance(semantic.get("traffic_drift"), dict) else None,
        math_breakdown=semantic.get("math_breakdown") if isinstance(semantic.get("math_breakdown"), dict) else None,
        atomic_signals=semantic.get("atomic_signals") if isinstance(semantic.get("atomic_signals"), dict) else None,
        perception_flags=semantic.get("perception_flags") if isinstance(semantic.get("perception_flags"), list) else [],
        serialized_request_sha256=semantic.get("serialized_request_sha256"),
        window1_media_sha256=semantic.get("window1_media_sha256"),
        window1_muted_media_sha256=semantic.get("window1_muted_media_sha256"),
        window1_locked_at=semantic.get("window1_locked_at"),
        window1_locked_seats=semantic.get("window1_locked_seats") if isinstance(semantic.get("window1_locked_seats"), list) else None,
        frame_actual_pts_s=semantic.get("frame_actual_pts_s") if isinstance(semantic.get("frame_actual_pts_s"), list) else None,
        endpoint_host=semantic.get("endpoint_host"),
        edit_decision=semantic.get("edit_decision", ""),
        focus_second_s=semantic.get("focus_second_s"),
        viewer_seats=semantic.get("viewer_seats") if isinstance(semantic.get("viewer_seats"), list) else [],
        seen_fact=semantic.get("seen_fact") or "",
        heard_fact=semantic.get("heard_fact") or "",
        viewer_evidence=semantic.get("viewer_evidence") or "",
        minimum_edit=semantic.get("minimum_edit") or "",
        possible_tradeoff=semantic.get("possible_tradeoff") or "",
    )


def _history_digest(cards, obs, series, now):
    # Recent five uses all versions, even when calibration only uses the current model.
    rows = sorted((k, v) for k, v in obs.items() if cards[k]["series"] == series
                  and timestamp(v["captured"]) <= now and timestamp(v["entered"]) <= now)
    return digest(compact(rows).encode())


def _load_preview(ticket, payload):
    nonce, _, checksum = ticket.partition(".")
    if not nonce or not secrets.compare_digest(checksum, digest((nonce + payload).encode())):
        raise ValueError("预览摘要不符或属于旧版，请重新预览")
    return json.loads(payload)


def _semantic_calibration_scope_key(series, sem):
    """Strict isolation scope for AI bias correction (P0-1 #3)."""
    if not isinstance(sem, dict):
        return None
    if sem.get("recognized_known_work") is True:
        return None
    ver = sem.get("model_version")
    if not isinstance(ver, str) or not ver.strip():
        return None
    scope = {
        "series": str(series),
        "metric": "douyin_2s_native_organic_24_25h",
        "provider": str(sem.get("provider") or ""),
        "model_version": ver.strip(),
        "preprocessing": str(sem.get("preprocessing") or ""),
        "aggregation_source": str(sem.get("aggregation_source") or ""),
        "audience_preset": str(sem.get("audience_preset") or "target_pool"),
        # Use anchor-agnostic calibration_scope_hash when present so updating dual anchors keeps 24h history!
        "config_hash": str(sem.get("calibration_scope_hash") or sem.get("config_hash") or ""),
        # 37-B: Strictly separate memory-assisted records from zero-shot records (even for legacy DB rows).
        "memory_used": bool(sem.get("memory_used")),
        "memory_policy": str(sem.get("memory_policy") or ""),
    }
    return digest(compact(scope).encode())[:20]


def _is_eligible_semantic_card(c, series, now, outcome):
    """Shared eligibility guard for AI calibration and opt-in error memory (38-A).

    Strictly requires exact current application MODEL fingerprint (missing/legacy skipped)
    so upgrading across versions never leaks old-version records into new AI tickets,
    while preserving legacy card reading, settlement, and recent-5 comparison.
    """
    if not isinstance(c, dict) or c.get("series") != series:
        return None
    if c.get("model") != MODEL:
        return None
    t_pub = timestamp(outcome["published"])
    t_cap = timestamp(outcome["captured"])
    t_ent = timestamp(outcome["entered"])
    if t_pub >= now or t_cap > now or t_ent > now:
        return None
    return t_pub, t_ent


def _collect_semantic_prior_triples(cards, obs, series, now, target_sem, target_opening):
    """Collect strictly prior same-scope (raw, actual) pairs and (atomic, seats, actual) triples."""
    scope_key = _semantic_calibration_scope_key(series, target_sem)
    if scope_key is None:
        return None, [], []
    items = []
    for key, outcome in obs.items():
        c = cards[key]
        ts_pair = _is_eligible_semantic_card(c, series, now, outcome)
        if ts_pair is None:
            continue
        t_pub, t_ent = ts_pair
        items.append((t_pub, t_ent, key, c, outcome))
    items.sort(key=lambda it: (it[0], it[1], it[2]))
    pairs = []
    triples = []
    seen_openings = {target_opening} if target_opening else set()
    for _, _, _, c, outcome in items:
        op_h = c.get("opening")
        if op_h and op_h in seen_openings:
            continue
        sem = c.get("semantic")
        if not isinstance(sem, dict) or sem.get("semantic_pct") is None:
            continue
        if _semantic_calibration_scope_key(series, sem) != scope_key:
            continue
        if op_h:
            seen_openings.add(op_h)
        y = float(outcome["actual"])
        pairs.append((float(sem["semantic_pct"]), y))
        mb = sem.get("math_breakdown") if isinstance(sem.get("math_breakdown"), dict) else {}
        ap = mb.get("atomic_prior_pct")
        sp = mb.get("seats_only_pct")
        if ap is not None and sp is not None and not (sem.get("anchor_grading") or {}).get("applied"):
            triples.append((float(ap), float(sp), y))
    return scope_key, pairs, triples


def _is_atomic_only_semantic(sem) -> bool:
    if not isinstance(sem, dict):
        return False
    agg = str(sem.get("aggregation_source") or "")
    if agg.startswith(("visionreward_atomic_shrunk", "visionreward_atomic_raw", "decision_atomic_")):
        return True
    if sem.get("scalar_mode") in ("atomic_shrunk", "atomic_raw"):
        return True
    sw = sem.get("seats_scalar_weight")
    return sw is not None and float(sw) == 0.0


def _compute_semantic_loop_calibration(
    raw_sem_pct, mb, anc_applied, pairs, triples, scope_key, *, allow_adaptive_blend: bool = True
):
    """Shared P0-2-safe Level-1 EB + optional Level-2 causal adaptive component blend pipeline."""
    raw_r = round(float(raw_sem_pct), 1)
    adp = None
    base_for_eb = float(raw_sem_pct)
    eb_pairs = pairs
    if (
        allow_adaptive_blend
        and (not anc_applied)
        and isinstance(mb, dict)
        and mb.get("atomic_prior_pct") is not None
        and mb.get("seats_only_pct") is not None
    ):
        adp = cal_mod.adaptive_component_blend(
            float(mb["atomic_prior_pct"]), float(mb["seats_only_pct"]), triples
        )
        # Only feed strictly causal blended history into EB when triples cover the entire scope cleanly.
        if adp["gate_active"] and len(triples) == len(pairs):
            base_for_eb = float(adp["adopted_pct"])
            eb_pairs = adp["causal_blended_pairs"]
        elif adp["gate_active"]:
            adp["gate_active"] = False
            adp["status_note"] += "（同配置含缺失分项旧记录，暂保持 70/30。）"
    lc = cal_mod.empirical_bayes_calibrate(base_for_eb, eb_pairs, scope_key=scope_key)
    eb_gate = bool(lc["gate_active"])
    adp_gate = bool(adp and adp["gate_active"])
    if adp is not None:
        adp_pub = {k: v for k, v in adp.items() if k != "causal_blended_pairs"}
        lc["adaptive_blend"] = adp_pub
    lc["eb_gate_active"] = eb_gate
    lc["raw_pct"] = raw_r
    lc["pre_eb_pct"] = round(base_for_eb, 1)
    lc["gate_active"] = bool(eb_gate or adp_gate)
    if not eb_gate:
        lc["adopted_pct"] = round(base_for_eb, 1) if adp_gate else raw_r
    lc["actual_applied_delta_pp"] = round(lc["adopted_pct"] - raw_r, 2)
    lc["applied_delta_pp"] = lc["actual_applied_delta_pp"]
    lc["recommended_mode"] = "calibrated" if lc["gate_active"] else "zero_shot"
    if adp_gate and not eb_gate:
        lc["status_note"] = lc["adaptive_blend"]["status_note"] + "（残差平移门控暂未开启，仅应用自适应权重。）"
    return lc


def _build_error_memory_note(
    cards, obs, series, now, *, provider: str, preset: str,
    model: str | None = None, protocol: str | None = None,
    preprocessing: str | None = None, use_dual_anchors: bool | None = None,
    target_opening: str | None = None,
    model_version: str | None = None,
    config_hash: str | None = None,
) -> str:
    """Build strictly numeric, zero-PII error-paired reflection memory from settled prior records.

    OPT-IN ONLY (P0-2). Never mixes different `(model_version, config_hash)` tuples and skips
    unversioned records. NEVER includes titles, filenames, post IDs, seen_fact, viewer_evidence,
    or private notes.
    """
    req_ver = model_version.strip() if isinstance(model_version, str) and model_version.strip() else None
    req_cfg = config_hash.strip() if isinstance(config_hash, str) and config_hash.strip() else None
    groups: dict[tuple[str, str, bool, str, bool], list[tuple[dt.datetime, float, float, float, object, object]]] = {}
    cand_items = []
    for key, outcome in obs.items():
        c = cards[key]
        ts_pair = _is_eligible_semantic_card(c, series, now, outcome)
        if ts_pair is None:
            continue
        cand_items.append((ts_pair[0], ts_pair[1], key, c, outcome))
    cand_items.sort(key=lambda it: (it[0], it[1], it[2]))
    seen_openings = {target_opening} if target_opening else set()
    for t_pub, _, _, c, outcome in cand_items:
        op_h = c.get("opening")
        if op_h and op_h in seen_openings:
            continue
        sem = c.get("semantic")
        if not isinstance(sem, dict) or sem.get("semantic_pct") is None:
            continue
        if sem.get("provider") != provider or sem.get("audience_preset") != preset:
            continue
        if model and sem.get("requested_model", sem.get("model")) != model and sem.get("model") != model:
            continue
        if protocol and sem.get("protocol") != protocol:
            continue
        if preprocessing and sem.get("preprocessing") != preprocessing:
            continue
        if use_dual_anchors is not None and bool(sem.get("use_dual_anchors")) != bool(use_dual_anchors):
            continue
        if sem.get("recognized_known_work") is True:
            continue
        mv = sem.get("model_version")
        mv_s = mv.strip() if isinstance(mv, str) and mv.strip() else ""
        ch = sem.get("calibration_scope_hash") or sem.get("config_hash")
        ch_s = ch.strip() if isinstance(ch, str) and ch.strip() else ""
        if not mv_s or not ch_s:
            continue
        if req_ver is not None and mv_s != req_ver:
            continue
        if req_cfg is not None and ch_s != req_cfg:
            continue
        # 38-A: Also isolate by memory_used, memory_policy, and residual memory markers (never mix plain & assisted).
        m_used = bool(sem.get("memory_used") or sem.get("memory_policy") or sem.get("memory_digest"))
        m_pol = str(sem.get("memory_policy") or "")
        m_has_note = bool(sem.get("memory_summary"))
        if op_h:
            seen_openings.add(op_h)
        pred = float(sem.get("unanchored_semantic_pct") if sem.get("unanchored_semantic_pct") is not None else sem["semantic_pct"])
        act = float(outcome["actual"])
        at = sem.get("atomic_signals") if isinstance(sem.get("atomic_signals"), dict) else {}
        groups.setdefault((mv_s, ch_s, m_used, m_pol, m_has_note), []).append((t_pub, abs(pred - act), pred, act, at.get("hook_score_10"), at.get("friction_score_10")))
    if not groups:
        return ""
    if req_ver is not None and req_cfg is not None:
        raw_rows = groups.get((req_ver, req_cfg, False, "", False), [])
    else:
        # Select ONLY the single most-recent `(model_version, config_hash, memory_state)` bucket (never mix).
        latest_key = max(groups.keys(), key=lambda gk: max(r[0] for r in groups[gk]))
        raw_rows = groups[latest_key]
    rows = [(ae, p, y, h, f) for _, ae, p, y, h, f in raw_rows]
    if len(rows) < 2:
        return ""
    rows.sort(key=lambda r: r[0])
    best = rows[0]
    worst = rows[-1]
    mean_err = sum(r[1] - r[2] for r in rows) / len(rows)
    if worst[0] < 3.0 and abs(mean_err) < 2.0:
        return ""
    def _fmt(tag, r):
        ae, p, y, h, f = r
        hf = f"（抓力 {int(h)}/10、摩擦 {int(f)}/10）" if (h is not None and f is not None) else ""
        return f"- {tag}：原估 {p:.1f}% vs 实测 {y:.1f}%（差 {p - y:+.1f} 点）{hf}"
    direction = "系统性偏低（请勿过度乐观）" if mean_err < -2.0 else "系统性偏高（请勿过度苛刻）" if mean_err > 2.0 else "整体偏差可控"
    return "\n".join([
        f"【本系列历史误差校准备忘（纯数值脱敏，基于 {len(rows)} 条已交卷记录）】",
        f"- 平均预测偏差（估−实）：{mean_err:+.1f} 点 → {direction}",
        _fmt("历史偏差最大", worst),
        _fmt("历史最接近", best),
        "仅作校准参考：请警惕在抓力/摩擦打分上重复上述方向性偏差。",
    ])


def _collect_semantic_prior_pairs(cards, obs, series, now, target_sem, target_opening):
    scope_key, pairs, _ = _collect_semantic_prior_triples(cards, obs, series, now, target_sem, target_opening)
    return scope_key, pairs


def _semantic_adopted_pct(sem):
    if not isinstance(sem, dict) or sem.get("semantic_pct") is None:
        return None
    raw_v = round(float(sem["semantic_pct"]), 1)
    lc = sem.get("loop_calibration")
    if isinstance(lc, dict):
        if lc.get("adopted_pct") is not None:
            return round(float(lc["adopted_pct"]), 1)
        if lc.get("gate_active") and lc.get("calibrated_pct") is not None:
            return round(float(lc["calibrated_pct"]), 1)
    return raw_v


def _build_official_forecast(
    *,
    local_raw,
    local_cand,
    local_primary,
    local_choice,
    sem_record,
    now,
    history_keys,
    all_hist_sha,
):
    """Build the single immutable official pre-publish forecast record for a ticket (P0-1)."""
    lp = round(float(local_primary), 1)
    if isinstance(sem_record, dict) and sem_record.get("semantic_pct") is not None:
        ai_raw = round(float(sem_record["semantic_pct"]), 1)
        lc = sem_record.get("loop_calibration") if isinstance(sem_record.get("loop_calibration"), dict) else {}
        gate = bool(lc.get("gate_active"))
        ai_cand = round(float(lc.get("calibrated_pct", ai_raw)), 1)
        ai_final = round(float(lc.get("adopted_pct", ai_cand if gate else ai_raw)), 1)
        actual_delta = round(ai_final - ai_raw, 2)
        mem_used = bool(sem_record.get("memory_used"))
        anc_used = bool((sem_record.get("anchor_grading") or {}).get("applied"))
        anc_refs_used = 2 if anc_used else 0
        uses_history = bool(mem_used or gate or anc_used)
        if anc_used:
            mode = "ai_calibrated_with_anchors" if gate else "ai_anchor_assisted"
        elif gate:
            mode = "ai_calibrated_with_memory" if mem_used else "ai_calibrated"
        else:
            mode = "ai_memory_assisted" if mem_used else "ai_zero_shot"
        prov = str(sem_record.get("provider") or "ai")
        preset_id = str(sem_record.get("audience_preset") or "target_pool")
        preset_lbl = str(sem_record.get("audience_label") or preset_id)
        smode = str(sem_record.get("scalar_mode") or "")
        a_raw = sem_record.get("atomic_raw_pct")
        a_shr = sem_record.get("atomic_shrunk_pct")
        clipped = bool(sem_record.get("shrink_clipped"))
        if smode == "atomic_shrunk":
            stage_tag = "冷启收缩 · 已启偏差修正" if gate else "冷启保守收缩"
            raw_suffix = f" | 原分 {float(a_raw):.1f}%" if a_raw is not None else ""
        else:
            stage_tag = "已启用偏差修正" if gate else "未修正原值"
            raw_suffix = ""
        label = f"AI 模拟观众（{prov} · {preset_lbl} · {stage_tag}{raw_suffix}）"
        return {
            "schema": "official-forecast-v1",
            "version": VERSION,
            "predictor_mode": mode,
            "predictor_label": label,
            "official_pct": ai_final,
            "local_raw_pct": round(float(local_raw), 1),
            "local_candidate_pct": round(float(local_cand), 1),
            "local_primary_pct": lp,
            "local_choice": local_choice,
            "ai_raw_pct": ai_raw,
            "ai_candidate_pct": ai_cand,
            "ai_gate_active": gate,
            "ai_applied_delta_pp": actual_delta,
            "ai_final_pct": ai_final,
            "scalar_mode": smode or None,
            "seats_scalar_weight": sem_record.get("seats_scalar_weight"),
            "atomic_raw_pct": round(float(a_raw), 1) if a_raw is not None else None,
            "atomic_shrunk_pct": round(float(a_shr), 1) if a_shr is not None else None,
            "shrink_clipped": clipped,
            "memory_used": mem_used,
            "memory_policy": sem_record.get("memory_policy"),
            "anchor_refs_used": anc_refs_used,
            "uses_history": uses_history,
            "prior_settled_n": len(history_keys),
            "provenance": sem_record.get("provenance") if isinstance(sem_record.get("provenance"), dict) else None,
            "audience_preset": preset_id,
            "audience_label": preset_lbl,
            "provider": prov,
            "model": sem_record.get("model"),
            "model_version": sem_record.get("model_version"),
            "preprocessing": sem_record.get("preprocessing"),
            "aggregation_source": sem_record.get("aggregation_source"),
            "protocol": sem_record.get("protocol"),
            "calibration_scope_key": lc.get("scope_key"),
            "calibration_prior_n": int(lc.get("n_prior") or 0),
            "history_snapshot_keys": list(history_keys),
            "history_snapshot_sha256": all_hist_sha,
            "locked_at": now.isoformat(),
        }
    mode = "local_calibrated" if local_choice == "candidate" else "local_raw"
    label = "本机声画估计（已启用本机校准）" if local_choice == "candidate" else "本机声画估计"
    return {
        "schema": "official-forecast-v1",
        "version": VERSION,
        "predictor_mode": mode,
        "uses_history": bool(local_choice == "candidate"),
        "anchor_refs_used": 0,
        "prior_settled_n": len(history_keys),
        "predictor_label": label,
        "official_pct": lp,
        "local_raw_pct": round(float(local_raw), 1),
        "local_candidate_pct": round(float(local_cand), 1),
        "local_primary_pct": lp,
        "local_choice": local_choice,
        "ai_raw_pct": None,
        "ai_candidate_pct": None,
        "ai_gate_active": False,
        "ai_applied_delta_pp": None,
        "ai_final_pct": None,
        "audience_preset": None,
        "audience_label": None,
        "provider": None,
        "model": MODEL,
        "model_version": MODEL,
        "preprocessing": None,
        "aggregation_source": "local_physical",
        "protocol": None,
        "calibration_scope_key": None,
        "calibration_prior_n": 0,
        "history_snapshot_keys": list(history_keys),
        "history_snapshot_sha256": all_hist_sha,
        "locked_at": now.isoformat(),
    }


_STRIP_SEM_SCALAR_KEYS = (
    "source", "opening", "provider", "input_modality", "model", "requested_model", "model_version",
    "preprocessing", "config_hash", "calibration_scope_hash", "original_audience_preset",
    "original_config_hash", "original_calibration_scope_hash", "reweighted_from",
    "unanchored_semantic_pct", "use_dual_anchors", "anchor_count", "memory_used",
    "memory_policy", "memory_digest", "decision_scorer_used", "recognition_checked",
    "opening_media_sha256", "request_manifest_sha256", "serialized_request_sha256",
    "window1_media_sha256", "window1_muted_media_sha256", "window1_locked_at",
    "frame_actual_pts_s", "endpoint_host", "semantic_pct", "semantic_band",
    "recognized_known_work", "confidence", "viewer_impulse", "reading_differs",
    "audience_preset", "aggregation_source", "protocol",
    "seat_scale_mode", "scalar_mode", "seats_scalar_weight", "atomic_raw_pct",
    "atomic_shrunk_pct", "atomic_raw_scenario_points", "atomic_shrunk_scenario_points",
    "shrink_clipped", "band_is_confidence_interval", "api_calls_count", "seats_generated",
    "seat_count", "scenario_points", "unanchored_scenario_points", "scenarios",
    "edit_decision", "focus_second_s",
)
_STRIP_SEAT_NUM_KEYS = (
    "moment_s", "moment_s1", "n_leave_s1", "n_leave_s2_add",
    "p_leave_s1", "p_leave_s2_given_s1", "cum_leave_2s_pct", "s1_locked",
    "weight", "weighted_contrib_pp",
)
_STRIP_SEAT_ENUMS = {
    "sound": ("on", "muted"),
    "action": ("swipe", "hesitate", "stay"),
    "choice_s1": ("swipe", "stay"),
    "choice_s2": ("swipe", "hesitate", "stay", "already_left"),
}
_STRIP_ATOMIC_KEYS = (
    "scores", "hook_score_10", "friction_score_10", "gates_score_6", "l1_penalty_pp",
    "cohort", "cohort_llm_only", "behavior_gates_enabled", "continuous_calibrated",
)
_STRIP_PROV_KEYS = (
    "schema", "provider", "endpoint_host", "requested_model", "model", "model_version",
    "api_version", "endpoint", "output_tokens", "questions_count", "questions_sha256",
    "questions_sha256_default", "anchor_calls_count",
    "prompt_sha256", "temperature", "input_modality", "can_hear_audio", "framework_version",
    "protocol", "seat_scale_mode", "scalar_mode", "seats_scalar_weight", "preprocessing",
    "config_hash", "calibration_scope_hash", "memory_used", "memory_policy", "memory_digest",
    "api_calls_count", "timeout_s", "auto_retry", "latency_s", "executed_at_utc", "status",
)
_STRIP_ANCHOR_KEYS = (
    "applied", "method", "tier", "u", "low_pct", "high_pct", "anchor_mapped_pct",
    "vs_low_risk", "vs_high_risk", "anchor_tier_5",
    "unanchored_hybrid_pct", "post_anchor_pct", "anchor_weight", "shift_pp",
)
_STRIP_DRIFT_KEYS = (
    "schema", "stages", "span_max_minus_min_pp", "drift_span_pp", "direction",
    "min_pct", "max_pct", "profile", "hybrid_points", "seats_only_points",
    "seats_only_span_pp", "seats_only_cold_minus_target_pp", "atomic_prior_points",
    "atomic_prior_cold_minus_target_pp", "decomposition", "decomposition_70_30",
)
_STRIP_MB_KEYS = (
    "preset", "seats_only_pct", "atomic_prior_pct", "atomic_raw_pct", "atomic_shrunk_pct",
    "hybrid_pct", "unanchored_hybrid_pct", "post_anchor_pct", "blend_weights", "scalar_mode",
    "seats_scalar_weight", "hint_band_half_width_pp", "shrink_rule", "shrink_clipped",
    "aggregation_source",
)
_STRIP_LC_KEYS = (
    "n_prior", "kappa", "shrinkage_weight", "mean_residual_pp", "candidate_delta_pp",
    "applied_delta_pp", "actual_applied_delta_pp", "raw_pct", "pre_eb_pct", "calibrated_pct",
    "adopted_pct", "causal_raw_mae_pp", "causal_cal_mae_pp", "replay_steps", "gate_active",
    "eb_gate_active", "recommended_mode", "scope_key",
)


def _copy_allow(obj, keys):
    if not isinstance(obj, dict):
        return None
    return {k: json.loads(compact(obj[k])) for k in keys if k in obj}


def _only_numeric_or_bool(obj):
    if obj is None or isinstance(obj, bool) or type(obj) in (int, float):
        return obj
    if isinstance(obj, dict):
        out = {}
        for k, v in obj.items():
            if isinstance(k, str):
                cv = _only_numeric_or_bool(v)
                if cv is not None or v is None:
                    out[k] = cv
        return out
    if isinstance(obj, list):
        return [_only_numeric_or_bool(v) for v in obj if v is None or isinstance(v, (bool, int, float, dict, list))]
    return None


def _scrub_req_opts(obj):
    if not isinstance(obj, dict):
        return None
    out = {}
    for k, v in obj.items():
        if k in ("reasoning_effort", "thinking_level") and isinstance(v, str) and v in ("auto", "minimal", "low", "medium", "high", "xhigh"):
            out[k] = v
        elif k == "thinking_budget" and type(v) is int:
            out[k] = v
    return out


def _scrub_provenance(obj):
    if not isinstance(obj, dict):
        return None
    out = _copy_allow(obj, _STRIP_PROV_KEYS) or {}
    if isinstance(obj.get("request_options"), dict):
        out["request_options"] = _scrub_req_opts(obj["request_options"])
    for nested_k in ("decision_scorer", "generator"):
        if isinstance(obj.get(nested_k), dict):
            out[nested_k] = _copy_allow(obj[nested_k], _STRIP_PROV_KEYS)
    return out


def _strip_semantic_free_text(sem):
    """Strict leaf-level allowlist scrubber: drop ALL model free text incl. role, rebuild canonical labels (P0-3 / 37-C)."""
    if not isinstance(sem, dict):
        return sem
    import semantic as sem_mod
    cleaned = _copy_allow(sem, _STRIP_SEM_SCALAR_KEYS) or {}
    preset = str(sem.get("audience_preset") or "target_pool")
    if preset in sem_mod.AUDIENCE_PRESETS:
        cleaned["audience_label"] = sem_mod.AUDIENCE_PRESETS[preset]["label"]
        role_map = dict(zip(sem_mod.SEAT_IDS_5, sem_mod.AUDIENCE_PRESETS[preset]["roles_5"]))
    else:
        role_map = {}
    proto = str(sem.get("protocol") or "single_pass")
    cleaned["protocol_label"] = "分窗盲看（第 1 秒物理裁切）" if proto == "two_window" else "单轮看完两秒后模拟（非首秒盲看）"
    if isinstance(sem.get("request_options"), dict):
        cleaned["request_options"] = _scrub_req_opts(sem["request_options"])
    for pk in ("provenance", "scorer_provenance", "generator_provenance"):
        if isinstance(sem.get(pk), dict):
            cleaned[pk] = _scrub_provenance(sem[pk])

    def _scrub_seat(row):
        if not isinstance(row, dict):
            return None
        out = {}
        sid = row.get("id")
        if isinstance(sid, str) and sid in sem_mod.SEAT_IDS_5:
            out["id"] = sid
            if sid in role_map:
                out["role"] = role_map[sid]
        elif isinstance(sid, str) and re.fullmatch(r"seat_[0-4]", sid):
            out["id"] = sid
        for ek, allowed in _STRIP_SEAT_ENUMS.items():
            if row.get(ek) in allowed:
                out[ek] = row[ek]
        for nk in _STRIP_SEAT_NUM_KEYS:
            if nk in row and (row[nk] is None or isinstance(row[nk], bool) or type(row[nk]) in (int, float)):
                out[nk] = row[nk]
        return out

    if isinstance(sem.get("atomic_signals"), dict):
        at = _copy_allow(sem["atomic_signals"], _STRIP_ATOMIC_KEYS) or {}
        cleaned_at = _only_numeric_or_bool(at)
        raw_items = sem["atomic_signals"].get("items")
        if isinstance(raw_items, dict):
            allowed_item_keys = set((*sem_mod.ATOMIC_HOOK_KEYS, *sem_mod.ATOMIC_RISK_KEYS, *sem_mod.BEHAVIOR_GATE_KEYS))
            safe_items = {
                ik: iv for ik, iv in raw_items.items()
                if ik in allowed_item_keys and type(iv) in (int, float) and math.isfinite(float(iv))
            }
            if safe_items:
                cleaned_at["items"] = safe_items
        cleaned["atomic_signals"] = cleaned_at
    if isinstance(sem.get("anchor_grading"), dict):
        cleaned["anchor_grading"] = _copy_allow(sem["anchor_grading"], _STRIP_ANCHOR_KEYS)
    if isinstance(sem.get("traffic_drift"), dict):
        td = _copy_allow(sem["traffic_drift"], _STRIP_DRIFT_KEYS) or {}
        if isinstance(td.get("stages"), list):
            safe_stages = []
            for st in td["stages"]:
                if isinstance(st, dict):
                    ss = {k: v for k, v in st.items() if k in ("id", "preset", "point", "band", "weight") and (k in ("id", "preset") and str(v) in sem_mod.AUDIENCE_PRESETS or k in ("point", "band", "weight"))}
                    safe_stages.append(ss)
            td["stages"] = safe_stages
        cleaned["traffic_drift"] = td
    if isinstance(sem.get("math_breakdown"), dict):
        mb = _copy_allow(sem["math_breakdown"], _STRIP_MB_KEYS) or {}
        if isinstance(sem["math_breakdown"].get("anchor_grading"), dict):
            mb["anchor_grading"] = _copy_allow(sem["math_breakdown"]["anchor_grading"], _STRIP_ANCHOR_KEYS)
        if isinstance(sem["math_breakdown"].get("seat_rows"), list):
            mb["seat_rows"] = [sr for r in sem["math_breakdown"]["seat_rows"] if (sr := _scrub_seat(r)) is not None]
        cleaned["math_breakdown"] = mb
    if isinstance(sem.get("loop_calibration"), dict):
        lc = _copy_allow(sem["loop_calibration"], _STRIP_LC_KEYS) or {}
        if isinstance(sem["loop_calibration"].get("adaptive_blend"), dict):
            lc["adaptive_blend"] = _copy_allow(
                sem["loop_calibration"]["adaptive_blend"],
                ("n_prior", "min_n", "gate_active", "w_atomic", "w_seats", "candidate_w_atomic",
                 "default_pct", "adopted_pct", "wf_default_mae_pp", "wf_adapted_mae_pp"),
            )
        cleaned["loop_calibration"] = lc
    for list_k in ("viewer_seats", "window1_locked_seats"):
        rows = sem.get(list_k)
        if isinstance(rows, list):
            cleaned[list_k] = [sr for s in rows if (sr := _scrub_seat(s)) is not None]
    cleaned["memory_summary"] = ""
    cleaned["text_stripped"] = True
    return cleaned


def _find_reusable_preview(conn, series, source_sha, opening_sha, history_keys, need_semantic,
                           model_id, history_digest, provider="gemini", base_url="",
                           audience_preset="target_pool", protocol="single_pass",
                           seat_scale_mode=None, scalar_mode="atomic_shrunk",
                           reasoning_effort=None, thinking_level=None, use_decision_scorer=False,
                           memory_used=False, memory_policy=None, memory_digest=None):
    """Find an unused frozen preview matching exact media, provider, model, history & semantic mode (P0-A1 / 37-B)."""
    _ensure_aux_tables(conn)
    rows = conn.execute(
        "SELECT ticket, payload FROM previews "
        "WHERE series=? AND source=? AND opening=? AND model=? AND has_semantic=? AND used_card IS NULL "
        "ORDER BY rowid DESC",
        (series, source_sha, opening_sha, MODEL, 1 if need_semantic else 0),
    ).fetchall()
    want_mem = bool(memory_used)
    for ticket, raw_payload in rows:
        p = _load_preview(ticket, raw_payload)
        sem = p.get("semantic") or {}
        if (p.get("history") == history_keys and p.get("all_history_sha256") == history_digest
                and sem.get("provider") == provider
                and sem.get("requested_model", sem.get("model")) == model_id):
            cached_mem = bool(sem.get("memory_used")) or bool(str(sem.get("memory_summary") or "").strip())
            if cached_mem != want_mem:
                continue
            if want_mem and (sem.get("memory_policy") != memory_policy or sem.get("memory_digest") != memory_digest):
                continue
            from semantic import compute_semantic_config_hash
            if sem.get("config_hash") != compute_semantic_config_hash(
                model_id=model_id, provider=provider, base_url=base_url,
                audience_preset=audience_preset, protocol=protocol,
                seat_scale_mode=seat_scale_mode, scalar_mode=scalar_mode,
                reasoning_effort=reasoning_effort, thinking_level=thinking_level,
                use_decision_scorer=use_decision_scorer,
                memory_used=want_mem, memory_policy=memory_policy, memory_digest=memory_digest,
            ):
                continue
            return ticket, p
    return None, None


def _edit_rule_tip(x):
    change, texture, contrast, level = x
    if change < 0.8:
        return "前两秒画面变化很慢。关掉声音回看第一秒：如果像静止封面，试试把第一个大动作或切镜提前到 0.5 秒内。"
    if level < 5.0:
        return "这段前两秒声音偏轻（或接近静音）。点下方静音回放看看：光靠画面本身，陌生人第一眼能看懂发生了什么吗？"
    if contrast < 26.0:
        return "第一帧明暗接近。静音看一次，让朋友指出第一眼看到的主体。认错时再试一个更清楚的构图。"
    if change > 6.5 and texture > 8.0:
        return "前两秒画面切换或细节很密集。用「给朋友盲看」试一次：两秒后对方只说一个词，能记住你要他看的主角吗？"
    return "声画统计看不懂剧情和字幕。用下方 4 段静音条和「给朋友盲看」核对：你想传达的钩子，第一秒就出现了吗？"


def revoke(conn, series, card_key, reason, now):
    if reason not in VALID_REVOKE_REASONS:
        raise ValueError(f"撤销原因须为 {', '.join(VALID_REVOKE_REASONS)}")
    cards, obs, revs = history_full(conn)
    c = cards.get(card_key)
    if not c or c["series"] != series:
        raise ValueError("卡不存在或不属于当前系列")
    if card_key in obs:
        raise ValueError("已结算的记录不可撤销")
    if card_key in revs:
        raise ValueError("该记录已撤销")
    token = archive(
        conn,
        "revocation",
        dict(kind="revocation", card=card_key, series=series, reason=reason, at=now.isoformat()),
    )
    return dict(revoked_card=card_key, revocation_id=token, reason=reason, at=now.isoformat())


def set_private_hypothesis(conn, series, card_key, text, now):
    """Store creator-only falsification_hypothesis in an isolated table (NEVER exported/logged)."""
    cards, _, _ = history_full(conn)
    c = cards.get(card_key)
    if not c or c["series"] != series:
        raise ValueError("卡不存在或不属于当前系列")
    if not isinstance(text, str):
        raise ValueError("假设内容须为文本")
    if len(text) > 1000:
        raise ValueError("私有假设最多 1000 字")
    _ensure_aux_tables(conn)
    conn.execute(
        "INSERT INTO private_notes(card, series, hypothesis, updated_at) VALUES (?,?,?,?) "
        "ON CONFLICT(card) DO UPDATE SET hypothesis=excluded.hypothesis, updated_at=excluded.updated_at",
        (card_key, series, text, now.isoformat()),
    )
    return dict(card=card_key, saved=True, has_hypothesis=bool(text), updated_at=now.isoformat())


def get_private_hypothesis(conn, series, card_key):
    """Explicitly read creator-only falsification_hypothesis for local review page only."""
    cards, _, _ = history_full(conn)
    c = cards.get(card_key)
    if not c or c["series"] != series:
        raise ValueError("卡不存在或不属于当前系列")
    _ensure_aux_tables(conn)
    row = conn.execute(
        "SELECT hypothesis, updated_at FROM private_notes WHERE card=? AND series=?",
        (card_key, series),
    ).fetchone()
    return dict(
        card=card_key,
        falsification_hypothesis=row[0] if row else "",
        updated_at=row[1] if row else None,
        local_only=True,
    )


def predict(
    conn,
    series,
    evidence,
    now,
    preview=False,
    human_guess=None,
    supersede=None,
    semantic=None,
    complete_release_history=False,
    release_registry=None,
    reused_ticket=None,
):
    cards, obs, revs = history_full(conn)
    clean_req_guess = None if human_guess is None else _valid_pct(human_guess, "我的猜数")
    superseded_card = _validate_predict_preconditions(
        cards, obs, revs, series, evidence, preview=preview, supersede=supersede
    )

    eligible_items = _eligible_outcome_items(cards, obs, series, now)
    previous = [(c, o["actual"]) for _, c, o in eligible_items]
    history_keys = [k for k, _, _ in eligible_items]

    raw, outside = estimate(evidence["x"], WEIGHTS)
    candidate, base = calibration(raw, [(c["raw"], y) for c, y in previous])
    use = choose(previous)
    recent5_settled = _recent5_settled_mean(cards, obs, series, now)
    b5_receipt = _freeze_baseline5(
        cards, obs, series, now,
        # Pending cards may conceal a release. Keep the ordinary settled comparison.
        complete_release_history=complete_release_history and not any(
            c["series"] == series and k not in obs and k not in revs and k != superseded_card
            for k, c in cards.items()),

        release_registry=release_registry,
    )

    official_guess, practice_guess, guess_frozen = _resolve_first_guess(
        conn, series, evidence["opening"], clean_req_guess, now
    )
    sem_record = _clean_semantic_record(semantic, evidence)
    all_hist_sha = _history_digest(cards, obs, series, now)
    if sem_record is not None:
        scope_key, sem_prior_pairs, sem_prior_triples = _collect_semantic_prior_triples(
            cards, obs, series, now, sem_record, evidence["opening"]
        )
        sem_record["loop_calibration"] = _compute_semantic_loop_calibration(
            sem_record["semantic_pct"],
            sem_record.get("math_breakdown"),
            bool((sem_record.get("anchor_grading") or {}).get("applied")),
            sem_prior_pairs,
            sem_prior_triples,
            scope_key,
            allow_adaptive_blend=not _is_atomic_only_semantic(sem_record),
        )
    local_primary = candidate if use == "candidate" else raw
    official_fc = _build_official_forecast(
        local_raw=raw,
        local_cand=candidate,
        local_primary=local_primary,
        local_choice=use,
        sem_record=sem_record,
        now=now,
        history_keys=history_keys,
        all_hist_sha=all_hist_sha,
    )
    check_tip = _edit_rule_tip(evidence["x"])

    data = dict(
        kind="prediction",
        model=MODEL,
        series=series,
        at=now.isoformat(),
        source=evidence["source"],
        opening=evidence["opening"],
        raw=raw,
        timeline=evidence.get("timeline", []),
        candidate=candidate,
        median=base,
        recent5_settled_mean=recent5_settled,
        baseline5_receipt=b5_receipt,
        n=len(previous),
        choice=use,
        primary=local_primary,
        official_forecast=official_fc,
        extrapolation=outside,
        history=history_keys,
        all_history_sha256=all_hist_sha,
    )
    if official_guess is not None:
        data["human_guess"] = official_guess
    if practice_guess is not None:
        data["practice_guess"] = practice_guess
    if superseded_card:
        data["supersedes"] = superseded_card
    if sem_record is not None:
        data["semantic"] = sem_record

    preview_token = None
    token = None
    if preview:
        if series != "sample":
            _ensure_aux_tables(conn)
            nonce = secrets.token_hex(16)
            saved_preview = dict(data, edit_test=check_tip, preview_chain_id=secrets.token_hex(12))
            preview_token = nonce + "." + digest((nonce + compact(saved_preview)).encode())
            conn.execute(
                "INSERT INTO previews(ticket, series, source, opening, model, has_semantic, created_at, payload, used_card) "
                "VALUES (?,?,?,?,?,?,?,?,NULL)",
                (
                    preview_token,
                    series,
                    evidence["source"],
                    evidence["opening"],
                    MODEL,
                    1 if sem_record is not None else 0,
                    now.isoformat(),
                    compact(saved_preview),
                ),
            )
    else:
        if superseded_card:
            archive(
                conn,
                "revocation",
                dict(kind="revocation", card=superseded_card, series=series, reason="replaced_cut", at=now.isoformat()),
            )
        token = archive(conn, "prediction", data)
        if reused_ticket:
            _ensure_aux_tables(conn)
            conn.execute("UPDATE previews SET used_card=? WHERE ticket=?", (token, reused_ticket))

    out = dict(
        jump_2s_pct=official_fc["official_pct"],
        official_forecast_pct=official_fc["official_pct"],
        official_forecast=official_fc,
        local_primary_pct=round(float(local_primary), 1),
        source=use,
        candidate_pct=candidate,
        fixed_pct=raw,
        history_median_pct=base,
        recent5_settled_mean_pct=recent5_settled,
        baseline5_mean_pct=b5_receipt["mean_pct"],
        baseline5_reason=b5_receipt["reason"],
        prior_n=len(previous),
        timeline=evidence.get("timeline", []),
        signal_outside_2sd=outside,
        opening=evidence["opening"],
        card=token,
        preview_token=preview_token,
        model=MODEL,
        notice=WARNING,
        edit_test=check_tip,
        human_guess_pct=official_guess,
        practice_guess_pct=practice_guess,
        guess_frozen=guess_frozen or (series != "sample"),
        supersedes=superseded_card,
        semantic=sem_record,
    )
    return out


def reweight_preview(conn, series, ticket, new_preset, now):
    """P0-1 #2: Re-score an unused AI preview ticket under another audience preset locally (ZERO API call)."""
    if not isinstance(ticket, str) or not ticket.strip():
        raise ValueError("缺少有效预览票据，请先预览再切换情景")
    import semantic as sem_mod
    preset = sem_mod.resolve_audience_preset(new_preset)
    _ensure_aux_tables(conn)
    row = conn.execute(
        "SELECT series, model, payload, used_card FROM previews WHERE ticket=?",
        (ticket.strip(),),
    ).fetchone()
    if row is None:
        raise ValueError("预览票据不存在或已失效，请重新预览")
    p_series, p_model, raw_payload, used_card = row
    if p_series != series or p_model != MODEL or used_card is not None:
        raise ValueError("该预览票据不可切换情景，请重新预览")
    saved = _load_preview(ticket.strip(), raw_payload)
    sem = saved.get("semantic")
    if not isinstance(sem, dict) or not isinstance(sem.get("scenario_points"), dict) or preset not in sem["scenario_points"]:
        raise ValueError("当前预览不含多情景 AI 模拟结果，无法本地切换")
    cards, obs, _ = history_full(conn)
    all_hist_sha = _history_digest(cards, obs, series, now)
    cur_hist_keys = [k for k, _, _ in _eligible_outcome_items(cards, obs, series, now)]
    if cur_hist_keys != saved.get("history", []) or saved.get("all_history_sha256") != all_hist_sha:
        raise ValueError("预览后本系列有新记录入账，请重新预览后再切换情景")

    new_sem = json.loads(compact(sem))
    orig_preset = str(new_sem.get("original_audience_preset") or new_sem.get("audience_preset") or "target_pool")
    orig_cfg = str(new_sem.get("original_config_hash") or new_sem.get("config_hash") or "")
    new_sem["original_audience_preset"] = orig_preset
    new_sem["original_config_hash"] = orig_cfg
    new_sem["audience_preset"] = preset
    new_sem["audience_label"] = sem_mod.AUDIENCE_PRESETS[preset]["label"]
    new_sem["semantic_pct"] = round(float(new_sem["scenario_points"][preset]), 1)
    if isinstance(new_sem.get("scenarios"), dict) and preset in new_sem["scenarios"]:
        new_sem["semantic_band"] = new_sem["scenarios"][preset]
    # P1-1: Recompute math_breakdown & unanchored/anchor_grading consistently for the new preset.
    unanc_pts = new_sem.get("unanchored_scenario_points")
    if isinstance(unanc_pts, dict) and preset in unanc_pts:
        new_sem["unanchored_semantic_pct"] = round(float(unanc_pts[preset]), 1)
    mb_old = new_sem.get("math_breakdown")
    if isinstance(mb_old, dict):
        s_rows = mb_old.get("seat_rows") or []
        w_list = sem_mod.SCENARIO_WEIGHTS_5[preset] if len(s_rows) == 5 else sem_mod.SCENARIO_WEIGHTS[preset] if len(s_rows) == 3 else ()
        if w_list:
            for r_row, w_val in zip(s_rows, w_list):
                r_row["weight"] = w_val
                if r_row.get("cum_leave_2s_pct") is not None:
                    r_row["weighted_contrib_pp"] = round(w_val * float(r_row["cum_leave_2s_pct"]), 3)
            cums = [r_row.get("cum_leave_2s_pct") for r_row in s_rows]
            if all(c is not None for c in cums):
                mb_old["seats_only_pct"] = round(sum(w * float(c) for w, c in zip(w_list, cums)), 2)
        ac = (new_sem.get("atomic_signals") or {}).get("cohort")
        if isinstance(ac, dict) and all(k in ac for k in ("core_match", "adjacent_curious", "cold_fatigued")):
            wa3 = sem_mod.SCENARIO_WEIGHTS[preset]
            mb_old["atomic_prior_pct"] = round(wa3[0] * ac["core_match"] + wa3[1] * ac["adjacent_curious"] + wa3[2] * ac["cold_fatigued"], 2)
        mb_old["preset"] = preset
        is_atomic_only = _is_atomic_only_semantic(new_sem)
        agg_src = str(new_sem.get("aggregation_source") or "")
        if is_atomic_only and mb_old.get("atomic_prior_pct") is not None:
            a_raw_pt = float(mb_old["atomic_prior_pct"])
            mb_old["atomic_raw_pct"] = round(a_raw_pt, 2)
            mb_old["blend_weights"] = {"atomic_prior": 1.0, "seats_only": 0.0}
            mb_old["seats_scalar_weight"] = 0.0
            new_sem["atomic_raw_pct"] = round(a_raw_pt, 1)
            if agg_src.startswith(("visionreward_atomic_shrunk", "decision_atomic_shrunk")) or new_sem.get("scalar_mode") == "atomic_shrunk":
                pt_s, was_clip = sem_mod.shrink_cold_start_atomic(a_raw_pt)
                mb_old["atomic_shrunk_pct"] = pt_s
                mb_old["shrink_clipped"] = bool(was_clip)
                mb_old["hybrid_pct"] = pt_s
                new_sem["atomic_shrunk_pct"] = round(pt_s, 1)
                new_sem["shrink_clipped"] = bool(was_clip)
                new_sem["semantic_pct"] = round(pt_s, 1)
            else:
                mb_old["hybrid_pct"] = round(a_raw_pt, 2)
                new_sem["semantic_pct"] = round(a_raw_pt, 1)
        elif mb_old.get("atomic_prior_pct") is not None and mb_old.get("seats_only_pct") is not None:
            mb_old["hybrid_pct"] = round(0.70 * mb_old["atomic_prior_pct"] + 0.30 * mb_old["seats_only_pct"], 2)
        ag_old = new_sem.get("anchor_grading")
        if isinstance(ag_old, dict) and ag_old.get("applied") and mb_old.get("hybrid_pct") is not None:
            u_new = float(mb_old["hybrid_pct"])
            mapped = float(ag_old["anchor_mapped_pct"])
            w_anc = float(ag_old.get("anchor_weight", 0.50))
            post_new = round(max(5.0, min(95.0, (1.0 - w_anc) * u_new + w_anc * mapped)), 2)
            ag_old["unanchored_hybrid_pct"] = u_new
            ag_old["post_anchor_pct"] = post_new
            ag_old["shift_pp"] = round(post_new - u_new, 2)
            mb_old["unanchored_hybrid_pct"] = u_new
            mb_old["post_anchor_pct"] = post_new
            mb_old["anchor_grading"] = ag_old
            new_sem["semantic_pct"] = round(post_new, 1)
    orig_scope = str(new_sem.get("original_calibration_scope_hash") or new_sem.get("calibration_scope_hash") or orig_cfg)
    new_sem["original_calibration_scope_hash"] = orig_scope
    new_sem["config_hash"] = orig_cfg if preset == orig_preset else f"{orig_cfg}:rw:{preset}"
    new_sem["calibration_scope_hash"] = orig_scope if preset == orig_preset else f"{orig_scope}:rw:{preset}"
    new_sem["reweighted_from"] = orig_preset if preset != orig_preset else None
    new_sem["reading_differs"] = sem_mod.split_reading(new_sem.get("viewer_impulse"), new_sem["semantic_pct"])
    scope_key, prior_pairs, prior_triples = _collect_semantic_prior_triples(cards, obs, series, now, new_sem, saved["opening"])
    new_sem["loop_calibration"] = _compute_semantic_loop_calibration(
        new_sem["semantic_pct"],
        new_sem.get("math_breakdown"),
        bool((new_sem.get("anchor_grading") or {}).get("applied")),
        prior_pairs,
        prior_triples,
        scope_key,
        allow_adaptive_blend=not _is_atomic_only_semantic(new_sem),
    )
    official_fc = _build_official_forecast(
        local_raw=saved["raw"],
        local_cand=saved["candidate"],
        local_primary=saved["primary"],
        local_choice=saved["choice"],
        sem_record=new_sem,
        now=now,
        history_keys=cur_hist_keys,
        all_hist_sha=all_hist_sha,
    )
    chain_id = saved.get("preview_chain_id") or secrets.token_hex(12)
    new_saved = dict(saved, semantic=new_sem, official_forecast=official_fc, at=now.isoformat(), preview_chain_id=chain_id)
    nonce = secrets.token_hex(16)
    new_ticket = nonce + "." + digest((nonce + compact(new_saved)).encode())
    conn.execute("UPDATE previews SET used_card=? WHERE ticket=?", ("reweighted:" + new_ticket[:12], ticket.strip()))
    conn.execute(
        "INSERT INTO previews(ticket, series, source, opening, model, has_semantic, created_at, payload, used_card) "
        "VALUES (?,?,?,?,?,?,?,?,NULL)",
        (new_ticket, series, saved["source"], saved["opening"], MODEL, 1, now.isoformat(), compact(new_saved)),
    )
    b5_rec = new_saved.get("baseline5_receipt") or {"mean_pct": None, "reason": "release_history_unverified"}
    return dict(
        jump_2s_pct=official_fc["official_pct"],
        official_forecast_pct=official_fc["official_pct"],
        official_forecast=official_fc,
        local_primary_pct=round(float(new_saved["primary"]), 1),
        source=new_saved["choice"],
        candidate_pct=new_saved["candidate"],
        fixed_pct=new_saved["raw"],
        history_median_pct=new_saved["median"],
        recent5_settled_mean_pct=new_saved.get("recent5_settled_mean"),
        baseline5_mean_pct=b5_rec.get("mean_pct"),
        baseline5_reason=b5_rec.get("reason"),
        prior_n=new_saved["n"],
        timeline=new_saved.get("timeline", []),
        signal_outside_2sd=new_saved["extrapolation"],
        opening=new_saved["opening"],
        card=None,
        preview_token=new_ticket,
        model=MODEL,
        notice=WARNING,
        edit_test=new_saved.get("edit_test", ""),
        human_guess_pct=new_saved.get("human_guess"),
        practice_guess_pct=new_saved.get("practice_guess"),
        guess_frozen=True,
        supersedes=None,
        semantic=new_sem,
    )


def lock_from_preview(conn, series, ticket, now, supersede=None, include_semantic=True, strip_semantic_text=False):
    """P0-A1: Atomically lock an existing one-time preview ticket with ZERO second model call."""
    if not isinstance(ticket, str) or not ticket.strip():
        raise ValueError("缺少有效预览票据，请先预览再登记")
    _ensure_aux_tables(conn)
    row = conn.execute(
        "SELECT series, model, payload, used_card FROM previews WHERE ticket=?",
        (ticket.strip(),),
    ).fetchone()
    if row is None:
        raise ValueError("预览票据不存在或已失效，请重新预览")
    p_series, p_model, raw_payload, used_card = row
    if p_series != series:
        raise ValueError("预览票据不属于当前系列，请重新预览")
    if p_model != MODEL:
        raise ValueError("预览后本地模型版本已变化，请重新预览")
    if used_card is not None:
        raise ValueError("该预览已完成登记，不可重复提交。原卡 " + used_card)

    saved = _load_preview(ticket.strip(), raw_payload)
    if saved["series"] != series or saved["model"] != MODEL:
        raise ValueError("预览版本或系列不符")
    cards, obs, revs = history_full(conn)
    evidence = {"source": saved["source"], "opening": saved["opening"]}
    superseded_card = _validate_predict_preconditions(
        cards, obs, revs, series, evidence, preview=False, supersede=supersede
    )

    # Reject silently changing history between preview and lock
    current_history_keys = [k for k, _, _ in _eligible_outcome_items(cards, obs, series, now)]
    if (current_history_keys != saved.get("history", [])
            or saved.get("all_history_sha256") != _history_digest(cards, obs, series, now)):
        raise ValueError("预览后本系列有新记录入账，为避免静默改数，请重新预览后再登记")

    if (saved.get("baseline5_receipt", {}).get("mean_pct") is not None and
            any(c["series"] == series and k not in obs and k not in revs and k != superseded_card
                for k, c in cards.items())):
        raise ValueError("预览后出现待结算作品，请重新核实完整发布历史并预览")
    chain_id = saved.get("preview_chain_id")
    data = {k: v for k, v in saved.items() if k not in ("edit_test", "preview_chain_id")}
    data["previewed_at"] = data["at"]
    data["at"] = now.isoformat()
    if superseded_card:
        data["supersedes"] = superseded_card
    if not include_semantic:
        data.pop("semantic", None)
    elif isinstance(data.get("semantic"), dict):
        _validate_semantic_contract(data["semantic"])
        if strip_semantic_text:
            data["semantic"] = _strip_semantic_free_text(data["semantic"])

    official_fc = _build_official_forecast(
        local_raw=data["raw"],
        local_cand=data["candidate"],
        local_primary=data["primary"],
        local_choice=data["choice"],
        sem_record=data.get("semantic"),
        now=now,
        history_keys=current_history_keys,
        all_hist_sha=saved.get("all_history_sha256"),
    )
    data["official_forecast"] = official_fc

    if superseded_card:
        archive(
            conn,
            "revocation",
            dict(kind="revocation", card=superseded_card, series=series, reason="replaced_cut", at=now.isoformat()),
        )
    token = archive(conn, "prediction", data)
    if strip_semantic_text or not include_semantic:
        # P0-3: Scrub the locked preview AND every ancestor/sibling preview in the same reweight chain!
        cand_rows = conn.execute(
            "SELECT ticket, payload, used_card FROM previews WHERE series=? AND opening=?",
            (series, saved["opening"]),
        ).fetchall()
        # Follow multi-hop legacy reweighted:<prefix> ancestor links when preview_chain_id is absent.
        legacy_chain = {ticket.strip()}
        if chain_id is None:
            grew = True
            while grew:
                grew = False
                prefixes = {"reweighted:" + t[:12] for t in legacy_chain}
                for r_ticket, _, r_used in cand_rows:
                    if r_ticket not in legacy_chain and r_used in prefixes:
                        legacy_chain.add(r_ticket)
                        grew = True
        for r_ticket, r_payload, r_used in cand_rows:
            try:
                r_obj = json.loads(r_payload)
            except (ValueError, TypeError):
                r_obj = None
            same_row = r_ticket == ticket.strip()
            same_chain = bool(chain_id and isinstance(r_obj, dict) and r_obj.get("preview_chain_id") == chain_id)
            legacy_reweight_anc = chain_id is None and r_ticket in legacy_chain
            if not (same_row or same_chain or legacy_reweight_anc):
                continue
            if isinstance(r_obj, dict):
                if isinstance(r_obj.get("semantic"), dict):
                    r_obj["semantic"] = _strip_semantic_free_text(r_obj["semantic"]) if include_semantic else None
                new_payload = compact(r_obj)
            else:
                new_payload = "{}"
            new_used = token if same_row else (r_used or ("scrubbed:" + token[:12]))
            conn.execute("UPDATE previews SET used_card=?, payload=? WHERE ticket=?", (new_used, new_payload, r_ticket))
    else:
        conn.execute("UPDATE previews SET used_card=? WHERE ticket=?", (token, ticket.strip()))
    # Hygiene: purge unused previews older than 24h in this series.
    cutoff_iso = (now - dt.timedelta(hours=24)).isoformat()
    conn.execute("DELETE FROM previews WHERE series=? AND used_card IS NULL AND created_at < ?", (series, cutoff_iso))

    b5_rec = data.get("baseline5_receipt") or {"mean_pct": None, "reason": "release_history_unverified"}
    return dict(
        jump_2s_pct=official_fc["official_pct"],
        official_forecast_pct=official_fc["official_pct"],
        official_forecast=official_fc,
        local_primary_pct=round(float(data["primary"]), 1),
        source=data["choice"],
        candidate_pct=data["candidate"],
        fixed_pct=data["raw"],
        history_median_pct=data["median"],
        recent5_settled_mean_pct=data.get("recent5_settled_mean"),
        baseline5_mean_pct=b5_rec.get("mean_pct"),
        baseline5_reason=b5_rec.get("reason"),
        prior_n=data["n"],
        timeline=data.get("timeline", []),
        signal_outside_2sd=data["extrapolation"],
        opening=saved["opening"],
        card=token,
        preview_token=None,
        model=MODEL,
        notice=WARNING,
        edit_test=saved.get("edit_test", ""),
        human_guess_pct=data.get("human_guess"),
        practice_guess_pct=data.get("practice_guess"),
        guess_frozen=True,
        supersedes=superseded_card,
        semantic=data.get("semantic"),
    )


def _duel_stats(tool_pred, human_guess, actual):
    tool_err = round(abs(tool_pred - actual), 4)
    if human_guess is None:
        return None, None, None
    human_err = round(abs(human_guess - actual), 4)
    human_signed = round(human_guess - actual, 4)
    if abs(human_err - tool_err) < 1e-6:
        winner = "tie"
    elif human_err < tool_err:
        winner = "human"
    else:
        winner = "tool"
    return human_err, human_signed, winner


def settle(conn, args, now):
    cards, obs, revs = history_full(conn)
    c = cards.get(args.card)
    if not c or c["series"] != args.series or args.card in obs or args.card in revs:
        raise ValueError("卡不存在、系列不同、已撤销或已经结算")
    if not args.confirm_native_organic or not 0 <= args.jump <= 100 or not math.isfinite(args.jump):
        raise ValueError("请核对同帖、同版、自然流量、后台原生两秒跳出率（百分数）")
    if not re.fullmatch(r"[1-9][0-9]{4,24}", args.post):
        raise ValueError("需填写规范数字作品号")
    post = digest(args.post.encode())
    if any(o["post"] == post for o in obs.values()):
        raise ValueError("同帖已经结算")
    if source_hash(Path(args.video)) != c["source"]:
        raise ValueError("实发文件和发前母片不同")
    p, t = timestamp(args.published), timestamp(args.captured)
    if not timestamp(c["at"]) < p <= t <= now:
        raise ValueError("发前封存、发布、取数、入账的时序不符")
    if not 86400 <= (t - p).total_seconds() < 90000:
        raise ValueError("主窗为满24至未满25小时。其他窗口不写入校准库")
    archive(
        conn,
        "result",
        dict(
            kind="result",
            card=args.card,
            post=post,
            actual=args.jump,
            published=p.isoformat(),
            captured=t.isoformat(),
            entered=now.isoformat(),
        ),
    )
    ofc = c.get("official_forecast") if isinstance(c.get("official_forecast"), dict) else None
    official_pct = float(ofc["official_pct"]) if (ofc and ofc.get("official_pct") is not None) else float(c["primary"])
    e_official = abs(official_pct - args.jump)
    e_local_primary = abs(c["primary"] - args.jump)
    e_fixed = abs(c["raw"] - args.jump)
    hg = c.get("human_guess")
    h_err, h_signed, winner = _duel_stats(official_pct, hg, args.jump)
    r5 = c.get("recent5_settled_mean")
    b5_rec = c.get("baseline5_receipt")
    strict_b5_gain = None
    if isinstance(b5_rec, dict) and b5_rec.get("mean_pct") is not None:
        strict_b5_gain = round(b5.paired(b5_rec, official_pct, args.jump), 4)

    out = dict(
        card=args.card,
        official_forecast_pct=round(official_pct, 1),
        error_pp=round(e_official, 4),
        official_error_pp=round(e_official, 4),
        local_error_pp=round(e_local_primary, 4),
        fixed_error_pp=round(e_fixed, 4),
        signed_pred_minus_actual_pp=round(official_pct - args.jump, 4),
        gain_vs_median_pp=None if c["median"] is None else round(abs(c["median"] - args.jump) - e_official, 4),
        gain_vs_recent5_settled_pp=None if r5 is None else round(abs(r5 - args.jump) - e_official, 4),
        gain_vs_strict_baseline5_pp=strict_b5_gain,
        human_guess_pct=hg,
        practice_guess_pct=c.get("practice_guess"),
        human_error_pp=h_err,
        human_signed_error_pp=h_signed,
        duel_winner=winner,
        formal_benchmark_eligible=False,
        notice=WARNING,
    )
    sem = c.get("semantic")
    if isinstance(sem, dict) and sem.get("semantic_pct") is not None:
        sem_raw_pct = float(sem["semantic_pct"])
        sem_adopted = _semantic_adopted_pct(sem)
        se_adopted = abs(sem_adopted - args.jump)
        se_raw = abs(sem_raw_pct - args.jump)
        out["semantic_pct"] = sem_adopted
        out["semantic_raw_pct"] = round(sem_raw_pct, 1)
        out["semantic_error_pp"] = round(se_adopted, 4)
        out["semantic_raw_error_pp"] = round(se_raw, 4)
        rk_s = sem.get("recognized_known_work")
        out["semantic_known_work"] = rk_s if isinstance(rk_s, bool) else None
        out["semantic_recognition_checked"] = sem.get("recognition_checked", isinstance(rk_s, bool))
        out["semantic_vs_fixed_gain_pp"] = round(e_fixed - se_adopted, 4)
        out["semantic_vs_primary_gain_pp"] = round(e_local_primary - se_adopted, 4)
    return out


def build_share_card(conn, series, card_key):
    """Build a shareable scorecard excluding direct identifiers, paths, and private notes."""
    cards, obs, revs = history_full(conn)
    c = cards.get(card_key)
    if not c or c["series"] != series:
        raise ValueError("卡不存在或不属于当前系列")
    if card_key in revs:
        raise ValueError("已撤销的卡不能生成对账成绩卡")
    o = obs.get(card_key)
    if not o:
        raise ValueError("该卡尚未完成次日回流核对，无法生成成绩分享卡")
    actual = o["actual"]
    ofc = c.get("official_forecast") if isinstance(c.get("official_forecast"), dict) else None
    official_pct = float(ofc["official_pct"]) if (ofc and ofc.get("official_pct") is not None) else float(c["primary"])
    e = round(abs(official_pct - actual), 2)
    signed = round(official_pct - actual, 2)
    hg = c.get("human_guess")
    h_err, _, winner = _duel_stats(official_pct, hg, actual)
    sem = c.get("semantic") if isinstance(c.get("semantic"), dict) else None

    sem_pct_out = None
    sem_err_out = None
    sem_raw_out = None
    sem_raw_err_out = None
    sem_excl = None
    if sem and sem.get("semantic_pct") is not None:
        if sem.get("recognized_known_work") is True:
            sem_excl = "recognized_known_work"
        elif not str(sem.get("model_version") or "").strip():
            sem_excl = "missing_model_version"
        else:
            adopted = _semantic_adopted_pct(sem)
            raw_s = round(float(sem["semantic_pct"]), 1)
            sem_pct_out = round(adopted, 1)
            sem_err_out = round(abs(adopted - actual), 2)
            sem_raw_out = raw_s
            sem_raw_err_out = round(abs(raw_s - actual), 2)

    r5 = c.get("recent5_settled_mean")
    b5_rec = c.get("baseline5_receipt") if isinstance(c.get("baseline5_receipt"), dict) else None
    strict_b5 = b5_rec.get("mean_pct") if b5_rec else None
    gain = None if c["median"] is None else round(abs(c["median"] - actual) - abs(official_pct - actual), 2)
    gain_r5 = None if r5 is None else round(abs(r5 - actual) - abs(official_pct - actual), 2)

    anc_applied = bool(sem and (sem.get("anchor_grading") or {}).get("applied"))
    anc_refs_used = int(ofc["anchor_refs_used"]) if (ofc and ofc.get("anchor_refs_used") is not None) else (2 if anc_applied else 0)
    prior_settled_n = int(ofc["prior_settled_n"]) if (ofc and ofc.get("prior_settled_n") is not None) else int(c.get("n") or 0)
    eff_mode = ofc.get("predictor_mode") if ofc else ("local_calibrated" if c.get("choice") == "candidate" else "local_raw")
    if anc_refs_used > 0 and eff_mode == "ai_zero_shot":
        eff_mode = "ai_anchor_assisted_legacy"
    uses_history = bool(anc_refs_used > 0 or (ofc and (ofc.get("memory_used") or ofc.get("ai_gate_active"))) or c.get("choice") == "candidate")
    prior_label = f"发前合格对账 {prior_settled_n} 条" + (f" · 本票另用 {anc_refs_used} 条旧片标尺" if anc_refs_used > 0 else "")

    return {
        "schema": f"ai-screening-room/share-card/{VERSION}",
        "privacy_guarantee": "成绩卡不含视频文件、作品号、账号名、系列代号、本机路径与私有假设等直接身份字段",
        "window_label": "满24至未满25小时 · 原生自然流",
        "predictor_mode": eff_mode,
        "model_mode": "local_plus_semantic" if sem_pct_out is not None else ("personal_calibrated" if c["choice"] == "candidate" else "local_physical"),
        "official_forecast_pct": round(official_pct, 1),
        "official_error_pp": e,
        "tool_forecast_pct": round(official_pct, 1),
        "local_primary_forecast_pct": round(float(c["primary"]), 1),
        "fixed_forecast_pct": round(c["raw"], 1),
        "human_guess_pct": None if hg is None else round(hg, 1),
        "actual_2s_pct": round(actual, 2),
        "tool_error_pp": e,
        "tool_signed_error_pp": signed,
        "human_error_pp": None if h_err is None else round(h_err, 2),
        "duel_winner": winner,
        "gain_vs_median_pp": gain,
        "median_forecast_pct": c["median"],
        "recent5_settled_mean_pct": None if r5 is None else round(r5, 3),
        "strict_baseline5_mean_pct": None if strict_b5 is None else round(strict_b5, 3),
        "gain_vs_recent5_settled_pp": gain_r5,
        "semantic_forecast_pct": sem_pct_out,
        "semantic_error_pp": sem_err_out,
        "semantic_raw_forecast_pct": sem_raw_out,
        "semantic_raw_error_pp": sem_raw_err_out,
        "semantic_excluded_reason": sem_excl,
        "prior_n": c["n"],
        "prior_settled_n": prior_settled_n,
        "anchor_refs_used": anc_refs_used,
        "uses_history": uses_history,
        "prior_history_label": prior_label,
        "disclaimer": "本机自报实验记录，逐条摘要校验，非外部认证。",
    }


def paired_report(vals):
    if not vals:
        return {"n": 0}
    gains = [b-a for a,b in vals]
    n = len(gains)
    return dict(n=n, tool_mae_pp=round(statistics.fmean(a for a,b in vals),3),
                baseline_mae_pp=round(statistics.fmean(b for a,b in vals),3),
                gain_pp=round(statistics.fmean(gains),3),
                wins=sum(g>1e-7 for g in gains), ties=sum(abs(g)<=1e-7 for g in gains),
                gain_without_best_pp=round((sum(gains)-max(gains))/(n-1),3) if n>1 else None,
                over_5pp=sum(a>5 for a,b in vals))


def status(conn, series, now):
    cards, obs, revs = history_full(conn)
    malformed_keys = [k for k, c in cards.items() if isinstance(c, dict) and c.get("series") == series and not _card_has_valid_model(c)]
    valid_cards = {k: c for k, c in cards.items() if _card_has_valid_model(c)}
    pending = [
        {
            "card": k,
            "opening": c.get("opening"),
            "locked_at": c["at"],
            "tool_forecast_pct": c["official_forecast"]["official_pct"] if isinstance(c.get("official_forecast"), dict) else c["primary"],
            "official_forecast_pct": c["official_forecast"]["official_pct"] if isinstance(c.get("official_forecast"), dict) else c["primary"],
            "predictor_label": c["official_forecast"].get("predictor_label", "") if isinstance(c.get("official_forecast"), dict) else "本机声画估计",
            "human_guess_pct": c.get("human_guess"),
            "practice_guess_pct": c.get("practice_guess"),
            "has_semantic": isinstance(c.get("semantic"), dict),
            "supersedes": c.get("supersedes"),
            "model": c["model"],
        }
        for k, c in valid_cards.items()
        if c.get("series") == series and k not in obs and k not in revs
    ]
    revoked = [
        {
            "card": k,
            "locked_at": valid_cards[k]["at"],
            "revoked_at": r["at"],
            "reason": r["reason"],
            "tool_forecast_pct": _official_pct(valid_cards[k]),
            "official_forecast_pct": _official_pct(valid_cards[k]),
            "local_primary_forecast_pct": valid_cards[k]["primary"],
        }
        for k, r in revs.items()
        if k in valid_cards and valid_cards[k].get("series") == series
    ]
    pairs = pool(valid_cards, {k: o for k, o in obs.items() if k in valid_cards}, series, now)
    paired = [p for p in pairs if p[0]["median"] is not None]
    signs = [_official_pct(c) - y for c, y in pairs[-3:]]
    drift = None
    if len(signs) == 3:
        drift = "连续高估" if min(signs) > 0 else ("连续低估" if max(signs) < 0 else None)
    local_signs = [c["primary"] - y for c, y in pairs[-3:]]
    local_drift = None
    if len(local_signs) == 3:
        local_drift = "连续高估" if min(local_signs) > 0 else ("连续低估" if max(local_signs) < 0 else None)

    settled_history = []
    human_wins = tool_wins = ties = 0
    human_errs = []
    tool_duel_errs = []

    # P1-1 & P1-2: Separate unfamiliar vs familiar vs missing_version, and raw vs primary, stratified by model version
    unfam_sem_errs = []
    unfam_fixed_errs = []
    unfam_primary_errs = []
    familiar_n = 0
    missing_ver_n = 0
    by_model_version = {}

    settled_items = [
        (k, valid_cards[k], o)
        for k, o in obs.items()
        if k in valid_cards and valid_cards[k].get("series") == series
    ]
    settled_items.sort(key=lambda it: (timestamp(it[2]["published"]), timestamp(it[2]["entered"]), it[0]))

    for k, c, o in settled_items:
        actual = o["actual"]
        ofc = c.get("official_forecast") if isinstance(c.get("official_forecast"), dict) else None
        official_pct = float(ofc["official_pct"]) if (ofc and ofc.get("official_pct") is not None) else float(c["primary"])
        t_err = round(abs(official_pct - actual), 2)
        raw_err = round(abs(float(c["raw"]) - actual), 2)
        hg = c.get("human_guess")
        h_err, _, winner = _duel_stats(official_pct, hg, actual)
        if winner == "human":
            human_wins += 1
        elif winner == "tool":
            tool_wins += 1
        elif winner == "tie":
            ties += 1
        if h_err is not None:
            human_errs.append(h_err)
            tool_duel_errs.append(abs(official_pct - actual))

        sem = c.get("semantic") if isinstance(c.get("semantic"), dict) else None
        sem_known = None
        has_ver = False
        sem_adopted = _semantic_adopted_pct(sem) if sem else None
        if sem and sem.get("semantic_pct") is not None:
            sem_known = sem.get("recognized_known_work") is True
            has_ver = isinstance(sem.get("model_version"), str) and bool(sem["model_version"].strip())
            if sem_known:
                familiar_n += 1
            elif not has_ver:
                missing_ver_n += 1
            else:
                se = abs(sem_adopted - actual)
                fe = abs(c["raw"] - actual)
                pe = abs(c["primary"] - actual)
                if c["model"] == MODEL:
                    unfam_sem_errs.append(se)
                    unfam_fixed_errs.append(fe)
                    unfam_primary_errs.append(pe)
                ver_key = "|".join((c["model"], sem.get("provider") or "unknown", sem.get("requested_model") or "unknown", sem["model_version"].strip(), sem.get("config_hash") or "legacy"))
                bucket = by_model_version.setdefault(ver_key, {"n": 0, "sem": [], "fixed": [], "primary": []})
                bucket["n"] += 1
                bucket["sem"].append(se)
                bucket["fixed"].append(fe)
                bucket["primary"].append(pe)

        settled_history.append(
            {
                "card": k,
                "opening": c.get("opening"),
                "locked_at": c["at"],
                "published": o["published"],
                "settled_at": o["entered"],
                "model": c["model"],
                "window_tier": "24h_strict",
                "traffic": "organic",
                "predictor_mode": ofc.get("predictor_mode") if ofc else ("local_calibrated" if c["choice"] == "candidate" else "local_raw"),
                "official_forecast_pct": round(official_pct, 1),
                "tool_forecast_pct": round(official_pct, 1),
                "local_primary_forecast_pct": round(float(c["primary"]), 1),
                "fixed_forecast_pct": c["raw"],
                "human_guess_pct": hg,
                "practice_guess_pct": c.get("practice_guess"),
                "recent5_settled_mean_pct": c.get("recent5_settled_mean"),
                "actual_2s_pct": actual,
                "official_error_pp": t_err,
                "tool_error_pp": t_err,
                "raw_error_pp": raw_err,
                "human_error_pp": None if h_err is None else round(h_err, 2),
                "duel_winner": winner,
                "semantic_pct": sem_adopted,
                "semantic_raw_pct": None if not sem else sem.get("semantic_pct"),
                "semantic_known_work": sem_known,
                "semantic_eligible": sem_known is False and has_ver and not bool(sem and (sem.get("anchor_grading") or {}).get("applied")),
                "anchor_refs_used": int(ofc["anchor_refs_used"]) if (ofc and ofc.get("anchor_refs_used") is not None) else (2 if bool(sem and (sem.get("anchor_grading") or {}).get("applied")) else 0),
                "uses_history": bool((sem and (sem.get("anchor_grading") or {}).get("applied")) or (ofc and (ofc.get("memory_used") or ofc.get("ai_gate_active"))) or c.get("choice") == "candidate"),
            }
        )

    duel_summary = {
        "duel_n": len(human_errs),
        "human_wins": human_wins,
        "tool_wins": tool_wins,
        "ties": ties,
        "human_mae_pp": round(statistics.mean(human_errs), 2) if human_errs else None,
        "tool_mae_pp": round(statistics.mean(tool_duel_errs), 2) if tool_duel_errs else None,
    }
    by_ver_clean = {
        vk: {
            "unfamiliar_n": b["n"],
            "semantic_mae_pp": round(statistics.mean(b["sem"]), 2),
            "fixed_mae_pp": round(statistics.mean(b["fixed"]), 2),
            "primary_mae_pp": round(statistics.mean(b["primary"]), 2),
        }
        for vk, b in by_model_version.items()
    }
    semantic_summary = {
        "unfamiliar_n": len(unfam_sem_errs),
        "familiar_n": familiar_n,
        "missing_version_n": missing_ver_n,
        "semantic_mae_pp": round(statistics.mean(unfam_sem_errs), 2) if unfam_sem_errs else None,
        "fixed_mae_pp": round(statistics.mean(unfam_fixed_errs), 2) if unfam_fixed_errs else None,
        "primary_mae_pp": round(statistics.mean(unfam_primary_errs), 2) if unfam_primary_errs else None,
        "by_model_version": by_ver_clean,
    }

    comparable = [
        (abs((c["official_forecast"]["official_pct"] if isinstance(c.get("official_forecast"), dict) else c["primary"]) - y),
         abs(c["recent5_settled_mean"] - y))
        for c, y in pairs if c.get("recent5_settled_mean") is not None
    ]
    recent5_now = _recent5_settled_mean(valid_cards, {k: o for k, o in obs.items() if k in valid_cards}, series, now)
    sem_scope_states = {}
    sem_scope_triples = {}
    sem_scope_allow_adp = {}
    seen_scope_openings = set()
    for _, c, o in settled_items:
        # 39-C: Share exact _is_eligible_semantic_card guard with prediction (requires current MODEL, excludes legacy).
        if _is_eligible_semantic_card(c, series, now, o) is None:
            continue
        sem = c.get("semantic")
        if not isinstance(sem, dict) or sem.get("semantic_pct") is None:
            continue
        if (sem.get("anchor_grading") or {}).get("applied"):
            continue
        sk = _semantic_calibration_scope_key(series, sem)
        if sk is None:
            continue
        op_h = c.get("opening")
        if op_h and (sk, op_h) in seen_scope_openings:
            continue
        if op_h:
            seen_scope_openings.add((sk, op_h))
        y = float(o["actual"])
        sem_scope_states.setdefault(sk, []).append((float(sem["semantic_pct"]), y))
        sem_scope_allow_adp[sk] = sem_scope_allow_adp.get(sk, True) and (not _is_atomic_only_semantic(sem))
        mb = sem.get("math_breakdown") if isinstance(sem.get("math_breakdown"), dict) else {}
        if mb.get("atomic_prior_pct") is not None and mb.get("seats_only_pct") is not None:
            sem_scope_triples.setdefault(sk, []).append((float(mb["atomic_prior_pct"]), float(mb["seats_only_pct"]), y))
    ref_pt = recent5_now if recent5_now is not None else 33.0
    sem_loop_by_scope = {
        sk: _compute_semantic_loop_calibration(
            ref_pt,
            {"atomic_prior_pct": ref_pt, "seats_only_pct": ref_pt} if sem_scope_triples.get(sk) else None,
            False,
            pts,
            sem_scope_triples.get(sk, []),
            sk,
            allow_adaptive_blend=sem_scope_allow_adp.get(sk, False),
        )
        for sk, pts in sem_scope_states.items()
    }
    if len(sem_loop_by_scope) == 1:
        sem_loop_state = next(iter(sem_loop_by_scope.values()))
    elif len(sem_loop_by_scope) > 1:
        base_idle = cal_mod.empirical_bayes_calibrate(ref_pt, [])
        base_idle["scope_ambiguous"] = True
        base_idle["scope_count"] = len(sem_loop_by_scope)
        base_idle["active_scope_count"] = sum(1 for v in sem_loop_by_scope.values() if v.get("gate_active"))
        base_idle["max_scope_n_prior"] = max(int(v.get("n_prior") or 0) for v in sem_loop_by_scope.values())
        base_idle["status_note"] = f"当前版本存在 {len(sem_loop_by_scope)} 个不同模型/配置分桶（其中 {base_idle['active_scope_count']} 个已开门控）；请按具体配置查看，未以单个分桶代表整个系列。"
        sem_loop_state = base_idle
    else:
        sem_loop_state = cal_mod.empirical_bayes_calibrate(ref_pt, [])
    pairwise_anchors = cal_mod.build_pairwise_anchors(settled_history)
    settled_total_valid = len(settled_items)
    settled_legacy = max(0, settled_total_valid - len(pairs))
    return dict(
        model=MODEL,
        series=series,
        settled_current=len(pairs),
        settled_total=settled_total_valid,
        settled_legacy=settled_legacy,
        malformed_cards_count=len(malformed_keys),
        malformed_notice=(f"检测到 {len(malformed_keys)} 条缺少 model 字段的异常记录已隔离（需迁移检查），未纳入统计或校准。" if malformed_keys else None),
        paired_recent5=paired_report(comparable),
        recent5_settled_mean_pct=recent5_now,
        pending_all_versions=pending,
        revoked_cards=revoked,
        settled_history=settled_history,
        duel_summary=duel_summary,
        semantic_summary=semantic_summary,
        semantic_loop_calibration=sem_loop_state,
        semantic_loop_by_scope=sem_loop_by_scope,
        pairwise_anchors=pairwise_anchors,
        paired_n=len(paired),
        paired_mae_pp=summarize(paired),
        next_choice=choose(pairs),
        drift_check=drift,
        local_drift_check=local_drift,
        notice=WARNING,
    )


def main():
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument("--db", type=Path, default=Path.home() / ".ai-screening-room" / "local.sqlite")
    cli.add_argument("--series", default="default", help="Use a unique local alias per account and series")
    sub = cli.add_subparsers(dest="cmd", required=True)

    pred = sub.add_parser("predict")
    pred.add_argument("video")
    pred.add_argument("--preview", action="store_true", help="Explore an edit without registering it")
    pred.add_argument("--persist-preview", action="store_true", help="Compatibility option. Personal previews always persist.")
    pred.add_argument("--human-guess", type=float, default=None, help="Optional creator guess (0-100) frozen on first reveal")
    pred.add_argument("--supersede", default=None, help="Optional unsettled old card ID to revoke as replaced_cut")
    pred.add_argument("--semantic", action="store_true", help="Opt-in multimodal semantic challenger (default OFF)")
    pred.add_argument("--allow-external-api", action="store_true", help="Required explicit confirmation for --semantic")
    pred.add_argument("--semantic-provider", choices=("doubao", "deepseek", "gemini", "openai_compat"), default=None)
    pred.add_argument("--semantic-model", default=None)
    pred.add_argument("--semantic-base-url", default=None)
    pred.add_argument("--audience-preset", choices=("target_pool", "cold_broad", "breakout_wide", "emotion_drama", "knowledge_ip"), default="target_pool")
    pred.add_argument("--protocol", choices=("two_window", "single_pass"), default="single_pass")
    pred.add_argument("--seat-scale-mode", choices=("direct_prob", "natural_freq"), default=None)
    pred.add_argument("--scalar-mode", choices=("atomic_shrunk", "atomic_raw", "legacy_hybrid_70_30"), default="atomic_shrunk")
    pred.add_argument("--reasoning-effort", choices=("auto", "minimal", "low", "medium", "high"), default=None)
    pred.add_argument("--thinking-level", choices=("auto", "low", "medium", "high", "xhigh"), default=None)
    pred.add_argument("--timeout-s", type=float, default=None, help="Hard HTTP deadline in seconds (5–360; default 120, high/xhigh/two_window 240)")
    pred.add_argument("--decision-scorer", action="store_true", help="Gemini only: decouple official scalar using gemini-decision-1 (v1beta, +1 call, 0 output tokens)")
    pred.add_argument("--no-decouple-atomic", action="store_true", help="Combine W2 seats and atomic director into 1 call (legacy 3-call two_window)")
    pred.add_argument("--early-glance", action="store_true", help="Use [0, 0.50s) first-glance W1 window + 180px squint thumbnail")
    pred.add_argument("--behavior-gates", action="store_true", help="Enable 3 structured behavioral gate risk items (b1-b3)")
    pred.add_argument("--use-dual-anchors", action="store_true", help="Paused in v0.8.6 (local side-by-side inspection only; passing this flag exits cleanly with 0 API calls)")
    pred.add_argument("--anchors-file", default=None, help="Path to series anchor meta.json inside db parent anchors/ dir")
    pred.add_argument("--allow-history-memory", action="store_true", help="Opt-in: inject numeric-only prior error memory from the single most-recent settled version+config bucket (never mixes versions; cannot pre-verify upcoming response model_version; default OFF)")
    pred.add_argument("--no-memory", action="store_true", help="Compatibility flag (history memory is now OFF by default)")
    pred.add_argument("--complete-release-history", action="store_true", help="Attest that series log covers all releases")

    lp = sub.add_parser("lock-preview")
    lp.add_argument("ticket")
    lp.add_argument("--supersede", default=None)
    lp.add_argument("--drop-semantic", action="store_true", help="Switch official forecast back to local physical baseline only")
    lp.add_argument("--strip-semantic-text", action="store_true", help="Keep AI numeric score/version for calibration while stripping free-text quotes")

    rw = sub.add_parser("reweight-preview")
    rw.add_argument("ticket")
    rw.add_argument("--audience-preset", choices=("target_pool", "cold_broad", "breakout_wide", "emotion_drama", "knowledge_ip"), required=True)

    sub.add_parser("status")

    s = sub.add_parser("settle", description="同一实发母片，发布满 24 小时、未满 25 小时取数 [24h, 25h)。取数和发布时间均须含时区。")
    for k in ("card", "video"):
        s.add_argument(k)
    for k in ("post", "published", "captured"):
        s.add_argument("--" + k, required=True)
    s.add_argument("--jump", type=float, required=True, help="抖音后台原生 2 秒跳出率，百分数 0 到 100，不带百分号")
    s.add_argument("--confirm-native-organic", action="store_true")

    rv = sub.add_parser("revoke")
    rv.add_argument("card")
    rv.add_argument("--reason", choices=VALID_REVOKE_REASONS, default="unpublished")

    sc_p = sub.add_parser("share-card")
    sc_p.add_argument("card")

    ns = sub.add_parser("note-set")
    ns.add_argument("card")
    ns.add_argument("--text", default=None)
    ns.add_argument("--text-stdin", action="store_true", help="Read private note from stdin instead of CLI argv")

    ng = sub.add_parser("note-get")
    ng.add_argument("card")

    cab = sub.add_parser("compare-ab", help="Shadow bidirectional AB/BA opening comparison via gemini-decision-1 (2 calls, never edits ledger)")
    cab.add_argument("video_a")
    cab.add_argument("video_b")
    cab.add_argument("--allow-external-api", action="store_true", help="Required explicit confirmation to send two 2s clips to Gemini")
    cab.add_argument("--margin", type=float, default=0.10, help="Abstain threshold on bidirectional score margin (default 0.10)")
    cab.add_argument("--timeout-s", type=float, default=120.0, help="HTTP timeout in seconds (default 120)")

    r4 = sub.add_parser("rank-4", help="Diagnostic 4-way risk triage from local JSON candidates (never edits ledger)")
    r4.add_argument("input_json", type=Path, help="JSON file containing list (or {candidates: [...]}) of {id, pred_pct, opening?, actual_pct?}")
    r4.add_argument("--margin", type=float, default=0.5, help="Abstain when top-2 predicted risk gap < margin pp (default 0.5)")
    r4.add_argument("--evaluate", action="store_true", help="Also evaluate C(n,4) quartets when every candidate has actual_pct")

    args = cli.parse_args()
    if args.cmd == "rank-4":
        import rank4 as rank4_mod
        data = json.loads(args.input_json.read_text(encoding="utf-8-sig"))
        if isinstance(data, dict) and "candidates" in data:
            data = data["candidates"]
        if not isinstance(data, list):
            raise ValueError("JSON 须为候选数组或含 candidates 数组的对象。")
        res = rank4_mod.rank_candidates(data, margin_pp=args.margin)
        if args.evaluate:
            pairs = []
            for it in data:
                p_val = it.get("pred_pct") if isinstance(it, dict) else None
                y_val = (it.get("actual_pct") if isinstance(it, dict) else None)
                if not (rank4_mod.is_valid_rate(p_val) and rank4_mod.is_valid_rate(y_val)):
                    raise ValueError("--evaluate 要求每条候选均提供有效的 pred_pct 与 actual_pct。")
                pairs.append((float(p_val), float(y_val)))
            res["quartet_eval"] = rank4_mod.evaluate_quartets(pairs)
            res["quartet_loo"] = rank4_mod.leave_one_out_quartets(pairs)
        print(json.dumps(res, ensure_ascii=False, indent=2, allow_nan=False))
        return
    if args.cmd == "compare-ab":
        import semantic as sem_mod
        res = sem_mod.compare_openings_ab_ba(
            Path(args.video_a), Path(args.video_b),
            allow_external_api=bool(args.allow_external_api),
            margin=args.margin,
            timeout_s=args.timeout_s,
        )
        print(json.dumps(res, ensure_ascii=False, indent=2))
        return
    if not re.fullmatch(r"[\w.-]{1,48}", args.series):
        raise ValueError("系列用简短代号")

    # Pre-validate arguments BEFORE opening media or calling any external API (P0-A1)
    if args.cmd == "predict":
        if args.human_guess is not None:
            _valid_pct(args.human_guess, "我的猜数")
        if getattr(args, "use_dual_anchors", False) or getattr(args, "anchors_file", None):
            raise ValueError("v0.8.6 已暂停联网双标尺外发与混分（请仅在本地做 3 帧人眼并排对照；已阻止外发，0 次调用、未生成票据）。")
        if args.semantic and not args.semantic_provider:
            raise ValueError("请选择 --semantic-provider，未选择接收方时不会外发。")
        if args.semantic and not args.allow_external_api:
            raise ValueError("语义挑战者默认关闭：必须显式确认允许发送 [0, 2.000s) 切片到外部 API 后才能运行。")
        if args.semantic and args.scalar_mode == "legacy_hybrid_70_30":
            import semantic as sem_mod
            req_m = (args.semantic_model or "").strip().lower().removeprefix("models/")
            if bool(args.decision_scorer) or (args.semantic_provider == "gemini" and req_m == sem_mod.DECISION_MODEL_ID):
                raise ValueError("gemini-decision-1 校准打分器禁止与 legacy_hybrid_70_30 混用（已阻止外发，未计费）。")

    evidence = inspect_opening(args.video) if args.cmd == "predict" else None

    db = args.db.expanduser().resolve()
    # The sample is a disposable exercise. Every real reveal must survive process exit.
    if args.series == "sample" and (args.cmd != "predict" or not args.preview or args.semantic):
        raise ValueError("sample 仅用于本机合成演示预览，请为自己的作品换一个系列代号")
    pure_cold_preview = args.series == "sample"
    if not pure_cold_preview:
        db.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    conn = sqlite3.connect(":memory:" if pure_cold_preview else db, timeout=15.0)
    conn.execute("PRAGMA busy_timeout=15000")
    if not pure_cold_preview and os.name == "posix" and db.exists():
        try:
            os.chmod(db, 0o600)
        except OSError:
            pass

    try:
        with conn:
            conn.execute("BEGIN IMMEDIATE")
            conn.execute("CREATE TABLE IF NOT EXISTS log(key TEXT PRIMARY KEY, kind TEXT, payload TEXT)")
            now = dt.datetime.now(dt.timezone.utc)
            if args.cmd == "predict":
                cards, obs, revs = history_full(conn)
                # P0-A1: Validate duplicates & supersede BEFORE ANY external semantic API call!
                _validate_predict_preconditions(
                    cards, obs, revs, args.series, evidence, preview=args.preview, supersede=args.supersede
                )
                sem_res = None
                reused_ticket = None
                if args.semantic:
                    import semantic as sem_mod
                    prov = args.semantic_provider
                    req_model = args.semantic_model or str(sem_mod.PROVIDER_DEFAULTS[prov]["model"])
                    req_base = sem_mod.provider_endpoint(prov, args.semantic_base_url)
                    anchor_refs = None
                    decouple_at = not bool(args.no_decouple_atomic)
                    early_g = bool(args.early_glance)
                    beh_g = bool(args.behavior_gates)
                    use_anc = False
                    use_dec = bool(args.decision_scorer)
                    is_dec_standalone = prov == "gemini" and req_model.strip().lower().removeprefix("models/") == sem_mod.DECISION_MODEL_ID
                    eff_ssm = args.seat_scale_mode if args.seat_scale_mode is not None else ("natural_freq" if args.protocol == "two_window" else sem_mod.DEFAULT_SEAT_SCALE_MODE)
                    mem_note = ""
                    if (not pure_cold_preview) and (not is_dec_standalone) and bool(args.allow_history_memory) and (not bool(args.no_memory)):
                        scope_cfg_hash = sem_mod.compute_semantic_config_hash(
                            model_id=req_model,
                            provider=prov,
                            base_url=req_base,
                            audience_preset=args.audience_preset,
                            protocol=args.protocol,
                            decouple_atomic=decouple_at,
                            early_glance_mode=early_g,
                            enable_behavior_gates=beh_g,
                            anchor_digests=None,
                            anchor_mode=use_anc,
                            seat_scale_mode=eff_ssm,
                            scalar_mode=args.scalar_mode,
                            reasoning_effort=args.reasoning_effort,
                            thinking_level=args.thinking_level,
                            use_decision_scorer=use_dec,
                        )
                        mem_note = _build_error_memory_note(
                            cards, obs, args.series, now,
                            provider=prov, preset=args.audience_preset,
                            model=req_model, protocol=args.protocol,
                            preprocessing=sem_mod.SEMANTIC_PREPROCESSING,
                            use_dual_anchors=use_anc,
                            target_opening=evidence["opening"],
                            config_hash=scope_cfg_hash,
                        )
                    if not args.preview and decouple_at and not (early_g or beh_g or use_anc or mem_note):
                        cur_hist = [k for k, _, _ in _eligible_outcome_items(cards, obs, args.series, now)]
                        reused_ticket, cached = _find_reusable_preview(
                            conn, args.series, evidence["source"], evidence["opening"], cur_hist, True,
                            req_model, _history_digest(cards, obs, args.series, now),
                            provider=prov, base_url=req_base, audience_preset=args.audience_preset,
                            protocol=args.protocol,
                            seat_scale_mode=eff_ssm,
                            scalar_mode=args.scalar_mode,
                            reasoning_effort=args.reasoning_effort,
                            thinking_level=args.thinking_level,
                            use_decision_scorer=use_dec,
                            memory_used=False,
                        )
                        if cached and isinstance(cached.get("semantic"), dict):
                            sem_res = dict(cached["semantic"], source=evidence["source"], opening=evidence["opening"])
                    if sem_res is None:
                        sem_res = sem_mod.run_semantic_challenger(
                            Path(args.video),
                            allow_external_api=bool(args.allow_external_api),
                            model_id=req_model,
                            provider=prov,
                            base_url=args.semantic_base_url,
                            audience_preset=args.audience_preset,
                            protocol=args.protocol,
                            decouple_atomic=decouple_at,
                            use_dual_anchors=use_anc,
                            anchor_refs=anchor_refs,
                            early_glance_mode=early_g,
                            enable_behavior_gates=beh_g,
                            memory_note=mem_note or None,
                            seat_scale_mode=eff_ssm,
                            scalar_mode=args.scalar_mode,
                            reasoning_effort=args.reasoning_effort,
                            thinking_level=args.thinking_level,
                            timeout_s=args.timeout_s,
                            use_decision_scorer=use_dec,
                        )
                    sem_res["requested_model"] = req_model
                    sem_res["provider"] = prov
                result = predict(
                    conn,
                    args.series,
                    evidence,
                    now,
                    args.preview,
                    human_guess=args.human_guess,
                    supersede=args.supersede,
                    semantic=sem_res,
                    complete_release_history=bool(args.complete_release_history),
                    reused_ticket=reused_ticket,
                )
            elif args.cmd == "lock-preview":
                result = lock_from_preview(
                    conn,
                    args.series,
                    args.ticket,
                    now,
                    supersede=args.supersede,
                    include_semantic=not bool(args.drop_semantic),
                    strip_semantic_text=bool(args.strip_semantic_text),
                )
            elif args.cmd == "reweight-preview":
                result = reweight_preview(conn, args.series, args.ticket, args.audience_preset, now)
            elif args.cmd == "settle":
                result = settle(conn, args, now)
            elif args.cmd == "revoke":
                result = revoke(conn, args.series, args.card, args.reason, now)
            elif args.cmd == "share-card":
                result = build_share_card(conn, args.series, args.card)
            elif args.cmd == "note-set":
                note_text = sys.stdin.read() if args.text_stdin else args.text
                if note_text is None:
                    raise ValueError("请通过 --text 或 --text-stdin 提供私有假设内容")
                result = set_private_hypothesis(conn, args.series, args.card, note_text, now)
            elif args.cmd == "note-get":
                result = get_private_hypothesis(conn, args.series, args.card)
            else:
                result = status(conn, args.series, now)
    finally:
        conn.close()
    print(json.dumps(result, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    try:
        main()
    except (ValueError, KeyError, TypeError, OSError, sqlite3.Error) as e:
        print(str(e) if type(e) == ValueError else "输入、媒体或本机数据库异常。请在本机复核。", file=sys.stderr)
        sys.exit(2)
