"""Evidence-ID binding, 4-state anti-hallucination guard, and 3-table local store (v0.8.7).

100% Python standard library (zero third-party dependencies, zero network).
Design inspirations (clean-room stdlib implementation; no third-party code/data bundled):
  - Round-40 `evidence40.py` contract: seats/cards may reference only verified evidence IDs
    from the same clip, same cutoff window, matching modality, and actual shown inputs.
    The program — never the model — renders factual sentences from verified records.
  - OVO-Bench & VideoHallucer (MIT design): four explicit evidence states
    (`before_appearance`, `already_appeared`, `absent`, `audio_only`) to catch temporal
    leakage, fabricated cues, and muted-channel acoustic claims.

Three strictly separated local SQLite tables (never mixed into the `log` ledger):
  1. `clip_records`     — version digest, cutoff, sampled frames/audio, events, creator intent
  2. `moment_judgments` — viewer condition, input manifest, cutoff, action, optional self-report
                          (records for departed viewers are enforced read-only)
  3. `post_checks`      — later evidence, creator verdict (kept/trialed/unhelpful/retracted),
                          verified/refuted judgment log, and early-clue counterexamples

Public API MUST NEVER accept client-supplied provenance or let a model mark `human_checked`.
"""
from __future__ import annotations

from dataclasses import dataclass, replace
import datetime as dt
import hashlib
import json
import sqlite3
from typing import Literal, Mapping, Sequence
import uuid

Action = Literal["swipe", "hesitate", "stay", "unknown"]
Modality = Literal["visual", "audio"]
EvidenceState = Literal["before_appearance", "already_appeared", "absent", "audio_only"]
VerificationSource = Literal["local_detector", "model_candidate", "human_checked"]

VALID_ACTIONS = frozenset({"swipe", "hesitate", "stay", "unknown"})
VALID_MODALITIES = frozenset({"visual", "audio"})
VALID_FEELINGS = frozenset({None, "curious", "bored", "uneasy", "warm", "unknown"})
VALID_REASONS = frozenset({None, "unclear", "predictable", "not_relevant", "unknown"})
VALID_VERIFICATION_SOURCES = frozenset({"local_detector", "model_candidate", "human_checked"})
VALID_CHECK_VERDICTS = frozenset({
    "kept",
    "trialed",
    "unhelpful",
    "verified",
    "refuted",
    "retracted",
    "early_clue_counterexample",
    "unknown",
})
VALID_STATES = frozenset({"before_appearance", "already_appeared", "absent", "audio_only"})


@dataclass(frozen=True)
class Event:
    """A verified time-bounded cue inside [0, 2000] ms.

    `verified_label` is supported somewhere inside [start, end]; it is NOT a claim
    of first occurrence unless explicitly verified by a human reviewer.
    """

    clip: str
    start: int
    end: int
    modality: str
    verified_label: str
    source: str = "model_candidate"

    def __post_init__(self) -> None:
        if not isinstance(self.clip, str) or not self.clip.strip():
            raise ValueError("Event.clip 不能为空")
        if type(self.start) is not int or type(self.end) is not int:
            raise ValueError("Event.start/end 必须为整数毫秒")
        if not (0 <= self.start < self.end <= 2000):
            raise ValueError("Event 时间区间须满足 0 <= start < end <= 2000")
        if self.modality not in VALID_MODALITIES:
            raise ValueError(f"Event.modality 无效：{self.modality!r}")
        if self.source not in VALID_VERIFICATION_SOURCES:
            raise ValueError(f"Event.source 无效：{self.source!r}")


@dataclass(frozen=True)
class Context:
    """Execution context built strictly by the prefix extractor, never by generated text."""

    clip: str
    stop: int
    input_end: int
    audible: bool
    action: Action
    shown: frozenset[str]
    physical_truncation: bool = True


def _utc_now() -> str:
    return dt.datetime.now(dt.timezone.utc).isoformat()


def _clean_optional_text(val: object, *, max_len: int = 300) -> str | None:
    """Preserve missing/blank values as None (never rewrite to '没记住' or '无')."""
    if val is None:
        return None
    if not isinstance(val, str):
        raise ValueError("可选文本字段必须为字符串或 null")
    s = val.strip()
    if not s:
        return None
    return s[:max_len]


def _normalize_label_slot(val: str | None, *, allowed: frozenset) -> str | None:
    if val is None:
        return None
    if not isinstance(val, str):
        raise ValueError("枚举标签必须为字符串或 null")
    s = val.strip()
    if not s:
        return None
    if s not in allowed:
        raise ValueError("Unapproved free text")
    return s


