#!/usr/bin/env python3
"""Public zero-API offline verification script for AI Screening Room (P0-5 / 37-E).

Run from repository root with zero API keys or network calls:
  python -B -X utf8 skills/opening-2s/scripts/verify_offline.py
  python -B -X utf8 skills/opening-2s/scripts/verify_offline.py --sync

Scope honesty: this script verifies synthetic fixtures, parser invariants,
and exact verbatim synchronization of generated tables in README.md, README.zh-CN.md,
and docs/method.md against `examples/public_metrics.json`. It CANNOT independently
reconstruct the private 18-clip studio experiment from published summary tables alone.
"""
from __future__ import annotations

import difflib
import json
import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[3]
SCRIPTS = ROOT / "skills/opening-2s/scripts"
sys.path.insert(0, str(SCRIPTS))

import calibration as cal  # noqa: E402
import semantic as sem  # noqa: E402
from version import VERSION  # noqa: E402

FORBIDDEN_CLAIMS = (
    "训练框架",
    "稳定胜过留一",
    "根治奉承",
    "永不倒退",
    "赢了才激活，不倒退",
    "绝对零隐私风险",
    "纯本地隐私无忧",
    "准确率 96%",
    "稳定三点内",
    "必然越用越准",
    "越用一定越准",
    "五个真人",
    "还原抖音推流",
    "60 条盲测碾压",
    "AAAI 2025",
    "关窗即清",
    "默认分窗",
    "最高稳定性与排序精度",
    "真实高跳出新号",
    "强粘性老号",
    "3.720 → 3.717",
    "抛硬币",
    "奉承偏差",
    "显著落后",
    "消除位置偏差",
    "±0.8 点顺序偏差",
)

BLOCK_RE = re.compile(r"(<!-- BEGIN_GEN:([A-Z0-9_]+) -->\n)(?:(.*?)\n)?(<!-- END_GEN:\2 -->)", re.S)


def _f(v: float, d: int = 3) -> str:
    return f"{float(v):.{d}f}"


def _sf(v: float, d: int = 3) -> str:
    return f"{float(v):+.{d}f}"


def _ci(pair: list[float], d: int = 3) -> str:
    return f"[{_sf(pair[0], d)}, {_sf(pair[1], d)}]"


def _check_fixtures() -> None:
    data = json.loads((ROOT / "examples/offline_verify_fixtures.json").read_text(encoding="utf8"))
    for c in data["cases"]:
        res = cal.empirical_bayes_calibrate(c["ai_raw_pct"], [tuple(p) for p in c["prior_pairs"]])
        assert res["gate_active"] is c["expected_gate_active"], (c["id"], res)
        assert abs(res["adopted_pct"] - c["expected_adopted_pct"]) < 1e-6, (c["id"], res)
        assert abs(res["actual_applied_delta_pp"] - c["expected_actual_delta_pp"]) < 1e-6, (c["id"], res)
        err = round(abs(res["adopted_pct"] - c["actual_pct"]), 2)
        assert abs(err - c["expected_error_pp"]) < 1e-6, (c["id"], err)
        if c["recent5_mean_pct"] is not None:
            gain = round(abs(c["recent5_mean_pct"] - c["actual_pct"]) - err, 2)
            assert abs(gain - c["expected_gain_vs_recent5_pp"]) < 1e-6, (c["id"], gain)
    print(f"[PASS] synthetic fixtures ({len(data['cases'])}/5 incl. honest loss vs recent-5 & clamp)")


