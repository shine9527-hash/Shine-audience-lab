"""Cognitive Self-Reflection Experience Loop (`loop_memory.py`, pure Python stdlib · v0.9.3).

Fixes ALL remaining Codex R94 P0-4 & P0-5 blockers:
  - Strict provenance separation: ONLY server-extracted video pipelines mint `server_sealed`;
    client-supplied sandbox evaluations (`client_sandbox_unverified`) are NEVER counted in official
    metrics or fed into real video upload history!
  - Strict cross-check of ALL THREE `(ticket_id, account_scope, opening_sha16)` on settle & reflect
    (any scope/opening mismatch raises ValueError / TicketConflict immediately!).
  - Real `published_at_epoch` maturity check: sealing at t0, publishing 24h later, and settling at t0+25h
    only has 1h since publish -> MUST stay `early_preview`! Unknown publish time cannot enter official 24h stats.
  - Naive auto-promotion DISABLED (Codex R94 #3): advisory lessons remain honestly marked
    `hypothesis_advisory` / `creator_tried` and are NEVER injected into numeric scoring prompts.
    Only explicitly paired pre-committed A/B shadow tickets (`applied_hypothesis_id` + paired control)
    can ever record quantitative verification evidence!
"""
from __future__ import annotations

import contextlib
import datetime as _dt
import hashlib
import json
import math
import os
import pathlib
import re
import statistics
import threading
import time as _time

from . import pk_fact_verify

try:
    import msvcrt as _msvcrt
except ImportError:  # pragma: no cover - non-Windows
    _msvcrt = None
try:
    import fcntl as _fcntl
except ImportError:  # pragma: no cover - Windows
    _fcntl = None

from . import mm_engine

SCHEMA_VERSION = "shine-loop-memory-v0.9.5"
SURPRISE_THRESHOLD_PP = 5.0
MIN_SETTLE_HOURS = 24.0
MAX_SETTLE_HOURS = 25.0
MIN_SETTLE_MS = 86_400_000
MAX_SETTLE_MS = 90_000_000
MIN_PAIRED_EXPERIMENTS = 3


class TicketConflict(ValueError):
    def __init__(self, message: str, code: str = "ticket_conflict"):
        super().__init__(message)
        self.code = code


def _now_epoch(now_epoch: float | None = None) -> float:
    return float(now_epoch) if now_epoch is not None else _time.time()


def _epoch_to_iso(ep: float) -> str:
    return _dt.datetime.fromtimestamp(ep, tz=_dt.timezone.utc).isoformat(timespec="seconds")