def classify_evidence_state(
    event: Event | None,
    cutoff_ms: int,
    *,
    audible: bool,
    clip: str,
) -> EvidenceState:
    """Classify an event into the 4 OVO-Bench/VideoHallucer states relative to `cutoff_ms`."""
    if event is None or event.clip != clip:
        return "absent"
    if not (0 <= cutoff_ms <= 2000):
        raise ValueError("cutoff_ms 须在 [0, 2000] 内")
    if event.modality == "audio":
        if not audible:
            return "audio_only"
        if event.end <= cutoff_ms:
            return "already_appeared"
        return "before_appearance"
    if event.end <= cutoff_ms:
        return "already_appeared"
    return "before_appearance"


def build(
    ctx: Context,
    index: Mapping[str, Event],
    before: Sequence[str],
    after: Sequence[str],
    *,
    feeling: str | None = None,
    reason: str | None = None,
    expectation: str | None = None,
    allow_retrospective: bool = False,
) -> dict:
    """Validate evidence-ID references and assemble a strictly grounded moment card.

    Compatible with `evidence40.py` tests while also exposing `claim_mode`
    (`blind_prefix` vs `retrospective_inference`) and 4-state evidence tags.
    """
    if type(ctx.stop) is not int or type(ctx.input_end) is not int:
        raise ValueError("No blind-prefix claim for this run")
    if not (0 < ctx.stop <= 2000):
        raise ValueError("No blind-prefix claim for this run")
    is_blind = bool(ctx.physical_truncation and ctx.input_end == ctx.stop)
    if not is_blind and not allow_retrospective:
        raise ValueError("No blind-prefix claim for this run")
    if ctx.action not in VALID_ACTIONS:
        raise ValueError("Bad action")
    if after and ctx.action != "swipe":
        raise ValueError("Hesitation and staying do not establish departure")

    norm_feeling = _normalize_label_slot(feeling, allowed=VALID_FEELINGS)
    norm_reason = _normalize_label_slot(reason, allowed=VALID_REASONS)
    norm_expectation = _clean_optional_text(expectation, max_len=160)

    def resolve(k: str, post: bool) -> tuple[int, int, str]:
        if k not in index:
            raise ValueError("No verified evidence")
        e = index[k]
        if e.clip != ctx.clip or not (0 <= e.start < e.end <= 2000):
            raise ValueError("Wrong clip or window")
        if e.modality not in VALID_MODALITIES or (e.modality == "audio" and not ctx.audible):
            raise ValueError("Wrong channel")
        if post:
            if e.start < ctx.stop:
                raise ValueError("Not wholly after the cutoff")
        elif e.end > ctx.stop or k not in ctx.shown:
            raise ValueError("Unavailable evidence")
        return (e.start, e.end, e.verified_label)

    pre = [resolve(k, False) for k in before]
    post = [resolve(k, True) for k in after]

    return {
        "schema": "evidence-card-v1",
        "claim_mode": "blind_prefix" if is_blind else "retrospective_inference",
        "physical_truncation": is_blind,
        "clip": ctx.clip,
        "cutoff_ms": ctx.stop,
        "input_end_ms": ctx.input_end,
        "audible": bool(ctx.audible),
        "action": ctx.action,
        "visible_to_simulation": pre,
        "later_evidence": post,
        "before_ids": list(before),
        "after_ids": list(after),
        "expectation": norm_expectation if pre else None,
        "hypothesized_affect": norm_feeling if pre else None,
        "hypothesized_exit_reason": norm_reason if (pre and ctx.action == "swipe") else None,
        "observed_human_reason": None,
        "notice": (
            "程序按已核对证据编号生成事实；单轮回看属于回看推演，不得冒充首窗盲看。"
            if not is_blind
            else "程序按已核对证据编号生成事实；画面可见不等于观众注意到。"
        ),
    }


def make_retractable_suggestion(
    *,
    action_text: str,
    falsification_condition: str,
    competing_interpretations: Sequence[str],
    status: str = "active",
) -> dict:
    """Build a single retractable edit suggestion paired with two competing interpretations."""
    act = _clean_optional_text(action_text, max_len=240)
    fals = _clean_optional_text(falsification_condition, max_len=240)
    if not act or not fals:
        raise ValueError("单条建议与推翻条件均不能为空")
    interps = [t for x in competing_interpretations if (t := _clean_optional_text(x, max_len=200))]
    if len(interps) != 2:
        raise ValueError("必须提供两条导向不同剪法的竞争解释")
    if status not in ("active", *VALID_CHECK_VERDICTS):
        raise ValueError(f"建议状态无效：{status!r}")
    return {
        "action_text": act,
        "falsification_condition": fals,
        "competing_interpretations": interps,
        "status": status,
    }


