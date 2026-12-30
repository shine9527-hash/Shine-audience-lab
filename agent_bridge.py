#!/usr/bin/env python3
"""Agent-Native Local Multimodal Bridge for Shine Audience Lab (DF-001 / v1.8.0).

Lets native multimodal Coding Agents (Antigravity Gemini, Claude Code, Codex, etc.) drive
the full Shine Audience Lab engine (strict <2.000s / <5.000s physical slicing, 0-2s barrel
shortboard detection, 2-5s continuity scoring, order-swapped 0-5s PK, deterministic AI
Shot-Revision Brief, and 24h loop ledger calibration) using their built-in native video+audio
perception — with ZERO extra REST API key and strict provenance isolation (`agent_native_sealed`).

Pure Python stdlib + FFmpeg. Zero third-party dependencies.
"""
from __future__ import annotations

import argparse
import json
import pathlib
import shutil
import subprocess
import sys
from typing import Any

ROOT = pathlib.Path(__file__).resolve().parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from personal import jev_xray, loop_memory, mm_engine, pk_fact_verify  # noqa: E402

BRIDGE_SCHEMA = "shine-agent-bridge-v1"
DEFAULT_TIER = "tier3_agent_native"
DEFAULT_MODEL = "antigravity-gemini-native"
AGENT_PROVENANCE = "agent_native_sealed"


def build_agent_prompt_2s(source_has_audio: bool) -> str:
    keys_json = ", ".join(f'"{k}": 5' for k in mm_engine.UNIVERSAL_18D_KEYS)
    if source_has_audio:
        media_note = "这是一条严格截断的前 2.000 秒含原声原生短视频切片（物理截断，无任何 2 秒后画面或声音）。请同时看画面与听原声（口播语气、配乐、停顿节奏）。"
        heard_hint = '"heard_0_2s": "30字内听到的原声/口播/配乐事实"'
    else:
        media_note = "这是一条严格截断的前 2.000 秒静音视频切片（无音轨，严禁编造任何声音、口播或配乐）。"
        heard_hint = '"heard_0_2s": ""'
    return (
        f"你是抖音手机端 0 记忆陌生观众理解器。{media_note}\n"
        "请严守「画面未演即未发生」原则：绝不编造 2 秒后的画面、人数或精确跳出率百分比。\n"
        "为 18 项感受打 0 到 10 的整数分，并按「看到啥 / 听到啥 / 第一感受 / 我在等什么 / 什么情况下会划走 / 谁留谁划 / 只改一处」输出严格 JSON：\n"
        f'{{{keys_json}, "seen_0_1s": "25字内", "seen_1_2s": "25字内", "seen_0_2s": "40字内画面证据", '
        f'{heard_hint}, "felt_first_reaction": "35字内第一感受", "waiting_for": "35字内此刻还在等什么", '
        '"motive_practical_buyer": "30字内想实用的人在等什么，无明确对象留空", '
        '"motive_casual_browser": "30字内看热闹路人在等什么，无明确对象留空", "leave_trigger": "35字内什么情况下会划走", '
        '"behavior_who_stays": "30字内谁可能留下", "behavior_who_leaves": "30字内谁容易划走", '
        '"one_line_edit_tip": "40字内只改一处的具体声画动作"}'
    )


def build_agent_prompt_5s(source_has_audio: bool) -> str:
    if source_has_audio:
        media_note = "这是一条严格截断的前 5.000 秒含原声原生短视频切片。请同时看画面与听原声，严禁编造 5 秒后的内容或任何留存百分比。"
    else:
        media_note = "这是一条严格截断的前 5.000 秒静音视频切片（无音轨，严禁编造声音或 5 秒后内容）。"
    return (
        f"你是抖音公域 0 记忆陌生观众，专门诊断「0–2 秒留住后，2–5 秒有没有兑现承诺」。{media_note}\n"
        "请按 4 项维度打 0–10 分（任一项 <= 4.0 将按木桶短板降档为红灯建议先改）：\n"
        "- same_metric_payoff（同指标兑现）：2–5 秒是否顺着前 2 秒同一个问题/指标给出看得见的证据、推进或对比，而非抛抽象标签/空黑话；\n"
        "- wait_vs_doubt（真实续看动力）：第 5 秒结束时，陌生人是否真想继续看第 6 秒；\n"
        "- no_early_pitch（防早切推销）：前 5 秒是否克制，没有过早切入空口卖课/吹战绩/硬广推销；\n"
        "- visual_continuity（视觉承接减负）：手机小屏下画面焦点是否清晰、节奏不拖沓。\n"
        '请只输出严格 JSON：{"verdict_headline": "35字内一句话结论", "hook_expectation_0_2s": "45字内前2秒建立的期待", '
        '"what_happens_2_5s": "55字内2到5秒实际演了什么", "drop_risk_moment": "45字内最容易掉人的秒点与原因", '
        '"one_line_fix_2_5s": "50字内只改一处的具体改法", '
        '"scores": {"same_metric_payoff": 7, "wait_vs_doubt": 6, "no_early_pitch": 8, "visual_continuity": 6}}'
    )


