"""4-candidate risk-triage ranking diagnostics (v0.8.7, pure Python stdlib).

Inspired by MIT-MI / ReactionBench (MIT) 4-way selection structure (clean-room stdlib;
no third-party code or CC BY-NC data bundled). Adapts the Round-42 quartet triage
evaluation (`equal-probability tie splitting`, `high_match`, `low_match`, `high_gap_pp`,
`low_gap_pp`) plus abstain support when top candidates are too close to separate.

Scope boundary:
  - Diagnostic ONLY: helps decide which of 4+ distinct openings to inspect first.
  - NEVER constitutes a guarantee that cut A will beat cut B on the same source video.
  - Overlapping C(n, 4) quartets share clips; NEVER treat C(n, 4) as independent trials.
"""
from __future__ import annotations

from collections import defaultdict
import itertools
import json
import math
from pathlib import Path
import statistics
import sys
from typing import Mapping, Sequence

DEFAULT_ABSTAIN_MARGIN_PP = 0.5
DISCLAIMER = "仅用于决定先复查哪条开头（4 选 1 挑风险诊断），不构成同母片 A/B 剪辑必胜承诺。"


def is_valid_rate(v: object) -> bool:
    return type(v) in (int, float) and math.isfinite(float(v)) and 0.0 <= float(v) <= 100.0


def evaluate_quartets(rows: Sequence[tuple[float, float]], *, min_n: int = 4, max_n: int = 48) -> dict:
    """Evaluate all unordered C(n, 4) quartets of `(prediction, truth)` with equal-prob tie split.

    All tied true maxima count as correct. Gap to optimum is an observed difference between
    distinct videos, NOT a causal edit effect.
    """
    n_rows = len(rows)
    if not (min_n <= n_rows <= max_n):
        raise ValueError(f"四选一评估需要 {min_n}–{max_n} 条有效样本，当前为 {n_rows} 条。")
    clean = []
    for p, y in rows:
        if not (is_valid_rate(p) and is_valid_rate(y)):
            raise ValueError("预测值与真实值均须为 0–100 之间的有限数值。")
        clean.append((float(p), float(y)))

    totals: dict[str, float] = defaultdict(float)
    n_q = 0
    for group in itertools.combinations(clean, 4):
        n_q += 1
        xs, ys = zip(*group)
        for which, pick, direction in (("high", max, 1.0), ("low", min, -1.0)):
            best_y = pick(ys)
            cutoff_x = pick(xs)
            choices = [b for a, b in group if a == cutoff_x]
            totals[which + "_match"] += choices.count(best_y) / len(choices)
            totals[which + "_random"] += ys.count(best_y) / 4.0
            totals[which + "_gap_pp"] += direction * (best_y - sum(choices) / len(choices))
            totals[which + "_random_gap_pp"] += direction * (best_y - sum(ys) / 4.0)
            totals[which + "_tie"] += 1.0 if len(choices) > 1 else 0.0
    out = {k: round(v / n_q, 6) for k, v in totals.items()}
    out["n_clips"] = n_rows
    out["overlapping_quartets"] = n_q
    return out


def leave_one_out_quartets(rows: Sequence[tuple[float, float]]) -> dict | None:
    """Compute leave-one-clip-out min/max sensitivity interval for quartet metrics."""
    if len(rows) < 5:
        return None
    runs = [evaluate_quartets([r for j, r in enumerate(rows) if j != i]) for i in range(len(rows))]
    return {
        "n_clips": len(rows),
        "high_match_range": [round(min(r["high_match"] for r in runs), 6), round(max(r["high_match"] for r in runs), 6)],
        "low_match_range": [round(min(r["low_match"] for r in runs), 6), round(max(r["low_match"] for r in runs), 6)],
        "high_gap_pp_range": [round(min(r["high_gap_pp"] for r in runs), 6), round(max(r["high_gap_pp"] for r in runs), 6)],
        "low_gap_pp_range": [round(min(r["low_gap_pp"] for r in runs), 6), round(max(r["low_gap_pp"] for r in runs), 6)],
    }