def ensure_evidence_tables(conn: sqlite3.Connection) -> None:
    """Create the 3 isolated evidence tables without altering the primary `log` ledger."""
    conn.execute(
        "CREATE TABLE IF NOT EXISTS clip_records("
        "id TEXT PRIMARY KEY,"
        "series TEXT NOT NULL,"
        "clip_opening TEXT NOT NULL,"
        "input_end_ms INTEGER NOT NULL,"
        "frames_json TEXT NOT NULL,"
        "has_audio INTEGER NOT NULL,"
        "events_json TEXT NOT NULL,"
        "creator_expectation_ms INTEGER,"
        "creator_expectation_text TEXT,"
        "verification_source TEXT NOT NULL,"
        "created_at TEXT NOT NULL)"
    )
    conn.execute(
        "CREATE TABLE IF NOT EXISTS moment_judgments("
        "id TEXT PRIMARY KEY,"
        "clip_record_id TEXT NOT NULL,"
        "series TEXT NOT NULL,"
        "viewer_kind TEXT NOT NULL,"
        "condition_json TEXT NOT NULL,"
        "input_manifest_json TEXT NOT NULL,"
        "cutoff_ms INTEGER NOT NULL,"
        "physical_truncation INTEGER NOT NULL,"
        "action TEXT NOT NULL,"
        "expectation TEXT,"
        "before_ids_json TEXT NOT NULL,"
        "after_ids_json TEXT NOT NULL,"
        "recall_text TEXT,"
        "feeling_text TEXT,"
        "why_text TEXT,"
        "telemetry_json TEXT,"
        "is_readonly INTEGER NOT NULL DEFAULT 1,"
        "created_at TEXT NOT NULL)"
    )
    conn.execute(
        "CREATE TABLE IF NOT EXISTS post_checks("
        "id TEXT PRIMARY KEY,"
        "clip_record_id TEXT NOT NULL,"
        "judgment_id TEXT,"
        "series TEXT NOT NULL,"
        "card TEXT,"
        "check_kind TEXT NOT NULL,"
        "verdict TEXT NOT NULL,"
        "claim_text TEXT,"
        "falsification_text TEXT,"
        "note TEXT,"
        "actual_2s_pct REAL,"
        "curve_2s_pct REAL,"
        "window_label TEXT,"
        "created_at TEXT NOT NULL)"
    )


def save_clip_record(
    conn: sqlite3.Connection,
    *,
    series: str,
    clip_opening: str,
    input_end_ms: int = 2000,
    frames_ms: Sequence[int] = (),
    has_audio: bool = True,
    events: Mapping[str, Event] | Sequence[dict] = (),
    creator_expectation_ms: int | None = None,
    creator_expectation_text: str | None = None,
    verification_source: str = "local_detector",
    from_model: bool = False,
) -> dict:
    """Persist a clip evidence inventory (models may NEVER self-mark `human_checked`)."""
    if verification_source not in VALID_VERIFICATION_SOURCES:
        raise ValueError(f"verification_source 无效：{verification_source!r}")
    if from_model and verification_source == "human_checked":
        raise ValueError("禁止模型自填 verification_source='human_checked'")
    if not (0 < int(input_end_ms) <= 2000):
        raise ValueError("input_end_ms 须在 (0, 2000] 内")
    if creator_expectation_ms is not None and not (0 <= int(creator_expectation_ms) <= 2000):
        raise ValueError("creator_expectation_ms 须在 [0, 2000] 内")

    ensure_evidence_tables(conn)
    if isinstance(events, Mapping):
        ev_list = [
            {
                "id": k,
                "clip": e.clip,
                "start": e.start,
                "end": e.end,
                "modality": e.modality,
                "verified_label": e.verified_label,
                "source": e.source,
            }
            for k, e in events.items()
        ]
    else:
        ev_list = []
        for item in events:
            if not isinstance(item, dict):
                raise ValueError("events 条目须为对象")
            ev_obj = Event(
                clip=str(item.get("clip") or clip_opening),
                start=int(item["start"]),
                end=int(item["end"]),
                modality=str(item["modality"]),
                verified_label=str(item["verified_label"])[:120],
                source="model_candidate" if from_model else str(item.get("source") or verification_source),
            )
            ev_list.append({
                "id": str(item.get("id") or f"ev_{len(ev_list)+1}"),
                "clip": ev_obj.clip,
                "start": ev_obj.start,
                "end": ev_obj.end,
                "modality": ev_obj.modality,
                "verified_label": ev_obj.verified_label,
                "source": ev_obj.source,
            })

    rec_id = "cr_" + uuid.uuid4().hex[:16]
    now = _utc_now()
    exp_txt = _clean_optional_text(creator_expectation_text, max_len=160)
    conn.execute(
        "INSERT INTO clip_records VALUES (?,?,?,?,?,?,?,?,?,?,?)",
        (
            rec_id,
            str(series),
            str(clip_opening),
            int(input_end_ms),
            json.dumps([int(x) for x in frames_ms], separators=(",", ":")),
            1 if has_audio else 0,
            json.dumps(ev_list, ensure_ascii=False, separators=(",", ":")),
            int(creator_expectation_ms) if creator_expectation_ms is not None else None,
            exp_txt,
            verification_source,
            now,
        ),
    )
    conn.commit()
    return {
        "id": rec_id,
        "series": str(series),
        "clip_opening": str(clip_opening),
        "input_end_ms": int(input_end_ms),
        "has_audio": bool(has_audio),
        "events_count": len(ev_list),
        "creator_expectation_ms": int(creator_expectation_ms) if creator_expectation_ms is not None else None,
        "creator_expectation_text": exp_txt,
        "verification_source": verification_source,
        "created_at": now,
    }