def build_agent_prompt_pk_5s(aud1: bool, aud2: bool) -> str:
    if aud1 and aud2:
        mnote = "两条候选均为严格截断的前 5.000 秒含原声原生视频，请同时看画面并听原声，严禁编造 5 秒后内容。"
    elif not aud1 and not aud2:
        mnote = "两条候选均为严格截断的前 5.000 秒静音视频，严禁编造任何声音或 5 秒后内容。"
    else:
        mnote = f"两条候选均严格截断前 5.000 秒（第1条{'含原声' if aud1 else '静音'}，第2条{'含原声' if aud2 else '静音'}），严禁编造静音片段声音或 5 秒后内容。"
    return (
        f"你是抖音公域前 5 秒选片盲测裁判，请站在「正常刷信息流的真实陌生路人」视角判断。{mnote}\n"
        "请同时比较两条候选的「0–2 秒停看」与「2–5 秒续看」，判断哪一条 5 秒完播率更高、更能让陌生路人留到第 6 秒：\n"
        "1. 0–2 秒先看「手机小屏一眼可读性 + 听感节奏 + 真实停看钩子」：\n"
        "   - 严扣【视觉/听感劝退硬伤】：满屏暗沉、密密麻麻看不清小字、静止拖沓或机械油腻腔；\n"
        "   - 精准区分【空口卖课/硬广 vs 真实实验/界面演示】：真正要严扣防备税（ad_alarm）的是空口承诺教你涨粉赚钱、浮夸晒战绩或直接推销买课买货；"
        "不要因为画风偏深色/科技感或展示一个真实测试/实验演示界面，就误判成卖课广告！\n"
        "2. 2–5 秒严查「具体实证兑现 vs 空喊概念黑话」：谁顺着前 2 秒抛出的问题给出了看得见的画面证据、真实验推进、直观对比或同指标落地，谁就更稳；"
        "2–5 秒只给抽象标签、空泛结论或堆砌行业黑话却拿不出具体对比证据的，必须重扣 payoff！\n"
        "请先分别写清两条前 5 秒的体感与评分，再综合给出胜负概率 p_first_better（0.0 到 1.0，>0.5 表示第一条前 5 秒更留人，<0.5 表示第二条更留人，必须与你给的两条评分保持一致，严禁偏袒排在第一条的视频）。\n"
        '请严格按以下字段顺序输出纯 JSON：{"first_summary": "45字内第一条前5秒观众体感与隐患", "second_summary": "45字内第二条前5秒观众体感与隐患", '
        '"first_ad_alarm": 5, "second_ad_alarm": 5, "first_payoff_2_5s": 7, "second_payoff_2_5s": 6, '
        '"diff_reason": "55字内核心胜负差异（说清0-2s可读性/听感或2-5s实证兑现差距）", "p_first_better": 0.55, '
        '"first_edit_tip": "35字内第一条只改一处", "second_edit_tip": "35字内第二条只改一处"}'
    )


def slice_video_for_agent(src_video: pathlib.Path, out_dir: pathlib.Path) -> dict[str, Any]:
    src = pathlib.Path(src_video).resolve(strict=True)
    out = pathlib.Path(out_dir).resolve()
    out.mkdir(parents=True, exist_ok=True)
    clip_2s = out / "clip_2s.mp4"
    clip_5s = out / "clip_5s.mp4"
    meta_2s = mm_engine.slice_strict_2s_mp4(src, clip_2s)
    meta_5s = mm_engine.slice_strict_5s_mp4(src, clip_5s)
    has_aud_2s = bool(meta_2s.get("has_audio"))
    has_aud_5s = bool(meta_5s.get("has_audio"))
    probe_audio_2s = out / "probe_audio_2s.wav"
    audio_probe_2s_path = ""
    audio_probe_2s_status = "no_audio"
    if has_aud_2s:
        try:
            ap2 = mm_engine.extract_native_audio_probe_wav(src, probe_audio_2s, window_sec=2.0)
        except Exception:
            ap2 = None
        if ap2 and probe_audio_2s.is_file():
            audio_probe_2s_path = str(probe_audio_2s)
            audio_probe_2s_status = "ok"
        else:
            probe_audio_2s.unlink(missing_ok=True)
            audio_probe_2s_status = "unavailable"
    probe_audio_5s = out / "probe_audio_5s.wav"
    audio_probe_5s_path = ""
    audio_probe_5s_status = "no_audio"
    if has_aud_5s:
        try:
            ap5 = mm_engine.extract_native_audio_probe_wav(src, probe_audio_5s, window_sec=5.0)
        except Exception:
            ap5 = None
        if ap5 and probe_audio_5s.is_file():
            audio_probe_5s_path = str(probe_audio_5s)
            audio_probe_5s_status = "ok"
        else:
            probe_audio_5s.unlink(missing_ok=True)
            audio_probe_5s_status = "unavailable"
    sha_2s = str(meta_2s["sha256"])
    sha_5s = str(meta_5s["sha256"])
    manifest = {
        "schema": "shine-agent-slice-manifest-v1",
        "source_name": src.name,
        "opening_sha16": sha_2s[:16],
        "opening_content_id_v1": meta_2s.get("opening_content_id_v1"),
        "payload_sha_2s": sha_2s,
        "payload_sha_5s": sha_5s,
        "source_has_audio": has_aud_2s,
        "source_has_audio_5s": has_aud_5s,
        "modality_2s": "native_video_audio_2s" if has_aud_2s else "native_video_silent_2s",
        "modality_5s": "native_video_audio_5s" if has_aud_5s else "native_video_silent_5s",
        "duration_2s": round(float(meta_2s.get("duration_s") or 0.0), 3),
        "duration_5s": round(float(meta_5s.get("duration_s") or 0.0), 3),
        "clip_2s_path": str(clip_2s),
        "clip_5s_path": str(clip_5s),
        "audio_probe_2s_path": audio_probe_2s_path,
        "audio_probe_2s_status": audio_probe_2s_status,
        "audio_probe_5s_path": audio_probe_5s_path,
        "audio_probe_5s_status": audio_probe_5s_status,
        "prompt_2s": build_agent_prompt_2s(has_aud_2s),
        "prompt_5s": build_agent_prompt_5s(has_aud_5s),
    }
    (out / "manifest.json").write_text(json.dumps(manifest, ensure_ascii=False, indent=2), encoding="utf8")
    return manifest