def _check_invariants_and_negatives() -> None:
    atoms = {k: 1 for k in sem.ATOMIC_HOOK_KEYS + sem.ATOMIC_RISK_KEYS}
    seats = [
        dict(
            id=sid,
            role="UNTRUSTED_ROLE_TXT",
            choice_s1="stay",
            choice_s2="stay",
            action="stay",
            moment_s=None,
            saw_or_heard="画面正常",
            feeling="原文案",
            p_leave_s1=30,
            p_leave_s2_given_s1=20,
        )
        for sid in sem.SEAT_IDS_5
    ]
    doc = dict(
        atomic_signals=atoms,
        recognized_known_work=False,
        viewer_seats=seats,
        viewer_gut=dict(impulse="hesitate", impulse_moment_s=None),
        grounded_observation=dict(seen_fact="画面正常", heard_fact=""),
    )
    base = sem.parse_semantic_response(json.dumps(doc), True, "demo", "v1", provider="doubao", can_hear_audio=False)
    assert "UNTRUSTED_ROLE_TXT" not in base["viewer_seats"][0]["role"], "model-authored role text leaked!"

    # Copy-only change -> identical score
    doc_reword = json.loads(json.dumps(doc))
    doc_reword["viewer_seats"][0]["feeling"] = "完全不同的文案表达"
    reword = sem.parse_semantic_response(json.dumps(doc_reword), True, "demo", "v1", provider="doubao", can_hear_audio=False)
    assert base["semantic_pct"] == reword["semantic_pct"], "copy-only change altered score!"

    # Raising one risk atom -> strictly higher score
    doc_risk = json.loads(json.dumps(doc))
    doc_risk["atomic_signals"]["r1_static_or_slow_trap"] = 2
    riskier = sem.parse_semantic_response(json.dumps(doc_risk), True, "demo", "v1", provider="doubao", can_hear_audio=False)
    assert riskier["semantic_pct"] > base["semantic_pct"], "raising risk atom did not raise score!"

    # Flat 5 seats -> 0.0pp pure seats-only drift across pools
    assert base["traffic_drift"]["seats_only_span_pp"] == 0.0
    assert base["traffic_drift"]["profile"] == "prior_only_drift"

    # Reversed & high-risk drift checks
    rev = cal.build_traffic_drift({k: [0, v, 100] for k, v in zip(["target_pool", "breakout_wide", "cold_broad"], [65, 45, 20])})
    assert rev["profile"] == "reversed_drift"
    hi = cal.build_traffic_drift({k: [0, 90, 100] for k in sem.SCENARIO_WEIGHTS})
    assert hi["profile"] == "high_risk_all_pools"

    # Negative/counterexample rejections: float atom, missing atomic_signals, missing seat id, w2 0.999, stay moment
    for label, mutate in (
        ("float_atom", lambda d: d["atomic_signals"].__setitem__("r1_static_or_slow_trap", 99.7)),
        ("missing_atomic", lambda d: d.pop("atomic_signals")),
        ("missing_seat_id", lambda d: d["viewer_seats"][0].pop("id")),
        ("w2_0999", lambda d: d["viewer_seats"][0].update(choice_s2="swipe", action="swipe", moment_s=0.999)),
        ("stay_moment", lambda d: d["viewer_seats"][0].__setitem__("moment_s", 0.42)),
    ):
        bad = json.loads(json.dumps(doc))
        mutate(bad)
        try:
            sem.parse_semantic_response(json.dumps(bad), True, "demo", "v1", provider="doubao", can_hear_audio=False)
            raise AssertionError(f"counterexample {label!r} was not rejected!")
        except ValueError:
            pass

    # "Both 30%" identifiability example
    assert round(0.8 * 20 + 0.2 * 70, 2) == 30.0
    assert round(0.5 * 20 + 0.5 * 40, 2) == 30.0
    assert round(0.3 * 20 + 0.7 * 70, 2) == 55.0
    assert round(0.3 * 20 + 0.7 * 40, 2) == 34.0
    print("[PASS] invariants (copy-only, monotonicity, strict atomic/id/moment rejects, role rebuild, 30% identifiability)")