def save_moment_judgment(
    conn: sqlite3.Connection,
    *,
    clip_record_id: str,
    series: str,
    viewer_kind: str,
    condition: Mapping[str, object],
    cutoff_ms: int,
    action: str,
    physical_truncation: bool = True,
    input_manifest: Mapping[str, object] | None = None,
    expectation: str | None = None,
    before_ids: Sequence[str] = (),
    after_ids: Sequence[str] = (),
    recall_text: str | None = None,
    feeling_text: str | None = None,
    why_text: str | None = None,
    telemetry: Mapping[str, object] | None = None,
) -> dict:
    """Persist a locked moment judgment. Blank answers remain None (never '没记住')."""
    if action not in VALID_ACTIONS:
        raise ValueError(f"action 无效：{action!r}")
    if after_ids and action != "swipe":
        raise ValueError("仅 action='swipe' 允许记录 after_ids（犹豫/留下不触发错过）")
    if not (0 <= int(cutoff_ms) <= 2000):
        raise ValueError("cutoff_ms 须在 [0, 2000] 内")
    if viewer_kind not in ("human_friend", "simulated_seat", "creator_self"):
        raise ValueError(f"viewer_kind 无效：{viewer_kind!r}")

    ensure_evidence_tables(conn)
    row = conn.execute("SELECT series FROM clip_records WHERE id=?", (clip_record_id,)).fetchone()
    if not row:
        raise ValueError("未找到对应的片段记录（clip_record_id）")
    if row[0] != str(series):
        raise ValueError("片段记录不属于当前系列（禁止跨系列关联）")

    jid = "mj_" + uuid.uuid4().hex[:16]
    now = _utc_now()
    rec_t = _clean_optional_text(recall_text, max_len=240)
    feel_t = _clean_optional_text(feeling_text, max_len=240)
    why_t = _clean_optional_text(why_text, max_len=240)
    exp_t = _clean_optional_text(expectation, max_len=160)
    readonly = 1  # All locked moment judgments (especially departed viewers) are immutable.
    manifest_obj = dict(input_manifest or {})
    manifest_obj.setdefault(
        "sha256",
        hashlib.sha256(
            json.dumps(
                {"clip_record_id": clip_record_id, "cutoff_ms": int(cutoff_ms), "before": list(before_ids)},
                sort_keys=True,
                separators=(",", ":"),
            ).encode("utf8")
        ).hexdigest()[:16],
    )
    conn.execute(
        "INSERT INTO moment_judgments VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
        (
            jid,
            str(clip_record_id),
            str(series),
            viewer_kind,
            json.dumps(dict(condition), ensure_ascii=False, separators=(",", ":")),
            json.dumps(manifest_obj, ensure_ascii=False, separators=(",", ":")),
            int(cutoff_ms),
            1 if physical_truncation else 0,
            action,
            exp_t,
            json.dumps(list(before_ids), ensure_ascii=False, separators=(",", ":")),
            json.dumps(list(after_ids), ensure_ascii=False, separators=(",", ":")),
            rec_t,
            feel_t,
            why_t,
            json.dumps(dict(telemetry or {}), ensure_ascii=False, separators=(",", ":")),
            readonly,
            now,
        ),
    )
    conn.commit()
    return {
        "id": jid,
        "clip_record_id": str(clip_record_id),
        "series": str(series),
        "viewer_kind": viewer_kind,
        "cutoff_ms": int(cutoff_ms),
        "physical_truncation": bool(physical_truncation),
        "action": action,
        "expectation": exp_t,
        "recall_text": rec_t,
        "feeling_text": feel_t,
        "why_text": why_t,
        "is_readonly": True,
        "created_at": now,
    }