def evaluate_agent_2s(
    manifest: dict[str, Any],
    raw_eval: dict[str, Any],
    *,
    data_dir: pathlib.Path,
    account_scope: str = "default",
    track: str = "talk",
    model_id: str = DEFAULT_MODEL,
    prediction_profile: str = "official_strict",
    seal: bool = False,
    import_actual_pct: float | None = None,
    import_actual_5s_pct: float | None = None,
    published_at_epoch: float | None = None,
    now_epoch: float | None = None,
) -> dict[str, Any]:
    if not isinstance(raw_eval, dict):
        raise ValueError("eval-json 必须是 JSON 对象。")
    op16 = str(manifest.get("opening_sha16") or "").strip().lower()
    if len(op16) != 16:
        raise ValueError("manifest 缺少有效的 16 位 opening_sha16。")
    has_aud = bool(manifest.get("source_has_audio"))
    modality = "native_video_audio_2s" if has_aud else "native_video_silent_2s"

    # Guard against forbidden percentage predictions in opinion/judgment fields
    # (never falsely block verbatim on-screen numbers in seen_0_1s / seen_1_2s / seen_0_2s / heard_0_2s!)
    for k in (
        "felt_first_reaction", "waiting_for", "motive_practical_buyer", "motive_casual_browser",
        "leave_trigger", "behavior_who_stays", "behavior_who_leaves", "one_line_edit_tip",
    ):
        txt_val = str(raw_eval.get(k) or "")
        if mm_engine._has_forbidden_pred_pct(txt_val):
            raise ValueError(f"字段 {k} 包含未验证的留存或跳出百分比预测，已拦截。")

    vec = mm_engine.vector_from_18d(raw_eval, scale="raw_0_10")
    card = mm_engine._build_audience_card(
        raw_eval,
        audio_observed=has_aud,
        audio_note=("已看画面并听原声（原生前 2 秒视频）。" if has_aud else "当前切片无有效音轨，未听原声。"),
    )
    hist = loop_memory.load_settled_mm_history(
        data_dir,
        account_scope=account_scope,
        track=track,
        tier=DEFAULT_TIER,
        model_id=model_id,
        modality=modality,
        bank_sha=None,
        source_has_audio=has_aud,
        dim=18,
        exclude_opening=op16,
        include_imported_refs=True,
        provenance=AGENT_PROVENANCE,
    )
    n_imp = sum(1 for r in hist if r.get("source_kind") == "imported_history_reference")
    n_pre = len(hist) - n_imp
    est = mm_engine.predict_complete_stdlib(
        hist,
        vec,
        track=track,
        query_op16=op16,
        use_fixed_share_base=True,
        expected_config={
            "tier": DEFAULT_TIER,
            "model_id": model_id,
            "modality": modality,
            "source_has_audio": has_aud,
        },
        now_ts=now_epoch,
        prediction_profile=prediction_profile,
    )
    expert_raw_18 = est.pop("expert_raw_18_internal", None)
    est.setdefault("controls", {})
    est["controls"]["n_imported_ref"] = n_imp
    est["controls"]["n_prepublish_settled"] = n_pre
    est["controls"]["n_settled"] = len(hist)

    brief = mm_engine.build_shot_revision_brief_stdlib(
        audience_card=card,
        shortboard_alert=est.get("shortboard_alert_2s"),
        source_has_audio=has_aud,
        audio_observed=has_aud,
        predicted_pct=est.get("predicted_pct"),
        shadow_pct=(est.get("shadow_challenger") or {}).get("predicted_pct"),
        track=track,
    )

    sealed_info = None
    if seal:
        if prediction_profile != "official_strict":
            raise ValueError("仅 official_strict 档位允许封存发前票（history_trained 仅作预览，不写票据）。")
        sealed_info = loop_memory.record_prepublish(
            data_dir,
            opening_sha16=op16,
            tier=DEFAULT_TIER,
            predicted_pct=float(est["predicted_pct"]),
            account_scope=account_scope,
            track=track,
            model_id=model_id,
            algorithm_version=mm_engine.VERSION,
            provenance=AGENT_PROVENANCE,
            base_pred=est.get("base_pred"),
            anchor_pct=est.get("anchor_pct"),
            controls=est.get("controls"),
            top_neighbors=est.get("top_neighbors"),
            prediction_snapshot=est,
            audience_card=card,
            expert_raw_18=expert_raw_18,
            prior_applied=bool(est.get("prior_applied")),
            prior_version=est.get("prior_version"),
            edit_advice=str(card.get("one_line_edit_tip") or ""),
            edit_advice_present=bool(card.get("advice_present")),
            seen_0_1s=str(raw_eval.get("seen_0_1s") or ""),
            seen_1_2s=str(raw_eval.get("seen_1_2s") or ""),
            modality=modality,
            source_has_audio=has_aud,
            sent_audio_to_cloud=False,
            silence_padded=not has_aud,
            includes_audio=has_aud,
            vec=vec,
            bank_sha=None,
            shadow_challenger=est.get("shadow_challenger"),
            opening_content_id_v1=manifest.get("opening_content_id_v1"),
            now_epoch=now_epoch,
        )

    imported_info = None
    if import_actual_pct is not None:
        item: dict[str, Any] = {
            "opening_sha16": op16,
            "opening_content_id_v1": manifest.get("opening_content_id_v1"),
            "actual_pct": float(import_actual_pct),
            "vec": vec,
            "card_summary": {
                "seen_0_2s": card.get("seen_0_2s", ""),
                "heard_0_2s": card.get("heard_0_2s", ""),
                "felt_first_reaction": card.get("felt_first_reaction", ""),
                "waiting_for": card.get("waiting_for", ""),
                "one_line_edit_tip": card.get("one_line_edit_tip", ""),
            },
        }
        if import_actual_5s_pct is not None:
            item["actual_5s_pct"] = float(import_actual_5s_pct)
        if published_at_epoch is not None:
            item["published_at_epoch"] = float(published_at_epoch)
        else:
            item["confirmed_24h"] = True
        imported_info = loop_memory.import_history_references(
            data_dir,
            account_scope=account_scope,
            track=track,
            tier=DEFAULT_TIER,
            model_id=model_id,
            modality=modality,
            source_has_audio=has_aud,
            bank_sha=None,
            items=[item],
            now_epoch=now_epoch,
        )

    return {
        "schema": BRIDGE_SCHEMA,
        "command": "score-2s",
        "provenance": AGENT_PROVENANCE,
        "tier": DEFAULT_TIER,
        "track": track,
        "model_id": model_id,
        "modality": modality,
        "audio_observed": has_aud,
        "opening_sha16": op16,
        "prediction": est,
        "audience_card": card,
        "shot_revision_brief": brief,
        "sealed_ticket": (
            {"ticket_id": sealed_info["record"]["ticket_id"], "reused": sealed_info["reused"], "ledger_sha": sealed_info["ledger_sha"]}
            if sealed_info else None
        ),
        "imported_reference": (
            {"imported_count": imported_info["imported_count"], "skipped_duplicate_count": imported_info["skipped_duplicate_count"], "total_in_scope": imported_info["imported_reference_total_in_scope"]}
            if imported_info else None
        ),
        "outbound_rest_api_calls": 0,
    }