def _canonical_sha(obj: object) -> str:
    raw = json.dumps(obj, sort_keys=True, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
    return hashlib.sha256(raw).hexdigest()


def ledger_path(data_dir: pathlib.Path) -> pathlib.Path:
    return pathlib.Path(data_dir) / "loop_experience_ledger.json"


def _empty_ledger() -> dict:
    return {
        "schema": SCHEMA_VERSION,
        "updated_at": _epoch_to_iso(_time.time()),
        "records": [],
        "genes": [],
        "hypotheses": [],
        "tombstones": [],
        "pk_evidence": [],
        "gepa_profiles": {},
    }


def load_ledger(data_dir: pathlib.Path) -> dict:
    p = ledger_path(data_dir)
    if not p.is_file():
        return _empty_ledger()
    raw = json.loads(p.read_text("utf-8"))
    if not isinstance(raw, dict) or "payload" not in raw or "sha256" not in raw:
        raise ValueError("经验回流账本格式损坏。")
    if _canonical_sha(raw["payload"]) != raw["sha256"]:
        raise ValueError("经验回流账本哈希校验失败。")
    return raw["payload"]


_DATA_LOCKS_GUARD = threading.Lock()
_DATA_LOCKS: dict[str, threading.RLock] = {}
_DATA_LOCK_DEPTH = threading.local()


def _data_lock_for(data_dir: pathlib.Path) -> tuple[str, threading.RLock]:
    key = str(pathlib.Path(data_dir).resolve())
    with _DATA_LOCKS_GUARD:
        rl = _DATA_LOCKS.get(key)
        if rl is None:
            rl = threading.RLock()
            _DATA_LOCKS[key] = rl
        return key, rl


@contextlib.contextmanager
def data_write_lock(data_dir: pathlib.Path, *, timeout: float = 20.0):
    """Cross-process + cross-thread reentrant write lock protecting ledger + prior coordination."""
    p_dir = pathlib.Path(data_dir)
    key, rlock = _data_lock_for(p_dir)
    depths = getattr(_DATA_LOCK_DEPTH, "depths", None)
    if depths is None:
        depths = {}
        _DATA_LOCK_DEPTH.depths = depths
    with rlock:
        depth = depths.get(key, 0)
        if depth > 0:
            depths[key] = depth + 1
            try:
                yield
            finally:
                depths[key] = depth
            return

        p_dir.mkdir(parents=True, exist_ok=True)
        lock_file = p_dir / ".shine_data_write.lock"
        fh = open(lock_file, "a+b")
        locked_os = False
        try:
            fh.seek(0, os.SEEK_END)
            if fh.tell() == 0:
                fh.write(b"0")
                fh.flush()
            deadline = _time.monotonic() + float(timeout)
            while True:
                try:
                    fh.seek(0)
                    if _msvcrt is not None:
                        _msvcrt.locking(fh.fileno(), _msvcrt.LK_NBLCK, 1)
                    elif _fcntl is not None:
                        _fcntl.flock(fh.fileno(), _fcntl.LOCK_EX | _fcntl.LOCK_NB)
                    locked_os = True
                    break
                except OSError:
                    if _time.monotonic() >= deadline:
                        raise TimeoutError("等待本机数据写锁超时，请稍后重试。") from None
                    _time.sleep(0.01)
            depths[key] = 1
            try:
                yield
            finally:
                depths.pop(key, None)
        finally:
            if locked_os:
                try:
                    fh.seek(0)
                    if _msvcrt is not None:
                        _msvcrt.locking(fh.fileno(), _msvcrt.LK_UNLCK, 1)
                    elif _fcntl is not None:
                        _fcntl.flock(fh.fileno(), _fcntl.LOCK_UN)
                except OSError:
                    pass
            try:
                fh.close()
            except OSError:
                pass


def _with_data_write_lock(fn):
    def _wrapped(data_dir, *args, **kwargs):
        with data_write_lock(data_dir):
            return fn(data_dir, *args, **kwargs)
    _wrapped.__name__ = fn.__name__
    _wrapped.__doc__ = fn.__doc__
    return _wrapped


def save_ledger(data_dir: pathlib.Path, payload: dict) -> str:
    with data_write_lock(data_dir):
        p = ledger_path(data_dir)
        p.parent.mkdir(parents=True, exist_ok=True)
        payload["updated_at"] = _epoch_to_iso(_time.time())
        digest = _canonical_sha(payload)
        wrapped = {"payload": payload, "sha256": digest}
        tmp = p.with_name(f".{p.name}.{os.getpid()}.{threading.get_ident()}.tmp")
        tmp.write_text(json.dumps(wrapped, ensure_ascii=False, indent=2), encoding="utf-8")
        for attempt in range(5):
            try:
                tmp.replace(p)
                break
            except PermissionError:
                if attempt == 4:
                    raise
                _time.sleep(0.02)
        return digest


def _ticket_scope_key(
    *, account_scope: str, track: str, tier: str, model_id: str, bank_sha: str | None, opening_sha16: str, provenance: str
) -> str:
    return _canonical_sha([account_scope, track, tier, model_id, bank_sha or "", opening_sha16, provenance])[:24]


def get_ticket(data_dir: pathlib.Path, ticket_id: str) -> dict | None:
    """Fetch a single ticket by exact ticket_id."""
    tid = str(ticket_id or "").strip()
    if not tid:
        return None
    led = load_ledger(data_dir)
    for rec in led["records"]:
        if rec.get("ticket_id") == tid:
            return rec
    return None


def find_existing_ticket(
    data_dir: pathlib.Path,
    *,
    account_scope: str,
    track: str,
    tier: str,
    model_id: str,
    bank_sha: str | None,
    opening_sha16: str,
    provenance: str = "server_sealed",
) -> dict | None:
    """Look up an existing sealed ticket BEFORE invoking any billable external provider (idempotent single-call!)."""
    tkey = _ticket_scope_key(
        account_scope=str(account_scope or "default").strip(),
        track=str(track or "other").strip(),
        tier=str(tier or "tier2_multimodal").strip(),
        model_id=str(model_id or "unspecified").strip(),
        bank_sha=bank_sha,
        opening_sha16=str(opening_sha16 or "").strip().lower(),
        provenance=provenance,
    )
    led = load_ledger(data_dir)
    for rec in led["records"]:
        if rec.get("ticket_id") == tkey:
            return rec
    return None


def _obs_delta_ms(pub: float | int | None, obs: float | int | None) -> int | None:
    if type(pub) not in (float, int) or type(obs) not in (float, int):
        return None
    if not (math.isfinite(pub) and math.isfinite(obs)):
        return None
    return int(round(float(obs) * 1000.0)) - int(round(float(pub) * 1000.0))


def _explicit_mature(r: dict) -> bool:
    """Codex R98 + R155 P0-A: ONLY records with explicit verified observation clock inside
    exact closed [86400, 90000]s ([24.0, 25.0]h) window enter official history, stats & reflections."""
    if r.get("observation_time_source") != "explicit_observation_clock":
        return False
    delta_ms = _obs_delta_ms(r.get("published_at_epoch"), r.get("observed_at_epoch"))
    if delta_ms is None:
        return False
    return MIN_SETTLE_MS <= delta_ms <= MAX_SETTLE_MS


def _valid_unit_vec(vec, dim: int) -> list[float] | None:
    if not isinstance(vec, list) or len(vec) != dim:
        return None
    out: list[float] = []
    for v in vec:
        if type(v) not in (int, float) or not math.isfinite(float(v)):
            return None
        fv = float(v)
        if not (0.0 <= fv <= 1.0):
            return None
        out.append(fv)
    return out


def _valid_pct_num(val) -> float | None:
    if type(val) not in (int, float) or not math.isfinite(float(val)):
        return None
    fv = float(val)
    if not (0.0 <= fv <= 100.0):
        return None
    return fv


def load_settled_mm_history(
    data_dir: pathlib.Path,
    *,
    account_scope: str,
    track: str,
    tier: str | None = None,
    model_id: str | None = None,
    modality: str | None = None,
    bank_sha: str | None = None,
    source_has_audio: bool | None = None,
    dim: int = 18,
    exclude_opening: str | None = None,
    include_imported_refs: bool = True,
    provenance: str = "server_sealed",
) -> list[dict]:
    """Load strictly same-config (account_scope, track, tier, model_id, modality, source_has_audio, EXACT bank_sha)
    reference memory rows (Codex R98 P0 + R102 history-reference bridge!).
    - Genuine prepublish tickets carry `source_kind="prepublish_settled_24h"` with `expert_abs_errors_18` & `abs_err_pp`.
    - Imported historical clips carry `source_kind="imported_history_reference"` and NEVER carry `expert_abs_errors_18`
      or `abs_err_pp` (strictly reference-only, NEVER inflate official prepublish scores or error-learning steps!).
    - Default `bank_sha=None` matches ONLY `bank_sha is None` (NEVER collides with named banks or literal strings!).
    """
    scope = str(account_scope or "default").strip()
    trk = str(track or "other").strip()
    b_norm = _norm_opt_bank(bank_sha)
    ex = str(exclude_opening or "").strip().lower()
    led = load_ledger(data_dir)
    out = []
    seen: set[str] = set()
    for r in led["records"]:
        if r.get("account_scope") != scope or r.get("track") != trk:
            continue
        if r.get("provenance") != provenance or r.get("is_experimental"):
            continue
        if r.get("status") != "settled" or r.get("maturity") != "settled_24h" or not _explicit_mature(r):
            continue
        if tier is not None and (not isinstance(r.get("tier"), str) or r.get("tier") != tier):
            continue
        if model_id is not None and (not isinstance(r.get("model_id"), str) or r.get("model_id") != model_id):
            continue
        if modality is not None and (not isinstance(r.get("modality"), str) or r.get("modality") != modality):
            continue
        if source_has_audio is not None and (type(r.get("source_has_audio")) is not bool or r.get("source_has_audio") is not source_has_audio):
            continue
        rb = _norm_opt_bank(r.get("bank_sha"))
        if (rb is None) != (b_norm is None) or rb != b_norm:
            continue
        op = str(r.get("opening_sha16") or "").strip().lower()
        if not op or op == ex or op in seen:
            continue
        act_v = _valid_pct_num(r.get("actual_pct"))
        if act_v is None:
            continue
        vec = r.get("vec")
        vec_clean = None
        if dim > 0:
            vec_clean = _valid_unit_vec(vec, dim)
            if vec_clean is None:
                continue
        elif isinstance(vec, list):
            vec_clean = _valid_unit_vec(vec, len(vec))
        seen.add(op)
        out.append({
            "op16": op,
            "source_kind": "prepublish_settled_24h",
            "tier": r.get("tier"),
            "model_id": r.get("model_id"),
            "modality": r.get("modality"),
            "source_has_audio": r.get("source_has_audio"),
            "published_at_epoch": float(r.get("published_at_epoch") or r.get("created_at_epoch") or 0.0),
            "actual_pct": act_v,
            "predicted_pct": float(r["predicted_pct"]) if type(r.get("predicted_pct")) in (int, float) and math.isfinite(float(r["predicted_pct"])) else None,
            "base_pred": r.get("base_pred"),
            "abs_err_pp": float(r["abs_err_pp"]) if type(r.get("abs_err_pp")) in (int, float) and math.isfinite(float(r["abs_err_pp"])) else None,
            "expert_abs_errors_18": list(r["expert_abs_errors_18"]) if isinstance(r.get("expert_abs_errors_18"), list) and len(r["expert_abs_errors_18"]) == 18 else None,
            "vec": vec_clean,
        })

    if include_imported_refs:
        for ref in led.get("imported_references") or []:
            if ref.get("account_scope") != scope or ref.get("track") != trk:
                continue
            if ref.get("withdrawn_at") or ref.get("provenance") != "imported_history_reference":
                continue
            if tier is not None and (not isinstance(ref.get("tier"), str) or ref.get("tier") != tier):
                continue
            if model_id is not None and (not isinstance(ref.get("model_id"), str) or ref.get("model_id") != model_id):
                continue
            if modality is not None and (not isinstance(ref.get("modality"), str) or ref.get("modality") != modality):
                continue
            if source_has_audio is not None and (type(ref.get("source_has_audio")) is not bool or ref.get("source_has_audio") is not source_has_audio):
                continue
            rb = _norm_opt_bank(ref.get("bank_sha"))
            if (rb is None) != (b_norm is None) or rb != b_norm:
                continue
            op = str(ref.get("opening_sha16") or "").strip().lower()
            if not op or op == ex or op in seen:
                continue
            act_v = _valid_pct_num(ref.get("actual_pct"))
            if act_v is None:
                continue
            vec = ref.get("vec")
            vec_clean = None
            if dim > 0:
                vec_clean = _valid_unit_vec(vec, dim)
                if vec_clean is None:
                    continue
            elif isinstance(vec, list):
                vec_clean = _valid_unit_vec(vec, len(vec))
            seen.add(op)
            out.append({
                "op16": op,
                "source_kind": "imported_history_reference",
                "tier": ref.get("tier"),
                "model_id": ref.get("model_id"),
                "modality": ref.get("modality"),
                "source_has_audio": ref.get("source_has_audio"),
                "published_at_epoch": ref.get("published_at_epoch"),
                "confirmed_24h": ref.get("confirmed_24h") is True,
                "actual_pct": act_v,
                "base_pred": None,
                "abs_err_pp": None,
                "expert_abs_errors_18": None,
                "vec": vec_clean,
            })

    # Undated user-confirmed references keep their import order. Do not invent
    # publication dates or interleave them with dated settlements.
    out.sort(key=lambda x: (0,) if x["published_at_epoch"] is None else
             (1, x["published_at_epoch"], x["op16"]))
    return out


def _norm_content_id_v1(raw) -> str | None:
    if raw is None or raw == "":
        return None
    if not isinstance(raw, str):
        raise ValueError("opening_content_id_v1 必须为 12–64 位十六进制字符串。")
    val = raw.strip().lower()
    if not re.fullmatch(r"[0-9a-f]{12,64}", val):
        raise ValueError("opening_content_id_v1 格式非法（需 12–64 位十六进制字符串）。")
    return val


@_with_data_write_lock
def import_history_references(
    data_dir: pathlib.Path,
    *,
    account_scope: str,
    track: str,
    tier: str,
    model_id: str,
    modality: str,
    source_has_audio: bool,
    bank_sha: str | None,
    items: list[dict],
    now_epoch: float | None = None,
) -> dict:
    """Import historical videos into isolated `imported_references` memory (Codex R102 bridge).
    - Deduplicates by opening_sha16 within exact 7-tuple scope.
    - NEVER writes into `records` (tickets), NEVER creates prepublish scores or expert error steps!
    """
    scope = str(account_scope or "default").strip()
    trk = str(track or "other").strip()
    t_str = str(tier or "tier1_local").strip()
    m_str = str(model_id or "").strip()
    mod_str = str(modality or "").strip()
    if type(source_has_audio) is not bool:
        raise ValueError("音轨状态须为布尔值。")
    aud = source_has_audio
    b_norm = _norm_opt_bank(bank_sha)
    if not scope or not trk or not m_str or not mod_str:
        raise ValueError("导入旧片参考必须提供完整的 account_scope / track / model_id / modality。")
    if not isinstance(items, list) or not items:
        raise ValueError("请至少提供一条历史参考样本。")

    led = load_ledger(data_dir)
    led.setdefault("imported_references", [])
    existing_ops = set()
    existing_ops.update(row["op16"] for row in load_settled_mm_history(
        data_dir, account_scope=scope, track=trk, tier=t_str, model_id=m_str,
        modality=mod_str, bank_sha=b_norm, source_has_audio=aud, dim=0, include_imported_refs=False))
    for ref in led["imported_references"]:
        rb = _norm_opt_bank(ref.get("bank_sha"))
        if (
            ref.get("account_scope") == scope
            and ref.get("track") == trk
            and ref.get("tier") == t_str
            and ref.get("model_id") == m_str
            and ref.get("modality") == mod_str
            and bool(ref.get("source_has_audio")) == aud
            and (rb is None) == (b_norm is None)
            and rb == b_norm
        ):
            existing_ops.add(str(ref.get("opening_sha16") or "").lower())

    ep = _now_epoch(now_epoch)
    imported = 0
    skipped_dup = 0
    for idx, it in enumerate(items):
        if not isinstance(it, dict):
            raise ValueError(f"第 {idx + 1} 条旧片参考格式非法。")
        op = str(it.get("opening_sha16") or "").strip().lower()
        if len(op) != 16 or any(c not in "0123456789abcdef" for c in op):
            raise ValueError(f"第 {idx + 1} 条旧片缺少有效 opening_sha16。")
        act_raw = it.get("actual_pct")
        if isinstance(act_raw, bool) or not isinstance(act_raw, (int, float)) or not math.isfinite(float(act_raw)):
            raise ValueError(f"第 {idx + 1} 条旧片 actual_pct 非法。")
        act = round(float(act_raw), 2)
        if not (0.0 <= act_raw <= 100.0):
            raise ValueError(f"第 {idx + 1} 条旧片 actual_pct 必须在 0 到 100 之间。")
        act5_raw = it.get("actual_5s_pct")
        act5 = None
        if act5_raw is not None and act5_raw != "":
            if isinstance(act5_raw, bool) or not isinstance(act5_raw, (int, float)) or not math.isfinite(float(act5_raw)):
                raise ValueError(f"第 {idx + 1} 条旧片 actual_5s_pct 非法。")
            act5 = round(float(act5_raw), 2)
            if not (0.0 <= act5 <= 100.0):
                raise ValueError(f"第 {idx + 1} 条旧片 actual_5s_pct 必须在 0 到 100 之间。")
        pub_raw = it.get("published_at_epoch")
        confirmed = "confirmed_24h" in it
        if confirmed:
            if it["confirmed_24h"] is not True or "published_at_epoch" in it:
                raise ValueError(f"第 {idx + 1} 条旧片请单独确认已发布满 24 小时。")
        elif isinstance(pub_raw, bool) or not isinstance(pub_raw, (int, float)) or not math.isfinite(float(pub_raw)) or not 0 < pub_raw <= ep:
            raise ValueError(f"第 {idx + 1} 条旧片 published_at_epoch 非法。")
        vec_raw = it.get("vec")
        vec_clean = None
        if t_str != "tier1_local":
            if not isinstance(vec_raw, list) or len(vec_raw) != 18:
                raise ValueError(f"第 {idx + 1} 条多模态旧片必须包含 18 维特征向量。")
            vec_clean = []
            for v in vec_raw:
                if isinstance(v, bool) or not isinstance(v, (int, float)) or not math.isfinite(float(v)) or not (0.0 <= float(v) <= 1.0):
                    raise ValueError(f"第 {idx + 1} 条旧片向量元素必须在 [0, 1] 之间。")
                vec_clean.append(round(float(v), 6))
        if op in existing_ops:
            skipped_dup += 1
            continue
        existing_ops.add(op)
        aud_obs_item = aud and t_str in ("tier3_flagship", "tier3_agent_native") and mod_str == "native_video_audio_2s"
        card_sum = mm_engine.sanitize_card_summary(it.get("card_summary"), audio_observed=aud_obs_item)
        cid_v1 = _norm_content_id_v1(it.get("opening_content_id_v1") or it.get("content_id_v1"))
        ref_id = "ref_" + _canonical_sha([scope, trk, t_str, m_str, mod_str, aud, _encode_opt_bank(b_norm), op])[:16]
        ref_entry = {
            "ref_id": ref_id,
            "provenance": "imported_history_reference",
            "account_scope": scope,
            "track": trk,
            "tier": t_str,
            "model_id": m_str,
            "modality": mod_str,
            "source_has_audio": aud,
            "bank_sha": b_norm,
            "opening_sha16": op,
            "actual_pct": act,
            "actual_5s_pct": act5,
            "published_at_epoch": None if confirmed else round(float(pub_raw), 3),
            "confirmed_24h": confirmed,
            "vec": vec_clean,
            "card_summary": card_sum,
            "imported_at": _epoch_to_iso(ep),
        }
        if cid_v1 is not None:
            ref_entry["opening_content_id_v1"] = cid_v1
        led["imported_references"].append(ref_entry)
        imported += 1

    sha = save_ledger(data_dir, led)
    dash = get_loop_dashboard(data_dir, account_scope=scope, track=trk)
    return {
        "ledger_sha": sha,
        "imported_count": imported,
        "skipped_duplicate_count": skipped_dup,
        "imported_reference_total_in_scope": len(existing_ops),
        "total_settled_24h_official": dash["total_settled_24h_official"],
        "dashboard": dash,
    }


@_with_data_write_lock
def record_prepublish(
    data_dir: pathlib.Path,
    *,
    opening_sha16: str,
    tier: str,
    predicted_pct: float,
    account_scope: str = "default",
    track: str = "other",
    model_id: str = "unspecified",
    algorithm_version: str = "mm-engine-v0.9.4",
    provenance: str = "server_sealed",
    base_pred: float | None = None,
    anchor_pct: float | None = None,
    controls: dict | None = None,
    top_neighbors: list[dict] | None = None,
    edit_advice: str = "",
    edit_advice_present: bool | None = None,
    seen_0_1s: str = "",
    seen_1_2s: str = "",
    modality: str = "",
    source_has_audio: bool | None = None,
    sent_audio_to_cloud: bool = False,
    silence_padded: bool = False,
    includes_audio: bool = False,
    prior_applied: bool = False,
    prior_version: str | None = None,
    prediction_snapshot: dict | None = None,
    audience_card: dict | None = None,
    expert_raw_18: list[float] | None = None,
    vec: list[float] | None = None,
    bank_sha: str | None = None,
    shadow_challenger: dict | None = None,
    is_backfill: bool = False,
    applied_hypothesis_id: str | None = None,
    opening_content_id_v1: str | None = None,
    now_epoch: float | None = None,
) -> dict:
    """Seal a scoped pre-publish prediction ticket with full integrity & exact replay snapshot."""
    op16 = str(opening_sha16 or "").strip().lower()
    if len(op16) < 8:
        raise ValueError("缺少有效开头指纹 opening_sha16。")
    if isinstance(predicted_pct, bool) or not isinstance(predicted_pct, (int, float)):
        raise ValueError("预测跳出率必须为有限数值。")
    pred = round(float(predicted_pct), 2)
    if not (math.isfinite(pred) and 0.0 <= pred <= 100.0):
        raise ValueError("预测跳出率必须在 0 到 100 之间。")
    if provenance not in ("server_sealed", "agent_native_sealed", "client_sandbox_unverified", "manual_replay_unverified"):
        raise ValueError("票据来源 provenance 字段非法。")

    scope = str(account_scope or "default").strip()
    trk = str(track or "other").strip()
    t_str = str(tier or "tier2_multimodal").strip()
    m_str = str(model_id or "unspecified").strip()
    tkey = _ticket_scope_key(
        account_scope=scope, track=trk, tier=t_str, model_id=m_str, bank_sha=bank_sha, opening_sha16=op16, provenance=provenance
    )

    led = load_ledger(data_dir)
    for rec in led["records"]:
        if rec.get("ticket_id") == tkey:
            same_pred = abs(float(rec["predicted_pct"]) - pred) <= 1e-6
            same_base = (rec.get("base_pred") == (round(float(base_pred), 2) if base_pred is not None else None))
            same_scope = (rec.get("account_scope") == scope and rec.get("track") == trk and rec.get("opening_sha16") == op16)
            if same_pred and same_base and same_scope:
                return {"ledger_sha": _canonical_sha(led), "record": rec, "reused": True}
            raise TicketConflict(
                f"该作用域下开头 {op16} 已有封存原票（{rec['predicted_pct']}%），禁止以冲突估值（{pred}%）覆盖。",
                code="ticket_conflict",
            )

    ep = _now_epoch(now_epoch)
    cid_v1 = _norm_content_id_v1(opening_content_id_v1)
    adv_clean = str(edit_advice or "").strip()[:200]
    adv_present = bool(adv_clean) if edit_advice_present is None else bool(edit_advice_present)
    entry = {
        "ticket_id": tkey,
        "account_scope": scope,
        "track": trk,
        "tier": t_str,
        "model_id": m_str,
        "algorithm_version": str(algorithm_version or "mm-engine-v0.9.4"),
        "provenance": provenance,
        "is_experimental": bool(applied_hypothesis_id),
        "opening_sha16": op16,
        "created_at": _epoch_to_iso(ep),
        "created_at_epoch": round(ep, 3),
        "bank_sha": bank_sha,
        "predicted_pct": pred,
        "base_pred": round(float(base_pred), 2) if base_pred is not None else None,
        "anchor_pct": round(float(anchor_pct), 2) if anchor_pct is not None else None,
        "controls": dict(controls or {}),
        "top_neighbors": list(top_neighbors or [])[:3],
        "prediction_snapshot": dict(prediction_snapshot) if isinstance(prediction_snapshot, dict) else None,
        "audience_card": dict(audience_card) if isinstance(audience_card, dict) else None,
        "expert_raw_18": [round(float(x), 5) for x in expert_raw_18] if isinstance(expert_raw_18, list) and len(expert_raw_18) == 18 else None,
        "expert_abs_errors_18": None,
        "prior_applied": bool(prior_applied),
        "prior_version": str(prior_version) if prior_version else None,
        "edit_advice": adv_clean,
        "edit_advice_present": adv_present,
        "seen_0_1s": str(seen_0_1s or "").strip()[:120],
        "seen_1_2s": str(seen_1_2s or "").strip()[:120],
        "modality": str(modality or ""),
        # Older internal callers specify the native audio modality without a separate flag.
        "source_has_audio": (modality == "native_video_audio_2s" if source_has_audio is None else bool(source_has_audio)),
        "sent_audio_to_cloud": bool(sent_audio_to_cloud),
        "silence_padded": bool(silence_padded),
        "includes_audio": bool(includes_audio),
        "applied_hypothesis_id": str(applied_hypothesis_id).strip() if applied_hypothesis_id else None,
        "vec": [round(float(x), 5) for x in vec] if vec else None,
        "shadow_challenger": dict(shadow_challenger) if isinstance(shadow_challenger, dict) else None,
        "shadow_challenger_eval": None,
        "is_backfill": bool(is_backfill),
        "visible_at_epoch": round(ep, 3),
        "status": "pending",
        "maturity": "unsettled",
        "published_at_epoch": None,
        "published_at_locked": False,
        "observed_at_epoch": None,
        "observation_time_source": None,
        "observation_age_bucket": None,
        "early_preview_actual_pct": None,
        "actual_pct": None,
        "settled_at": None,
        "settled_at_epoch": None,
        "hours_since_publish": None,
        "err_pp": None,
        "abs_err_pp": None,
        "needs_reflection": False,
        "reflection_id": None,
    }
    if cid_v1 is not None:
        entry["opening_content_id_v1"] = cid_v1
    if (prediction_snapshot or {}).get("previously_imported"):
        led.setdefault("unpublished",{})[entry["ticket_id"]]='auto_replay'  # Hide reminders while allowing explicit publication of a reused opening.
    led["records"].append(entry)
    sha = save_ledger(data_dir, led)
    return {"ledger_sha": sha, "record": entry, "reused": False}


@_with_data_write_lock
def settle_actual(
    data_dir: pathlib.Path,
    *,
    opening_sha16: str,
    actual_pct: float,
    actual_5s_pct: float | None = None,
    ticket_id: str | None = None,
    account_scope: str = "default",
    published_at_epoch: float | None = None,
    observed_at_epoch: float | None = None,
    require_ticket_id: bool = True,
    now_epoch: float | None = None,
) -> dict:
    """Settle a ticket with STRICT triple-check on (ticket_id, account_scope, opening_sha16),
    LOCKED first published_at_epoch, and explicit observation-age maturity check (Codex R96 P0-4/P0-5 fixed!).
    """
    op16 = str(opening_sha16 or "").strip().lower()
    scope = str(account_scope or "").strip()
    tid = str(ticket_id or "").strip()
    if require_ticket_id and not tid:
        raise ValueError("正式结账必须提供 ticket_id、account_scope 与 opening_sha16 三项核验信息。")
    if not scope or len(op16) < 8:
        raise ValueError("缺少有效 account_scope 或开头指纹 opening_sha16。")
    if isinstance(actual_pct, bool) or not isinstance(actual_pct, (int, float)):
        raise ValueError("真实 2 秒跳出率必须为有限数值。")
    act = round(float(actual_pct), 2)
    if not (math.isfinite(act) and 0.0 <= act <= 100.0):
        raise ValueError("真实 2 秒跳出率必须在 0 到 100 之间。")
    act5 = None
    if actual_5s_pct is not None and actual_5s_pct != "":
        if isinstance(actual_5s_pct, bool) or not isinstance(actual_5s_pct, (int, float)):
            raise ValueError("真实 5 秒完播率必须为有限数值。")
        act5 = round(float(actual_5s_pct), 2)
        if not (math.isfinite(act5) and 0.0 <= act5 <= 100.0):
            raise ValueError("真实 5 秒完播率必须在 0 到 100 之间。")

    led = load_ledger(data_dir)
    if tid:
        matches = [r for r in led["records"] if r.get("ticket_id") == tid]
        if not matches:
            raise ValueError("未找到指定票号对应的发前封存记录。")
        target = matches[0]
        if target.get("account_scope") != scope or target.get("opening_sha16") != op16:
            raise TicketConflict("票号与当前账号或开头指纹不匹配，已拒绝结账。", code="scope_mismatch")
    else:
        cands = [r for r in led["records"] if r["opening_sha16"] == op16 and r.get("account_scope") == scope]
        if not cands:
            raise ValueError("未找到当前账号下对应的发前封存记录。")
        if len(cands) > 1:
            raise TicketConflict("该开头存在多条票据，请传入唯一 ticket_id 结账。", code="ambiguous_ticket")
        target = cands[0]

    if target.get("status") == "settled" and target.get("maturity") == "settled_24h" and _explicit_mature(target):
        raise TicketConflict("该记录已完成 24–25h 正式结账，不可重复覆盖。", code="already_settled")

    if led.get("unpublished",{}).get(target.get("ticket_id")) is True:
        raise TicketConflict("该片已标记为没发，请先恢复待核对。", code="trial_shelved")
    # Codex R155 RC3 P2: Convert any legacy out-of-window settled record BEFORE any early-return write!
    if (
        target.get("status") == "settled"
        and not _explicit_mature(target)
        and target.get("observation_age_bucket") == "settled_24h_plus"
        and not target.get("late_archive")
    ):
        old_late = {
            k: target.get(k)
            for k in (
                "actual_pct", "observed_at_epoch", "observation_time_source", "hours_since_publish",
                "settled_at_epoch", "settled_at", "err_pp", "abs_err_pp",
            )
        }
        old_late["source"] = "legacy_settled_24h_plus"
        target.setdefault("late_archives", []).append(old_late)
        target["late_archive"] = old_late
        target["status"] = "pending"
        for k in ("actual_pct", "err_pp", "abs_err_pp", "settled_at_epoch", "settled_at",
                  "expert_abs_errors_18", "shadow_challenger_eval"):
            target[k] = None
    ep = _now_epoch(now_epoch)
    created_ep = float(target.get("created_at_epoch") or ep)

    if published_at_epoch is None:
        target["maturity"] = "early_preview"
        target["early_preview_actual_pct"] = act
        sha = save_ledger(data_dir, led)
        return {
            "ledger_sha": sha,
            "record": target,
            "settled_24h": False,
            "needs_reflection": False,
            "note": "未提供实际发布时间 published_at_epoch，暂记为观察预览，不计入正式 24h 结账。",
            "dashboard": get_loop_dashboard(data_dir, account_scope=scope, track=target.get("track")),
        }

    if isinstance(published_at_epoch, bool) or not isinstance(published_at_epoch, (int, float)) or not math.isfinite(float(published_at_epoch)):
        raise ValueError("实际发布时间 published_at_epoch 无效。")
    pub_ep = float(published_at_epoch)
    if pub_ep < created_ep - 1.0:
        raise ValueError("实际发布时间早于发前封存时间（疑似事后补录），不可按发前正式票结账。")
    if pub_ep > ep + 1.0:
        raise ValueError("实际发布时间晚于当前观测时间，已拒绝。")

    # Codex R98 P0/P1: Normalize to ms once & lock strictly (no 1-second rolling drift!)
    pub_ep = round(pub_ep, 3)
    if target.get("published_at_locked") and target.get("published_at_epoch") is not None:
        if float(target["published_at_epoch"]) != pub_ep:
            raise TicketConflict("实际发布时间一经首次确认即锁定，禁止事后修改。", code="publish_time_locked")

    # Codex R98 P0: Missing `observed_at_epoch` NEVER settles as official 24h! Locks publish time & stays early_preview.
    if observed_at_epoch is not None:
        if isinstance(observed_at_epoch, bool) or not isinstance(observed_at_epoch, (int, float)) or not math.isfinite(float(observed_at_epoch)):
            raise ValueError("观测时间 observed_at_epoch 无效。")
        obs_ep = round(float(observed_at_epoch), 3)
        if obs_ep < pub_ep - 1.0 or obs_ep > ep + 1.0:
            raise ValueError("观测时间必须位于实际发布时间与当前提交时间之间。")
        obs_src = "explicit_observation_clock"
    else:
        target["published_at_epoch"] = pub_ep
        target["published_at_locked"] = True
        target["maturity"] = "early_preview"
        target["pending_unverified_actual_pct"] = act
        sha = save_ledger(data_dir, led)
        return {
            "ledger_sha": sha,
            "record": target,
            "settled_24h": False,
            "needs_reflection": False,
            "note": "请补充后台截图或导出数据的时间（observed_at_epoch），再进行正式 24h 核对。",
            "dashboard": get_loop_dashboard(data_dir, account_scope=scope, track=target.get("track")),
        }
    target.pop("pending_unverified_actual_pct", None)

    delta_ms = _obs_delta_ms(pub_ep, obs_ep)
    if delta_ms is None:
        raise ValueError("发布时间或观测时间无效。")
    hours_since_pub = delta_ms / 3_600_000.0
    if target["provenance"] == "server_sealed" and MIN_SETTLE_MS <= delta_ms <= MAX_SETTLE_MS:
        check_publication(led, scope, target["track"], op16, pub_ep, obs_ep, act)
    target["published_at_epoch"] = pub_ep
    target["published_at_locked"] = True

    if delta_ms < MIN_SETTLE_MS:
        target["observed_at_epoch"] = obs_ep
        target["observation_time_source"] = obs_src
        target["hours_since_publish"] = round(hours_since_pub, 2)
        target["maturity"] = "early_preview"
        target["observation_age_bucket"] = "lt_24h_early"
        target["early_preview_actual_pct"] = act
        sha = save_ledger(data_dir, led)
        return {
            "ledger_sha": sha,
            "record": target,
            "settled_24h": False,
            "late_archived": False,
            "needs_reflection": False,
            "note": f"观测时点距实际发布仅 {hours_since_pub:.2f} 小时（不足 24h），已锁定发布时间并记为早期预览。",
            "dashboard": get_loop_dashboard(data_dir, account_scope=scope, track=target.get("track")),
        }

    # Codex R155 P0-A: Exact closed [86400, 90000]s ([24.0, 25.0]h) official window!
    # Observations > 90000s are saved strictly as non-scoring late archives; never enter official stats,
    # history learning, expert errors, or research reconciliation, and still allow valid in-window backfill!
    if delta_ms > MAX_SETTLE_MS:
        late_err = round(act - float(target["predicted_pct"]), 2)
        late_entry = {
            "source": "late_settle_submission",
            "actual_pct": act,
            **({"actual_5s_pct": act5} if act5 is not None else {}),
            "observed_at_epoch": obs_ep,
            "observation_time_source": obs_src,
            "hours_since_publish": round(hours_since_pub, 2),
            "recorded_at": _epoch_to_iso(ep),
            "recorded_at_epoch": round(ep, 3),
            "err_pp": late_err,
            "abs_err_pp": round(abs(late_err), 2),
        }
        target.setdefault("late_archives", []).append(late_entry)
        target["late_archive"] = late_entry
        target["observed_at_epoch"] = obs_ep
        target["observation_time_source"] = obs_src
        target["hours_since_publish"] = round(hours_since_pub, 2)
        target["status"] = "pending"
        target["maturity"] = "late_archive"
        target["observation_age_bucket"] = "settled_24h_plus"
        target["actual_pct"] = None
        target["actual_5s_pct"] = None
        target["err_pp"] = None
        target["abs_err_pp"] = None
        target["expert_abs_errors_18"] = None
        target["shadow_challenger_eval"] = None
        target["needs_reflection"] = False
        sha = save_ledger(data_dir, led)
        return {
            "ledger_sha": sha,
            "record": target,
            "settled_24h": False,
            "late_archived": True,
            "needs_reflection": False,
            "note": f"观测时点距实际发布已超过 25 小时（{hours_since_pub:.2f} 小时），仅保存为迟录档案，不计入正式 24–25h 成绩、误差学习与研究对账。若仍保留发布后 24–25 小时内截图，可按该截图时间补录正式核对。",
            "dashboard": get_loop_dashboard(data_dir, account_scope=scope, track=target.get("track")),
        }

    target["observed_at_epoch"] = obs_ep
    target["observation_time_source"] = obs_src
    target["hours_since_publish"] = round(hours_since_pub, 2)
    err = round(act - float(target["predicted_pct"]), 2)
    aerr = round(abs(err), 2)
    target["actual_pct"] = act
    if act5 is not None:
        target["actual_5s_pct"] = act5
    target["settled_at"] = _epoch_to_iso(ep)
    target["settled_at_epoch"] = round(ep, 3)
    target["err_pp"] = err
    target["abs_err_pp"] = aerr
    if isinstance(target.get("expert_raw_18"), list) and len(target["expert_raw_18"]) == 18:
        target["expert_abs_errors_18"] = [round(abs(float(v) - act), 4) for v in target["expert_raw_18"]]
    sc = target.get("shadow_challenger")
    if isinstance(sc, dict) and sc.get("status") == "ready" and type(sc.get("predicted_pct")) in (int, float) and math.isfinite(float(sc["predicted_pct"])):
        sc_pred = float(sc["predicted_pct"])
        sc_err = round(act - sc_pred, 2)
        target["shadow_challenger_eval"] = {
            "challenger_id": sc.get("challenger_id") or "joint_ridge_all_eligible_v1",
            "algorithm_version": sc.get("algorithm_version") or "joint-ridge-lam15-sd2-v1",
            "reference_set_sha16": sc.get("reference_set_sha16"),
            "input_fingerprint_sha16": sc.get("input_fingerprint_sha16"),
            "predicted_pct": round(sc_pred, 1),
            "raw_pred": sc.get("raw_pred"),
            "err_pp": sc_err,
            "abs_err_pp": round(abs(sc_err), 2),
        }
    target["status"] = "settled"
    target["maturity"] = "settled_24h"
    target["observation_age_bucket"] = "snapshot_24_25h"
    target["needs_reflection"] = bool(aerr >= SURPRISE_THRESHOLD_PP and target.get("provenance") == "server_sealed" and not target.get("is_experimental"))

    sha = save_ledger(data_dir, led)
    return {
        "ledger_sha": sha,
        "record": target,
        "settled_24h": True,
        "late_archived": False,
        "needs_reflection": target["needs_reflection"],
        "dashboard": get_loop_dashboard(data_dir, account_scope=scope, track=target.get("track")),
    }


@_with_data_write_lock
def commit_reflection(
    data_dir: pathlib.Path,
    *,
    opening_sha16: str,
    lesson_text: str,
    falsifiable_check: str,
    ticket_id: str | None = None,
    account_scope: str = "default",
    support_openings: list[str] | None = None,
    require_ticket_id: bool = True,
    now_epoch: float | None = None,
) -> dict:
    """Record an advisory reflection hypothesis with STRICT required triple (ticket_id, account_scope, opening_sha16).
    Remains `hypothesis_advisory` only (Codex R96 P0-4/P0-5 fixed!).
    """
    op16 = str(opening_sha16 or "").strip().lower()
    scope = str(account_scope or "").strip()
    tid = str(ticket_id or "").strip()
    lesson = str(lesson_text or "").strip()
    check = str(falsifiable_check or "").strip()
    if require_ticket_id and not tid:
        raise ValueError("沉淀经验必须同时提供 ticket_id、account_scope 与 opening_sha16 三项核验信息。")
    if not scope or len(op16) < 8:
        raise ValueError("缺少有效 account_scope 或开头指纹 opening_sha16。")
    if len(lesson) < 6 or len(check) < 6:
        raise ValueError("经验总结与可证伪检验条件均至少 6 个字符。")

    led = load_ledger(data_dir)
    if tid:
        matches = [r for r in led["records"] if r.get("ticket_id") == tid]
        if not matches:
            raise ValueError("未找到指定票号。")
        target = matches[0]
        if target.get("account_scope") != scope or target.get("opening_sha16") != op16:
            raise TicketConflict("票号与当前账号或开头指纹不匹配，已拒绝沉淀经验。", code="scope_mismatch")
    else:
        cands = [r for r in led["records"] if r["opening_sha16"] == op16 and r.get("account_scope") == scope]
        target = cands[0] if len(cands) == 1 else None

    if target is None or not _explicit_mature(target) or target.get("status") != "settled" or target.get("maturity") != "settled_24h" or target.get("provenance") != "server_sealed":
        raise ValueError("只能针对本账号已满 24h 正式结账的服务端封存作品沉淀经验。")

    ep = _now_epoch(now_epoch)
    ref_id = f"hyp_{len(led['hypotheses']) + len(led['genes']) + len(led['tombstones']) + 1:03d}"
    supports = sorted({op16, *[str(x).strip().lower() for x in (support_openings or []) if str(x).strip()]})
    card = {
        "id": ref_id,
        "account_scope": target["account_scope"],
        "track": target["track"],
        "created_at": _epoch_to_iso(ep),
        "created_at_epoch": round(ep, 3),
        "source_ticket_id": target["ticket_id"],
        "source_opening": op16,
        "source_err_pp": target["err_pp"],
        "lesson": lesson[:240],
        "falsifiable_check": check[:200],
        "support_openings": supports[:8],
        "status": "hypothesis_advisory",
        "paired_trials": [],
        "paired_mean_gain_pp": None,
    }
    led["hypotheses"].append(card)
    target["needs_reflection"] = False
    target["reflection_id"] = ref_id
    sha = save_ledger(data_dir, led)
    return {"ledger_sha": sha, "card": card}


def evaluate_hypothesis_server(
    data_dir: pathlib.Path,
    *,
    hypothesis_id: str,
    account_scope: str = "default",
) -> dict:
    """Codex R96 P0-5: Promotion DISABLED until server-bound real treatment interventions are implemented.
    Zero ledger mutation; advisory hypotheses stay `hypothesis_advisory` and CANNOT become `verified_gene`.
    """
    scope = str(account_scope or "").strip()
    led = load_ledger(data_dir)
    found = next((h for h in led["hypotheses"] if h["id"] == hypothesis_id and h.get("account_scope") == scope), None)
    if found is None:
        raise ValueError("未找到本账号下对应的待验证建议卡。")
    raise TicketConflict(
        "当前版本已停用无真实服务端干预绑定的经验自动晋升，该建议卡保持 hypothesis_advisory（未改动账本）。",
        code="promotion_disabled",
    )


def _archive_rows(ledger, scope, track):
    for row in reversed(ledger.get("imported_references") or []):
        if (row.get("provenance") == "imported_history_reference"
                and row.get("account_scope") == scope and row.get("track") == track):
            yield row


@_with_data_write_lock
def reference_status(data_dir, scope, track, revisions, *, withdraw):
    """Change exactly the variants shown in the confirmation, or none."""
    led = load_ledger(data_dir)
    if (not isinstance(revisions, list) or not revisions or
            any(not isinstance(x, str) or not x for x in revisions) or len(set(revisions)) != len(revisions)):
        raise ValueError("请选择要处理的旧片。")
    wanted = set(revisions)
    rows = [r for r in _archive_rows(led, scope, track) if _canonical_sha(r) in wanted]
    if len(rows) != len(wanted) or len({r["opening_sha16"] for r in rows}) != 1:
        return False
    for r in rows:
        if bool(r.get("withdrawn_at")) == withdraw:
            return False
    for r in rows:
        if withdraw:
            r["withdrawn_at"] = _epoch_to_iso(_time.time())
        else:
            r.pop("withdrawn_at", None)
        r["edit_count"] = r.get("edit_count", 0) + 1
    save_ledger(data_dir, led)
    return True


def pk_plans(data_dir, scope, track):
    rows = load_ledger(data_dir).get("pk_plans", {})
    return [dict(pk_id=k, **v) for k, v in rows.items()
            if v["account_scope"] == scope and v["track"] == track]


def check_publication(ledger, scope, track, op, pub, obs, actual):
    # Multiple comparisons may refer to the same published opening. Never let
    # inconsistent observations of the same posting masquerade as distinct results.
    # Codex R155 RC2 New P0: Late (>25h) notes do NOT own the official observation for this publication!
    rows = [
        r for r in ledger.get("pk_plans", {}).values()
        if MIN_SETTLE_MS <= (_obs_delta_ms(r.get("published_at_epoch"), r.get("observed_at_epoch")) or 0) <= MAX_SETTLE_MS
    ]
    rows += [
        r for r in ledger["records"]
        if r.get("provenance") == "server_sealed"
        and r.get("status") == "settled"
        and r.get("maturity") == "settled_24h"
        and _explicit_mature(r)
    ]
    for r in rows:
        if (r.get("account_scope")==scope and r.get("track")==track and r.get("op",r.get("opening_sha16"))==op
                and r.get("published_at_epoch")==pub and r.get("actual_pct") is not None
                and (round(r["actual_pct"],2)!=round(actual,2) or round(r["observed_at_epoch"],3)!=round(obs,3))):
            raise ValueError("同一开头和发布时间已有实测 "+str(r["actual_pct"])+"%，请使用首次记录的查看时间和跳出率。")


@_with_data_write_lock
def follow_pk(data_dir, body):
    """One published opening can document a result, never a comparative win."""
    mode = body.get("action")
    required = {"action", "account_scope", "track", "pk_id", "revision", "op"}
    if mode == "settle":
        required.update(("actual_pct", "published_at_epoch", "observed_at_epoch"))
    if (mode not in ("choose", "cancel", "settle") or set(body) != required
            or not all(isinstance(body[k], str) and body[k].strip()
                       for k in ("account_scope", "track", "pk_id", "op"))
            or type(body["revision"]) is not int or body["revision"] < 0):
        raise ValueError("请从本机选片记录中选择要核对的开头。")
    led = load_ledger(data_dir)
    pk, op = body["pk_id"], body["op"]
    evidence = next((r for r in led.get("pk_evidence", [])
                     if r.get("provenance") == "server_bidirectional_pk"
                     and all(r.get(k) == body[k] for k in ("pk_id", "account_scope", "track"))
                     and op in (r["opening_a"], r["opening_b"])), None)
    if not evidence:
        return None
    journal = led.setdefault("pk_plans", {})
    old = journal.get(pk, {})
    now = _now_epoch()
    if old.get("actual_pct") is not None or old.get("revision", 0) != body["revision"]:
        return None
    if mode != "choose" and op != old.get("op"):
        return None
    entry = dict(account_scope=body["account_scope"], track=body["track"],
                 revision=body["revision"] + 1, op=op, planned_at=round(now, 3))
    if mode == "cancel":
        entry["op"] = ""
    if mode == "settle":
        pub, obs, pct = [body[k] for k in ("published_at_epoch", "observed_at_epoch", "actual_pct")]
        if not (all(type(x) in (int, float) for x in (pub, obs, pct)) and
                0 < pub < obs <= now and 0 <= pct <= 100):
            raise ValueError("请检查时间与跳出率。")
        pub, obs = round(pub, 3), round(obs, 3)
        if pub < evidence["created_at_epoch"]:
            raise ValueError("发布时间早于这次选片，请确认实发版本和时间。")
        age_ms = round(obs * 1000) - round(pub * 1000)
        if age_ms < 86400000:
            raise ValueError("请在发布满 24 小时后核对。")
        check_publication(led,body["account_scope"],body["track"],op,pub,obs,pct)
        entry.update(planned_at=old["planned_at"], published_at_epoch=pub, observed_at_epoch=obs,
                     actual_pct=round(pct, 2), late=age_ms > 90000000)
    journal[pk] = entry
    save_ledger(data_dir, led)
    return dict(pk_id=pk, **entry)




@_with_data_write_lock
def move_reference(data_dir, scope, track, revisions, dest, kind):
    if (not isinstance(revisions, list) or not revisions or
            any(not isinstance(x, str) or not x for x in revisions) or len(set(revisions)) != len(revisions)):
        raise ValueError("请选择要转移的旧片。")
    if not isinstance(dest, str) or not 1 <= len(dest.strip()) <= 32 or dest.strip() != dest or not isinstance(kind,str) or not kind.strip():
        raise ValueError("请选择目标账号和类型。")
    if (scope,track) == (dest,kind):
        raise ValueError("请选择不同的账号或类型。")
    ledger = load_ledger(data_dir)
    wanted=set(revisions)
    rows=[r for r in _archive_rows(ledger,scope,track) if _canonical_sha(r) in wanted]
    if len(rows)!=len(wanted) or len({r["opening_sha16"] for r in rows})!=1 or any(r.get("withdrawn_at") for r in rows):
        return False
    op = rows[0]["opening_sha16"]
    if (any(r["opening_sha16"] == op for r in _archive_rows(ledger,dest,kind))
            or any(r.get("account_scope")==dest and r.get("track")==kind and r.get("opening_sha16")==op
                   and r.get("status")=="settled" for r in ledger["records"])):
        raise ValueError("目标账号的这个类型已有同一开头，请先检查旧片和已撤回记录。")
    for row in rows:
        row["ref_id"]="ref_"+_canonical_sha([dest,kind,row["tier"],row["model_id"],row["modality"],
                        row["source_has_audio"],_encode_opt_bank(row["bank_sha"]),op])[:16]
        row.update(account_scope=dest,track=kind,edit_count=row.get("edit_count",0)+1)
    # RC3 P0-2: Moving a reference out of source `scope` NEVER erases source account's prior knowledge!
    from . import pk_prior
    pk_prior.record_known_outcome(
        data_dir,
        account_scope=scope,
        op16=op,
        source="moved_imported_reference",
        caller_holds_lock=True,
    )
    save_ledger(data_dir,ledger)
    return True


def freeze_sources(data_dir, prediction, history, scope, track, op):
    prediction["reference_snapshot"] = [
        {"op":row["op16"], "rate":row["actual_pct"],
         "imported":row.get("source_kind")=="imported_history_reference"} for row in history]
    prediction["previously_imported"]=any(r.get("opening_sha16")==op and not r.get("withdrawn_at")
                                    for r in _archive_rows(load_ledger(data_dir),scope,track))


def trial_list(data_dir,scope,track):
    led=load_ledger(data_dir)
    hidden=led.get("unpublished",{})
    result=[]
    for row in reversed(led["records"]):
        if row.get("account_scope")!=scope or row.get("track")!=track or row.get("provenance")!="server_sealed":
            continue
        official_done = (row.get("status") == "settled" and row.get("maturity") == "settled_24h" and _explicit_mature(row))
        late_info = row.get("late_archive")
        if not late_info and row.get("status") == "settled" and not _explicit_mature(row) and row.get("observation_age_bucket") == "settled_24h_plus":
            late_info = {
                "actual_pct": row.get("actual_pct"),
                "hours_since_publish": row.get("hours_since_publish"),
                "abs_err_pp": row.get("abs_err_pp"),
            }
        tid = row["ticket_id"]
        snap = row.get("prediction_snapshot") or {}
        pred_mode = snap.get("mode") if isinstance(snap.get("mode"), str) and snap.get("mode").strip() else None
        pred_ready = snap.get("ready") if isinstance(snap.get("ready"), bool) else None
        cold_start = None
        if row.get("tier") == "tier1_local":
            if (
                snap.get("is_cold_start_fixed_baseline") is True
                or pred_mode == "tier1_cold_start_constant35"
                or pred_ready is False
            ):
                cold_start = True
            elif (
                pred_mode in ("tier1_local_history_mean", "account_mean", "dynamic_fixed_share")
                or (pred_ready is True and snap.get("is_cold_start_fixed_baseline") is False)
                or (pred_ready is True and pred_mode is None)
            ):
                cold_start = False
            else:
                cold_start = None
        result.append(dict(id=tid, op=row["opening_sha16"], at=round(row["created_at_epoch"] * 1000),
                 tier=row["tier"], pred=row["predicted_pct"], shelved=bool(not official_done and hidden.get(tid)),
                 cold_start=cold_start, pred_mode=pred_mode, pred_ready=pred_ready,
                 refs=snap.get("reference_snapshot"),
                 replay=bool(snap.get("previously_imported")),
                 content_adjustment_enabled=snap.get("content_adjustment_enabled"),
                 shadow_challenger=row.get("shadow_challenger"),
                 shadow_challenger_eval=row.get("shadow_challenger_eval") if official_done else None,
                 late_archive=late_info if not official_done else None,
                 done=(dict(actual=row["actual_pct"], error=row["abs_err_pp"],
                            late=False) if official_done else None)))
    return result


def _is_legacy_late_settled(r: dict) -> bool:
    return (
        r.get("status") == "settled"
        and not _explicit_mature(r)
        and r.get("observation_age_bucket") == "settled_24h_plus"
    )


@_with_data_write_lock
def trial_status(data_dir, scope, track, ticket_id, op, shelve):
    led=load_ledger(data_dir)
    row=next((r for r in led["records"] if r.get("account_scope")==scope and r.get("track")==track
            and r.get("ticket_id")==ticket_id and r.get("opening_sha16")==op and r.get("provenance")=="server_sealed"
            and ((r.get("status")=="pending" and r.get("maturity") in ("unsettled", "late_archive", "early_preview"))
                 or _is_legacy_late_settled(r))),None)
    if not row or bool(led.get("unpublished",{}).get(ticket_id))==shelve:
        return False
    led.setdefault("unpublished",{})[ticket_id]=shelve
    save_ledger(data_dir,led)
    return True


def reference_archive(data_dir, scope, track, *, withdrawn=False):
    """One entry per stored reference. The UI groups versions by opening."""
    if not scope or not track:
        raise ValueError("请选择账号与内容类型。")
    return [dict(op16=r["opening_sha16"], tier=r["tier"], actual_pct=r["actual_pct"],
                 **({"actual_5s_pct": r["actual_5s_pct"]} if r.get("actual_5s_pct") is not None else {}),
                 source_has_audio=r["source_has_audio"], imported_at=r.get("imported_at"),
                 corrected_at=r.get("corrected_at"), revision=_canonical_sha(r))
            for r in _archive_rows(load_ledger(data_dir), scope, track)
            if bool(r.get("withdrawn_at")) == withdrawn]


_UNSET_5S = object()


@_with_data_write_lock
def correct_reference(data_dir, *, account_scope, track, revision, actual_pct, actual_5s_pct=_UNSET_5S):
    """Called under web.lock. Compare the exact stored version before changing a reference."""
    if not account_scope or not track or not isinstance(revision, str) or not revision:
        raise ValueError("请从旧片档案重新选择。")
    if type(actual_pct) not in (int, float) or not 0 <= actual_pct <= 100:
        raise ValueError("请填写 0 到 100 的跳出率。")
    val5 = _UNSET_5S
    if actual_5s_pct is not _UNSET_5S:
        if actual_5s_pct is None or actual_5s_pct == "":
            val5 = None
        else:
            if type(actual_5s_pct) not in (int, float) or not 0 <= actual_5s_pct <= 100:
                raise ValueError("5 秒完播率请填写 0 到 100 的百分数，或留空。")
            val5 = round(float(actual_5s_pct), 2)
    ledger = load_ledger(data_dir)
    for row in _archive_rows(ledger, account_scope, track):
        if row.get("withdrawn_at") or _canonical_sha(row) != revision:
            continue
        value = round(float(actual_pct), 2)
        same_2s = (value == row["actual_pct"])
        same_5s = (val5 is _UNSET_5S) or (val5 == row.get("actual_5s_pct"))
        if same_2s and same_5s:
            return False
        row["actual_pct"] = value
        if val5 is not _UNSET_5S:
            row["actual_5s_pct"] = val5
        row["corrected_at"] = _epoch_to_iso(_time.time())
        row["edit_count"] = row.get("edit_count", 0) + 1
        save_ledger(data_dir, ledger)
        return True
    return None


def get_loop_dashboard(data_dir: pathlib.Path, *, account_scope: str = "default", track: str | None = None) -> dict:
    scope = str(account_scope or "default").strip()
    led = load_ledger(data_dir)
    scoped = [
        r for r in led["records"]
        if r.get("account_scope") == scope and (track is None or r.get("track") == track)
    ]
    official_settled = [
        r for r in scoped
        if r.get("status") == "settled"
        and r.get("maturity") == "settled_24h"
        and _explicit_mature(r)
        and r.get("provenance") == "server_sealed"
        and not r.get("is_experimental")
    ]
    experimental_tickets = [r for r in scoped if r.get("is_experimental")]
    early_previews = [r for r in scoped if r.get("maturity") == "early_preview"]
    def _config_slice_key(r: dict) -> tuple:
        return (
            str(r.get("account_scope") or "default"),
            str(r.get("track") or "other"),
            str(r.get("tier") or ""),
            str(r.get("model_id") or ""),
            str(r.get("modality") or ""),
            bool(r.get("source_has_audio")),
            _norm_opt_bank(r.get("bank_sha")) or "",
            str(r.get("algorithm_version") or ""),
        )

    late_archived = [
        r for r in scoped
        if r.get("provenance") == "server_sealed"
        and not r.get("is_experimental")
        and not (r.get("status") == "settled" and r.get("maturity") == "settled_24h" and _explicit_mature(r))
        and (
            bool(r.get("late_archive") or r.get("late_archives"))
            or r.get("maturity") == "late_archive"
            or (r.get("status") == "settled" and not _explicit_mature(r) and r.get("observation_age_bucket") == "settled_24h_plus")
        )
    ]
    pending = [
        r for r in scoped
        if (
            (r.get("status") == "pending" and r.get("maturity") in ("unsettled", "late_archive", "early_preview"))
            or _is_legacy_late_settled(r)
        )
        and not led.get("unpublished", {}).get(r.get("ticket_id"))
    ]
    sandbox_records = [r for r in scoped if r.get("provenance") != "server_sealed"]
    need_ref = [r["ticket_id"] for r in official_settled if r.get("needs_reflection")]
    unique_openings = len({r["opening_sha16"] for r in official_settled})

    n = len(official_settled)
    all_mae = round(statistics.mean(r["abs_err_pp"] for r in official_settled), 2) if n else None
    early_mae = late_mae = recent_delta = None
    if n >= 4:
        mid = n // 2
        early_mae = round(statistics.mean(r["abs_err_pp"] for r in official_settled[:mid]), 2)
        late_mae = round(statistics.mean(r["abs_err_pp"] for r in official_settled[mid:]), 2)
        recent_delta = round(early_mae - late_mae, 2)

    def _classify_tier1_settled(r: dict) -> str:
        """Classify settled ticket for content-prediction denominator:
        - 'cold_start_fixed': confirmed cold-start fixed 35% baseline
        - 'local_history_mean': confirmed tier1_local historical mean (non-content baseline)
        - 'unknown_legacy_tier1': legacy tier1_local lacking snapshot fields (ambiguous)
        - 'content_prediction': content-analyzing tier2/tier3 prediction
        """
        if r.get("tier") != "tier1_local":
            return "content_prediction"
        snap = r.get("prediction_snapshot")
        if not isinstance(snap, dict) or not snap:
            return "unknown_legacy_tier1"
        if (
            snap.get("is_cold_start_fixed_baseline") is True
            or snap.get("mode") == "tier1_cold_start_constant35"
            or snap.get("ready") is False
        ):
            return "cold_start_fixed"
        if (
            snap.get("is_cold_start_fixed_baseline") is False
            or snap.get("mode") == "tier1_local_history_mean"
            or snap.get("ready") is True
        ):
            return "local_history_mean"
        return "unknown_legacy_tier1"

    cold_start_fixed_settled_count = 0
    local_history_mean_settled_count = 0
    unknown_legacy_tier1_settled_count = 0
    content_comparable_settled = []
    for r in official_settled:
        cls_k = _classify_tier1_settled(r)
        if cls_k == "cold_start_fixed":
            cold_start_fixed_settled_count += 1
        elif cls_k == "local_history_mean":
            local_history_mean_settled_count += 1
        elif cls_k == "unknown_legacy_tier1":
            unknown_legacy_tier1_settled_count += 1
        else:
            content_comparable_settled.append(r)
    content_comparable_mae = (
        round(statistics.mean(r["abs_err_pp"] for r in content_comparable_settled), 2)
        if content_comparable_settled
        else None
    )

    # Codex R155 P0-C: Per-config frozen initial reference (sorted by ticket creation time, NEVER settlement order!)
    # and strict same-config, same-ticket 4-way intersection!
    cfg_buckets: dict[tuple, list[dict]] = {}
    for r in official_settled:
        cfg_buckets.setdefault(_config_slice_key(r), []).append(r)

    cfg_frozen_meta: dict[tuple, tuple[float | None, float | None]] = {}
    by_config_same_batch: list[dict] = []
    for ck, rows in sorted(cfg_buckets.items()):
        rows_chrono = sorted(rows, key=lambda x: (float(x.get("created_at_epoch") or 0.0), str(x.get("ticket_id") or "")))
        with_mean = [
            x for x in rows_chrono
            if type((x.get("controls") or {}).get("mean")) in (int, float)
            and math.isfinite(float(x["controls"]["mean"]))
        ]
        if with_mean:
            f_mean = float(with_mean[0]["controls"]["mean"])
            f_ep = float(with_mean[0].get("created_at_epoch") or 0.0)
        else:
            f_mean = None
            f_ep = None
        cfg_frozen_meta[ck] = (f_mean, f_ep)

        four_way_rows = [
            x for x in with_mean
            if isinstance(x.get("shadow_challenger_eval"), dict)
            and type(x["shadow_challenger_eval"].get("abs_err_pp")) in (int, float)
            and math.isfinite(float(x["shadow_challenger_eval"]["abs_err_pp"]))
        ]
        if with_mean and f_mean is not None:
            cm_errs = [abs(x["actual_pct"] - float(x["controls"]["mean"])) for x in with_mean]
            co_errs = [float(x["abs_err_pp"]) for x in with_mean]
            cf_errs = [abs(x["actual_pct"] - f_mean) for x in with_mean]
            c_mean_mae = round(statistics.mean(cm_errs), 2)
            c_off_mae = round(statistics.mean(co_errs), 2)
            c_froz_mae = round(statistics.mean(cf_errs), 2)
            c_wins = sum(1 for pe, me in zip(co_errs, cm_errs) if pe < me - 1e-9)
            c_gain = round(statistics.mean(cm_errs) - statistics.mean(co_errs), 2)
        else:
            c_mean_mae = c_off_mae = c_froz_mae = c_gain = None
            c_wins = 0

        if four_way_rows and f_mean is not None:
            fw_sc = [float(x["shadow_challenger_eval"]["abs_err_pp"]) for x in four_way_rows]
            fw_off = [float(x["abs_err_pp"]) for x in four_way_rows]
            fw_mean = [abs(x["actual_pct"] - float(x["controls"]["mean"])) for x in four_way_rows]
            fw_froz = [abs(x["actual_pct"] - f_mean) for x in four_way_rows]
            fw_dict = {
                "n_compared": len(four_way_rows),
                "challenger_mae": round(statistics.mean(fw_sc), 2),
                "official_mae": round(statistics.mean(fw_off), 2),
                "mean_mae": round(statistics.mean(fw_mean), 2),
                "frozen_ref_mae": round(statistics.mean(fw_froz), 2),
                "wins_vs_mean": sum(1 for ce, me in zip(fw_sc, fw_mean) if ce < me - 1e-9),
                "gain_vs_mean_pp": round(statistics.mean(fw_mean) - statistics.mean(fw_sc), 2),
                "wins_vs_official": sum(1 for ce, oe in zip(fw_sc, fw_off) if ce < oe - 1e-9),
                "gain_vs_official_pp": round(statistics.mean(fw_off) - statistics.mean(fw_sc), 2),
            }
        else:
            fw_dict = {
                "n_compared": 0,
                "challenger_mae": None,
                "official_mae": None,
                "mean_mae": None,
                "frozen_ref_mae": None,
                "wins_vs_mean": 0,
                "gain_vs_mean_pp": None,
                "wins_vs_official": 0,
                "gain_vs_official_pp": None,
            }

        by_config_same_batch.append({
            "tier": ck[2],
            "model_id": ck[3],
            "modality": ck[4],
            "source_has_audio": ck[5],
            "bank_sha": ck[6] or None,
            "algorithm_version": ck[7],
            "n_tickets": len(rows_chrono),
            "unique_openings": len({x["opening_sha16"] for x in rows_chrono}),
            "frozen_ref_mean": round(f_mean, 2) if f_mean is not None else None,
            "frozen_at_epoch": round(f_ep, 3) if f_ep is not None else None,
            "n_compared": len(with_mean),
            "mean_mae": c_mean_mae,
            "official_mae": c_off_mae,
            "frozen_ref_mae": c_froz_mae,
            "official_wins_vs_mean": c_wins,
            "official_gain_vs_mean_pp": c_gain,
            "n_four_way_comparable": len(four_way_rows),
            "excluded_missing_mean": len(rows_chrono) - len(with_mean),
            "excluded_missing_shadow": len(with_mean) - len(four_way_rows),
            "four_way": fw_dict,
        })

    paired_gain_vs_mean = None
    paired_wins = 0
    mean_pairs = [
        r for r in official_settled
        if type((r.get("controls") or {}).get("mean")) in (int, float)
        and math.isfinite(float(r["controls"]["mean"]))
    ]
    mean_mae_same = official_mae_same = frozen_ref_mae_same = None
    if mean_pairs:
        m_errs = [abs(r["actual_pct"] - float(r["controls"]["mean"])) for r in mean_pairs]
        p_errs = [float(r["abs_err_pp"]) for r in mean_pairs]
        # Each ticket uses its OWN config slice's chronological initial frozen reference (NEVER cross-config!)
        f_errs = [abs(r["actual_pct"] - float(cfg_frozen_meta[_config_slice_key(r)][0])) for r in mean_pairs]
        mean_mae_same = round(statistics.mean(m_errs), 2)
        official_mae_same = round(statistics.mean(p_errs), 2)
        frozen_ref_mae_same = round(statistics.mean(f_errs), 2)
        paired_gain_vs_mean = round(statistics.mean(m_errs) - statistics.mean(p_errs), 2)
        paired_wins = sum(1 for pe, me in zip(p_errs, m_errs) if pe < me - 1e-9)

    sc_pairs = [
        r for r in mean_pairs
        if isinstance(r.get("shadow_challenger_eval"), dict)
        and type(r["shadow_challenger_eval"].get("abs_err_pp")) in (int, float)
        and math.isfinite(float(r["shadow_challenger_eval"]["abs_err_pp"]))
    ]
    if sc_pairs:
        sc_errs = [float(r["shadow_challenger_eval"]["abs_err_pp"]) for r in sc_pairs]
        sc_off_errs = [float(r["abs_err_pp"]) for r in sc_pairs]
        sc_mean_errs = [abs(r["actual_pct"] - float(r["controls"]["mean"])) for r in sc_pairs]
        sc_frozen_errs = [abs(r["actual_pct"] - float(cfg_frozen_meta[_config_slice_key(r)][0])) for r in sc_pairs]
        shadow_same_batch = {
            "challenger_id": sc_pairs[-1]["shadow_challenger_eval"].get("challenger_id") or "joint_ridge_all_eligible_v1",
            "visibility": "research_shadow_only",
            "n_compared": len(sc_pairs),
            "unique_openings": len({r["opening_sha16"] for r in sc_pairs}),
            "challenger_mae": round(statistics.mean(sc_errs), 2),
            "official_mae": round(statistics.mean(sc_off_errs), 2),
            "mean_mae": round(statistics.mean(sc_mean_errs), 2),
            "frozen_ref_mae": round(statistics.mean(sc_frozen_errs), 2),
            "wins_vs_mean": sum(1 for ce, me in zip(sc_errs, sc_mean_errs) if ce < me - 1e-9),
            "gain_vs_mean_pp": round(statistics.mean(sc_mean_errs) - statistics.mean(sc_errs), 2),
            "wins_vs_official": sum(1 for ce, oe in zip(sc_errs, sc_off_errs) if ce < oe - 1e-9),
            "gain_vs_official_pp": round(statistics.mean(sc_off_errs) - statistics.mean(sc_errs), 2),
        }
    else:
        shadow_same_batch = {
            "challenger_id": "joint_ridge_all_eligible_v1",
            "visibility": "research_shadow_only",
            "n_compared": 0,
            "unique_openings": 0,
            "challenger_mae": None,
            "official_mae": None,
            "mean_mae": None,
            "frozen_ref_mae": None,
            "wins_vs_mean": 0,
            "gain_vs_mean_pp": None,
            "wins_vs_official": 0,
            "gain_vs_official_pp": None,
        }

    genes = [g for g in led["genes"] if g.get("account_scope") == scope and (track is None or g.get("track") == track)]
    hyps = [h for h in led["hypotheses"] if h.get("account_scope") == scope and (track is None or h.get("track") == track)]
    tombs = [t for t in led["tombstones"] if t.get("account_scope") == scope and (track is None or t.get("track") == track)]

    # Codex R96 P1-1: breakdown by (tier, model_id, modality, algorithm_version, bank_sha)
    groups: dict[tuple[str, str, str, str, str], list[dict]] = {}
    for r in official_settled:
        gk = (
            str(r.get("tier") or ""),
            str(r.get("model_id") or ""),
            str(r.get("modality") or ""),
            str(r.get("algorithm_version") or ""),
            str(r.get("bank_sha") or ""),
        )
        groups.setdefault(gk, []).append(r)
    by_slice = [
        {
            "tier": k[0],
            "model_id": k[1],
            "modality": k[2],
            "algorithm_version": k[3],
            "bank_sha": k[4] or None,
            "n_settled": len(rows),
            "unique_openings": len({x["opening_sha16"] for x in rows}),
            "mae": round(statistics.mean(float(x["abs_err_pp"]) for x in rows), 2),
        }
        for k, rows in sorted(groups.items())
    ]

    imported_refs = [
        ref for ref in (led.get("imported_references") or [])
        if not ref.get("withdrawn_at") and ref.get("account_scope") == scope and (track is None or ref.get("track") == track)
    ]
    imported_unique_openings = len({str(ref.get("opening_sha16") or "").lower() for ref in imported_refs})

    # Never pool models, tracks, audio modes or reference banks to reach the minimum.
    # Choose by coverage only, before looking at outcomes. Settled duplicates take priority.
    cohorts = {}
    for row in (imported_refs + official_settled) if track else []:
        cohort = cohorts.setdefault(_config_slice_key(row)[:7], {})
        op = str(row.get("opening_sha16") or "").lower()
        if not op:
            continue
        sample = dict(row)
        if row.get("provenance") == "server_sealed":
            snap = row.get("prediction_snapshot") or {}
            sample.update(source_kind="prepublish_settled_24h",
                          card_summary=snap.get("audience_card") or {
                              "seen_0_1s": row.get("seen_0_1s"), "seen_1_2s": row.get("seen_1_2s"),
                              "one_line_edit_tip": row.get("edit_advice")})
        cohort[op] = sample
    selected = max(cohorts.values(), key=lambda group: (
        sum(bool(x.get("vec")) for x in group.values()), len(group)), default={})
    opening_diagnosis = mm_engine.build_account_opening_diagnosis_stdlib(list(selected.values()))
    opening_diagnosis["revision"] = _canonical_sha([
        (x.get("opening_sha16"), x.get("actual_pct"), x.get("edit_count"), x.get("source_kind"))
        for x in selected.values()])
    opening_diagnosis.update(cohort_count=len(cohorts), cohort_tier=next(
        (x.get("tier") for x in selected.values()), None))

    # v1.4.0 (Codex P1-2, P1-3, P1-4 hardened): Order-invariant, exact-config-scoped 5s completion & 2s->5s survival summary.
    five_cohorts: dict[tuple[str, str, str, bool, str], dict[str, tuple[tuple[str, str], dict]]] = {}
    for row in (imported_refs + official_settled):
        op = str(row.get("opening_sha16") or "").lower()
        v5 = _valid_pct_num(row.get("actual_5s_pct"))
        v2 = _valid_pct_num(row.get("actual_pct"))
        if not op or v5 is None or v2 is None:
            continue
        f2, f5 = round(v2, 2), round(v5, 2)
        cfg_key = (
            str(row.get("tier") or ""),
            str(row.get("model_id") or ""),
            str(row.get("modality") or ""),
            bool(row.get("source_has_audio")),
            str(row.get("bank_sha") or ""),
        )
        ts_key = (
            str(row.get("corrected_at") or row.get("settled_at") or row.get("imported_at") or ""),
            str(row.get("ticket_id") or row.get("id") or _canonical_sha(row)),
        )
        max_5s = round(100.0 - f2, 4)
        if f5 > max_5s + 0.05:
            compatible = False
            surv = None
        elif max_5s < 0.5:
            compatible = True
            surv = None
        else:
            compatible = True
            surv = round(min(100.0, max(0.0, f5 / max_5s * 100.0)), 1)
        entry = {
            "opening_sha16": op,
            "actual_pct": f2,
            "actual_5s_pct": f5,
            "survival_2s_to_5s_pct": surv,
            "compatible": compatible,
        }
        bucket = five_cohorts.setdefault(cfg_key, {})
        prev = bucket.get(op)
        if prev is None or ts_key >= prev[0]:
            bucket[op] = (ts_key, entry)

    def _summarize_five_cohort(cfg_key: tuple[str, str, str, bool, str], bucket: dict[str, tuple[tuple[str, str], dict]]) -> dict:
        rows_all = [item[1] for _, item in sorted(bucket.items())]
        rows_ok = [x for x in rows_all if x["compatible"]]
        rows_bad = [x for x in rows_all if not x["compatible"]]
        surv_vals = [x["survival_2s_to_5s_pct"] for x in rows_ok if x["survival_2s_to_5s_pct"] is not None]
        return {
            "tier": cfg_key[0],
            "model_id": cfg_key[1],
            "modality": cfg_key[2],
            "source_has_audio": cfg_key[3],
            "bank_sha": cfg_key[4] or None,
            "n_with_5s": len(rows_all),
            "n_valid_5s": len(rows_ok),
            "n_valid_survival": len(surv_vals),
            "n_incompatible_5s": len(rows_bad),
            "ready_for_5s_ref": len(rows_ok) >= 5,
            "mean_5s_pct": round(statistics.mean(x["actual_5s_pct"] for x in rows_ok), 2) if rows_ok else None,
            "mean_2s_pct": round(statistics.mean(x["actual_pct"] for x in rows_ok), 2) if rows_ok else None,
            "mean_2s_to_5s_survival_pct": round(statistics.mean(surv_vals), 1) if surv_vals else None,
            "best_5s": max(rows_ok, key=lambda x: (x["actual_5s_pct"], x["opening_sha16"])) if rows_ok else None,
            "worst_5s": min(rows_ok, key=lambda x: (x["actual_5s_pct"], x["opening_sha16"])) if rows_ok else None,
        }

    cohort_summaries = [_summarize_five_cohort(k, b) for k, b in sorted(five_cohorts.items())]
    cohort_summaries.sort(key=lambda s: (-s["n_valid_5s"], -s["n_with_5s"], s["tier"], s["model_id"], s["modality"], s["source_has_audio"], s["bank_sha"] or ""))
    primary_5s = cohort_summaries[0] if cohort_summaries else {
        "tier": None, "model_id": None, "modality": None, "source_has_audio": None, "bank_sha": None,
        "n_with_5s": 0, "n_valid_5s": 0, "n_valid_survival": 0, "n_incompatible_5s": 0,
        "ready_for_5s_ref": False, "mean_5s_pct": None, "mean_2s_pct": None,
        "mean_2s_to_5s_survival_pct": None, "best_5s": None, "worst_5s": None,
    }
    five_sec_summary = {
        **primary_5s,
        "label_basis": "largest_homogeneous_cohort",
        "cohort_count": len(cohort_summaries),
        "total_recorded_across_configs": sum(s["n_with_5s"] for s in cohort_summaries),
        "weighting_note": "各作品等权平均（无播放量加权），按样本最多的同配置分组展示，仅作本号历史对照，不参与 AI 单条评分。",
    }

    return {
        "schema": SCHEMA_VERSION,
        "account_scope": scope,
        "track": track,
        "total_settled_24h_official": n,
        "unique_settled_openings": unique_openings,
        "total_late_archived": len(late_archived),
        "imported_reference_count": len(imported_refs),
        "imported_unique_openings": imported_unique_openings,
        "opening_diagnosis": opening_diagnosis,
        "five_sec_summary": five_sec_summary,
        "experimental_tickets_count": len(experimental_tickets),
        "total_early_preview": len(early_previews),
        "total_pending": len(pending),
        "total_sandbox_unverified": len(sandbox_records),
        "by_model_mode_bank": by_slice,
        "recent_error_change": {
            "all_mae": all_mae,
            "early_half_mae": early_mae,
            "late_half_mae": late_mae,
            "recent_vs_early_delta_pp": recent_delta,
            "includes_cold_start_fixed_baseline": cold_start_fixed_settled_count > 0,
            "cold_start_fixed_baseline_count": cold_start_fixed_settled_count,
            "content_comparable_count": len(content_comparable_settled),
            "content_comparable_mae": content_comparable_mae,
        },
        "content_prediction_summary": {
            "total_official_settled": n,
            "cold_start_fixed_baseline_count": cold_start_fixed_settled_count,
            "local_history_mean_count": local_history_mean_settled_count,
            "unknown_legacy_tier1_count": unknown_legacy_tier1_settled_count,
            "content_comparable_count": len(content_comparable_settled),
            "content_comparable_mae": content_comparable_mae,
            "includes_cold_start_in_legacy_all_mae": cold_start_fixed_settled_count > 0,
        },
        "paired_vs_mean_baseline": {
            "n_paired": len(mean_pairs),
            "paired_gain_vs_mean_pp": paired_gain_vs_mean,
            "wins_vs_mean": paired_wins,
        },
        "same_batch_comparison": {
            "unique_openings": unique_openings,
            "total_tickets": n,
            "config_slices_count": len(by_config_same_batch),
            "n_compared": len(mean_pairs),
            "n_four_way_comparable": len(sc_pairs),
            "excluded_reasons": {
                "missing_mean_control": n - len(mean_pairs),
                "missing_shadow_challenger": len(mean_pairs) - len(sc_pairs),
                "late_out_of_window": len(late_archived),
            },
            "mean_mae": mean_mae_same,
            "official_mae": official_mae_same,
            "frozen_ref_mae": frozen_ref_mae_same,
            "official_wins_vs_mean": paired_wins,
            "official_gain_vs_mean_pp": paired_gain_vs_mean,
            "shadow_challenger": shadow_same_batch,
            "by_config": by_config_same_batch,
        },
        "hypothesis_verification": {
            "promotion_enabled": False,
            "verified_genes_count": len(genes),
            "pending_hypotheses_count": len(hyps),
            "falsified_tombstones_count": len(tombs),
            "pending_reflection_tickets": need_ref,
            "genes": genes[-8:],
            "hypotheses": hyps[-8:],
            "tombstones": tombs[-5:],
        },
    }


# ---------------------------------------------------------------------------
# Server-Sealed Bidirectional PK Evidence & Validated GEPA Profile Storage
# ---------------------------------------------------------------------------

def _encode_opt_bank(bank_sha: str | None) -> list:
    """Collision-free structural encoding separating real None from any literal string (Codex R101 P0-2)."""
    if bank_sha is None:
        return ["null"]
    s = str(bank_sha).strip()
    if not s:
        return ["null"]
    return ["str", s]


def _norm_opt_bank(bank_sha: str | None) -> str | None:
    if bank_sha is None:
        return None
    s = str(bank_sha).strip()
    return s if s else None


def gepa_rules_digest(criteria: list[str] | None) -> str:
    clean = []
    for raw in criteria or []:
        c = " ".join(str(raw or "").strip().split())[:200].strip()
        if c:
            clean.append(c)
        if len(clean) >= 4:
            break
    if not clean:
        return "none"
    return _canonical_sha(clean)[:16]


def _pk_evidence_key(
    *,
    account_scope: str,
    track: str,
    model_id: str,
    protocol_version: str,
    bank_sha: str | None,
    rules_digest: str,
    opening_a: str,
    opening_b: str,
) -> str:
    return _canonical_sha([
        "pk-key-v3",
        account_scope,
        track,
        model_id,
        protocol_version,
        _encode_opt_bank(bank_sha),
        rules_digest or "none",
        opening_a.lower(),
        opening_b.lower(),
    ])[:24]


def _pk_rec_matches_scope(
    rec: dict,
    *,
    scope: str,
    trk: str,
    mod: str,
    pver: str,
    b_norm: str | None,
    rd: str,
) -> bool:
    if rec.get("account_scope") != scope:
        return False
    if rec.get("track") != trk:
        return False
    if rec.get("model_id") != mod:
        return False
    if (rec.get("protocol_version") or "pk-swapped-v3") != pver:
        return False
    rec_b = _norm_opt_bank(rec.get("bank_sha"))
    if (rec_b is None) != (b_norm is None) or rec_b != b_norm:
        return False
    if (rec.get("rules_digest") or "none") != rd:
        return False
    return True


def _swap_pk_payload(payload: dict, *, oa: str, ob: str) -> dict:
    """Symmetrically align a stored PK payload from (B, A) -> (A, B), including unrounded raw votes."""
    out = dict(payload)
    out["opening_a"] = oa
    out["opening_b"] = ob
    if "raw_p_a_when_first" in out and "raw_p_b_when_first" in out:
        out["raw_p_a_when_first"], out["raw_p_b_when_first"] = (
            out["raw_p_b_when_first"],
            out["raw_p_a_when_first"],
        )
    w = out.get("winner")
    if w == "A":
        out["winner"] = "B"
    elif w == "B":
        out["winner"] = "A"
    if "p_a_better" in out and isinstance(out["p_a_better"], (int, float)):
        out["p_a_better"] = round(1.0 - float(out["p_a_better"]), 4)
    p_ab_old = out.get("p_ab")
    p_ba_for_a_old = out.get("p_ba_for_a")
    if isinstance(p_ab_old, (int, float)) and isinstance(p_ba_for_a_old, (int, float)):
        out["p_ab"] = round(1.0 - float(p_ba_for_a_old), 4)
        out["p_ba_for_a"] = round(1.0 - float(p_ab_old), 4)
    if "source_has_audio_a" in out or "source_has_audio_b" in out:
        aud_a_old = out.get("source_has_audio_a")
        aud_b_old = out.get("source_has_audio_b")
        out["source_has_audio_a"] = aud_b_old
        out["source_has_audio_b"] = aud_a_old

    def _flip_ab_labels(txt: str) -> str:
        return pk_fact_verify.flip_ab_candidate_labels(txt)

    _SKIP_FLIP_KEYS = frozenset((
        "feedback_status", "model", "audio_guard_stripped_fields",
        "tech_status", "claim_type", "source_pass", "probe_metrics",
        "probe", "evidence", "dimension", "action", "flag", "status",
        "coverage", "audio_state", "verified_pass", "ab_polarity", "ba_polarity",
        "downgraded", "needs_human_frame_glance", "semantic_object_detected",
        "fact_conflict_flagged", "reason_code", "honesty_note", "schema",
        "probes_executed", "tech_notes", "tip_policy_status", "trigger_kind",
        "origin_field", "polarity", "side",
        "matched_in_diff_reason", "matched_diff_passes",
        "ab_matched_in_diff", "ba_matched_in_diff",
        "audio_probe_sha256_a", "audio_probe_sha256_b",
    ))

    def _swap_pass_name(p):
        if p == "ab":
            return "ba"
        if p == "ba":
            return "ab"
        return p

    def _swap_side_name(s_val):
        if s_val == "A":
            return "B"
        if s_val == "B":
            return "A"
        return s_val

    def _flip_val(val):
        if isinstance(val, str):
            return _flip_ab_labels(val)
        if isinstance(val, dict):
            return {k: (v if k in _SKIP_FLIP_KEYS else _flip_val(v)) for k, v in val.items()}
        if isinstance(val, list):
            return [_flip_val(x) for x in val]
        return val

    def _flip_alerts(items):
        if not isinstance(items, list):
            return items
        res = []
        for it in items:
            if not isinstance(it, dict):
                res.append(_flip_val(it))
                continue
            d = _flip_val(it)
            if "source_pass" in it:
                d["source_pass"] = _swap_pass_name(it["source_pass"])
            if "side" in it:
                d["side"] = _swap_side_name(it["side"])
            if "matched_diff_passes" in it and isinstance(it.get("matched_diff_passes"), list):
                d["matched_diff_passes"] = [_swap_pass_name(p) for p in it["matched_diff_passes"]]
            res.append(d)
        return res

    def _flip_conflicts(items):
        if not isinstance(items, list):
            return items
        res = []
        for it in items:
            if not isinstance(it, dict):
                res.append(_flip_val(it))
                continue
            d = _flip_val(it)
            if "ab_quote" in it or "ba_quote" in it:
                d["ab_quote"] = _flip_ab_labels(it.get("ba_quote", ""))
                d["ba_quote"] = _flip_ab_labels(it.get("ab_quote", ""))
            if "ab_raw_clause" in it or "ba_raw_clause" in it:
                d["ab_raw_clause"] = _flip_ab_labels(it.get("ba_raw_clause", ""))
                d["ba_raw_clause"] = _flip_ab_labels(it.get("ab_raw_clause", ""))
            if "ab_polarity" in it or "ba_polarity" in it:
                d["ab_polarity"] = it.get("ba_polarity")
                d["ba_polarity"] = it.get("ab_polarity")
            if "ab_matched_in_diff" in it or "ba_matched_in_diff" in it:
                d["ab_matched_in_diff"] = it.get("ba_matched_in_diff")
                d["ba_matched_in_diff"] = it.get("ab_matched_in_diff")
            if "matched_diff_passes" in it and isinstance(it.get("matched_diff_passes"), list):
                d["matched_diff_passes"] = [_swap_pass_name(p) for p in it["matched_diff_passes"]]
            if "verified_pass" in it:
                d["verified_pass"] = _swap_pass_name(it.get("verified_pass"))
            if "side" in it:
                d["side"] = _swap_side_name(it["side"])
            res.append(d)
        return res

    def _flip_tip_policy(tp):
        if not isinstance(tp, dict):
            return tp
        d = dict(tp)
        for lk in ("active_tips", "paused_tips", "suppressed_tips"):
            if isinstance(tp.get(lk), list):
                new_list = []
                for tip_item in tp[lk]:
                    if isinstance(tip_item, dict):
                        td = _flip_val(tip_item)
                        if "source_pass" in tip_item:
                            td["source_pass"] = _swap_pass_name(tip_item["source_pass"])
                        new_list.append(td)
                    else:
                        new_list.append(_flip_val(tip_item))
                d[lk] = new_list
        return d

    def _flip_card(card_obj):
        if not isinstance(card_obj, dict):
            return card_obj
        d = _flip_val(card_obj)
        po = card_obj.get("pass_observations")
        if isinstance(po, dict):
            new_po = {
                "ab": _flip_val(po.get("ba")) if "ba" in po else {},
                "ba": _flip_val(po.get("ab")) if "ab" in po else {},
            }
            d["pass_observations"] = new_po
            old_ab = po.get("ab") if isinstance(po.get("ab"), dict) else {}
            new_ab = new_po.get("ab") if isinstance(new_po.get("ab"), dict) else {}
            # Keep top-level observation fields coherent with swapped pass_observations["ab"]
            # when top-level originally mirrored pass_observations["ab"] (preserves exact double-swap round-trip).
            for ok_k in (
                "seen_0_2s", "seen_0_1s", "seen_1_2s", "heard_0_2s",
                "felt_first_reaction", "behavior_who_stays", "behavior_who_leaves", "summary",
            ):
                if ok_k in new_ab and isinstance(new_ab.get(ok_k), str) and new_ab[ok_k].strip():
                    orig_top = str(card_obj.get(ok_k) or "").strip()
                    orig_ab_v = str(old_ab.get(ok_k) or "").strip()
                    if (not orig_top) or (orig_top == orig_ab_v):
                        d[ok_k] = new_ab[ok_k]
        etp = card_obj.get("edit_tips_by_pass")
        if isinstance(etp, dict):
            d["edit_tips_by_pass"] = {
                "ab": _flip_ab_labels(etp.get("ba", "")),
                "ba": _flip_ab_labels(etp.get("ab", "")),
            }
        if "unilateral_alerts" in card_obj:
            d["unilateral_alerts"] = _flip_alerts(card_obj.get("unilateral_alerts"))
        if "fact_conflicts" in card_obj:
            d["fact_conflicts"] = _flip_conflicts(card_obj.get("fact_conflicts"))
        if "tip_policy" in card_obj:
            d["tip_policy"] = _flip_tip_policy(card_obj.get("tip_policy"))
        return d

    dr_ab = _flip_ab_labels(out.get("diff_reason_ab", ""))
    dr_ba = _flip_ab_labels(out.get("diff_reason_ba", ""))
    out["diff_reason_ab"] = dr_ba
    out["diff_reason_ba"] = dr_ab
    cards = out.get("side_by_side_cards")
    if isinstance(cards, dict):
        out["side_by_side_cards"] = {"A": _flip_card(cards.get("B")), "B": _flip_card(cards.get("A"))}
    if "card_a" in out or "card_b" in out:
        old_ca, old_cb = out.get("card_a"), out.get("card_b")
        out["card_a"] = _flip_card(old_cb)
        out["card_b"] = _flip_card(old_ca)
    fv_old = out.get("fact_verification")
    if isinstance(fv_old, dict):
        fv_new = dict(fv_old)
        if "audio_probe_sha256_a" in fv_old or "audio_probe_sha256_b" in fv_old:
            fv_new["audio_probe_sha256_a"] = fv_old.get("audio_probe_sha256_b", "")
            fv_new["audio_probe_sha256_b"] = fv_old.get("audio_probe_sha256_a", "")
        ss = fv_old.get("side_summary")
        if isinstance(ss, dict):
            def _flip_ss(s_obj):
                if not isinstance(s_obj, dict):
                    return s_obj
                sd = dict(s_obj)
                if "unilateral_alerts" in s_obj:
                    sd["unilateral_alerts"] = _flip_alerts(s_obj.get("unilateral_alerts"))
                if "fact_conflicts" in s_obj:
                    sd["fact_conflicts"] = _flip_conflicts(s_obj.get("fact_conflicts"))
                return sd
            fv_new["side_summary"] = {"A": _flip_ss(ss.get("B")), "B": _flip_ss(ss.get("A"))}
        gt = fv_old.get("glance_timestamps_by_side")
        if isinstance(gt, dict):
            gt_new = {}
            if "B" in gt:
                gt_new["A"] = gt["B"]
            if "A" in gt:
                gt_new["B"] = gt["A"]
            fv_new["glance_timestamps_by_side"] = gt_new
        trigs = fv_old.get("downgrade_triggers")
        if isinstance(trigs, list):
            new_trigs = []
            for tr in trigs:
                if isinstance(tr, dict):
                    td = dict(tr)
                    if tr.get("side") == "A":
                        td["side"] = "B"
                    elif tr.get("side") == "B":
                        td["side"] = "A"
                    if "source_pass" in tr:
                        td["source_pass"] = _swap_pass_name(tr.get("source_pass"))
                    if "in_diff_reason_ab" in tr or "in_diff_reason_ba" in tr:
                        td["in_diff_reason_ab"] = tr.get("in_diff_reason_ba")
                        td["in_diff_reason_ba"] = tr.get("in_diff_reason_ab")
                    if "remaining_pillars_ab" in tr or "remaining_pillars_ba" in tr:
                        td["remaining_pillars_ab"] = tr.get("remaining_pillars_ba")
                        td["remaining_pillars_ba"] = tr.get("remaining_pillars_ab")
                    new_trigs.append(td)
                else:
                    new_trigs.append(tr)
            fv_new["downgrade_triggers"] = new_trigs
        out["fact_verification"] = fv_new
    if out.get("tentative_winner") in ("A", "B"):
        out["tentative_winner"] = "B" if out["tentative_winner"] == "A" else "A"
    if out.get("verdict") == "decided" and out.get("winner") in ("A", "B"):
        out["reason"] = f"正反两次盲比方向一致且差距达标，更推荐 {out['winner']}（前 2 秒跳出风险更低）。"
    elif out.get("verdict") == "decided_needs_fact_review" and out.get("winner") in ("A", "B"):
        out["official_recommendation"] = False
        trigs_cur = ((out.get("fact_verification") or {}).get("downgrade_triggers") or [])
        dims_zh = "、".join(sorted({str(t.get("dimension") or "") for t in trigs_cur if isinstance(t, dict) and t.get("dimension")}))
        out["reason"] = (
            f"正反两轮虽均偏选 {out['winner']}，但核心区分依据涉及待核实事实（{dims_zh or 'fact_conflict'}），"
            "已暂停正式推荐，请并排速览原片关键帧后自行拍板（未强行翻转胜负）。"
        )
    out["swapped_from_cached_order"] = True
    return out


def get_pk_evidence(
    data_dir: pathlib.Path,
    *,
    account_scope: str,
    opening_a: str,
    opening_b: str,
    track: str,
    model_id: str,
    protocol_version: str = "pk-swapped-v3",
    bank_sha: str | None = None,
    rules_digest: str = "none",
    allow_reversed_order: bool = True,
) -> dict | None:
    """Strict full-scope PK evidence lookup (Codex R100 P0-B + R101 P0-2 fixed).
    Default bank (`bank_sha=None`) matches ONLY `bank_sha=None` — NEVER collides with literal strings or other scopes!
    """
    scope = str(account_scope or "default").strip()
    trk = str(track or "other").strip()
    mod = str(model_id or "").strip()
    pver = str(protocol_version or "pk-swapped-v3").strip()
    b_norm = _norm_opt_bank(bank_sha)
    rd = str(rules_digest or "none").strip()
    oa, ob = str(opening_a or "").strip().lower(), str(opening_b or "").strip().lower()
    led = load_ledger(data_dir)
    reversed_hit = None
    for rec in led.get("pk_evidence") or []:
        if not _pk_rec_matches_scope(rec, scope=scope, trk=trk, mod=mod, pver=pver, b_norm=b_norm, rd=rd):
            continue
        if rec.get("opening_a") == oa and rec.get("opening_b") == ob:
            return rec
        if allow_reversed_order and rec.get("opening_a") == ob and rec.get("opening_b") == oa and reversed_hit is None:
            reversed_hit = rec
    if reversed_hit is not None:
        return {
            **reversed_hit,
            "payload": _swap_pk_payload(reversed_hit["payload"], oa=oa, ob=ob),
            "swapped_from_pk_id": reversed_hit["pk_id"],
        }
    return None


@_with_data_write_lock
def record_pk_evidence(
    data_dir: pathlib.Path,
    *,
    account_scope: str,
    track: str,
    model_id: str,
    protocol_version: str = "pk-swapped-v3",
    bank_sha: str | None,
    rules_digest: str = "none",
    opening_a: str,
    opening_b: str,
    verdict_payload: dict,
    now_epoch: float | None = None,
) -> dict:
    scope = str(account_scope or "default").strip()
    trk = str(track or "other").strip()
    pver = str(protocol_version or "pk-swapped-v3").strip()
    b_norm = _norm_opt_bank(bank_sha)
    rd = str(rules_digest or "none").strip()
    oa, ob = str(opening_a or "").strip().lower(), str(opening_b or "").strip().lower()
    if len(oa) < 8 or len(ob) < 8 or oa == ob:
        raise ValueError("双向选片封存必须具备两条互异的有效开头指纹。")
    led = load_ledger(data_dir)
    led.setdefault("pk_evidence", [])
    pk_id = _pk_evidence_key(
        account_scope=scope, track=trk, model_id=model_id, protocol_version=pver,
        bank_sha=b_norm, rules_digest=rd, opening_a=oa, opening_b=ob,
    )
    reversed_existing = None
    for rec in led["pk_evidence"]:
        if not _pk_rec_matches_scope(rec, scope=scope, trk=trk, mod=model_id, pver=pver, b_norm=b_norm, rd=rd):
            continue
        if rec.get("pk_id") == pk_id and rec.get("opening_a") == oa and rec.get("opening_b") == ob:
            return {"ledger_sha": _canonical_sha(led), "record": rec, "reused": True}
        if rec.get("opening_a") == ob and rec.get("opening_b") == oa and reversed_existing is None:
            reversed_existing = rec
    if reversed_existing is not None:
        return {
            "ledger_sha": _canonical_sha(led),
            "record": {
                **reversed_existing,
                "payload": _swap_pk_payload(reversed_existing["payload"], oa=oa, ob=ob),
                "swapped_from_pk_id": reversed_existing["pk_id"],
            },
            "reused": True,
        }
    ep = _now_epoch(now_epoch)
    entry = {
        "pk_id": pk_id,
        "account_scope": scope,
        "track": trk,
        "model_id": model_id,
        "protocol_version": pver,
        "bank_sha": b_norm,
        "rules_digest": rd,
        "opening_a": oa,
        "opening_b": ob,
        "created_at": _epoch_to_iso(ep),
        "created_at_epoch": round(ep, 3),
        "provenance": "server_bidirectional_pk",
        "payload": dict(verdict_payload),
    }
    led["pk_evidence"].append(entry)
    sha = save_ledger(data_dir, led)
    return {"ledger_sha": sha, "record": entry, "reused": False}


def _gepa_scope_key(account_scope: str, track: str, bank_sha: str | None) -> str:
    """Collision-free structured GEPA scope key (Codex R101 P1-2: no delimiter ambiguity!)."""
    return "g2_" + _canonical_sha([account_scope, track, _encode_opt_bank(bank_sha)])[:24]


def _gepa_prof_matches_scope(prof: dict, *, scope: str, trk: str, b_norm: str | None) -> bool:
    if prof.get("account_scope") != scope or prof.get("track") != trk:
        return False
    pb = _norm_opt_bank(prof.get("bank_sha"))
    return (pb is None) == (b_norm is None) and pb == b_norm


def load_gepa_profile(data_dir: pathlib.Path, *, account_scope: str, track: str, bank_sha: str | None = None) -> dict | None:
    scope = str(account_scope or "default").strip()
    trk = str(track or "other").strip()
    b_norm = _norm_opt_bank(bank_sha)
    led = load_ledger(data_dir)
    profiles = led.get("gepa_profiles") or {}
    prof = profiles.get(_gepa_scope_key(scope, trk, b_norm))
    if prof is None:
        # Legacy migration fallback ONLY if all 3 stored fields match exactly
        legacy = profiles.get(f"{scope}|{trk}|{b_norm or ''}")
        if legacy and _gepa_prof_matches_scope(legacy, scope=scope, trk=trk, b_norm=b_norm):
            prof = legacy
    if prof is None:
        return None
    if not _gepa_prof_matches_scope(prof, scope=scope, trk=trk, b_norm=b_norm):
        return None
    if prof.get("verified_source") != "server_ledger_tickets":
        return None
    return prof


@_with_data_write_lock
def save_gepa_profile(
    data_dir: pathlib.Path,
    *,
    account_scope: str,
    track: str,
    bank_sha: str | None,
    validation_result: dict,
    verified_source: str = "server_ledger_tickets",
    now_epoch: float | None = None,
) -> dict:
    if verified_source != "server_ledger_tickets":
        raise ValueError("正式 GEPA 本号专属留人规律库仅接受服务端可追溯票据回流验证，拒绝写入客户端自报试算结果。")
    scope = str(account_scope or "default").strip()
    trk = str(track or "other").strip()
    b_norm = _norm_opt_bank(bank_sha)
    led = load_ledger(data_dir)
    led.setdefault("gepa_profiles", {})
    ep = _now_epoch(now_epoch)
    acc = []
    for q in list(validation_result["accepted"]):
        q2 = dict(q)
        if "instructions" in q2:
            q2["instructions"] = " ".join(str(q2["instructions"] or "").strip().split())[:200].strip()
        acc.append(q2)
    profile = {
        "account_scope": scope,
        "track": trk,
        "bank_sha": b_norm,
        "verified_source": verified_source,
        "updated_at": _epoch_to_iso(ep),
        "dev_val_gap_hours": validation_result["dev_val_gap_hours"],
        "val_count": validation_result["val_count"],
        "base_18d_val_mae": validation_result["base_18d_val_mae"],
        "rules_digest": gepa_rules_digest([q.get("instructions", "") for q in acc]),
        "accepted_questions": acc,
        "rejected_questions": list(validation_result["rejected"]),
    }
    led["gepa_profiles"][_gepa_scope_key(scope, trk, b_norm)] = profile
    sha = save_ledger(data_dir, led)
    return {"ledger_sha": sha, "profile": profile}