def update_moment_judgment(conn: sqlite3.Connection, judgment_id: str, **fields) -> None:
    """Reject mutations to locked/departed judgment records (enforces read-only contract)."""
    ensure_evidence_tables(conn)
    row = conn.execute(
        "SELECT action, is_readonly FROM moment_judgments WHERE id=?", (judgment_id,)
    ).fetchone()
    if not row:
        raise ValueError("未找到对应的判断记录")
    if row[1] == 1 or row[0] == "swipe":
        raise ValueError("已封存/已离场记录只读，不可修改；请改在 post_checks 表追加事后核对。")
    raise ValueError("判断记录不支持覆盖修改")


def save_post_check(
    conn: sqlite3.Connection,
    *,
    clip_record_id: str,
    series: str,
    check_kind: str,
    verdict: str,
    judgment_id: str | None = None,
    card: str | None = None,
    claim_text: str | None = None,
    falsification_text: str | None = None,
    note: str | None = None,
    actual_2s_pct: float | None = None,
    curve_2s_pct: float | None = None,
    window_label: str | None = None,
) -> dict:
    """Append a post-hoc check, verdict (kept/trialed/unhelpful/retracted), or verified/refuted lesson."""
    if verdict not in VALID_CHECK_VERDICTS:
        raise ValueError(f"verdict 无效：{verdict!r}")
    if check_kind not in ("suggestion_verdict", "experience_lesson", "early_clue", "retraction", "curve_note"):
        raise ValueError(f"check_kind 无效：{check_kind!r}")
    cr_id = str(clip_record_id or "").strip()
    if not cr_id or cr_id in ("local", "local_clip"):
        raise ValueError("缺少有效的片段记录（clip_record_id）")
    ensure_evidence_tables(conn)
    cr_row = conn.execute("SELECT series, clip_opening FROM clip_records WHERE id=?", (cr_id,)).fetchone()
    if not cr_row:
        raise ValueError("未找到对应的片段记录（clip_record_id）")
    if cr_row[0] != str(series):
        raise ValueError("片段记录不属于当前系列（禁止跨系列关联）")
    if judgment_id:
        j_row = conn.execute(
            "SELECT series, clip_record_id FROM moment_judgments WHERE id=?", (str(judgment_id),)
        ).fetchone()
        if not j_row:
            raise ValueError("未找到对应的判断记录（judgment_id）")
        if j_row[0] != str(series) or j_row[1] != cr_id:
            raise ValueError("判断记录与当前系列或片段记录不匹配")
    if card:
        has_log = conn.execute(
            "SELECT 1 FROM sqlite_master WHERE type='table' AND name='log'"
        ).fetchone()
        c_row = (
            conn.execute("SELECT kind, payload FROM log WHERE key=?", (str(card),)).fetchone()
            if has_log
            else None
        )
        if not c_row or c_row[0] != "prediction":
            raise ValueError("未找到对应的预测票（card）")
        try:
            c_obj = json.loads(c_row[1])
        except (ValueError, TypeError):
            c_obj = {}
        if c_obj.get("series") != str(series):
            raise ValueError("预测票不属于当前系列（禁止跨系列关联）")
        op = c_obj.get("opening")
        if not isinstance(op, str) or len(op) != 64 or op != cr_row[1]:
            raise ValueError("预测票与当前片段开头不符，请重新选择")
    pid = "pc_" + uuid.uuid4().hex[:16]
    now = _utc_now()
    for lbl, v in (("actual_2s_pct", actual_2s_pct), ("curve_2s_pct", curve_2s_pct)):
        if v is not None and (type(v) not in (int, float) or not (0.0 <= float(v) <= 100.0)):
            raise ValueError(f"{lbl} 须为 0–100 之间的数字")
    # Strict separation: NEVER overwrite native actual_2s_pct with curve_2s_pct!
    conn.execute(
        "INSERT INTO post_checks VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
        (
            pid,
            str(clip_record_id),
            str(judgment_id) if judgment_id else None,
            str(series),
            str(card) if card else None,
            check_kind,
            verdict,
            _clean_optional_text(claim_text, max_len=240),
            _clean_optional_text(falsification_text, max_len=240),
            _clean_optional_text(note, max_len=400),
            round(float(actual_2s_pct), 2) if actual_2s_pct is not None else None,
            round(float(curve_2s_pct), 2) if curve_2s_pct is not None else None,
            _clean_optional_text(window_label, max_len=48),
            now,
        ),
    )
    conn.commit()
    return {
        "id": pid,
        "clip_record_id": str(clip_record_id),
        "judgment_id": judgment_id,
        "series": str(series),
        "card": card,
        "check_kind": check_kind,
        "verdict": verdict,
        "claim_text": _clean_optional_text(claim_text, max_len=240),
        "falsification_text": _clean_optional_text(falsification_text, max_len=240),
        "note": _clean_optional_text(note, max_len=400),
        "actual_2s_pct": round(float(actual_2s_pct), 2) if actual_2s_pct is not None else None,
        "curve_2s_pct": round(float(curve_2s_pct), 2) if curve_2s_pct is not None else None,
        "window_label": _clean_optional_text(window_label, max_len=48),
        "created_at": now,
    }