def evaluate_agent_5s(
    manifest: dict[str, Any],
    raw_eval: dict[str, Any],
    *,
    model_id: str = DEFAULT_MODEL,
    track: str | None = None,
    score_2s_result: dict[str, Any] | None = None,
) -> dict[str, Any]:
    if not isinstance(raw_eval, dict):
        raise ValueError("eval-json 必须是 JSON 对象。")
    has_aud = bool(manifest.get("source_has_audio_5s") if "source_has_audio_5s" in manifest else manifest.get("source_has_audio"))
    modality = "native_video_audio_5s" if has_aud else "native_video_silent_5s"
    raw_sc = raw_eval.get("scores")
    if not isinstance(raw_sc, dict):
        raise ValueError("5 秒续看诊断缺少四维评分 scores。")
    dims = []
    vals = []
    for k, lbl in mm_engine.FIVE_SEC_DIMS:
        v = mm_engine._check_finite_number(raw_sc.get(k), k, 0.0, 10.0)
        rv = round(float(v), 1)
        vals.append(rv)
        dims.append({"key": k, "label": lbl, "score": rv})
    overall = round(sum(vals) / len(vals), 1)
    min_v = min(vals)
    capped = False
    if min_v <= 4.0 or overall < 5.0:
        tier, tone, label = "rewrite", "red", "2–5 秒易断崖掉人，建议先改"
        capped = overall >= 5.0 and min_v <= 4.0
    elif overall < 6.5:
        tier, tone, label = "tweak", "yellow", "2–5 秒承接偏弱，建议微调"
    elif overall < 8.0:
        tier, tone, label = "tweak", "yellow", "方向可拍，2–5 秒还能更紧"
    else:
        tier, tone, label = "ready", "green", "前 5 秒承接扎实，值得试拍"

    def _c(k: str, lim: int = 140) -> str:
        s = str(raw_eval.get(k) or "").strip()[:lim]
        if not has_aud and mm_engine._has_ungrounded_audio_claim(s):
            return ""
        if mm_engine._has_forbidden_pred_pct(s):
            raise ValueError("模型输出包含未验证的留存或完播百分比预测，已拦截。")
        return s

    five_sec_card = {
        "schema": "shine-5s-continuity-v1",
        "model": model_id,
        "provider": "agent_native",
        "modality": modality,
        "audio_observed": has_aud,
        "audio_note": "已听原声并看前 5 秒连续视频。" if has_aud else "当前仅看前 5 秒静音视频，未听原声。",
        "verdict_headline": _c("verdict_headline", 80) or label,
        "hook_expectation_0_2s": _c("hook_expectation_0_2s", 120),
        "what_happens_2_5s": _c("what_happens_2_5s", 140),
        "drop_risk_moment": _c("drop_risk_moment", 120),
        "one_line_fix_2_5s": _c("one_line_fix_2_5s", 140),
        "score": {
            "overall_10": overall,
            "scale": 10,
            "tier": tier,
            "tone": tone,
            "label": label,
            "capped_by_shortboard": capped,
            "dims": dims,
            "disclaimer": "模拟观众 2–5 秒续看参考分（满分 10 分，非精确 5 秒完播率预测）",
        },
        "outbound_calls": 0,
    }
    prev_card = (score_2s_result or {}).get("audience_card") if isinstance(score_2s_result, dict) else None
    prev_pred = (score_2s_result or {}).get("prediction") if isinstance(score_2s_result, dict) else None
    eff_track = str(
        track
        or ((score_2s_result or {}).get("track") if isinstance(score_2s_result, dict) else None)
        or "other"
    ).strip() or "other"
    brief = mm_engine.build_shot_revision_brief_stdlib(
        audience_card=prev_card,
        five_sec_card=five_sec_card,
        shortboard_alert=(prev_pred or {}).get("shortboard_alert_2s") if isinstance(prev_pred, dict) else None,
        source_has_audio=has_aud,
        audio_observed=has_aud,
        predicted_pct=(prev_pred or {}).get("predicted_pct") if isinstance(prev_pred, dict) else None,
        track=eff_track,
    )
    return {
        "schema": BRIDGE_SCHEMA,
        "command": "score-5s",
        "provenance": AGENT_PROVENANCE,
        "track": eff_track,
        "opening_sha16": str(manifest.get("opening_sha16") or ""),
        "continuity_5s": five_sec_card,
        "shot_revision_brief": brief,
        "outbound_rest_api_calls": 0,
    }