def grade_shared_groups(
    rows: Sequence[tuple[str, str, Mapping[str, float | None], float | None]],
    ref_key: str,
) -> dict:
    """Compare `candidate` vs `ref_key` on shared tickets; series equal inside author, authors equal."""
    groups: dict[tuple[str, str], list[tuple[float, float, float]]] = defaultdict(list)
    for author, series, pred, y in rows:
        if is_valid_rate(pred.get(ref_key)) and is_valid_rate(pred.get("candidate")) and is_valid_rate(y):
            groups[(author, series)].append((float(pred["candidate"]), float(pred[ref_key]), float(y)))
    by_author: dict[str, list[dict[str, float]]] = defaultdict(list)
    n_q = sets = cases = 0
    for (author, _), g in groups.items():
        if len(g) < 4:
            continue
        if len(g) > 48:
            raise ValueError("单组样本超过 48 条上限")
        metrics: dict[str, float] = {}
        for idx, lead in ((0, "candidate"), (1, "reference")):
            q = evaluate_quartets([(r[idx], r[2]) for r in g])
            q_num = {k: float(v) for k, v in q.items() if k not in ("n_clips", "overlapping_quartets")}
            q_num["mae_pp"] = statistics.fmean(abs(r[idx] - r[2]) for r in g)
            metrics.update({f"{lead}_{k}": v for k, v in q_num.items()})
        by_author[author].append(metrics)
        sets += 1
        n_q += math.comb(len(g), 4)
        cases += len(g)
    res: dict[str, object] = {
        "shared_clips": sum(len(g) for g in groups.values()),
        "qualified_clips": cases,
        "authors": len(by_author),
        "series": sets,
        "overlapping_quartets": n_q,
    }
    if by_author:
        keys = list(next(iter(by_author.values()))[0].keys())
        author_means = [{k: statistics.fmean(m[k] for m in seq) for k in keys} for seq in by_author.values()]
        res.update({k: round(statistics.fmean(am[k] for am in author_means), 6) for k in keys})
    return res


