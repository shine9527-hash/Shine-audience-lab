"""Independent persistent ACID store for 2s PK voluntary human priors, 5s exposure marks,
irrevocable known-outcome flags, and cross-process execution leases (v2.1.0-RC2).

Strictly separated from `loop_experience_ledger.json` so:
- Enabling/disabling or rolling back the prior UI never alters official 24–25h ledgers.
- Cross-process / multi-thread concurrency is serialized via `loop_memory.data_write_lock`
  + SQLite `BEGIN IMMEDIATE` + `PRIMARY KEY (account_scope, pair_key)` using FULL 64-hex
  SHA-256 clip digests.
- Withdrawing an imported reference NEVER erases previously known clip outcome knowledge.
- 5s exposure records are stored independently per `(5s pair, request_token)` with nullable
  `pair_key_2s`, so same-2s/divergent-5s clips STILL fail closed when storage is unwritable,
  and separate 5s versions NEVER overwrite each other's status.
- Display ack (`returned -> displayed`) requires an exact per-return `return_ack_token`
  and never transitions `technical_failed` or `requested` to `displayed`.
- Prior choices NEVER enter upstream model prompts, model history, official ledger, or share payloads.
"""
from __future__ import annotations

import hashlib
import json
import os
import pathlib
import re
import secrets
import sqlite3
import time
from typing import Any

from . import loop_memory

VALID_PRIOR_CHOICES = frozenset(("A", "B", "both_weak", "unsure", "skipped"))
_EXPLICIT_BLIND_CHOICES = frozenset(("A", "B", "both_weak", "unsure"))
_SHA64_RE = re.compile(r"^[0-9a-f]{64}$")


class PriorValidationError(ValueError):
    """Client supplied an invalid prior enum or invalid media digest (HTTP 400)."""


class PriorConflictError(RuntimeError):
    """Attempted to overwrite, backfill, or race a locked/exposed pair prior (HTTP 409)."""

    def __init__(self, message: str, *, code: str = "pk_prior_conflict", existing: dict | None = None):
        super().__init__(message)
        self.code = code
        self.existing = existing


class PriorStorageError(RuntimeError):
    """Persistent prior lock store failed; fail closed before any outbound API call (HTTP 503)."""


def store_path(data_dir: pathlib.Path) -> pathlib.Path:
    return pathlib.Path(data_dir) / "pk_prior_store.sqlite"


def _epoch_to_iso(ep: float) -> str:
    return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(ep))


def _norm_sha64(val: str, name: str) -> str:
    s = str(val or "").strip().lower()
    if not _SHA64_RE.match(s):
        raise PriorValidationError(f"缺少有效的完整素材摘要（{name}）。")
    return s


def pair_key_for_shas(account_scope: str, full_sha_a: str, full_sha_b: str) -> tuple[str, str, str]:
    scope = str(account_scope or "default").strip() or "default"
    sa = _norm_sha64(full_sha_a, "full_sha_a")
    sb = _norm_sha64(full_sha_b, "full_sha_b")
    if sa == sb:
        raise PriorValidationError("两条候选视频的前 2 秒完整摘要相同，无需建立双片初选。")
    sha_low, sha_high = (sa, sb) if sa < sb else (sb, sa)
    raw = json.dumps(["pk-pair-prior-v1", scope, sha_low, sha_high], ensure_ascii=False, separators=(",", ":")).encode("utf-8")
    return hashlib.sha256(raw).hexdigest(), sha_low, sha_high