def build_pk_5s_prompts_for_manifests(a_manifest: dict[str, Any], b_manifest: dict[str, Any]) -> dict[str, Any]:
    aud_a = bool(a_manifest.get("source_has_audio_5s") if "source_has_audio_5s" in a_manifest else a_manifest.get("source_has_audio"))
    aud_b = bool(b_manifest.get("source_has_audio_5s") if "source_has_audio_5s" in b_manifest else b_manifest.get("source_has_audio"))
    return {
        "schema": BRIDGE_SCHEMA,
        "command": "pk-5s-prompt",
        "a_clip_5s_path": str(a_manifest.get("clip_5s_path") or ""),
        "b_clip_5s_path": str(b_manifest.get("clip_5s_path") or ""),
        "source_has_audio_a_5s": aud_a,
        "source_has_audio_b_5s": aud_b,
        "prompt_fwd_a_then_b": build_agent_prompt_pk_5s(aud_a, aud_b),
        "prompt_rev_b_then_a": build_agent_prompt_pk_5s(aud_b, aud_a),
    }


def combine_agent_pk_5s(
    *,
    a_id: str,
    b_id: str,
    a_manifest: dict[str, Any],
    b_manifest: dict[str, Any],
    fwd_eval: dict[str, Any],
    rev_eval: dict[str, Any],
    model_id: str = DEFAULT_MODEL,
) -> dict[str, Any]:
    aud_a = bool(a_manifest.get("source_has_audio_5s") if "source_has_audio_5s" in a_manifest else a_manifest.get("source_has_audio"))
    aud_b = bool(b_manifest.get("source_has_audio_5s") if "source_has_audio_5s" in b_manifest else b_manifest.get("source_has_audio"))
    op_a = str(a_manifest.get("opening_sha16") or "").strip().lower()
    op_b = str(b_manifest.get("opening_sha16") or "").strip().lower()

    def _parse_pass(data: dict[str, Any], aud1: bool, aud2: bool) -> dict[str, Any]:
        if not isinstance(data, dict):
            raise ValueError("PK 单轮评估必须是 JSON 对象。")
        p_first = mm_engine._check_finite_number(data.get("p_first_better"), "p_first_better", 0.0, 1.0)
        reason_raw = str(data.get("diff_reason") or "").strip()[:160]
        if mm_engine._has_forbidden_pred_pct(reason_raw):
            raise ValueError("PK diff_reason 包含未验证百分比预测，已拦截。")
        audio_pol = "none" if (not aud1 and not aud2) else ("mixed" if (aud1 != aud2) else "both")
        reason, _ = mm_engine._verify_pk_free_text(reason_raw, window_sec=5.0, audio_policy=audio_pol)

        def _f(k: str, aud: bool, lim: int = 120) -> str:
            s = str(data.get(k) or "").strip()[:lim]
            if mm_engine._has_forbidden_pred_pct(s):
                raise ValueError(f"PK 字段 {k} 包含未验证百分比预测，已拦截。")
            clean_s, _ = mm_engine._verify_pk_free_text(
                s, window_sec=5.0, audio_policy=("both" if aud else "none")
            )
            return clean_s

        def _opt(k: str) -> float | None:
            v = data.get(k)
            if v is None or v == "":
                return None
            return round(mm_engine._check_finite_number(v, k, 0.0, 10.0), 1)

        return {
            "p_first_better": p_first,
            "diff_reason": reason,
            "first_ad_alarm": _opt("first_ad_alarm"),
            "second_ad_alarm": _opt("second_ad_alarm"),
            "first_payoff": _opt("first_payoff_2_5s"),
            "second_payoff": _opt("second_payoff_2_5s"),
            "first_summary": _f("first_summary", aud1),
            "second_summary": _f("second_summary", aud2),
            "first_edit_tip": _f("first_edit_tip", aud1, 100),
            "second_edit_tip": _f("second_edit_tip", aud2, 100),
        }

    fwd = _parse_pass(fwd_eval, aud_a, aud_b)
    rev = _parse_pass(rev_eval, aud_b, aud_a)

    def _avg(v1: float | None, v2: float | None) -> float | None:
        vals = [x for x in (v1, v2) if x is not None]
        return round(sum(vals) / len(vals), 1) if vals else None

    comb = mm_engine.combine_swapped_pk(
        float(fwd["p_first_better"]),
        float(rev["p_first_better"]),
        id_a=a_id,
        id_b=b_id,
        opening_a=op_a,
        opening_b=op_b,
        min_margin=mm_engine.OFFICIAL_PK_MIN_MARGIN,
        window_label="前 5 秒",
    )
    diff_ab = mm_engine._relabel_pk_ab(fwd["diff_reason"], a_id, b_id)
    diff_ba = mm_engine._relabel_pk_ab(rev["diff_reason"], b_id, a_id)
    clip_a_raw = str(a_manifest.get("clip_5s_path") or "").strip()
    clip_b_raw = str(b_manifest.get("clip_5s_path") or "").strip()
    media_a = clip_a_raw if (clip_a_raw and pathlib.Path(clip_a_raw).is_file()) else None
    media_b = clip_b_raw if (clip_b_raw and pathlib.Path(clip_b_raw).is_file()) else None

    def _probe_audio_codec(media_path: str | None) -> str:
        if not media_path:
            return ""
        ffprobe = shutil.which("ffprobe")
        if not ffprobe:
            return ""
        try:
            r = subprocess.run(
                [ffprobe, "-v", "error", "-select_streams", "a:0",
                 "-show_entries", "stream=codec_name", "-of", "default=nw=1:nk=1", media_path],
                capture_output=True, text=True, encoding="utf-8", timeout=15,
            )
            if r.returncode != 0:
                return ""
            return (r.stdout or "").strip().lower()
        except Exception:
            return ""

    def _resolve_audio_probe_5s(man: dict[str, Any], media_path: str | None, aud_obs: bool) -> str | None:
        if not aud_obs:
            return None
        ap_path = str(man.get("audio_probe_5s_path") or "").strip()
        ap_status = str(man.get("audio_probe_5s_status") or "").strip().lower()
        if ap_path and ap_status != "unavailable" and pathlib.Path(ap_path).is_file():
            return ap_path
        if (
            ap_status == "unavailable"
            or bool(ap_path)
            or str(man.get("schema") or "").strip() == "shine-agent-slice-manifest-v1"
        ):
            return pk_fact_verify.NATIVE_AUDIO_PROBE_FAILED
        # Legacy/ad-hoc manifest without native probe metadata: allow direct lossless PCM/FLAC/ALAC media
        # ONLY when ffprobe explicitly confirms a lossless codec; fail closed on unknown/failed probe or lossy AAC!
        if not media_path:
            return None
        codec = _probe_audio_codec(media_path)
        if codec.startswith("pcm_") or codec in ("flac", "alac"):
            return None
        return pk_fact_verify.NATIVE_AUDIO_PROBE_FAILED

    audio_probe_a = _resolve_audio_probe_5s(a_manifest, media_a, aud_a)
    audio_probe_b = _resolve_audio_probe_5s(b_manifest, media_b, aud_b)

    fv_res = pk_fact_verify.reconcile_bidirectional_pk(
        window_sec=5.0,
        id_a=a_id,
        id_b=b_id,
        card_a_ab={"summary": fwd["first_summary"], "one_line_edit_tip": fwd["first_edit_tip"]},
        card_a_ba={"summary": rev["second_summary"], "one_line_edit_tip": rev["second_edit_tip"]},
        card_b_ab={"summary": fwd["second_summary"], "one_line_edit_tip": fwd["second_edit_tip"]},
        card_b_ba={"summary": rev["first_summary"], "one_line_edit_tip": rev["first_edit_tip"]},
        diff_reason_ab=diff_ab,
        diff_reason_ba=diff_ba,
        combined=comb,
        media_a=media_a,
        media_b=media_b,
        audio_probe_media_a=audio_probe_a,
        audio_probe_media_b=audio_probe_b,
        audio_observed_a=aud_a,
        audio_observed_b=aud_b,
    )
    comb_final = fv_res["combined"] if isinstance(fv_res.get("combined"), dict) else comb
    card_a = pk_fact_verify.apply_card_patch(
        {
            "ad_alarm_0_2s": _avg(fwd["first_ad_alarm"], rev["second_ad_alarm"]),
            "payoff_2_5s": _avg(fwd["first_payoff"], rev["second_payoff"]),
            "summary": fwd["first_summary"] or rev["second_summary"],
            "one_line_edit_tip": fwd["first_edit_tip"] or rev["second_edit_tip"],
        },
        fv_res["card_a_patch"],
        fv_res["sanitized_tip_a"],
    )
    card_b = pk_fact_verify.apply_card_patch(
        {
            "ad_alarm_0_2s": _avg(fwd["second_ad_alarm"], rev["first_ad_alarm"]),
            "payoff_2_5s": _avg(fwd["second_payoff"], rev["first_payoff"]),
            "summary": fwd["second_summary"] or rev["first_summary"],
            "one_line_edit_tip": fwd["second_edit_tip"] or rev["first_edit_tip"],
        },
        fv_res["card_b_patch"],
        fv_res["sanitized_tip_b"],
    )
    return {
        "schema": "shine-pk-5s-swapped-v1",
        "bridge_schema": BRIDGE_SCHEMA,
        "provenance": AGENT_PROVENANCE,
        "model": model_id,
        "provider": "agent_native",
        "modality": "native_video_audio_5s" if (aud_a and aud_b) else "native_video_5s_mixed_or_silent",
        "audio_observed_a": aud_a,
        "audio_observed_b": aud_b,
        "p_a_when_first": fwd["p_first_better"],
        "p_b_when_first": rev["p_first_better"],
        "diff_reason_ab": diff_ab,
        "diff_reason_ba": diff_ba,
        "card_a": card_a,
        "card_b": card_b,
        "combined": comb_final,
        "official_recommendation": bool(comb_final.get("verdict") == "decided"),
        "fact_verification": fv_res["fact_verification"],
        "outbound_rest_api_calls": 0,
    }