def _check_metrics_internal_consistency(m: dict) -> None:
    assert m["version"] == VERSION, f"public_metrics.json version {m['version']} != {VERSION}"
    # 38-B: Verify sample-count & outside-clamp invariants
    assert m["n_core"] + m["n_cross"] == m["n_total"] == 18, "n_core + n_cross must equal n_total == 18"
    assert 0 <= int(m["n_actual_outside_30_40"]) <= int(m["n_total"]), "n_actual_outside_30_40 out of range"
    c35 = next(b for b in m["baselines"] if b["id"] == "const_35")
    assert c35["rho_18"] is None, "const_35 Spearman rho must be null (zero rank variance)"
    for entry in (*m["models"], *m["historical_research_experiments"]):
        gp, gt = int(entry["gate_passed"]), int(entry["gate_total"])
        assert 0 <= gp <= gt and gt == 10, (entry["id"], gp, gt)
        # 39-D: Cross-check stored redundant gate labels against numerator/denominator.
        if entry in m["models"]:
            assert entry.get("gate_label_zh") == f"{gp}/{gt}（{'通过' if gp == gt else '未过'}）", (entry["id"], entry.get("gate_label_zh"))
            assert entry.get("gate_label_en") == f"{gp}/{gt} ({'pass' if gp == gt else 'fail'})", (entry["id"], entry.get("gate_label_en"))
        else:
            assert str(entry.get("gate_label_zh", "")).startswith(f"{gp}/{gt}（"), entry["id"]
            assert str(entry.get("gate_label_en", "")).startswith(f"{gp}/{gt} ("), entry["id"]
        pw = entry["pairwise_core_gap5"]
        assert pw["fw_win"] + pw["fw_loss"] + pw["fw_tie"] == pw["comparable_pairs"], entry["id"]
        assert pw["bare_win"] + pw["bare_loss"] + pw["bare_tie"] == pw["comparable_pairs"], entry["id"]
        assert pw["comparable_pairs"] + pw["missing_pairs"] == pw["total_pairs"] == 44, entry["id"]
        lp = entry["loop_chrono_t4plus_1dp"]
        if lp["gates_opened"] == 0:
            assert lp["off_mae"] == lp["on_mae"], f"{entry['id']} gates_opened=0 must have off_mae==on_mae"
    # 39-D: Recompute shipped 13q digests from actual GEMINI_DECISION_QUESTIONS_13 object.
    real_q13_def = sem._default_json_sha256(sem.GEMINI_DECISION_QUESTIONS_13)[:16]
    real_q13_cmp = sem._canonical_sha256(sem.GEMINI_DECISION_QUESTIONS_13)[:16]
    top_d = m.get("decision_13q_digests") or {}
    assert top_d.get("default") == real_q13_def, (top_d.get("default"), real_q13_def)
    assert top_d.get("compact") == real_q13_cmp, (top_d.get("compact"), real_q13_cmp)
    m_dec = next((e for e in m["models"] if e["id"] == "gemini_decision_1_v085_13q"), None)
    assert m_dec is not None, "missing gemini_decision_1_v085_13q"
    assert m_dec.get("questions_sha256_default") == real_q13_def, (m_dec.get("questions_sha256_default"), real_q13_def)
    assert m_dec.get("questions_sha256_compact") == real_q13_cmp, (m_dec.get("questions_sha256_compact"), real_q13_cmp)
    # 39-D: Validate v085_experiments counts, calls, and abstain decomposition.
    v85 = m.get("v085_experiments") or {}
    anc = v85.get("dual_anchor_l2o_11") or {}
    assert int(anc.get("swap_n", -1)) > 0, anc.get("swap_n")
    ab = v85.get("ab_ba_shadow_15") or {}
    tp, tc, oc = int(ab.get("total_pairs", -1)), int(ab.get("total_calls", -1)), int(ab.get("ok_calls", -1))
    assert tp > 0 and tc == 2 * tp and oc == tc, (tp, tc, oc)
    assert 0 <= int(ab["agreed_ok"]) <= int(ab["agreed_cov"]) <= tp
    assert int(ab["agreed_cov"]) + int(ab["abstain"]) == tp
    assert int(ab["abstain_disagree"]) + int(ab["abstain_tie"]) == int(ab["abstain"])
    assert 0 <= int(ab["forced_ok"]) <= tp
    print("[PASS] public_metrics.json internal consistency (version, counts, gates, labels, 13q digests, v085 counts, pairwise sums, 1dp loop)")