def list_experience_library(conn: sqlite3.Connection, series: str, *, limit: int = 50) -> list[dict]:
    """Return verified/refuted/retracted judgments for a series (HookLab-inspired experience log)."""
    ensure_evidence_tables(conn)
    rows = conn.execute(
        "SELECT id, clip_record_id, judgment_id, card, check_kind, verdict, claim_text, "
        "falsification_text, note, actual_2s_pct, curve_2s_pct, window_label, created_at "
        "FROM post_checks WHERE series=? ORDER BY created_at DESC, rowid DESC LIMIT ?",
        (str(series), max(1, min(200, int(limit)))),
    ).fetchall()
    return [
        {
            "id": r[0],
            "clip_record_id": r[1],
            "judgment_id": r[2],
            "card": r[3],
            "check_kind": r[4],
            "verdict": r[5],
            "claim_text": r[6],
            "falsification_text": r[7],
            "note": r[8],
            "actual_2s_pct": r[9],
            "curve_2s_pct": r[10],
            "window_label": r[11],
            "created_at": r[12],
        }
        for r in rows
    ]


def list_friend_judgments(conn: sqlite3.Connection, series: str, *, limit: int = 50) -> list[dict]:
    """Return saved human_friend blind-swipe sessions for a series."""
    ensure_evidence_tables(conn)
    rows = conn.execute(
        "SELECT j.id, j.clip_record_id, c.clip_opening, j.cutoff_ms, j.action, "
        "j.condition_json, j.recall_text, j.feeling_text, j.why_text, j.telemetry_json, j.created_at "
        "FROM moment_judgments j LEFT JOIN clip_records c ON j.clip_record_id = c.id AND c.series = j.series "
        "WHERE j.series=? AND j.viewer_kind='human_friend' ORDER BY j.created_at DESC, j.rowid DESC LIMIT ?",
        (str(series), max(1, min(200, int(limit)))),
    ).fetchall()
    out = []
    for r in rows:
        out.append({
            "id": r[0],
            "clip_record_id": r[1],
            "clip_opening": r[2],
            "cutoff_ms": r[3],
            "action": r[4],
            "condition": json.loads(r[5]) if r[5] else {},
            "recall_text": r[6],
            "feeling_text": r[7],
            "why_text": r[8],
            "telemetry": json.loads(r[9]) if r[9] else {},
            "created_at": r[10],
        })
    return out


__all__ = [
    "Action",
    "Context",
    "Event",
    "EvidenceState",
    "VALID_ACTIONS",
    "VALID_CHECK_VERDICTS",
    "VALID_FEELINGS",
    "VALID_MODALITIES",
    "VALID_REASONS",
    "VALID_STATES",
    "build",
    "classify_evidence_state",
    "ensure_evidence_tables",
    "list_experience_library",
    "list_friend_judgments",
    "make_retractable_suggestion",
    "replace",
    "save_clip_record",
    "save_moment_judgment",
    "save_post_check",
    "update_moment_judgment",
]