def settle_ticket_by_id(
    data_dir: pathlib.Path,
    *,
    ticket_id: str,
    actual_pct: float,
    published_at_epoch: float,
    observed_at_epoch: float | None = None,
    actual_5s_pct: float | None = None,
    now_epoch: float | None = None,
) -> dict[str, Any]:
    led = loop_memory.load_ledger(data_dir)
    matches = [r for r in led.get("records") or [] if r.get("ticket_id") == ticket_id]
    if not matches:
        raise ValueError(f"未找到票号 {ticket_id} 对应的封存记录。")
    rec = matches[0]
    if rec.get("provenance") != AGENT_PROVENANCE:
        raise ValueError(
            f"agent_bridge.py 仅允许核对 provenance={AGENT_PROVENANCE} 的 Agent 封存票，"
            f"拒绝跨源改写 {rec.get('provenance')} 票据。"
        )
    # Never fabricate observed_at_epoch with time.time()! Pass None straight through to
    # loop_memory.settle_actual so missing observation timestamps stay early_preview.
    return loop_memory.settle_actual(
        data_dir,
        opening_sha16=str(rec["opening_sha16"]),
        actual_pct=float(actual_pct),
        actual_5s_pct=actual_5s_pct,
        account_scope=str(rec.get("account_scope") or "default"),
        ticket_id=ticket_id,
        published_at_epoch=float(published_at_epoch),
        observed_at_epoch=(float(observed_at_epoch) if observed_at_epoch is not None else None),
        now_epoch=now_epoch,
    )