def render_blocks(m: dict) -> dict[str, str]:
    """Render deterministic verbatim Markdown tables from `examples/public_metrics.json`."""
    all_entries = [*m["models"], *m["historical_research_experiments"]]
    r5 = next(b for b in m["baselines"] if b["id"] == "recent5_core_last8")["mae_core_last8"]

    # 1. Shipped 4 generative lanes (ZH)
    main_zh = [
        "| 模型（精确型号） | 推理档位 / 温度 | 实际模态（可听？） | 裸 MAE / ρ | 同收缩裸 MAE | 历史两位首测 / 重测 MAE | **一位正式票首测 / 重测 MAE** | 相对最强无历史基线 95% 区间（pp） | 核心 13 条 / 跨题材 5 条 | 后 8 条 vs 前 5 均值 (`" + _f(r5) + "`)（1 位票 / 胜-负-平） | 成功 / 首测中位耗时 | 按提交门槛 |",
        "| :--- | :--- | :---: | :---: | :---: | :---: | :---: | :---: | :---: | :---: | :---: | :---: |",
    ]
    for e in m["models"]:
        t1 = e["ticket_1dp_replay"]
        aud = "**是**" if e["can_hear_audio"] else "否"
        mod = ("视频+原声+6 帧（" + aud + "）") if e["can_hear_audio"] else "6 帧+探针（否）"
        temp = "无" if e["temperature"] is None else str(e["temperature"])
        gp, gt = int(e["gate_passed"]), int(e["gate_total"])
        g_zh = f"{gp}/{gt}（{'通过' if gp == gt else '未过'}）"
        main_zh.append(
            f"| `{e['requested_model']}` | {e['effort_zh']} / `{temp}` | {mod} "
            f"| `{_f(e['bare_raw_mae_18'])}` / `{_sf(e['bare_raw_rho_18'])}` "
            f"| `{_f(e['bare_shrunk_mae_18'])}` "
            f"| `{_f(e['fw_first_mae_18'])}` / `{_f(e['fw_retest_mae_18'])}` "
            f"| **`{_f(t1['first_mae'], 4)}`** / `{_f(t1['retest_mae'], 4)}` "
            f"| `{e['best_base_zh']}`: `{_ci(e['log_2dp_vs_best_base_ci95'])}` "
            f"| `{_f(e['fw_first_mae_core_13'])}` / `{_f(e['fw_first_mae_cross_5'])}` "
            f"| `{_f(t1['rolling8_mae'])}`（`{t1['vs_recent5_wlt']}`） "
            f"| `{e['ok_total']}` / `{_f(e['med_latency_s_fw'], 2)}s` "
            f"| {g_zh} |"
        )

    # 2. Historical research experiment (Decision 13q, ZH)
    res_zh = [
        "| 研究实验（非成品主榜） | 题目与摘要（研究 vs 成品） | 裸 MAE / ρ | 同收缩裸 MAE | 历史两位首测 / 重测 MAE | 一位票回放首测 / 重测 MAE | vs 同收缩裸 95% 区间（两位） | vs 常数 35 95% 区间 | 核心 13 条（原分 / 收缩） | 成功 / 中位耗时 | 按提交门槛（研究 13 题） |",
        "| :--- | :--- | :---: | :---: | :---: | :---: | :---: | :---: | :---: | :---: | :---: |",
    ]
    for e in m["historical_research_experiments"]:
        t1 = e["ticket_1dp_replay"]
        gp, gt = int(e["gate_passed"]), int(e["gate_total"])
        g_zh = f"{gp}/{gt}（仅 13 题归档研究）"
        res_zh.append(
            f"| `{e['requested_model']}`（`v1beta`，0 输出 token，v0.8.3 归档） "
            f"| 研究 `{e['questions_count']}` 题（`{e['prompt_sha256']}`）；旧成品 `{e['product_questions_count']}` 题（`{e['product_questions_sha256']}`，v0.8.5 已由主榜 13 题取代） "
            f"| `{_f(e['bare_raw_mae_18'])}` / `{_sf(e['bare_raw_rho_18'])}` "
            f"| `{_f(e['bare_shrunk_mae_18'])}` "
            f"| `{_f(e['fw_first_mae_18'])}` / `{_f(e['fw_retest_mae_18'])}` "
            f"| `{_f(t1['first_mae'], 4)}` / `{_f(t1['retest_mae'], 4)}` "
            f"| `{_ci(e['ci95_vs_bare_shrunk_pp'])}` "
            f"| `{_ci(e['log_2dp_vs_best_base_ci95'])}` "
            f"| `{_f(e['fw_raw_mae_core_13'])}` / `{_f(e['fw_first_mae_core_13'])}` "
            f"| `{e['ok_total']}` / `{_f(e['med_latency_s_fw'], 2)}s` "
            f"| {g_zh} |"
        )

    # 3. Pairwise same-comparable-pairs table (ZH)
    pw_zh = [
        "| 线路 | 归属 | 同一批可比对数 / 44 | 缺失对数 | 框架 对 / 错 / 平 | 同日裸估 对 / 错 / 平 |",
        "| :--- | :---: | :---: | :---: | :---: | :---: |",
    ]
    for e in all_entries:
        pw = e["pairwise_core_gap5"]
        pw_zh.append(
            f"| `{e['short_label']}` | {e['bucket_zh']} "
            f"| `{pw['comparable_pairs']}` / `{pw['total_pairs']}` | `{pw['missing_pairs']}` "
            f"| `{pw['fw_win']}` / `{pw['fw_loss']}` / `{pw['fw_tie']}` "
            f"| `{pw['bare_win']}` / `{pw['bare_loss']}` / `{pw['bare_tie']}` |"
        )

    # 4. Chronological Loop 1dp (ZH)
    lc_zh = [
        "| 线路 | 归属 | 评估条数（核心 13 条自第 4 条起） | 门控实际开启次数 | 关校准 MAE（1 位票） | 开校准 MAE（1 位票） | 差值 |",
        "| :--- | :---: | :---: | :---: | :---: | :---: | :---: |",
    ]
    total_open = sum(e["loop_chrono_t4plus_1dp"]["gates_opened"] for e in all_entries)
    total_trials = sum(e["loop_chrono_t4plus_1dp"]["trials"] for e in all_entries)
    for e in all_entries:
        lp = e["loop_chrono_t4plus_1dp"]
        lc_zh.append(
            f"| `{e['short_label']}` | {e['bucket_zh']} | `{lp['trials']}` | `{lp['gates_opened']}` "
            f"| `{_f(lp['off_mae'])}` | `{_f(lp['on_mae'])}` | `{_sf(lp['on_mae'] - lp['off_mae'])}` |"
        )
    lc_zh.append(f"| **合计** | {len(all_entries)} 路 | **`{total_trials}`** | **`{total_open}`** | — | — | — |")

    # 5. Synthetic label-shift 100-perm stress test (ZH)
    sh = m["loop_replay_core13_100perm_t5plus"]
    ls_zh = [
        "| 人为平移标签量（非真实新/老号） | `doubao_high`（关 → 门控） | `gemini-4-hydrogen`（关 → 门控） | `gemini-4-neon`（关 → 门控） | `deepseek-flash`（关 → 门控） | `decision-13q` 研究（关 → 门控） |",
        "| :--- | :---: | :---: | :---: | :---: | :---: |",
    ]
    order_keys = ["doubao_seed_2_2_turbo_high", "gemini_4_hydrogen", "gemini_4_neon", "deepseek_flash", "gemini_decision_1_research_13q"]
    for sk, slabel in (
        ("shift_0", "**`+0 pp`（零平移）**"),
        ("shift_p6", "`+6 pp`（人为上移）"),
        ("shift_p15", "`+15 pp`（人为大幅上移）"),
        ("shift_m12", "`-12 pp`（人为大幅下移）"),
    ):
        cells = []
        for ok in order_keys:
            row = sh[ok][sk]
            diff = row["eb_k3_gated"] - row["no_loop"]
            cells.append(f"`{_f(row['no_loop'])}` → `{_f(row['eb_k3_gated'])}`（`{_sf(diff)}`）")
        ls_zh.append(f"| {slabel} | " + " | ".join(cells) + " |")

    # 6. Provenance, baselines & v0.8.5 experiment blocks (ZH, closes 38-B + P2-1)
    b_c35 = next(b for b in m["baselines"] if b["id"] == "const_35")
    b_lr = next(b for b in m["baselines"] if b["id"] == "local_physical_raw")
    b_ls = next(b for b in m["baselines"] if b["id"] == "local_physical_shrunk")
    base_zh = (
        f"- **无历史确定性基线（同 `{m['n_total']}` 条 = `{m['n_core']}` 核心 + `{m['n_cross']}` 跨题材，其中 `{m['n_actual_outside_30_40']}` 条真值落在 `30%–40%` 之外）**："
        f"固定常数 `35.0%` MAE `{_f(b_c35['mae_18'])}`（核心 13 条 `{_f(b_c35['mae_core_13'])}`，Spearman 秩相关为 `null`，因常数无秩方差）；"
        f"本机声画 `local-v1` 未收缩 `{_f(b_lr['mae_18'])}`（同收缩 `{_f(b_ls['mae_18'])}`）；"
        f"核心 13 条给定顺序后 8 条的最近 5 条均值（先留两位）`{_f(r5)}`。"
    )
    d13_dig = m.get("decision_13q_digests", {})
    prov_zh = (
        f"{base_zh}\n"
        f"- 基准日志代码树摘要前缀（仅顶层 `scripts/*.py`）：`{m['benchmark_code_tree_sha256_prefix']}`；"
        f"本发布包 `scripts/*.py` 摘要前缀：`{m['shipped_scripts_tree_sha256_prefix']}`（不等于发布 ZIP 哈希；4 条生成式路线 142/142 条成功框架记录的静态提示词摘要与包内重建完全一致）。\n"
        f"- `v0.8.5` `gemini-decision-1` 13 题成品摘要（同对象两种 JSON 序列化）：紧凑分隔符（`_canonical_sha256`，票据主字段）`{d13_dig.get('compact', '')}`；"
        f"默认分隔符（`json.dumps(sort_keys=True, ensure_ascii=False)`，基准日志字段）`{d13_dig.get('default', '')}`。"
    )
    v85 = m.get("v085_experiments", {})
    anc = v85.get("dual_anchor_l2o_11", {})
    ab = v85.get("ab_ba_shadow_15", {})
    v85_zh = "\n".join([
        "| 研究模块 | 验证方式与样本 | 结果（含盲对照 / 直接排序对照） | 边界与状态 |",
        "| :--- | :--- | :--- | :--- |",
        f"| **双标尺两两相对定位**（归档研究 · `v0.8.6` 已暂停联网混分） | 两组互斥 `(低, 高)` 标尺，各留 2 条在余下 11 条核心片测试（旧调用新公式回放，成品两步舍入 1 位票；两组重叠 9 条） | 组 A：`{_f(anc['pairA_blend_mae'], 3)}` vs 无标尺 `{_f(anc['pairA_no_anchor_mae'], 3)}` vs 盲中点 `{_f(anc['pairA_blind_mid_mae'], 3)}`（纯映射 `{_f(anc['pairA_pw_mae'], 3)}`）；组 B：`{_f(anc['pairB_blend_mae'], 3)}` vs 无标尺 `{_f(anc['pairB_no_anchor_mae'], 3)}` vs 盲中点 `{_f(anc['pairB_blind_mid_mae'], 3)}`（纯映射 `{_f(anc['pairB_pw_mae'], 3)}`） | 排序相关均下降（A `{anc['pairA_rho_before_after'][0]}→{anc['pairA_rho_before_after'][1]}`、B `{anc['pairB_rho_before_after'][0]}→{anc['pairB_rho_before_after'][1]}`）；前视标尺 A `{anc['pairA_lookahead_n']}/11`、B `{anc['pairB_lookahead_n']}/11`；换序 `{int(anc['swap_n'])}` 条未舍入纯映射 MAD `{_f(anc['swap_mad_pp'], 3)}` 点（高先减低先均值 `{_sf(anc['swap_mean_diff_pp'], 2)}` 点；成品 1 位融合票 MAD `{_f(anc['swap_1dp_blend_mad_pp'], 3)}` 点）。**`v0.8.6` 仅保留本地人眼对照** |",
        f"| **AB/BA 双向换位赛马**（`compare-ab`，影子诊断） | 核心 13 条差值至少 5 点按间距分层抽 `{int(ab['total_pairs'])}` 对 × 2 序 = `{int(ab['ok_calls'])}/{int(ab['total_calls'])}` 成功（涉 `{int(ab['unique_clips_15'])}` 条作品） | 直接按 D3 1 位主票排序：**`{int(ab['direct_d3_1dp_ok'])}/{int(ab['total_pairs'])}`**（同 8 对亦 **`{int(ab['direct_d3_on_agreed8_ok'])}/{int(ab['agreed_cov'])}`**）；双序强制选：`{int(ab['forced_ok'])}/{int(ab['total_pairs'])}`；同向且平均优势至少 `{ab['margin']:.2f}`：`{int(ab['agreed_ok'])}/{int(ab['agreed_cov'])}`（覆盖 `53.3%`，涉 `{int(ab['unique_clips_8'])}` 条；弃权 `{int(ab['abstain'])}` 对：反向 `{int(ab['abstain_disagree'])}`、优势不足 `{int(ab['abstain_tie'])}`） | 位置项均值 `{_sf(ab['position_bias_mean'], 3)}`、MAD `{_f(ab['position_bias_mad'], 3)}`；交换播放顺序做复核，两次指向相反或平均优势不足就弃权；仅作影子诊断，绝不改写正式票 |",
    ])

    # 7. English tables
    main_en = [
        "| Model | Effort / Temp | Modality (audio?) | Bare MAE / ρ | Shrunk Bare | 2dp Log 1st / Retest | **1dp Ticket 1st / Retest** | 95% CI vs Strongest Base (pp) | Core 13 / Cross 5 | Last-8 vs `" + _f(r5) + "` (1dp / W-L-T) | OK / 1st Med Lat | Submitted Gate |",
        "| :--- | :--- | :---: | :---: | :---: | :---: | :---: | :---: | :---: | :---: | :---: | :---: |",
    ]
    for e in m["models"]:
        t1 = e["ticket_1dp_replay"]
        mod = "video+audio+6f (**yes**)" if e["can_hear_audio"] else "6f+probe (no)"
        temp = "none" if e["temperature"] is None else str(e["temperature"])
        gp, gt = int(e["gate_passed"]), int(e["gate_total"])
        g_en = f"{gp}/{gt} ({'pass' if gp == gt else 'fail'})"
        main_en.append(
            f"| `{e['requested_model']}` | {e['effort_en']} / `{temp}` | {mod} "
            f"| `{_f(e['bare_raw_mae_18'])}` / `{_sf(e['bare_raw_rho_18'])}` "
            f"| `{_f(e['bare_shrunk_mae_18'])}` "
            f"| `{_f(e['fw_first_mae_18'])}` / `{_f(e['fw_retest_mae_18'])}` "
            f"| **`{_f(t1['first_mae'], 4)}`** / `{_f(t1['retest_mae'], 4)}` "
            f"| `{e['best_base_en']}`: `{_ci(e['log_2dp_vs_best_base_ci95'])}` "
            f"| `{_f(e['fw_first_mae_core_13'])}` / `{_f(e['fw_first_mae_cross_5'])}` "
            f"| `{_f(t1['rolling8_mae'])}` (`{t1['vs_recent5_wlt']}`) "
            f"| `{e['ok_total']}` / `{_f(e['med_latency_s_fw'], 2)}s` "
            f"| {g_en} |"
        )

    res_en = [
        "| Research Run (Not Shipped Rank) | Questions Digest (Research vs Shipped) | Bare / Shrunk Bare | 2dp Log 1st / Retest | 1dp Ticket 1st / Retest | 95% CI vs Shrunk Bare (2dp) | 95% CI vs Const 35 | Core 13 (raw / shrunk) | OK / Med Lat | Submitted Gate |",
        "| :--- | :--- | :---: | :---: | :---: | :---: | :---: | :---: | :---: | :---: |",
    ]
    for e in m["historical_research_experiments"]:
        t1 = e["ticket_1dp_replay"]
        res_en.append(
            f"| `{e['requested_model']}` (`v1beta`, 0 out tok) "
            f"| Research `{e['questions_count']}q` (`{e['prompt_sha256']}`); prior v0.8.3–0.8.4 shipped `{e['product_questions_count']}q` (`{e['product_questions_sha256']}`, superseded by `13q` in v0.8.5) "
            f"| `{_f(e['bare_raw_mae_18'])}` / `{_f(e['bare_shrunk_mae_18'])}` "
            f"| `{_f(e['fw_first_mae_18'])}` / `{_f(e['fw_retest_mae_18'])}` "
            f"| `{_f(t1['first_mae'], 4)}` / `{_f(t1['retest_mae'], 4)}` "
            f"| `{_ci(e['ci95_vs_bare_shrunk_pp'])}` "
            f"| `{_ci(e['log_2dp_vs_best_base_ci95'])}` "
            f"| `{_f(e['fw_raw_mae_core_13'])}` / `{_f(e['fw_first_mae_core_13'])}` "
            f"| `{e['ok_total']}` / `{_f(e['med_latency_s_fw'], 2)}s` "
            f"| {e['gate_label_en']} |"
        )

    pw_en = [
        "| Lane | Group | Comparable / 44 | Missing | Framework W / L / T | Same-Day Bare W / L / T |",
        "| :--- | :---: | :---: | :---: | :---: | :---: |",
    ]
    for e in all_entries:
        pw = e["pairwise_core_gap5"]
        pw_en.append(
            f"| `{e['short_label']}` | {e['bucket_en']} "
            f"| `{pw['comparable_pairs']}` / `{pw['total_pairs']}` | `{pw['missing_pairs']}` "
            f"| `{pw['fw_win']}` / `{pw['fw_loss']}` / `{pw['fw_tie']}` "
            f"| `{pw['bare_win']}` / `{pw['bare_loss']}` / `{pw['bare_tie']}` |"
        )

    lc_en = [
        "| Lane | Group | Trials (core 13, t ≥ 4) | Gates Opened | Cal OFF MAE (1dp) | Cal ON MAE (1dp) |",
        "| :--- | :---: | :---: | :---: | :---: | :---: |",
    ]
    for e in all_entries:
        lp = e["loop_chrono_t4plus_1dp"]
        lc_en.append(
            f"| `{e['short_label']}` | {e['bucket_en']} | `{lp['trials']}` | `{lp['gates_opened']}` "
            f"| `{_f(lp['off_mae'])}` | `{_f(lp['on_mae'])}` |"
        )
    lc_en.append(f"| **Total** | {len(all_entries)} lanes | **`{total_trials}`** | **`{total_open}`** | — | — |")

    return {
        "MAIN_ZH": "\n".join(main_zh),
        "RESEARCH_ZH": "\n".join(res_zh),
        "PAIRWISE_ZH": "\n".join(pw_zh),
        "LOOP_CHRONO_ZH": "\n".join(lc_zh),
        "LOOP_SHIFT_ZH": "\n".join(ls_zh),
        "PROVENANCE_ZH": prov_zh,
        "V085_EXPERIMENTS_ZH": v85_zh,
        "MAIN_EN": "\n".join(main_en),
        "RESEARCH_EN": "\n".join(res_en),
        "PAIRWISE_EN": "\n".join(pw_en),
        "LOOP_CHRONO_EN": "\n".join(lc_en),
    }