def lease_key_for_2s_pk(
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
    scope = str(account_scope or "default").strip() or "default"
    trk = str(track or "other").strip()
    mod = str(model_id or "").strip()
    pver = str(protocol_version or "").strip()
    b_enc = loop_memory._encode_opt_bank(bank_sha)
    rd = str(rules_digest or "none").strip()
    oa, ob = sorted((str(opening_a or "").strip().lower(), str(opening_b or "").strip().lower()))
    raw = json.dumps(
        ["pk-2s-lease-v1", scope, trk, mod, pver, b_enc, rd, oa, ob],
        ensure_ascii=False,
        separators=(",", ":"),
    ).encode("utf-8")
    return hashlib.sha256(raw).hexdigest()


def _ensure_schema(conn: sqlite3.Connection) -> None:
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS pk_pair_priors (
            account_scope TEXT NOT NULL,
            pair_key TEXT NOT NULL,
            sha_low TEXT NOT NULL,
            sha_high TEXT NOT NULL,
            ordered_sha_a TEXT NOT NULL,
            ordered_sha_b TEXT NOT NULL,
            prior_choice TEXT NOT NULL,
            picked_full_sha TEXT,
            window_label TEXT NOT NULL DEFAULT '2s',
            source_origin TEXT NOT NULL,
            blind_qualified INTEGER NOT NULL,
            exposure_state TEXT NOT NULL,
            idempotency_token TEXT,
            return_ack_token TEXT,
            locked_at_epoch REAL NOT NULL,
            locked_at_iso TEXT NOT NULL,
            updated_at_epoch REAL NOT NULL,
            PRIMARY KEY (account_scope, pair_key)
        )
        """
    )
    cols_p = {r[1] for r in conn.execute("PRAGMA table_info(pk_pair_priors)").fetchall()}
    if "return_ack_token" not in cols_p:
        conn.execute("ALTER TABLE pk_pair_priors ADD COLUMN return_ack_token TEXT")

    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS known_clip_outcomes (
            account_scope TEXT NOT NULL,
            op16 TEXT NOT NULL,
            first_seen_source TEXT NOT NULL,
            recorded_at_epoch REAL NOT NULL,
            PRIMARY KEY (account_scope, op16)
        )
        """
    )

    # Upgrade legacy pk_5s_exposures (RC1 single-row-per-pair_key_2s) -> RC2 independent per-5s-request rows
    cols_5 = {r[1] for r in conn.execute("PRAGMA table_info(pk_5s_exposures)").fetchall()}
    if cols_5 and "exposure_id" not in cols_5:
        conn.execute("ALTER TABLE pk_5s_exposures RENAME TO pk_5s_exposures_legacy_rc1")
        cols_5 = set()

    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS pk_5s_exposures (
            exposure_id TEXT NOT NULL PRIMARY KEY,
            account_scope TEXT NOT NULL,
            pair_key_2s TEXT,
            sha_2s_low TEXT,
            sha_2s_high TEXT,
            sha_5s_low TEXT NOT NULL,
            sha_5s_high TEXT NOT NULL,
            request_token TEXT NOT NULL,
            requested_at_epoch REAL NOT NULL,
            updated_at_epoch REAL NOT NULL,
            exposure_state TEXT NOT NULL
        )
        """
    )
    conn.execute(
        "CREATE INDEX IF NOT EXISTS idx_pk_5s_exposures_pair2s ON pk_5s_exposures (account_scope, pair_key_2s)"
    )
    has_legacy_5 = conn.execute(
        "SELECT 1 FROM sqlite_master WHERE type='table' AND name='pk_5s_exposures_legacy_rc1'"
    ).fetchone()
    if has_legacy_5:
        legacy_rows = conn.execute(
            "SELECT account_scope, pair_key_2s, sha_5s_low, sha_5s_high, requested_at_epoch, exposure_state FROM pk_5s_exposures_legacy_rc1"
        ).fetchall()
        for lr in legacy_rows:
            eid = hashlib.sha256(
                f"legacy|{lr[0]}|{lr[1]}|{lr[2]}|{lr[3]}|{lr[4]}".encode("utf-8")
            ).hexdigest()[:32]
            conn.execute(
                """
                INSERT OR IGNORE INTO pk_5s_exposures (
                    exposure_id, account_scope, pair_key_2s, sha_2s_low, sha_2s_high,
                    sha_5s_low, sha_5s_high, request_token, requested_at_epoch, updated_at_epoch, exposure_state
                ) VALUES (?, ?, ?, NULL, NULL, ?, ?, 'legacy', ?, ?, ?)
                """,
                (eid, lr[0], lr[1], lr[2], lr[3], lr[4], lr[4], lr[5]),
            )
        conn.execute("DROP TABLE pk_5s_exposures_legacy_rc1")

    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS pk_2s_inflight_leases (
            lease_key TEXT NOT NULL PRIMARY KEY,
            owner_token TEXT NOT NULL,
            owner_pid INTEGER NOT NULL,
            account_scope TEXT NOT NULL,
            pair_key TEXT NOT NULL,
            status TEXT NOT NULL,
            created_at_epoch REAL NOT NULL,
            expires_at_epoch REAL NOT NULL
        )
        """
    )
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS pk_5s_inflight_leases (
            lease_key TEXT NOT NULL PRIMARY KEY,
            owner_token TEXT NOT NULL,
            owner_pid INTEGER NOT NULL,
            account_scope TEXT NOT NULL,
            status TEXT NOT NULL,
            created_at_epoch REAL NOT NULL,
            expires_at_epoch REAL NOT NULL
        )
        """
    )


def _connect(data_dir: pathlib.Path, *, readonly: bool = False) -> sqlite3.Connection:
    p = store_path(data_dir)
    conn: sqlite3.Connection | None = None
    if readonly:
        if not p.is_file():
            raise PriorStorageError("独立初选记录库文件缺失或路径异常。")
        try:
            conn = sqlite3.connect(f"file:{p.resolve().as_posix()}?mode=ro", uri=True, timeout=10.0, isolation_level=None)
            conn.row_factory = sqlite3.Row
            conn.execute("PRAGMA busy_timeout = 5000")
            # Lightweight integrity probe so corrupt files fail closed even in read-only mode
            conn.execute("SELECT name FROM sqlite_master LIMIT 1").fetchall()
            return conn
        except (sqlite3.Error, OSError) as exc:
            if conn is not None:
                try:
                    conn.close()
                except Exception:
                    pass
            raise PriorStorageError("独立初选记录存储不可读，请检查文件权限或存储完整性。") from None
    try:
        p.parent.mkdir(parents=True, exist_ok=True)
        conn = sqlite3.connect(str(p), timeout=10.0, isolation_level=None)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA busy_timeout = 5000")
        conn.execute("PRAGMA journal_mode = DELETE")
        conn.execute("PRAGMA synchronous = FULL")
        try:
            conn.execute("BEGIN IMMEDIATE")
            _ensure_schema(conn)
            conn.execute("COMMIT")
        except sqlite3.OperationalError as op_exc:
            try:
                conn.execute("ROLLBACK")
            except Exception:
                pass
            if "duplicate column name" not in str(op_exc).lower():
                raise
        return conn
    except PriorStorageError:
        if conn is not None:
            try:
                conn.close()
            except Exception:
                pass
        raise
    except (sqlite3.Error, OSError, TimeoutError) as exc:
        if conn is not None:
            try:
                conn.close()
            except Exception:
                pass
        raise PriorStorageError("独立初选记录存储不可用，已中止且未外发模型请求。") from None


def _row_to_dict(row: sqlite3.Row | None) -> dict[str, Any] | None:
    if row is None:
        return None
    keys = set(row.keys())
    return {
        "account_scope": row["account_scope"],
        "pair_key": row["pair_key"],
        "sha_low": row["sha_low"],
        "sha_high": row["sha_high"],
        "ordered_sha_a": row["ordered_sha_a"],
        "ordered_sha_b": row["ordered_sha_b"],
        "prior_choice": row["prior_choice"],
        "picked_full_sha": row["picked_full_sha"],
        "window_label": row["window_label"],
        "source_origin": row["source_origin"],
        "blind_qualified": bool(row["blind_qualified"]),
        "exposure_state": row["exposure_state"],
        "idempotency_token": row["idempotency_token"],
        "return_ack_token": row["return_ack_token"] if "return_ack_token" in keys else None,
        "locked_at_epoch": float(row["locked_at_epoch"]),
        "locked_at_iso": row["locked_at_iso"],
        "updated_at_epoch": float(row["updated_at_epoch"]),
    }


def _record_known_outcomes_in_conn(
    conn: sqlite3.Connection,
    *,
    account_scope: str,
    ops_with_source: dict[str, str],
) -> None:
    if not ops_with_source:
        return
    now_ep = round(time.time(), 3)
    for op16, src in ops_with_source.items():
        if not op16:
            continue
        conn.execute(
            """
            INSERT OR IGNORE INTO known_clip_outcomes (
                account_scope, op16, first_seen_source, recorded_at_epoch
            ) VALUES (?, ?, ?, ?)
            """,
            (account_scope, op16, src, now_ep),
        )


def record_known_outcome(
    data_dir: pathlib.Path,
    *,
    account_scope: str,
    op16: str,
    source: str = "ledger_known_outcome",
    caller_holds_lock: bool = False,
) -> None:
    """Irrevocably persist `(account_scope, op16)` into `known_clip_outcomes` (e.g. before `move_reference`)."""
    scope = str(account_scope or "default").strip() or "default"
    op = str(op16 or "").strip().lower()
    if not op:
        return

    def _do_write() -> None:
        conn = _connect(data_dir)
        try:
            conn.execute("BEGIN IMMEDIATE")
            _record_known_outcomes_in_conn(conn, account_scope=scope, ops_with_source={op: source})
            conn.execute("COMMIT")
        except (sqlite3.Error, OSError):
            try:
                conn.execute("ROLLBACK")
            except Exception:
                pass
            raise PriorStorageError("写入已知成绩防倒填记录失败。") from None
        finally:
            conn.close()

    if caller_holds_lock:
        _do_write()
    else:
        with loop_memory.data_write_lock(data_dir):
            _do_write()


def _table_exists(conn: sqlite3.Connection, table_name: str) -> bool:
    row = conn.execute(
        "SELECT 1 FROM sqlite_master WHERE type='table' AND name = ? LIMIT 1",
        (table_name,),
    ).fetchone()
    return row is not None


def has_known_outcome_for_clips(
    data_dir: pathlib.Path,
    *,
    account_scope: str,
    op16_a: str,
    op16_b: str,
    conn: sqlite3.Connection | None = None,
) -> dict[str, Any]:
    """Check official ledger + irrevocable known_clip_outcomes table for any prior outcome or 2s PK evidence.

    CRITICAL (RC2 P0-2): Withdrawing an imported reference (`withdrawn_at` set) NEVER erases
    the fact that the user already knew/entered its outcome! Reference eligibility and prior
    blindness knowledge are strictly separated.
    """
    scope = str(account_scope or "default").strip() or "default"
    oa = str(op16_a or "").strip().lower()
    ob = str(op16_b or "").strip().lower()
    led = loop_memory.load_ledger(pathlib.Path(data_dir))
    settled_ops: dict[str, str] = {}

    for r in led.get("records") or []:
        if r.get("account_scope") != scope:
            continue
        op = str(r.get("opening_sha16") or "").strip().lower()
        if op not in (oa, ob):
            continue
        has_actual = (
            r.get("actual_pct") is not None
            or r.get("actual_5s_pct") is not None
            or r.get("early_preview_actual_pct") is not None
            or r.get("pending_unverified_actual_pct") is not None
            or r.get("status") == "settled"
            or bool(r.get("late_archive"))
            or bool(r.get("late_archives"))
        )
        if has_actual:
            settled_ops.setdefault(op, "ledger_settled_record")

    # Include BOTH active AND withdrawn imported references (withdrawal never erases knowledge!)
    for ref in led.get("imported_references") or []:
        if ref.get("account_scope") != scope:
            continue
        op = str(ref.get("opening_sha16") or "").strip().lower()
        if op in (oa, ob) and (ref.get("actual_pct") is not None or ref.get("actual_5s_pct") is not None):
            src = "withdrawn_imported_reference" if ref.get("withdrawn_at") else "imported_reference"
            settled_ops.setdefault(op, src)

    for pl in (led.get("pk_plans") or {}).values():
        if pl.get("account_scope") != scope:
            continue
        op = str(pl.get("op") or "").strip().lower()
        if op in (oa, ob) and pl.get("actual_pct") is not None:
            settled_ops.setdefault(op, "pk_plan_settled")

    # Also check irrevocable known_clip_outcomes table if DB exists or connection provided
    if conn is not None:
        if _table_exists(conn, "known_clip_outcomes"):
            for row in conn.execute(
                "SELECT op16, first_seen_source FROM known_clip_outcomes WHERE account_scope = ? AND op16 IN (?, ?)",
                (scope, oa, ob),
            ).fetchall():
                settled_ops.setdefault(str(row["op16"]).lower(), str(row["first_seen_source"]))
    elif store_path(data_dir).is_file():
        c_ro = _connect(data_dir, readonly=True)
        try:
            if _table_exists(c_ro, "known_clip_outcomes"):
                for row in c_ro.execute(
                    "SELECT op16, first_seen_source FROM known_clip_outcomes WHERE account_scope = ? AND op16 IN (?, ?)",
                    (scope, oa, ob),
                ).fetchall():
                    settled_ops.setdefault(str(row["op16"]).lower(), str(row["first_seen_source"]))
        finally:
            c_ro.close()

    existing_pk_evidence = False
    pair_set = {oa, ob}
    for ev in led.get("pk_evidence") or []:
        if ev.get("account_scope") != scope:
            continue
        e_pair = {str(ev.get("opening_a") or "").strip().lower(), str(ev.get("opening_b") or "").strip().lower()}
        if e_pair == pair_set:
            existing_pk_evidence = True
            break

    return {
        "any_clip_settled": bool(settled_ops),
        "settled_ops": sorted(settled_ops.keys()),
        "settled_sources": settled_ops,
        "existing_pk_evidence": existing_pk_evidence,
    }


def format_prior_for_orientation(
    rec: dict[str, Any] | None,
    *,
    current_full_sha_a: str,
    current_full_sha_b: str,
    reused_view: bool = False,
) -> dict[str, Any]:
    """Map stored prior (using exact full SHA) cleanly onto the current A/B slot orientation."""
    sa = str(current_full_sha_a or "").strip().lower()
    sb = str(current_full_sha_b or "").strip().lower()
    if not rec:
        return {
            "recorded": False,
            "choice_in_current_order": "skipped",
            "picked_full_sha": None,
            "blind_qualified": False,
            "source_origin": "unknown",
            "exposure_state": "unknown",
            "window": "2s",
            "reused_view": bool(reused_view),
            "locked_at_iso": None,
            "note": "本机未找到发前初选记录或暴露状态不明，不宣称真盲初选。",
        }
    choice = rec["prior_choice"]
    picked_sha = rec.get("picked_full_sha")
    mapped = choice
    if choice in ("A", "B") and picked_sha:
        if picked_sha == sa:
            mapped = "A"
        elif picked_sha == sb:
            mapped = "B"
        else:
            mapped = "unknown"
    blind_ok = bool(rec.get("blind_qualified")) and mapped in ("A", "B", "both_weak", "unsure")
    origin = rec.get("source_origin") or "unknown"
    exp = rec.get("exposure_state") or "unknown"
    if blind_ok:
        note = "已在首次向模型发送前锁定本人初选（未发送给模型）。"
    elif origin == "blocked_by_5s":
        note = "这组视频已先做过前 5 秒对比，本轮不记为 2 秒发前盲选。"
    elif origin == "blocked_by_settled":
        note = "至少一条视频在本机曾有已知实测/导入成绩（含已撤回记录），本轮不记为发前盲选。"
    elif origin == "blocked_by_existing_pk":
        note = "这组视频此前已存在 2 秒选片结果，本轮仅作复看。"
    elif mapped == "skipped":
        note = "本次未填写个人初选（已锁定为跳过，结果返回后不可倒填）。"
    else:
        note = "已记录本地选择（不宣称真盲初选）。"
    return {
        "recorded": True,
        "choice_in_current_order": mapped,
        "picked_full_sha": picked_sha,
        "blind_qualified": blind_ok,
        "source_origin": origin,
        "exposure_state": exp,
        "window": rec.get("window_label") or "2s",
        "reused_view": bool(reused_view),
        "locked_at_iso": rec.get("locked_at_iso"),
        "note": note,
    }


def inspect_2s_exposure(
    data_dir: pathlib.Path,
    *,
    account_scope: str,
    full_sha_a: str,
    full_sha_b: str,
    op16_a: str,
    op16_b: str,
) -> dict[str, Any]:
    """Read-only exposure inspection for dry_run preview (ZERO writes!)."""
    scope = str(account_scope or "default").strip() or "default"
    pair_key, _, _ = pair_key_for_shas(scope, full_sha_a, full_sha_b)
    existing_rec = None
    seen_5s = False
    p = store_path(data_dir)
    if p.exists() and not p.is_file():
        raise PriorStorageError("独立初选记录库路径异常（非有效文件）。")
    conn = _connect(data_dir, readonly=True) if p.is_file() else None
    try:
        ledger_check = has_known_outcome_for_clips(
            data_dir, account_scope=scope, op16_a=op16_a, op16_b=op16_b, conn=conn
        )
        if conn is not None:
            if _table_exists(conn, "pk_pair_priors"):
                row = conn.execute(
                    "SELECT * FROM pk_pair_priors WHERE account_scope = ? AND pair_key = ?",
                    (scope, pair_key),
                ).fetchone()
                existing_rec = _row_to_dict(row)
            if _table_exists(conn, "pk_5s_exposures"):
                row5 = conn.execute(
                    "SELECT 1 FROM pk_5s_exposures WHERE account_scope = ? AND pair_key_2s = ? LIMIT 1",
                    (scope, pair_key),
                ).fetchone()
                seen_5s = row5 is not None
    finally:
        if conn is not None:
            conn.close()

    reasons: list[str] = []
    if existing_rec is not None:
        reasons.append("existing_prior_lock")
    if seen_5s:
        reasons.append("seen_via_5s_pk")
    if ledger_check["any_clip_settled"]:
        reasons.append("clip_has_known_outcome")
    if ledger_check["existing_pk_evidence"]:
        reasons.append("existing_2s_pk_evidence")

    already_exposed = bool(reasons)
    return {
        "eligible_for_blind_prior": not already_exposed,
        "already_exposed": already_exposed,
        "reasons": reasons,
        "locked_prior": (
            format_prior_for_orientation(
                existing_rec,
                current_full_sha_a=full_sha_a,
                current_full_sha_b=full_sha_b,
                reused_view=True,
            )
            if existing_rec
            else None
        ),
    }


def _semantic_matches(existing: dict[str, Any], *, req_choice: str, req_picked_sha: str | None) -> bool:
    ex_choice = existing["prior_choice"]
    if ex_choice in ("A", "B") and req_choice in ("A", "B"):
        return bool(existing.get("picked_full_sha") and existing.get("picked_full_sha") == req_picked_sha)
    return ex_choice == req_choice


def acquire_or_verify_2s_prior(
    data_dir: pathlib.Path,
    *,
    account_scope: str,
    full_sha_a: str,
    full_sha_b: str,
    op16_a: str,
    op16_b: str,
    human_prior_raw: Any,
    preview_token: str,
) -> dict[str, Any]:
    """Atomically lock or verify 2s PK human prior BEFORE cache check or outbound API call.

    - Serializes cross-process & cross-thread with ledger writers via `loop_memory.data_write_lock`
      AND SQLite `BEGIN IMMEDIATE`, re-checking known outcomes INSIDE the transaction!
    - Preview / cancel must NEVER call this function.
    - Storage failure raises `PriorStorageError` (fail closed, 0 outbound calls).
    """
    scope = str(account_scope or "default").strip() or "default"
    if human_prior_raw is not None:
        if not isinstance(human_prior_raw, str) or human_prior_raw.strip() not in VALID_PRIOR_CHOICES:
            raise PriorValidationError("个人初选只允许选择：A、B、both_weak、unsure 或 skipped。")
        hp = human_prior_raw.strip()
    else:
        hp = None

    sa = _norm_sha64(full_sha_a, "full_sha_a")
    sb = _norm_sha64(full_sha_b, "full_sha_b")
    pair_key, sha_low, sha_high = pair_key_for_shas(scope, sa, sb)
    req_choice = hp if hp is not None else "skipped"
    req_picked_sha = sa if req_choice == "A" else (sb if req_choice == "B" else None)
    tok = str(preview_token or "").strip()

    try:
        lock_ctx = loop_memory.data_write_lock(data_dir)
    except OSError as exc:
        raise PriorStorageError("独立初选写锁不可用，已中止且未外发模型请求。") from None

    try:
        with lock_ctx:
            conn = _connect(data_dir)
            try:
                conn.execute("BEGIN IMMEDIATE")
                # Re-verify ledger + known outcomes INSIDE both data_write_lock AND SQLite BEGIN IMMEDIATE!
                ledger_check = has_known_outcome_for_clips(
                    data_dir, account_scope=scope, op16_a=op16_a, op16_b=op16_b, conn=conn
                )
                if ledger_check["settled_sources"]:
                    _record_known_outcomes_in_conn(
                        conn, account_scope=scope, ops_with_source=ledger_check["settled_sources"]
                    )
                row = conn.execute(
                    "SELECT * FROM pk_pair_priors WHERE account_scope = ? AND pair_key = ?",
                    (scope, pair_key),
                ).fetchone()
                existing = _row_to_dict(row)
                row5 = conn.execute(
                    "SELECT 1 FROM pk_5s_exposures WHERE account_scope = ? AND pair_key_2s = ? LIMIT 1",
                    (scope, pair_key),
                ).fetchone()
                seen_5s = row5 is not None

                if existing is not None:
                    conn.execute("COMMIT")
                    if hp is None:
                        return {
                            "record": existing,
                            "created": False,
                            "reused_view": True,
                            "summary": format_prior_for_orientation(
                                existing, current_full_sha_a=sa, current_full_sha_b=sb, reused_view=True
                            ),
                        }
                    same_sem = _semantic_matches(existing, req_choice=req_choice, req_picked_sha=req_picked_sha)
                    same_tok = bool(tok and existing.get("idempotency_token") and tok == existing.get("idempotency_token"))
                    if same_sem and (same_tok or req_choice == "skipped"):
                        return {
                            "record": existing,
                            "created": False,
                            "reused_view": not same_tok,
                            "summary": format_prior_for_orientation(
                                existing, current_full_sha_a=sa, current_full_sha_b=sb, reused_view=(not same_tok)
                            ),
                        }
                    raise PriorConflictError(
                        "这组视频已在本机锁定过发前初选或已发起过比较，不能覆盖或倒填初选（本次未外发请求）。",
                        code="pk_prior_conflict",
                        existing=format_prior_for_orientation(
                            existing, current_full_sha_a=sa, current_full_sha_b=sb, reused_view=True
                        ),
                    )

                blocker_origin = None
                blocker_msg = ""
                if seen_5s:
                    blocker_origin = "blocked_by_5s"
                    blocker_msg = "这组视频已先做过 0–5 秒比较，不能再倒填前 2 秒发前初选（本次未外发请求）。"
                elif ledger_check["any_clip_settled"]:
                    blocker_origin = "blocked_by_settled"
                    blocker_msg = "至少一条视频在本机曾有已知实测或导入成绩（含已撤回记录），不能再记录为发前盲选（本次未外发请求）。"
                elif ledger_check["existing_pk_evidence"]:
                    blocker_origin = "blocked_by_existing_pk"
                    blocker_msg = "这组视频此前已出过 2 秒选片结果，不能事后补填发前初选（本次未外发请求）。"

                if blocker_origin is not None and hp in _EXPLICIT_BLIND_CHOICES:
                    # Commit any discovered known_clip_outcomes flags before raising 409!
                    conn.execute("COMMIT")
                    raise PriorConflictError(blocker_msg, code="pk_prior_backfill_blocked")

                now_ep = round(time.time(), 3)
                now_iso = _epoch_to_iso(now_ep)
                if blocker_origin is not None:
                    final_choice = "skipped"
                    final_picked = None
                    origin = blocker_origin
                    blind_q = 0
                else:
                    final_choice = req_choice
                    final_picked = req_picked_sha
                    origin = "user_pre_ai" if hp is not None else "legacy_omitted"
                    blind_q = 1 if (hp in _EXPLICIT_BLIND_CHOICES) else 0

                conn.execute(
                    """
                    INSERT INTO pk_pair_priors (
                        account_scope, pair_key, sha_low, sha_high,
                        ordered_sha_a, ordered_sha_b, prior_choice, picked_full_sha,
                        window_label, source_origin, blind_qualified, exposure_state,
                        idempotency_token, return_ack_token, locked_at_epoch, locked_at_iso, updated_at_epoch
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, '2s', ?, ?, 'requested', ?, NULL, ?, ?, ?)
                    """,
                    (
                        scope, pair_key, sha_low, sha_high,
                        sa, sb, final_choice, final_picked,
                        origin, blind_q, tok, now_ep, now_iso, now_ep,
                    ),
                )
                new_row = conn.execute(
                    "SELECT * FROM pk_pair_priors WHERE account_scope = ? AND pair_key = ?",
                    (scope, pair_key),
                ).fetchone()
                conn.execute("COMMIT")
                rec_dict = _row_to_dict(new_row)
                return {
                    "record": rec_dict,
                    "created": True,
                    "reused_view": False,
                    "summary": format_prior_for_orientation(
                        rec_dict, current_full_sha_a=sa, current_full_sha_b=sb, reused_view=False
                    ),
                }
            except (PriorConflictError, PriorValidationError):
                raise
            except (sqlite3.Error, OSError) as exc:
                try:
                    conn.execute("ROLLBACK")
                except Exception:
                    pass
                raise PriorStorageError("写入独立初选锁失败，已中止且未外发模型请求。") from None
            finally:
                conn.close()
    except (PriorConflictError, PriorValidationError, PriorStorageError):
        raise
    except (OSError, TimeoutError):
        raise PriorStorageError("获取独立初选写锁失败，已中止且未外发模型请求。") from None


def claim_2s_inflight_lease(
    data_dir: pathlib.Path,
    *,
    lease_key: str,
    owner_token: str,
    account_scope: str,
    pair_key: str,
    ttl_sec: float = 300.0,
) -> dict[str, Any]:
    """Cross-process atomic claim for 2s PK upstream execution ownership."""
    scope = str(account_scope or "default").strip() or "default"
    now_ep = round(time.time(), 3)
    exp_ep = round(now_ep + float(ttl_sec), 3)
    try:
        with loop_memory.data_write_lock(data_dir):
            conn = _connect(data_dir)
            try:
                conn.execute("BEGIN IMMEDIATE")
                row = conn.execute(
                    "SELECT * FROM pk_2s_inflight_leases WHERE lease_key = ?",
                    (lease_key,),
                ).fetchone()
                if row is not None and row["status"] == "running" and float(row["expires_at_epoch"]) > now_ep:
                    conn.execute("COMMIT")
                    return {
                        "role": "waiter",
                        "lease_key": lease_key,
                        "owner_token": row["owner_token"],
                        "owner_pid": int(row["owner_pid"]),
                    }
                conn.execute(
                    """
                    INSERT OR REPLACE INTO pk_2s_inflight_leases (
                        lease_key, owner_token, owner_pid, account_scope, pair_key,
                        status, created_at_epoch, expires_at_epoch
                    ) VALUES (?, ?, ?, ?, ?, 'running', ?, ?)
                    """,
                    (lease_key, owner_token, os.getpid(), scope, pair_key, now_ep, exp_ep),
                )
                conn.execute("COMMIT")
                return {
                    "role": "owner",
                    "lease_key": lease_key,
                    "owner_token": owner_token,
                    "owner_pid": os.getpid(),
                }
            except (sqlite3.Error, OSError) as exc:
                try:
                    conn.execute("ROLLBACK")
                except Exception:
                    pass
                raise PriorStorageError("跨实例并发执行锁不可用，已中止且未外发模型请求。") from None
            finally:
                conn.close()
    except PriorStorageError:
        raise
    except (OSError, TimeoutError):
        raise PriorStorageError("获取跨实例并发执行锁失败，已中止且未外发模型请求。") from None


def check_2s_inflight_lease(data_dir: pathlib.Path, *, lease_key: str) -> dict[str, Any]:
    if not store_path(data_dir).is_file():
        return {"running": False, "status": "missing"}
    conn = _connect(data_dir, readonly=True)
    try:
        if not _table_exists(conn, "pk_2s_inflight_leases"):
            return {"running": False, "status": "missing"}
        row = conn.execute(
            "SELECT status, owner_token, expires_at_epoch FROM pk_2s_inflight_leases WHERE lease_key = ?",
            (lease_key,),
        ).fetchone()
        if row is None:
            return {"running": False, "status": "missing"}
        now_ep = time.time()
        running = (row["status"] == "running" and float(row["expires_at_epoch"]) > now_ep)
        return {"running": running, "status": row["status"], "owner_token": row["owner_token"]}
    finally:
        conn.close()


def lease_key_for_5s_pk(
    *,
    account_scope: str,
    track: str,
    provider: str,
    model: str,
    endpoint: str,
    modality: str,
    sent_sha_a: str,
    sent_sha_b: str,
) -> str:
    scope = str(account_scope or "default").strip() or "default"
    pair = sorted((str(sent_sha_a or "").strip().lower(), str(sent_sha_b or "").strip().lower()))
    raw = json.dumps(
        ["pk-5s-lease-v1", scope, str(track or "other"), str(provider), str(model), str(endpoint), str(modality), pair[0], pair[1]],
        ensure_ascii=False,
        separators=(",", ":"),
    ).encode("utf-8")
    return hashlib.sha256(raw).hexdigest()


def claim_5s_inflight_lease(
    data_dir: pathlib.Path,
    *,
    lease_key: str,
    owner_token: str,
    account_scope: str,
    ttl_sec: float = 300.0,
) -> dict[str, Any]:
    """Cross-process atomic execution mutex for 5s PK (prevents multi-process double billing)."""
    scope = str(account_scope or "default").strip() or "default"
    now_ep = round(time.time(), 3)
    exp_ep = round(now_ep + float(ttl_sec), 3)
    try:
        with loop_memory.data_write_lock(data_dir):
            conn = _connect(data_dir)
            try:
                conn.execute("BEGIN IMMEDIATE")
                row = conn.execute(
                    "SELECT * FROM pk_5s_inflight_leases WHERE lease_key = ?",
                    (lease_key,),
                ).fetchone()
                if row is not None and row["status"] == "running" and float(row["expires_at_epoch"]) > now_ep:
                    conn.execute("COMMIT")
                    return {"role": "busy", "lease_key": lease_key, "owner_token": row["owner_token"]}
                conn.execute(
                    """
                    INSERT OR REPLACE INTO pk_5s_inflight_leases (
                        lease_key, owner_token, owner_pid, account_scope,
                        status, created_at_epoch, expires_at_epoch
                    ) VALUES (?, ?, ?, ?, 'running', ?, ?)
                    """,
                    (lease_key, owner_token, os.getpid(), scope, now_ep, exp_ep),
                )
                conn.execute("COMMIT")
                return {"role": "owner", "lease_key": lease_key, "owner_token": owner_token}
            except (sqlite3.Error, OSError) as exc:
                try:
                    conn.execute("ROLLBACK")
                except Exception:
                    pass
                raise PriorStorageError("前 5 秒跨实例并发锁不可用，已中止且未外发模型请求。") from None
            finally:
                conn.close()
    except PriorStorageError:
        raise
    except (OSError, TimeoutError):
        raise PriorStorageError("获取前 5 秒跨实例并发锁失败，已中止且未外发模型请求。") from None


def release_5s_inflight_lease(
    data_dir: pathlib.Path,
    *,
    lease_key: str,
    owner_token: str,
    status: str = "completed",
) -> bool:
    st = status if status in ("completed", "failed") else "failed"
    try:
        with loop_memory.data_write_lock(data_dir):
            if not store_path(data_dir).is_file():
                return False
            conn = _connect(data_dir)
            try:
                conn.execute("BEGIN IMMEDIATE")
                cur = conn.execute(
                    "UPDATE pk_5s_inflight_leases SET status = ?, expires_at_epoch = ? WHERE lease_key = ? AND owner_token = ?",
                    (st, round(time.time(), 3), lease_key, owner_token),
                )
                conn.execute("COMMIT")
                return cur.rowcount > 0
            except (sqlite3.Error, OSError):
                try:
                    conn.execute("ROLLBACK")
                except Exception:
                    pass
                return False
            finally:
                conn.close()
    except Exception:
        return False


def release_2s_inflight_lease(
    data_dir: pathlib.Path,
    *,
    lease_key: str,
    owner_token: str,
    status: str = "completed",
) -> bool:
    st = status if status in ("completed", "failed") else "failed"
    try:
        with loop_memory.data_write_lock(data_dir):
            if not store_path(data_dir).is_file():
                return False
            conn = _connect(data_dir)
            try:
                conn.execute("BEGIN IMMEDIATE")
                cur = conn.execute(
                    "UPDATE pk_2s_inflight_leases SET status = ?, expires_at_epoch = ? WHERE lease_key = ? AND owner_token = ?",
                    (st, round(time.time(), 3), lease_key, owner_token),
                )
                conn.execute("COMMIT")
                return cur.rowcount > 0
            except (sqlite3.Error, OSError):
                try:
                    conn.execute("ROLLBACK")
                except Exception:
                    pass
                return False
            finally:
                conn.close()
    except Exception:
        return False


def get_2s_prior_state(
    data_dir: pathlib.Path,
    *,
    account_scope: str,
    full_sha_a: str,
    full_sha_b: str,
) -> dict[str, Any] | None:
    """Read-only lookup for current `exposure_state` & `return_ack_token` of a 2s PK pair."""
    scope = str(account_scope or "default").strip() or "default"
    try:
        pair_key, _, _ = pair_key_for_shas(scope, full_sha_a, full_sha_b)
    except PriorValidationError:
        return None
    if not store_path(data_dir).is_file():
        return None
    try:
        conn = _connect(data_dir, readonly=True)
    except PriorStorageError:
        return None
    try:
        if not _table_exists(conn, "pk_pair_priors"):
            return None
        row = conn.execute(
            "SELECT exposure_state, return_ack_token FROM pk_pair_priors WHERE account_scope = ? AND pair_key = ?",
            (scope, pair_key),
        ).fetchone()
        if row is None:
            return None
        return {
            "exposure_state": str(row["exposure_state"] or ""),
            "return_ack_token": str(row["return_ack_token"]) if row["return_ack_token"] else None,
        }
    finally:
        conn.close()


def get_2s_return_ack_token(
    data_dir: pathlib.Path,
    *,
    account_scope: str,
    full_sha_a: str,
    full_sha_b: str,
) -> str | None:
    st = get_2s_prior_state(data_dir, account_scope=account_scope, full_sha_a=full_sha_a, full_sha_b=full_sha_b)
    return st.get("return_ack_token") if st else None


def update_2s_exposure_state(
    data_dir: pathlib.Path,
    *,
    account_scope: str,
    full_sha_a: str,
    full_sha_b: str,
    state: str,
    return_ack_token: str | None = None,
    require_ack_token: str | None = None,
    raise_on_storage_error: bool = False,
) -> dict[str, Any]:
    """Transition 2s prior exposure state cleanly.

    - Transitioning to `displayed` STRICTLY requires `require_ack_token` matching the stored
      `return_ack_token` AND current state in `('returned', 'displayed')`.
    - Repeated identical `displayed` acks with the matching token are idempotent (`ok=True, already_displayed=True`).
    - `technical_failed` or `requested` can NEVER transition to `displayed`.
    """
    if state not in ("requested", "returned", "displayed", "technical_failed"):
        return {"ok": False, "updated": False, "already_displayed": False, "reason": "invalid_state"}
    scope = str(account_scope or "default").strip() or "default"
    pair_key, _, _ = pair_key_for_shas(scope, full_sha_a, full_sha_b)
    p = store_path(data_dir)
    if not p.is_file():
        if raise_on_storage_error:
            raise PriorStorageError("独立初选记录库文件缺失或路径异常。")
        return {"ok": False, "updated": False, "already_displayed": False, "reason": "store_missing"}

    try:
        with loop_memory.data_write_lock(data_dir):
            conn = _connect(data_dir)
            try:
                conn.execute("BEGIN IMMEDIATE")
                row = conn.execute(
                    "SELECT exposure_state, return_ack_token FROM pk_pair_priors WHERE account_scope = ? AND pair_key = ?",
                    (scope, pair_key),
                ).fetchone()
                if row is None:
                    conn.execute("COMMIT")
                    return {"ok": False, "updated": False, "already_displayed": False, "reason": "row_not_found"}

                cur_state = str(row["exposure_state"] or "")
                cur_tok = str(row["return_ack_token"] or "")
                now_ep = round(time.time(), 3)

                if state == "displayed":
                    req_tok = str(require_ack_token or "").strip()
                    if not req_tok or not cur_tok or not secrets.compare_digest(req_tok, cur_tok):
                        conn.execute("COMMIT")
                        return {"ok": False, "updated": False, "already_displayed": False, "reason": "display_token_mismatch"}
                    if cur_state == "displayed":
                        conn.execute("COMMIT")
                        return {"ok": True, "updated": False, "already_displayed": True, "reason": "already_displayed"}
                    if cur_state != "returned":
                        conn.execute("COMMIT")
                        return {"ok": False, "updated": False, "already_displayed": False, "reason": f"invalid_transition_from_{cur_state}"}
                    cur = conn.execute(
                        "UPDATE pk_pair_priors SET exposure_state = 'displayed', updated_at_epoch = ? WHERE account_scope = ? AND pair_key = ? AND exposure_state = 'returned' AND return_ack_token = ?",
                        (now_ep, scope, pair_key, req_tok),
                    )
                    conn.execute("COMMIT")
                    return {"ok": cur.rowcount > 0, "updated": cur.rowcount > 0, "already_displayed": False, "reason": "ok"}

                if state == "returned":
                    # Monotonic: NEVER regress an already 'displayed' row back to 'returned' or lose its ack token!
                    if cur_state == "displayed":
                        kept_tok = cur_tok or str(return_ack_token or "").strip() or secrets.token_hex(16)
                        if not cur_tok:
                            conn.execute(
                                "UPDATE pk_pair_priors SET return_ack_token = ?, updated_at_epoch = ? WHERE account_scope = ? AND pair_key = ? AND exposure_state = 'displayed'",
                                (kept_tok, now_ep, scope, pair_key),
                            )
                        conn.execute("COMMIT")
                        return {
                            "ok": True,
                            "updated": False,
                            "already_displayed": True,
                            "exposure_state": "displayed",
                            "return_ack_token": kept_tok,
                            "reason": "already_displayed",
                        }
                    new_tok = str(return_ack_token or "").strip() or secrets.token_hex(16)
                    cur = conn.execute(
                        "UPDATE pk_pair_priors SET exposure_state = 'returned', return_ack_token = ?, updated_at_epoch = ? WHERE account_scope = ? AND pair_key = ? AND exposure_state != 'displayed'",
                        (new_tok, now_ep, scope, pair_key),
                    )
                    conn.execute("COMMIT")
                    return {
                        "ok": cur.rowcount > 0,
                        "updated": cur.rowcount > 0,
                        "already_displayed": False,
                        "exposure_state": "returned" if cur.rowcount > 0 else cur_state,
                        "return_ack_token": new_tok if cur.rowcount > 0 else None,
                        "reason": "ok" if cur.rowcount > 0 else "row_not_found",
                    }

                # Monotonic: NEVER downgrade an already 'returned' or 'displayed' pair back to 'technical_failed' or 'requested'
                # (e.g. a subsequent cross-track attempt timing out or direct storage call must NOT erase prior display/token!).
                if cur_state in ("returned", "displayed"):
                    conn.execute("COMMIT")
                    return {
                        "ok": True,
                        "updated": False,
                        "already_displayed": (cur_state == "displayed"),
                        "exposure_state": cur_state,
                        "return_ack_token": cur_tok or None,
                        "reason": f"preserved_{cur_state}",
                    }
                if state == "technical_failed":
                    cur = conn.execute(
                        "UPDATE pk_pair_priors SET exposure_state = 'technical_failed', return_ack_token = NULL, updated_at_epoch = ? WHERE account_scope = ? AND pair_key = ? AND exposure_state NOT IN ('returned', 'displayed')",
                        (now_ep, scope, pair_key),
                    )
                else:
                    cur = conn.execute(
                        "UPDATE pk_pair_priors SET exposure_state = ?, updated_at_epoch = ? WHERE account_scope = ? AND pair_key = ? AND exposure_state NOT IN ('returned', 'displayed')",
                        (state, now_ep, scope, pair_key),
                    )
                conn.execute("COMMIT")
                return {
                    "ok": cur.rowcount > 0,
                    "updated": cur.rowcount > 0,
                    "already_displayed": False,
                    "exposure_state": state if cur.rowcount > 0 else cur_state,
                    "reason": "ok" if cur.rowcount > 0 else "row_not_found",
                }
            except (sqlite3.Error, OSError):
                try:
                    conn.execute("ROLLBACK")
                except Exception:
                    pass
                if raise_on_storage_error:
                    raise PriorStorageError("更新独立初选状态失败，请检查存储状态后重试。") from None
                return {"ok": False, "updated": False, "already_displayed": False, "reason": "storage_error"}
            finally:
                conn.close()
    except PriorStorageError:
        if raise_on_storage_error:
            raise
        return {"ok": False, "updated": False, "already_displayed": False, "reason": "storage_error"}
    except (OSError, TimeoutError):
        if raise_on_storage_error:
            raise PriorStorageError("更新独立初选状态获取写锁失败，请稍后重试。") from None
        return {"ok": False, "updated": False, "already_displayed": False, "reason": "storage_lock_error"}


def record_5s_exposure(
    data_dir: pathlib.Path,
    *,
    account_scope: str,
    full_sha_2s_a: str,
    full_sha_2s_b: str,
    full_sha_5s_a: str,
    full_sha_5s_b: str,
    state: str = "requested",
    request_token: str | None = None,
    require_existing: bool = False,
) -> dict[str, Any]:
    """Record an independent 5s PK exposure row keyed by `(account_scope, sha_5s_low, sha_5s_high, request_token)`.

    - ALWAYS persists to SQLite even when `full_sha_2s_a == full_sha_2s_b` (`pair_key_2s = NULL`),
      so unwritable storage fails closed (HTTP 503, 0 outbound calls) on ALL valid 5s pairs!
    - Distinct 5s versions sharing the same 2s pair get independent rows and NEVER overwrite
      each other's `exposure_state`!
    - When `require_existing=True` (post-send state transition), missing DB or missing pre-send
      row raises `PriorStorageError` instead of silently recreating a brand-new SQLite file!
    """
    scope = str(account_scope or "default").strip() or "default"
    sa2 = str(full_sha_2s_a or "").strip().lower()
    sb2 = str(full_sha_2s_b or "").strip().lower()
    s5a = _norm_sha64(full_sha_5s_a, "full_sha_5s_a")
    s5b = _norm_sha64(full_sha_5s_b, "full_sha_5s_b")
    sha5_low, sha5_high = (s5a, s5b) if s5a < s5b else (s5b, s5a)

    pair_key_2s: str | None = None
    sha2_low: str | None = None
    sha2_high: str | None = None
    if _SHA64_RE.match(sa2) and _SHA64_RE.match(sb2) and sa2 != sb2:
        pair_key_2s, sha2_low, sha2_high = pair_key_for_shas(scope, sa2, sb2)
    elif _SHA64_RE.match(sa2) and _SHA64_RE.match(sb2):
        sha2_low, sha2_high = sa2, sb2

    req_tok = str(request_token or "").strip() or "v1"
    exp_id = hashlib.sha256(
        json.dumps(["pk-5s-exp-v2", scope, sha5_low, sha5_high, req_tok], separators=(",", ":")).encode("utf-8")
    ).hexdigest()[:32]
    now_ep = round(time.time(), 3)

    if require_existing and not store_path(data_dir).is_file():
        raise PriorStorageError("5 秒暴露留痕库文件在请求期间已缺失或被移除。")

    try:
        with loop_memory.data_write_lock(data_dir):
            if require_existing and not store_path(data_dir).is_file():
                raise PriorStorageError("5 秒暴露留痕库文件在请求期间已缺失或被移除。")
            conn = _connect(data_dir)
            try:
                conn.execute("BEGIN IMMEDIATE")
                if require_existing:
                    cur = conn.execute(
                        "UPDATE pk_5s_exposures SET exposure_state = ?, updated_at_epoch = ? WHERE exposure_id = ?",
                        (state, now_ep, exp_id),
                    )
                    conn.execute("COMMIT")
                    if cur.rowcount <= 0:
                        raise PriorStorageError("未找到对应的 5 秒发前暴露留痕记录，无法更新状态。")
                else:
                    conn.execute(
                        """
                        INSERT INTO pk_5s_exposures (
                            exposure_id, account_scope, pair_key_2s, sha_2s_low, sha_2s_high,
                            sha_5s_low, sha_5s_high, request_token, requested_at_epoch, updated_at_epoch, exposure_state
                        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                        ON CONFLICT(exposure_id) DO UPDATE SET
                            exposure_state = excluded.exposure_state,
                            updated_at_epoch = excluded.updated_at_epoch
                        """,
                        (
                            exp_id, scope, pair_key_2s, sha2_low, sha2_high,
                            sha5_low, sha5_high, req_tok, now_ep, now_ep, state,
                        ),
                    )
                    conn.execute("COMMIT")
                return {
                    "exposure_id": exp_id,
                    "linked_2s_pair": pair_key_2s is not None,
                    "pair_key_2s": pair_key_2s,
                    "state": state,
                }
            except PriorStorageError:
                raise
            except (sqlite3.Error, OSError) as exc:
                try:
                    conn.execute("ROLLBACK")
                except Exception:
                    pass
                raise PriorStorageError("写入 5 秒暴露留痕失败，已中止且未外发模型请求。") from None
            finally:
                conn.close()
    except PriorStorageError:
        raise
    except (OSError, TimeoutError):
        raise PriorStorageError("写入 5 秒暴露留痕获取写锁失败，已中止且未外发模型请求。") from None