def _read_json_file(path: str) -> dict[str, Any]:
    return json.loads(pathlib.Path(path).read_text(encoding="utf8"))


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Shine Audience Lab Agent-Native Multimodal Bridge (0 extra REST API key)")
    sub = parser.add_subparsers(dest="cmd", required=True)

    p_slice = sub.add_parser("slice", help="Physically slice strict <2.000s & <5.000s metadata-free native MP4s + prompts")
    p_slice.add_argument("video", help="Path to source video")
    p_slice.add_argument("--out-dir", required=True, help="Output directory for clip_2s.mp4, clip_5s.mp4, manifest.json")

    p_2s = sub.add_parser("score-2s", help="Run Shine 0-2s shortboard + loop prediction + revision brief from native Agent JSON")
    p_2s.add_argument("--manifest", required=True)
    p_2s.add_argument("--eval-json", required=True)
    p_2s.add_argument("--data-dir", default=str(ROOT / "personal-data"))
    p_2s.add_argument("--account", default="default")
    p_2s.add_argument("--track", default="talk")
    p_2s.add_argument("--model", default=DEFAULT_MODEL)
    p_2s.add_argument("--profile", default="official_strict", choices=["official_strict", "history_trained"])
    p_2s.add_argument("--seal", action="store_true", help="Seal prepublish ticket (provenance=agent_native_sealed)")
    p_2s.add_argument("--import-actual", type=float, default=None, help="Import past video into agent_native imported_references")
    p_2s.add_argument("--actual-5s", type=float, default=None)
    p_2s.add_argument("--out", default="", help="Optional path to save JSON output")

    p_5s = sub.add_parser("score-5s", help="Score 2-5s continuity + unified shot-revision brief from native Agent JSON")
    p_5s.add_argument("--manifest", required=True)
    p_5s.add_argument("--eval-json", required=True)
    p_5s.add_argument("--model", default=DEFAULT_MODEL)
    p_5s.add_argument("--track", default="", help="Optional track override (defaults to score-2s-out track)")
    p_5s.add_argument("--score-2s-out", default="", help="Optional JSON output from score-2s to merge into unified brief")
    p_5s.add_argument("--out", default="")

    p_pkp = sub.add_parser("pk-5s-prompt", help="Emit swapped-order (A->B and B->A) 0-5s blind PK prompts for two manifests")
    p_pkp.add_argument("--a-manifest", required=True)
    p_pkp.add_argument("--b-manifest", required=True)

    p_pk = sub.add_parser("pk-5s-combine", help="Combine swapped-order (A->B and B->A) 0-5s native Agent PK evaluations")
    p_pk.add_argument("--a-id", required=True)
    p_pk.add_argument("--b-id", required=True)
    p_pk.add_argument("--a-manifest", required=True)
    p_pk.add_argument("--b-manifest", required=True)
    p_pk.add_argument("--fwd-json", required=True)
    p_pk.add_argument("--rev-json", required=True)
    p_pk.add_argument("--model", default=DEFAULT_MODEL)
    p_pk.add_argument("--out", default="")

    p_settle = sub.add_parser("settle", help="Settle a pending ticket after real publishing (24-25h official window)")
    p_settle.add_argument("--ticket-id", required=True)
    p_settle.add_argument("--actual-pct", type=float, required=True)
    p_settle.add_argument("--actual-5s-pct", type=float, default=None)
    p_settle.add_argument("--published-at-epoch", type=float, required=True)
    p_settle.add_argument("--observed-at-epoch", type=float, default=None)
    p_settle.add_argument("--data-dir", default=str(ROOT / "personal-data"))

    p_status = sub.add_parser("status", help="Inspect pending tickets & imported references grouped by provenance")
    p_status.add_argument("--data-dir", default=str(ROOT / "personal-data"))
    p_status.add_argument("--account", default="default")
    p_status.add_argument("--track", default="talk")

    p_xray = sub.add_parser("xray-jev", help="Fast Brain causal retention X-Ray via Gemini Decisions v1beta (pure stdlib)")
    p_xray.add_argument("video", help="Path to source video")
    p_xray.add_argument("--profile", default="universal_short", choices=list(jev_xray.PROFILE_DEFAULT_CPS))
    p_xray.add_argument("--checkpoints", default="", help="Optional comma-separated seconds (e.g. 2.0,3.5,5.0,8.0,10.5)")
    p_xray.add_argument("--no-strip", action="store_true", help="Disable 5-frame horizontal motion strip")
    p_xray.add_argument("--label", default="")
    p_xray.add_argument("--consent", default="", help="Pass 'jev-xray-once' to execute live calls; omit for 0-cost dry_run")
    p_xray.add_argument("--api-key-env", default="GEMINI_API_KEY", help="Env var holding Gemini API key (default GEMINI_API_KEY)")
    p_xray.add_argument("--out", default="")

    p_dual = sub.add_parser("dual-brain", help="Combine Fast Brain (Jev X-Ray) + Slow Brain (score-2s/score-5s) AND gate (0 API calls)")
    p_dual.add_argument("--xray-json", required=True)
    p_dual.add_argument("--score-2s-json", default="")
    p_dual.add_argument("--score-5s-json", default="")
    p_dual.add_argument("--out", default="")

    args = parser.parse_args(argv)
    if args.cmd == "slice":
        res = slice_video_for_agent(pathlib.Path(args.video), pathlib.Path(args.out_dir))
    elif args.cmd == "score-2s":
        res = evaluate_agent_2s(
            _read_json_file(args.manifest),
            _read_json_file(args.eval_json),
            data_dir=pathlib.Path(args.data_dir),
            account_scope=args.account,
            track=args.track,
            model_id=args.model,
            prediction_profile=args.profile,
            seal=bool(args.seal),
            import_actual_pct=args.import_actual,
            import_actual_5s_pct=args.actual_5s,
        )
        if args.out:
            pathlib.Path(args.out).write_text(json.dumps(res, ensure_ascii=False, indent=2), encoding="utf8")
    elif args.cmd == "score-5s":
        prev2 = _read_json_file(args.score_2s_out) if args.score_2s_out else None
        res = evaluate_agent_5s(
            _read_json_file(args.manifest),
            _read_json_file(args.eval_json),
            model_id=args.model,
            track=(args.track or None),
            score_2s_result=prev2,
        )
        if args.out:
            pathlib.Path(args.out).write_text(json.dumps(res, ensure_ascii=False, indent=2), encoding="utf8")
    elif args.cmd == "pk-5s-prompt":
        res = build_pk_5s_prompts_for_manifests(
            _read_json_file(args.a_manifest),
            _read_json_file(args.b_manifest),
        )
    elif args.cmd == "pk-5s-combine":
        res = combine_agent_pk_5s(
            a_id=args.a_id,
            b_id=args.b_id,
            a_manifest=_read_json_file(args.a_manifest),
            b_manifest=_read_json_file(args.b_manifest),
            fwd_eval=_read_json_file(args.fwd_json),
            rev_eval=_read_json_file(args.rev_json),
            model_id=args.model,
        )
        if args.out:
            pathlib.Path(args.out).write_text(json.dumps(res, ensure_ascii=False, indent=2), encoding="utf8")
    elif args.cmd == "settle":
        res = settle_ticket_by_id(
            pathlib.Path(args.data_dir),
            ticket_id=args.ticket_id,
            actual_pct=args.actual_pct,
            actual_5s_pct=args.actual_5s_pct,
            published_at_epoch=args.published_at_epoch,
            observed_at_epoch=args.observed_at_epoch,
        )
    elif args.cmd == "status":
        led = loop_memory.load_ledger(pathlib.Path(args.data_dir))
        recs = [r for r in led.get("records") or [] if r.get("account_scope") == args.account and r.get("track") == args.track]
        refs = [r for r in led.get("imported_references") or [] if r.get("account_scope") == args.account and r.get("track") == args.track and not r.get("withdrawn_at")]
        by_prov: dict[str, dict[str, int]] = {}
        for r in recs:
            p = str(r.get("provenance") or "unknown")
            by_prov.setdefault(p, {"total": 0, "pending": 0, "settled_24h": 0})
            by_prov[p]["total"] += 1
            if r.get("status") == "settled" and r.get("maturity") == "settled_24h":
                by_prov[p]["settled_24h"] += 1
            elif r.get("status") == "pending":
                by_prov[p]["pending"] += 1
        res = {
            "schema": BRIDGE_SCHEMA,
            "command": "status",
            "account_scope": args.account,
            "track": args.track,
            "records_by_provenance": by_prov,
            "imported_references_count": len(refs),
            "agent_native_pending_tickets": [
                {
                    "ticket_id": r.get("ticket_id"),
                    "provenance": r.get("provenance"),
                    "tier": r.get("tier"),
                    "model_id": r.get("model_id"),
                    "opening_sha16": r.get("opening_sha16"),
                    "predicted_pct": r.get("predicted_pct"),
                    "created_at": r.get("created_at"),
                }
                for r in recs if r.get("status") == "pending" and r.get("provenance") == AGENT_PROVENANCE
            ],
        }
    elif args.cmd == "xray-jev":
        import os as _os
        cps = [float(x.strip()) for x in args.checkpoints.split(",") if x.strip()] if args.checkpoints.strip() else None
        is_live = (args.consent == "jev-xray-once")
        api_key = _os.environ.get(args.api_key_env, "").strip() if is_live else ""
        res = jev_xray.analyze_video_xray(
            pathlib.Path(args.video),
            api_key=api_key,
            profile=args.profile,
            checkpoints=cps,
            use_motion_strip=not args.no_strip,
            dry_run=not is_live,
            label=args.label,
        )
        if args.out:
            pathlib.Path(args.out).write_text(json.dumps(res, ensure_ascii=False, indent=2), encoding="utf8")
    elif args.cmd == "dual-brain":
        res = jev_xray.combine_dual_brain_gate(
            xray_result=_read_json_file(args.xray_json),
            score_2s_result=_read_json_file(args.score_2s_json) if args.score_2s_json else None,
            score_5s_result=_read_json_file(args.score_5s_json) if args.score_5s_json else None,
        )
        if args.out:
            pathlib.Path(args.out).write_text(json.dumps(res, ensure_ascii=False, indent=2), encoding="utf8")
    else:
        raise SystemExit(2)

    print(json.dumps(res, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