def rank_candidates(
    items: Sequence[Mapping[str, object]],
    *,
    margin_pp: float = DEFAULT_ABSTAIN_MARGIN_PP,
) -> dict:
    """Rank 4+ pre-publish candidate openings to pick which to inspect first (with abstain).

    Each item needs `id` (or `label`) and `pred_pct` (0–100). Optional `opening` deduplicates
    identical 2s openings (refuses to rank duplicate openings as distinct candidates).
    """
    if len(items) < 4:
        raise ValueError("四选一挑风险至少需要 4 条不同开头。")
    if len(items) > 48:
        raise ValueError("单批最多支持 48 条候选开头。")
    if type(margin_pp) not in (int, float) or not math.isfinite(float(margin_pp)) or float(margin_pp) < 0:
        raise ValueError("margin_pp 须为非负有限数字。")

    seen_ids: set[str] = set()
    seen_openings: set[str] = set()
    clean: list[dict] = []
    for idx, it in enumerate(items):
        if not isinstance(it, Mapping):
            raise ValueError("候选条目须为对象。")
        cid = str(it.get("id") or it.get("label") or "").strip()
        if not cid:
            raise ValueError(f"第 {idx+1} 条候选缺少 id。")
        if cid in seen_ids:
            raise ValueError(f"候选 id 重复：{cid}")
        seen_ids.add(cid)
        op = it.get("opening") or it.get("opening_sha256")
        if op is not None and str(op).strip():
            op_s = str(op).strip()
            op_low = op_s.lower()
            for prev in seen_openings:
                prev_low = prev.lower()
                if op_s == prev or (
                    min(len(op_low), len(prev_low)) >= 8
                    and (op_low.startswith(prev_low) or prev_low.startswith(op_low))
                ):
                    raise ValueError(f"检测到重复或前缀冲突的开头指纹（{op_s[:12]}），拒绝把同开头计作多条候选。")
            seen_openings.add(op_s)
        sc = it.get("pred_pct")
        if not is_valid_rate(sc):
            raise ValueError(f"候选 {cid} 的 pred_pct 无效（须在 0–100 内）。")
        clean.append({"id": cid, "pred_pct": round(float(sc), 4), "opening": str(op).strip() if op else None})

    # Sort descending by risk (higher 2s jump = higher risk); tie order is NOT treated as winner!
    scores_desc = sorted({c["pred_pct"] for c in clean}, reverse=True)
    top_score = scores_desc[0]
    bot_score = scores_desc[-1]
    top_items = sorted([c["id"] for c in clean if c["pred_pct"] == top_score])
    bot_items = sorted([c["id"] for c in clean if c["pred_pct"] == bot_score])
    span = round(top_score - bot_score, 4)

    abstain_high = False
    abstain_high_reason = None
    top_gap = round(top_score - scores_desc[1], 4) if len(scores_desc) >= 2 else 0.0
    if len(top_items) > 1:
        abstain_high = True
        abstain_high_reason = "top_tie"
    elif top_gap < float(margin_pp) - 1e-9:
        abstain_high = True
        abstain_high_reason = "below_margin"

    abstain_low = False
    abstain_low_reason = None
    bot_gap = round(scores_desc[-2] - bot_score, 4) if len(scores_desc) >= 2 else 0.0
    if len(bot_items) > 1:
        abstain_low = True
        abstain_low_reason = "bottom_tie"
    elif bot_gap < float(margin_pp) - 1e-9:
        abstain_low = True
        abstain_low_reason = "below_margin"

    # Assign tie-aware rank (1-based)
    rank_of = {}
    cursor = 1
    for sc in scores_desc:
        grp = [c for c in clean if c["pred_pct"] == sc]
        rank_of[sc] = cursor
        cursor += len(grp)
    ordered = sorted(
        [
            {"rank_risk": rank_of[c["pred_pct"]], "id": c["id"], "pred_pct": round(c["pred_pct"], 2), "tied": sum(1 for x in clean if x["pred_pct"] == c["pred_pct"]) > 1}
            for c in clean
        ],
        key=lambda r: (-r["pred_pct"], r["id"]),
    )
    return {
        "schema": "rank4-triage-v1",
        "n_candidates": len(clean),
        "margin_pp": float(margin_pp),
        "span_pp": span,
        "highest_risk_pct": round(top_score, 2),
        "highest_risk_ids": top_items,
        "top_gap_pp": top_gap,
        "abstain_high": abstain_high,
        "abstain_high_reason": abstain_high_reason,
        "inspect_first": None if abstain_high else top_items[0],
        "lowest_risk_pct": round(bot_score, 2),
        "lowest_risk_ids": bot_items,
        "bottom_gap_pp": bot_gap,
        "abstain_low": abstain_low,
        "abstain_low_reason": abstain_low_reason,
        "lowest_risk_pick": None if abstain_low else bot_items[0],
        "ranking": ordered,
        "disclaimer": DISCLAIMER,
    }


def main(argv: list[str] | None = None) -> int:
    import argparse

    ap = argparse.ArgumentParser(description="AI 观众放映厅 · 四选一挑风险离线诊断 (v0.8.9)")
    ap.add_argument("input_json", type=Path, help="包含候选列表 [{id, pred_pct, opening?}] 的 JSON 文件")
    ap.add_argument("--margin", type=float, default=DEFAULT_ABSTAIN_MARGIN_PP, help="弃权最小差距（百分点，默认 0.5）")
    args = ap.parse_args(argv)
    try:
        data = json.loads(args.input_json.read_text(encoding="utf-8-sig"))
        if isinstance(data, dict) and "candidates" in data:
            data = data["candidates"]
        if not isinstance(data, list):
            raise ValueError("JSON 须为候选数组或含 candidates 数组的对象。")
        print(json.dumps(rank_candidates(data, margin_pp=args.margin), ensure_ascii=False, indent=2, allow_nan=False))
        return 0
    except (ValueError, OSError, json.JSONDecodeError) as exc:
        print(str(exc), file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