def _check_or_sync_docs(*, sync: bool) -> None:
    metrics = json.loads((ROOT / "examples/public_metrics.json").read_text(encoding="utf8"))
    _check_metrics_internal_consistency(metrics)
    blocks = render_blocks(metrics)
    targets = {
        "README.md": {"MAIN_EN", "RESEARCH_EN", "PAIRWISE_EN", "LOOP_CHRONO_EN"},
        "README.zh-CN.md": {"MAIN_ZH", "RESEARCH_ZH", "PAIRWISE_ZH", "LOOP_CHRONO_ZH", "LOOP_SHIFT_ZH", "PROVENANCE_ZH", "V085_EXPERIMENTS_ZH"},
        "docs/method.md": {"MAIN_ZH", "RESEARCH_ZH", "PAIRWISE_ZH", "LOOP_CHRONO_ZH", "PROVENANCE_ZH"},
    }
    for rel, required in targets.items():
        path = ROOT / rel
        raw = path.read_text(encoding="utf8").replace("\r\n", "\n")
        seen: set[str] = set()

        def _repl(match: re.Match) -> str:
            head, key, body, tail = match.groups()
            body = "" if body is None else body
            assert key in blocks, f"{rel}: unknown generated block {key!r}"
            seen.add(key)
            expected = blocks[key]
            if not sync and body != expected:
                diff = "\n".join(
                    difflib.unified_diff(
                        expected.splitlines(),
                        body.splitlines(),
                        fromfile=f"expected:{key}",
                        tofile=f"{rel}:{key}",
                        lineterm="",
                    )
                )
                raise AssertionError(f"Generated block mismatch in {rel} [{key}]:\n{diff}")
            return head + expected + "\n" + tail

        updated = BLOCK_RE.sub(_repl, raw)
        missing = required - seen
        assert not missing, f"{rel}: missing generated block markers: {sorted(missing)}"
        if sync and updated != raw:
            path.write_text(updated, encoding="utf8", newline="\n")
            print(f"[SYNC] updated generated blocks in {rel}")

    for rel in ("README.md", "README.zh-CN.md", "README.en.md", "docs/method.md", "skills/opening-2s/SKILL.md"):
        txt = (ROOT / rel).read_text(encoding="utf8")
        for bad in FORBIDDEN_CLAIMS:
            assert bad not in txt, f"overstated/wrong claim {bad!r} found in {rel}"
    print(f"[PASS] docs generated-table verbatim match & forbidden-claim scan (v{metrics['version']})")


def main() -> int:
    sync = "--sync" in sys.argv[1:]
    _check_fixtures()
    _check_invariants_and_negatives()
    _check_or_sync_docs(sync=sync)
    print("ALL OFFLINE VERIFICATION CHECKS PASSED.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
