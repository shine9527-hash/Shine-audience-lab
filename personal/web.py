"""Mounted behind the parent app's loopback, Host, Origin, CSRF and size checks."""
from __future__ import annotations

import base64
import hashlib
import importlib.util
import json
import math
import os
from pathlib import Path
import re
import secrets
import tempfile
import threading
import time

from . import batch as b
from . import intake
from . import feedback, calibrate
from . import track as t
from . import mm_engine
from . import loop_memory
from . import pk_prior
from . import pk_fact_verify
from . import script_lab
from . import jev_xray

lock = threading.Lock()
_MAX_JSON_PLAN = 16 * 1024 * 1024  # 16 MiB (handles base64 XLSX/CSV cleanly)
_PLAN_TTL_S = 7200.0
_DETAIL_TABLE_RE = re.compile(r"^内容吸引力数据(?:\s*\(\d+\))?\.xlsx$", re.I)


class _HttpError(Exception):
    def __init__(self, code: int, message: str, *, err_code: str = "", extra: dict | None = None):
        super().__init__(message)
        self.code = code
        self.message = message
        self.err_code = err_code
        self.extra = extra or {}


def _has_mod(name: str) -> bool:
    try:
        return bool(importlib.util.find_spec(name))
    except (ImportError, ValueError):
        return False


def _hydrate_pk_fact_verification_status(payload: dict) -> dict:
    """Attach explicit `fact_verification_status` across all PK live & replay routes."""
    fv_obj = payload.get("fact_verification")
    if isinstance(fv_obj, dict) and fv_obj.get("schema"):
        payload["fact_verification_status"] = "verified_post_watch"
    else:
        payload["fact_verification_status"] = "not_available_legacy"
    return payload


def _ht_cache_path() -> Path:
    return Path(t.DATA) / "history_trained_vec_cache.json"


def _ht_cache_key(
    *,
    account_scope: str,
    track: str,
    tier: str,
    model_id: str,
    modality: str,
    source_has_audio: bool,
    opening_sha16: str,
) -> str:
    raw = json.dumps(
        [account_scope, track, tier, model_id, modality, bool(source_has_audio), opening_sha16.lower()],
        ensure_ascii=False,
        separators=(",", ":"),
    ).encode("utf-8")
    return hashlib.sha256(raw).hexdigest()[:24]


def _load_ht_cached_feature(cache_key: str) -> dict | None:
    """Strictly isolated non-official 18D feature cache for `history_trained` previews.
    NEVER stored inside `loop_experience_ledger.json` and NEVER treated as a 24h official ticket.
    """
    p = _ht_cache_path()
    if not p.is_file():
        return None
    try:
        doc = json.loads(p.read_text(encoding="utf-8"))
        entries = doc.get("entries") if isinstance(doc, dict) else None
        rec = entries.get(cache_key) if isinstance(entries, dict) else None
        if isinstance(rec, dict) and isinstance(rec.get("vec"), list) and len(rec["vec"]) == 18:
            return rec
    except Exception:
        return None
    return None


def _save_ht_cached_feature(cache_key: str, item: dict) -> None:
    p = _ht_cache_path()
    p.parent.mkdir(parents=True, exist_ok=True)
    doc = {"schema": "shine-history-trained-vec-cache-v1", "entries": {}}
    if p.is_file():
        try:
            old = json.loads(p.read_text(encoding="utf-8"))
            if isinstance(old, dict) and isinstance(old.get("entries"), dict):
                doc["entries"] = old["entries"]
        except Exception:
            pass
    doc["entries"][cache_key] = item
    # Keep cache bounded cleanly to 512 most recent clips
    if len(doc["entries"]) > 512:
        keys = sorted(doc["entries"].keys(), key=lambda k: float((doc["entries"][k] or {}).get("cached_at_epoch") or 0.0))
        for k in keys[:-512]:
            doc["entries"].pop(k, None)
    tmp = p.with_suffix(".tmp.json")
    tmp.write_text(json.dumps(doc, ensure_ascii=False, indent=2), encoding="utf-8")
    tmp.replace(p)


def _session_gemini_key(h) -> str | None:
    """Read Gemini key from parent Room HTTPServer's RAM-only key store without touching os.environ."""
    srv = getattr(h, "server", None)
    store = getattr(srv, "_session_keys", None)
    klock = getattr(srv, "_key_lock", None)
    if not isinstance(store, dict):
        return None
    if klock is not None:
        with klock:
            val = store.get("gemini")
    else:
        val = store.get("gemini")
    return val if isinstance(val, str) and val.strip() else None


def _state(h) -> dict:
    srv = getattr(h, "server", None)
    st = getattr(srv, "_personal_state", None)
    if st is None:
        st = {
            "scan_roots": {},
            "plans": {},
            "active_plan_id": None,
            "batches": {},
        }
        srv._personal_state = st
    return st


def _register_scan_root(h, root: Path) -> str:
    roots = _state(h)["scan_roots"]
    tok = secrets.token_hex(16)
    roots[tok] = root
    while len(roots) > 8:
        roots.pop(next(iter(roots)))
    return tok


def _invalidate_active_state(st: dict, reason: str) -> bool:
    """Immediately invalidate active plan(s) and revoke active batch consent(s) on server (52-C/52-D)."""
    # Also invalidate requests still parsing a table outside the lock.
    st["revision"] = st.get("revision", 0) + 1
    changed = False
    if st.get("active_plan_id") is not None:
        st["active_plan_id"] = None
        changed = True
    for p in st["plans"].values():
        if p.get("status") == "active":
            p["status"] = "invalidated"
            p["invalidated_reason"] = reason
            changed = True
    for bt in st["batches"].values():
        if bt.get("status") == "active":
            bt["status"] = "revoked"
            bt["revoked_reason"] = reason
            changed = True
    return changed


def _begin_plan(h, reason: str) -> int:
    st = _state(h)
    _invalidate_active_state(st, reason)
    return st["revision"]


def _current_plan_request(h, revision: int) -> None:
    if _state(h).get("revision") != revision:
        raise _HttpError(409, "表格或目录已切换，旧预检结果已忽略", err_code="plan_invalidated")


def _prune_old(mapping: dict, limit: int = 16) -> None:
    while len(mapping) > limit:
        mapping.pop(next(iter(mapping)))


def _register_plan(
    h,
    plan: dict,
    *,
    source: str,
    table_name: str,
    table_sha: str,
    scan_token: str | None = None,
    root_dir: Path | None = None,
) -> tuple[str | None, str | None, bool]:
    """Store server-side plan only when ok_to_build is True; always invalidates prior plans/batches first."""
    st = _state(h)
    prev_invalidated = _invalidate_active_state(st, "superseded_by_new_plan")
    if not plan.get("ok_to_build"):
        return None, None, prev_invalidated

    ok_rows = [
        {
            "order_index": idx,
            "rel": str(r["video_rel"]),
            "client_rel": str(r.get("client_rel") or r["video_rel"]),
            "actual_pct": float(r["actual_pct"]),
            "expected_sha256": r.get("expected_sha256"),
        }
        for idx, r in enumerate(plan.get("rows") or [])
        if r.get("status") == "ok" and r.get("include")
    ]
    if not (5 <= len(ok_rows) <= 120):
        return None, None, prev_invalidated

    digest_payload = {
        "source": source,
        "table_sha": table_sha,
        "excluded_rows": plan.get("excluded_rows", []),
        "unit": plan.get("unit"),
        "table_name": table_name,
        "selected_sheet": plan.get("selected_sheet"),
        "rows": ok_rows,
    }
    plan_sha = hashlib.sha256(
        json.dumps(digest_payload, sort_keys=True, ensure_ascii=False, separators=(",", ":")).encode("utf8")
    ).hexdigest()
    plan_id = secrets.token_hex(16)
    now = time.time()
    st["plans"][plan_id] = {
        "plan_id": plan_id,
        "plan_sha": plan_sha,
        "source": source,
        "scan_token": scan_token,
        "root_dir": root_dir,
        "table_name": table_name,
        "selected_sheet": plan.get("selected_sheet"),
        "rows": ok_rows,
        "by_rel": {r["rel"]: r for r in ok_rows},
        "by_client_rel": {r["client_rel"]: r for r in ok_rows},
        "status": "active",
        "created_at": now,
        "expires_at": now + _PLAN_TTL_S,
    }
    st["active_plan_id"] = plan_id
    _prune_old(st["plans"], 16)
    return plan_id, plan_sha, prev_invalidated


def _require_active_plan(st: dict, plan_id: str) -> dict:
    if not plan_id:
        raise ValueError("缺少导入计划编号，请先完成表格与视频预检")
    plan_obj = st["plans"].get(plan_id)
    now = time.time()
    if (
        plan_obj is None
        or st.get("active_plan_id") != plan_id
        or plan_obj.get("status") != "active"
        or now > float(plan_obj.get("expires_at", 0.0))
    ):
        raise _HttpError(409, "当前导入计划已失效或已被新预检覆盖，请重新预检", err_code="plan_invalidated")
    return plan_obj


def _require_active_batch(st: dict, plan_id: str, batch_id: str) -> tuple[dict, dict]:
    if not plan_id or not batch_id:
        raise ValueError("缺少导入计划或建库授权编号，请先完成预检与授权")
    plan_obj = _require_active_plan(st, plan_id)
    batch_obj = st["batches"].get(batch_id)
    now = time.time()
    if (
        batch_obj is None
        or batch_obj.get("plan_id") != plan_id
        or batch_obj.get("status") != "active"
        or now > float(batch_obj.get("expires_at", 0.0))
    ):
        raise _HttpError(409, "当前建库授权已失效或已被撤销，请重新确认授权", err_code="consent_revoked")
    return plan_obj, batch_obj


def _resolve_batch_row(batch_obj: dict, raw_rel: str) -> dict:
    rel = str(raw_rel or "").strip().replace("\\", "/")
    t.require(bool(rel), "缺少视频相对路径")
    row = batch_obj["by_rel"].get(rel) or batch_obj["by_client_rel"].get(rel)
    if row is None:
        raise ValueError("该视频不在本次已授权的导入计划清单中")
    return row


def _strict_bool(body: dict, key: str, default: bool = False) -> bool:
    if key not in body or body[key] is None:
        return default
    val = body[key]
    if type(val) is not bool:
        raise ValueError(f"布尔参数 {key} 仅接受 true 或 false")
    return val


def _strict_int(body: dict, key: str, default: int | None = None) -> int | None:
    if key not in body or body[key] is None:
        return default
    val = body[key]
    if type(val) is not int:
        raise ValueError(f"整数参数 {key} 仅接受整数")
    return val


def _pick_default_table(tables: list[str]) -> str:
    def rank(name: str) -> tuple[int, str]:
        low = name.lower()
        base = Path(name).name.lower()
        if "视频指标汇总" in name or "指标汇总" in name:
            return (0 if low.endswith(".csv") else 1, low)
        if "映射" in name or "总表" in name:
            return (2 if low.endswith(".csv") else 3, low)
        if "history" in base:
            return (4, low)
        if "指标" in name or "原始" in name:
            return (5, low)
        if "样本索引" in name:
            return (8, low)
        return (6, low)
    return sorted(tables, key=rank)[0]


def _scan_tables_depth2(root: Path) -> list[str]:
    """Bounded depth<=2 table scan via os.scandir (skips symlinks, ~$* temp files, and per-clip detail Excels)."""
    root_res = root.resolve()
    found: list[str] = []

    def _maybe_add_file(path_str: str) -> None:
        p = Path(path_str)
        if p.suffix.lower() not in (".csv", ".xlsx"):
            return
        if p.name.startswith("~$") or _DETAIL_TABLE_RE.match(p.name):
            return
        try:
            rp = p.resolve(strict=True)
        except OSError:
            return
        if not rp.is_relative_to(root_res):
            return
        rel = rp.relative_to(root_res)
        if len(rel.parts) <= 2:
            found.append(rel.as_posix())

    try:
        with os.scandir(root_res) as it1:
            for e1 in it1:
                try:
                    if e1.is_symlink():
                        continue
                    if e1.is_file(follow_symlinks=False):
                        _maybe_add_file(e1.path)
                    elif e1.is_dir(follow_symlinks=False):
                        d1 = Path(e1.path).resolve()
                        if not d1.is_relative_to(root_res):
                            continue
                        with os.scandir(d1) as it2:
                            for e2 in it2:
                                try:
                                    if e2.is_symlink():
                                        continue
                                    if e2.is_file(follow_symlinks=False):
                                        _maybe_add_file(e2.path)
                                except OSError:
                                    continue
                except OSError:
                    continue
    except OSError:
        return []
    return sorted(found)


def _read_json(h, n: int, limit: int = 262144) -> dict:
    t.require(0 < n <= limit, "请求体大小无效")
    raw = h._read_body(n)
    body = json.loads(raw.decode("utf8"))
    t.require(isinstance(body, dict), "请求体须为 JSON 对象")
    return body


def _execute_authorized_step(
    h,
    plan_id: str,
    batch_id: str,
    row_rel: str,
    mode: str,
    video_path: Path,
    *,
    api_key: str | None,
    allow_net_flag: bool,
) -> dict:
    """Server-enforced per-clip build step: SHA/dedup preflight + atomic cloud budget reservation (52-C/52-D)."""
    st = _state(h)
    with lock:
        _plan_obj, batch_obj = _require_active_batch(st, plan_id, batch_id)
        t.require(mode == batch_obj["mode"], "当前步骤模式与已授权建库模式不一致")
        row_info = _resolve_batch_row(batch_obj, row_rel)
        canonical_rel = row_info["rel"]
        expected_sha = batch_obj.get("checked_sources", {}).get(canonical_rel) or row_info.get("expected_sha256")

    # 1) Local [0, 2.000s) decoding & SHA verification BEFORE touching cloud budget
    with tempfile.TemporaryDirectory() as td_pre:
        loc = t.m.extract_local_2s(video_path, Path(td_pre))
        f_local = t.describe_hx(video_path, loc) if mode in t.HX_MODES else t.describe(loc)
    if expected_sha:
        t.require(f_local["src"] == str(expected_sha).strip().lower(), "视频文件 SHA-256 与导入表记录不一致，已拦截")

    cache_path = b.import_cache_path(f_local["src"], mode)
    is_cloud = mode in t.CLOUD_MODES
    reserved = False

    with lock:
        _plan_obj, batch_obj = _require_active_batch(st, plan_id, batch_id)
        # Cross-row duplicate opening / source guard before spending any cloud credit
        for key_name, seen_key in (("src", "seen_src"), ("op", "seen_op"), ("vis", "seen_vis")):
            owner = batch_obj[seen_key].get(f_local[key_name])
            if owner is not None and owner != canonical_rel:
                raise _HttpError(
                    409,
                    "检测到重复原片或相同开头画面，已停止（0 次新增外部请求）",
                    err_code="duplicate_opening",
                )
        previous = batch_obj["completed"].get(canonical_rel)
        if previous and any(previous[k] != f_local[k] for k in ("src", "op", "vis")):
            raise _HttpError(409, "同一条记录的原片已变化，请重新预检", err_code="plan_invalidated")
        if batch_obj["budget_reserved"]:
            raise _HttpError(409, "上一条尚未处理完，请等它完成", err_code="step_in_progress")
        cache_hit = cache_path.exists()
        if is_cloud and not cache_hit:
            if not batch_obj.get("grant"):
                raise _HttpError(409, "当前批次未获云端逐片授权，已停止（0 次外部请求）", err_code="consent_revoked")
            if not allow_net_flag:
                raise _HttpError(409, "当前请求禁止联网，已停止（0 次外部请求）", err_code="network_disabled")
            if batch_obj["budget_used"] + batch_obj["budget_reserved"] >= batch_obj["budget_total"]:
                raise _HttpError(
                    409,
                    "已达到本次授权的外部请求上限，已完成条目已缓存，确认续跑不会重发",
                    err_code="budget_exhausted",
                    extra={
                        "budget_total": batch_obj["budget_total"],
                        "budget_used": batch_obj["budget_used"],
                        "budget_remaining": 0,
                    },
                )
            batch_obj["budget_reserved"] += 1
            reserved = True

    res: dict | None = None
    succeeded = False
    try:
        res = b.cache_one_video(
            video_path,
            mode,
            grant=bool(reserved),
            api_key=api_key,
            allow_network=bool(reserved),
            expected_sha256=f_local["src"],
        )
        succeeded = True
    finally:
        if reserved:
            with lock:
                batch_obj["budget_reserved"] = max(0, batch_obj["budget_reserved"] - 1)
                # Keep credit consumed on any attempted cloud call (including failures / unknown billing).
                # Refund only if cache_one_video provably succeeded without calling API (e.g. concurrent cache hit).
                if not (succeeded and res is not None and res.get("called_api") is False and res.get("cached") is True):
                    batch_obj["budget_used"] += 1

    with lock:
        # Ensure batch wasn't revoked mid-flight before advancing batch state
        _plan_obj, batch_obj = _require_active_batch(st, plan_id, batch_id)
        previous = batch_obj["completed"].get(canonical_rel)
        if previous and any(previous[k] != res[k] for k in ("src", "op", "vis")):
            raise _HttpError(409, "同一条记录的原片已变化，请重新预检", err_code="plan_invalidated")
        for key_name, seen_key in (("src", "seen_src"), ("op", "seen_op"), ("vis", "seen_vis")):
            owner = batch_obj[seen_key].get(res[key_name])
            if owner is not None and owner != canonical_rel:
                raise _HttpError(
                    409,
                    "检测到重复原片或相同开头画面，已停止",
                    err_code="duplicate_opening",
                )
        batch_obj["completed"][canonical_rel] = {"src": res["src"], "op": res["op"], "vis": res["vis"]}
        batch_obj["seen_src"][res["src"]] = canonical_rel
        batch_obj["seen_op"][res["op"]] = canonical_rel
        batch_obj["seen_vis"][res["vis"]] = canonical_rel
        if res.get("cached"):
            batch_obj["cached_reused"] += 1
        remaining = max(0, batch_obj["budget_total"] - batch_obj["budget_used"] - batch_obj["budget_reserved"])
        return dict(
            res,
            rel=canonical_rel,
            plan_id=plan_id,
            batch_id=batch_id,
            budget_total=batch_obj["budget_total"],
            budget_used=batch_obj["budget_used"],
            budget_remaining=remaining,
            completed_count=len(batch_obj["completed"]),
            total_count=len(batch_obj["rows"]),
        )


def _import_staged(h, body, scope, trk, tier, target_model, api_key):
    """One historical opening per consent. No forecast, ticket or error is generated."""
    sid = body["stage_id"]
    actual, pub = body.get("actual_pct"), body.get("published_at_epoch")
    actual_5s = body.get("actual_5s_pct")
    t.require(isinstance(sid, str) and not any(k in body for k in
              ("items", "vec", "bank_sha", "model_id", "modality", "source_has_audio")), "请重新选择旧片。")
    t.require(type(actual) in (int, float) and 0 <= actual <= 100, "请填 0 到 100 的跳出率。")
    if actual_5s is not None and actual_5s != "":
        t.require(type(actual_5s) in (int, float) and 0 <= actual_5s <= 100, "5 秒完播率须在 0 到 100 之间。")
        actual_5s = round(float(actual_5s), 2)
    else:
        actual_5s = None
    if "confirmed_24h" in body:
        t.require(body["confirmed_24h"] is True and "published_at_epoch" not in body,
                  "请确认这批旧片均已发布满 24 小时。")
        timing = {"confirmed_24h": True}
    else:
        t.require(type(pub) in (int, float) and 0 < pub <= time.time() - 86400, "请选择已发布满 24 小时的旧片。")
        timing = {"published_at_epoch": pub}
    local = tier == "tier1_local"
    native = tier == "tier3_flagship"
    with lock:
        st = _state(h)
        staged = st.get("pk_staged", {})
        row = staged.get(sid)
        if not row or row["account_scope"] != scope or row["expires_at"] <= time.time():
            raise _HttpError(410, "旧片预览已失效，请重新选择。", err_code="preview_expired")
        src_has_aud, op = row["has_audio"], row["opening_sha16"]
        shape = ("local_strict_2s_slice" if local else
                 ("native_video_audio_2s" if src_has_aud else "native_video_silent_2s")
                 if native else "vision_6frame_strip_no_audio")
        cfg = dict(account_scope=scope, track=trk, tier=tier, model_id=target_model,
                   modality=shape, source_has_audio=src_has_aud, bank_sha=None)
        key = (*cfg.values(), op)
        signature = (key, sid, actual, actual_5s, tuple(timing.items()))
        previews = st.setdefault("reference_previews", {})
        inflight = st.setdefault("reference_inflight", set())
        if key in inflight:
            raise _HttpError(409, "这条旧片正在导入。", err_code="request_in_flight")
        for old in loop_memory.load_ledger(t.DATA).get("imported_references", []):
            if (old.get("withdrawn_at") and old.get("opening_sha16") == op
                    and all(old.get(k) == v for k, v in cfg.items())):
                raise _HttpError(409, "该旧片已撤回。在我的观众里打开「已撤回的旧片」即可恢复，不用重新上传。", err_code="withdrawn")
        hist = loop_memory.load_settled_mm_history(t.DATA, **cfg, dim=0)
        if any(v["op16"] == op for v in hist):
            return h.send(dict(imported_count=0, skipped_duplicate_count=1, opening_sha16=op,
                               max_requests=0, outbound_calls=0))
        if body.get("dry_run") is True:
            tok = secrets.token_hex(20)
            previews[tok] = (signature, time.time() + 600)
            _prune_old(previews, 32)
            return h.send(dict(dry_run=True, preview_token=tok, opening_sha16=op,
                               max_requests=int(not local), outbound_calls=0, **cfg))
        tok = body.get("preview_token")
        record = previews.get(tok) if isinstance(tok, str) else None
        if not record or record[0] != signature or record[1] <= time.time() or body.get("consent") != "import-old-opening":
            raise _HttpError(409, "信息变了，请重新检查旧片并确认。", err_code="consent_required")
        gkey = api_key or os.environ.get("GEMINI_API_KEY", "").strip()
        ark = os.environ.get("ARK_API_KEY", "").strip() or os.environ.get("DOUBAO_API_KEY", "").strip()
        t.require(local or bool(gkey if native else ark), "还没连接所选 AI，请先设置或改用本机。")
        previews.pop(tok)
        inflight.add(key)
        clip_bytes = row["bytes"]
    try:
        vec = None
        card_summary = None
        if not local:
            with tempfile.TemporaryDirectory() as d:
                clip_dst = Path(d) / "clip.mp4"
                clip_dst.write_bytes(clip_bytes)
                if tier == "tier3_flagship":
                    cloud = mm_engine.call_gemini_neon_native_mp4(gkey, clip_bytes, source_has_audio=src_has_aud)
                else:
                    strip_p = Path(d) / "strip.jpg"
                    mm_engine.subprocess.run([
                        "ffmpeg", "-v", "error", "-y", "-nostdin", "-i", str(clip_dst),
                        "-vf", "fps=3,scale=216:384:force_original_aspect_ratio=decrease,pad=216:384:(ow-iw)/2:(oh-ih)/2:black,tile=6x1",
                        "-frames:v", "1", "-q:v", "3", str(strip_p),
                    ], check=True, timeout=30)
                    cloud = mm_engine.call_openai_compat_18d(
                        ark, "https://ark.cn-beijing.volces.com/api/v3",
                        target_model, strip_p.read_bytes(), source_has_audio=src_has_aud,
                    )
                t.require(cloud["model"] == target_model and cloud["modality"] == shape
                          and cloud["source_has_audio"] is src_has_aud, "返回的参考方式不匹配，未导入。")
                vec = cloud["vec"]
                card_summary = cloud.get("audience_card")
        with lock:
            imp_item = dict(opening_sha16=op, actual_pct=actual, actual_5s_pct=actual_5s, vec=vec, card_summary=card_summary, **timing)
            if row.get("opening_content_id_v1"):
                imp_item["opening_content_id_v1"] = row["opening_content_id_v1"]
            res = loop_memory.import_history_references(t.DATA, **cfg, items=[imp_item])
            staged.pop(sid, None)
        return h.send(dict(res, opening_sha16=op, outbound_calls=int(not local)))
    finally:
        with lock:
            inflight.discard(key)


def _diagnose_ai(h, body: dict, api_key: str | None) -> dict:
    """One short-lived consent for one explicit, account-bound summary. No automatic retries."""
    t.require(all(isinstance(body.get(k), str) and body[k].strip() for k in ("account_scope", "track")),
              "请指定账号和内容类型。")
    scope, track = body["account_scope"].strip(), body["track"].strip()
    preview = body.get("preview", False)
    token = body.get("preview_token")
    t.require(type(preview) is bool and (preview or (
        body.get("consent") == "diagnose-once" and isinstance(token, str) and token)),
        "请先预览要发送的内容，再确认一次总结。")
    gkey = api_key or os.environ.get("GEMINI_API_KEY", "").strip()
    ark = os.environ.get("ARK_API_KEY", "").strip() or os.environ.get("DOUBAO_API_KEY", "").strip()
    t.require(bool(gkey or ark), "还没连接模型，请先在设置里连接 Gemini 或豆包。")
    use_gemini = bool(gkey) and (body.get("tier") == "tier3_flagship" or not ark)
    key = gkey if use_gemini else ark
    provider = "gemini" if use_gemini else "openai_compat"
    model = "gemini-4-neon" if use_gemini else os.environ.get("ARK_MODEL", "").strip() or "doubao-seed-2-0-lite-260215"
    subject = (scope, track)

    def snapshot():
        return loop_memory.get_loop_dashboard(t.DATA, account_scope=scope, track=track)["opening_diagnosis"]

    with lock:
        state = _state(h)
        pending = state.setdefault("diagnosis_pending", {})
        running = state.setdefault("diagnosis_running", set())
        now = time.monotonic()
        for old in list(pending):
            if pending[old][0] <= now:
                del pending[old]
        if subject in running:
            raise _HttpError(409, "正在总结这组旧片，请稍等。", err_code="diagnosis_busy")
        diag = snapshot()
        digest = loop_memory._canonical_sha([subject, provider, model, key, body.get("tier"), diag])
        if preview:
            t.require(diag["ai_deep_available"], "请先用同一种方式分析至少 4 条表现不同的旧片。")
            token = secrets.token_hex(24)
            pending[token] = (now + 180, subject, digest)
            while len(pending) > 32:
                del pending[next(iter(pending))]
            return {"preview_token": token, "provider": provider, "model": model, "revision": diag["revision"],
                    "brief": mm_engine.diagnosis_brief(diag), "max_requests": 1, "outbound_calls": 0}
        permit = pending.pop(token, None)
        if not permit or permit[2] != digest or not diag["ai_deep_available"]:
            raise _HttpError(409, "旧片或设置有变化，或确认已失效。请刷新后重新预览。", err_code="diagnosis_stale")
        for old in list(pending):
            if pending[old][1] == subject:
                del pending[old]
        running.add(subject)
    try:
        try:
            result = mm_engine.call_ai_opening_diagnosis(key, provider=provider, model=model, diagnosis=diag)
        except Exception as exc:
            if isinstance(exc, TimeoutError) or "超时" in str(exc):
                raise _HttpError(504, "总结超时，服务商可能已计费。没有自动重试。") from None
            if "401" in str(exc) or "403" in str(exc):
                raise _HttpError(502, "服务商拒绝了请求，请检查密钥和模型权限。") from None
            raise _HttpError(502, "未收到有效总结，请检查模型连接和额度。没有自动重试。") from None
        with lock:
            if snapshot() != diag:
                raise _HttpError(409, "旧片已更新，本次已发送，旧结果已丢弃。请刷新。", err_code="diagnosis_stale")
        if not any(result.get(k) for k in ("summary", "good_habits", "bad_traps", "next_actions")):
            raise _HttpError(502, "这次没有可用的建议，请先看本机对照。没有自动重试。")
        return {"ai_diagnosis": result, "outbound_calls": 1}
    finally:
        with lock:
            running.discard(subject)


def _script_opening_diag(body: dict) -> dict | None:
    # Caller owns lock. Treat unreadable history as unavailable, never use stale memory.
    scope = str(body.get("account_scope") or "default").strip() or "default"
    trk = str(body.get("track") or "other").strip() or "other"
    try:
        return loop_memory.get_loop_dashboard(t.DATA, account_scope=scope, track=trk).get("opening_diagnosis")
    except (ValueError, OSError):
        return None


def _script_analyze(body: dict) -> dict:
    with lock:
        diag = _script_opening_diag(body)
    return script_lab.analyze_script_local(body, opening_diagnosis=diag)


def _script_review_ai(h, body: dict, api_key: str | None) -> dict:
    preview, token = body.get("preview", False), body.get("preview_token")
    if body.get("cancel") is True:
        t.require(isinstance(token, str) and token, "缺少确认凭证。")
        with lock:
            _state(h).get("script_review_pending", {}).pop(token, None)
        return {"cancelled": True, "outbound_calls": 0}
    t.require(type(preview) is bool and (preview or (
        body.get("consent") == "script-review-once" and isinstance(token, str) and token)),
        "请先预览将发送的内容，再确认本次试映。")
    scope = str(body.get("account_scope") or "default").strip() or "default"
    trk = str(body.get("track") or "other").strip() or "other"
    subject = (scope, trk)
    gkey = api_key or os.environ.get("GEMINI_API_KEY", "").strip()
    ark = os.environ.get("ARK_API_KEY", "").strip() or os.environ.get("DOUBAO_API_KEY", "").strip()
    t.require(body.get("provider") in (None,"gemini","openai_compat"), "请选择有效的模型服务。")
    use_gemini = body.get("provider") == "gemini" or (not body.get("provider") and not ark)
    key = gkey if use_gemini else ark
    t.require(bool(key), "所选服务没有可用密钥。请先设置，或复制给豆包办公。")
    provider = "gemini" if use_gemini else "openai_compat"
    model = "gemini-4-neon" if use_gemini else (os.environ.get("ARK_MODEL", "").strip() or "doubao-seed-2-2-turbo-261215")
    base_url = os.environ.get("ARK_BASE_URL", "https://ark.cn-beijing.volces.com/api/v3").strip().rstrip("/")
    endpoint = "https://generativelanguage.googleapis.com" if use_gemini else base_url
    from urllib.parse import urlsplit
    dest = urlsplit(endpoint)
    t.require(dest.scheme == "https" and dest.hostname and not (dest.username or dest.password or dest.query or dest.fragment),
              "模型服务地址无效，请核对设置。")
    with lock:
        state = _state(h)
        pending = state.setdefault("script_review_pending", {})
        running = state.setdefault("script_review_running", set())
        now = time.monotonic()
        for old in list(pending):
            if pending[old][0] <= now:
                del pending[old]
        if subject in running:
            raise _HttpError(409, "正在做脚本观众试映，请稍等。", err_code="script_review_busy")
        permit = None if preview else pending.pop(token, None)
        diag = _script_opening_diag(body)
        local_res = script_lab.analyze_script_local(body, opening_diagnosis=diag)
        is_pk = local_res["mode"] == "pk"
        max_reqs = 2 if is_pk else 1
        material = script_lab.review_material(local_res)
        digest = loop_memory._canonical_sha([subject, provider, endpoint, model, key, diag, local_res])
        if preview:
            tok = secrets.token_hex(24)
            # Supersede previous previews, including other tabs of this account.
            for old in list(pending):
                if pending[old][1] == subject:
                    del pending[old]
            pending[tok] = (time.monotonic() + 180, subject, digest)
            while len(pending) > 32:
                del pending[next(iter(pending))]
            return {
                "preview_token": tok, "mode": local_res["mode"], "provider": provider,
                "model": model, "destination": dest.netloc, "material": material,
                "max_requests": max_reqs, "outbound_calls": 0,
                "account_memory_used": local_res["account_memory_used"],
                "constraints_summary": local_res["constraints_summary"],
                "a_chars": local_res["a"]["slice"]["total_chars"],
                "b_chars": local_res["b"]["slice"]["total_chars"] if is_pk else 0,
                "notice": (("发送两稿完整口播，交换顺序各读一次。" if local_res["include_body"] else "只发送两稿的开头，交换顺序各读一次。") if is_pk else
                           "发送完整口播，结合后文审稿。" if local_res["include_body"] else "只发送估算的开头。")
                          + "还会发送下列画面描述、要求和可用的历史摘要。请移除隐私，不发送视频。可能计费。",
            }
        if not permit or permit[0] <= time.monotonic() or permit[2] != digest:
            raise _HttpError(409, "脚本、历史或设置有变动，或确认已过期。请重新预览。", err_code="script_review_stale")
        running.add(subject)

    def check_snapshot():
        with lock:
            if _script_opening_diag(body) != diag:
                raise _HttpError(409, "旧片已变化，已停止并丢弃结果。已发送的请求可能计费。", err_code="script_review_stale")
    try:
        args = dict(provider=provider, model=model, base_url=base_url, local_analysis=local_res)
        if is_pk:
            ai_res = script_lab.call_ai_script_pk(key, **args, before_second=check_snapshot)
        else:
            ai_res = script_lab.call_ai_script_solo(key, **args)
        check_snapshot()
        rev_brief = mm_engine.build_shot_revision_brief_stdlib(
            script_review=ai_res,
            track=trk,
        )
        return {"mode": local_res["mode"], "ai_review": ai_res, "local": local_res,
                "shot_revision_brief": rev_brief,
                "outbound_calls": ai_res["outbound_calls"]}
    except _HttpError:
        raise
    except Exception as exc:
        if isinstance(exc, TimeoutError) or "超时" in str(exc):
            raise _HttpError(504, "脚本试映超时，服务商可能已计费。没有自动重试。") from None
        if "401" in str(exc) or "403" in str(exc):
            raise _HttpError(502, "服务商拒绝了请求，请检查密钥和模型权限。") from None
        raise _HttpError(502, "模型反馈不完整或不可用，未给出结论。已发送的请求可能计费，没有自动重试。") from None
    finally:
        with lock:
            running.discard(subject)


def handle(h, route: str, n: int, get):
    try:
        api_key = _session_gemini_key(h)
        if route == "/personal/info":
            meta = t.bank_meta()
            rows = meta["rows"]
            yam_ex, yam_ok = t.yamnet_status()
            st_p = t.DATA / "build_state.json"
            build_state = None
            if st_p.is_file():
                try:
                    build_state = json.loads(st_p.read_text(encoding="utf8"))
                except Exception:
                    build_state = None
            bank_track = meta["track"]
            bank_mode = meta["mode"]
            bank_sha = t.m.canonical_sha256(rows) if rows else None
            diag = t.fit_diagnostic(rows, bank_mode, track=bank_track) if (len(rows) >= 5 and bank_mode in t.MODES) else None
            shift = t.regime_shift_check([r["y"] for r in rows]) if len(rows) >= 5 else None
            with lock:
                srv_st = _state(h)
                active_pid = srv_st.get("active_plan_id")
                if active_pid:
                    ap = srv_st["plans"].get(active_pid)
                    if not ap or ap.get("status") != "active" or time.time() > float(ap.get("expires_at", 0.0)):
                        active_pid = None
            return h.send(
                dict(
                    version=t.VERSION,
                    account_loop=("r80" if t.account.available(rows, meta["mode"])
                                  and meta["track"] != "other" else "legacy") if rows else None,
                    feedback_enabled=True,
                    saved_picks_enabled=True,
                    n=len(rows),
                    bank_sha=bank_sha,
                    window=meta["window"],
                    bank_mode=bank_mode,
                    track=bank_track,
                    tracks=t.public_tracks(),
                    active_plan_id=active_pid,
                    full=t.full(rows),
                    has_emb=t.has_embeddings(rows),
                    has_hx=t.has_hx(rows),
                    has_hx_full=t.has_hx_full(rows),
                    numpy=_has_mod("numpy"),
                    ort=_has_mod("onnxruntime"),
                    genai=_has_mod("google.genai"),
                    yamnet=yam_ex,
                    yamnet_sha_ok=yam_ok,
                    has_key=bool(t._resolve_key(api_key)),
                    why=t.ready(rows, "F1y", api_key=api_key),
                    why_noq=t.ready(rows, "noQ"),
                    why_m4e=t.ready(rows, "M4e"),
                    why_hxm5=t.ready(rows, "HX-M5"),
                    why_hxf1=t.ready(rows, "HX-F1", api_key=api_key),
                    build_why_f1y=t.ready(rows, "F1y", api_key=api_key, for_build=True),
                    build_why_noq=t.ready(rows, "noQ", for_build=True),
                    build_why_m4e="",
                    build_why_hxm5="",
                    build_why_hxf1=t.ready(rows, "HX-F1", api_key=api_key, for_build=True),
                    cached_imports=b.cached_import_counts(),
                    build_state=build_state,
                    fit_diagnostic=diag,
                    level_shift=shift,
                    yamnet_expected_sha256=t.MODEL,
                )
            )
        if route == "/personal/replay":
            meta = t.bank_meta()
            kind = (get("kind") or "past").strip()
            return h.send(feedback.replay(meta, get("mode"), kind, int(get("split") or "16"), get("bank_sha")))
        if route in ("/personal/lock", "/personal/results", "/personal/settle", "/personal/void", "/personal/save-pick"):
            body = _read_json(h, n, limit=4096)
            with lock:
                tokens = _state(h).setdefault("lock_tokens", {})
                pk_tokens = _state(h).setdefault("pk_tokens", {})
                out = feedback.request(t.bank_meta(), route.rsplit("/", 1)[-1], body, tokens, pk_tokens)
            return h.send(out)
        if route == "/personal/intake/cancel":
            with lock:
                inv = _invalidate_active_state(_state(h), "user_cancelled")
            return h.send({"ok": True, "invalidated": inv})
        if route == "/personal/intake/plan":
            # Invalidate even when another request is still parsing its input.
            with lock:
                revision = _begin_plan(h, "new_intake_plan_started")
            body = _read_json(h, n, limit=_MAX_JSON_PLAN)
            tname = str(body.get("table_name") or "").strip()
            tb64 = str(body.get("table_b64") or "")
            t.require(bool(tname) and bool(tb64), "请先选择平台表（CSV 或 XLSX）")
            try:
                tbytes = base64.b64decode(tb64, validate=True)
            except Exception:
                raise ValueError("表格内容解码失败") from None
            t.require(len(tbytes) <= 10 * 1024 * 1024, "表格文件超过 10 MiB 上限")
            vids = body.get("videos")
            t.require(isinstance(vids, list), "请先选择视频文件夹")
            confirm_order = _strict_bool(body, "confirm_order", False)
            allow_same_ts = _strict_bool(body, "allow_same_timestamp", False)
            skip_missing = _strict_bool(body, "skip_missing_video", False)
            skip_zero = _strict_bool(body, "skip_zero_placeholder", False)
            plan = intake.plan_intake(
                tbytes,
                tname,
                vids,
                sheet=body.get("sheet") or None,
                unit_mode=str(body.get("unit_mode") or "auto"),
                confirm_order=confirm_order,
                allow_same_timestamp=allow_same_ts,
                skip_missing_video=skip_missing,
                skip_zero_placeholder=skip_zero,
                overrides=body.get("overrides") if isinstance(body.get("overrides"), dict) else None,
            )
            with lock:
                _current_plan_request(h, revision)
                pid, psha, _prev = _register_plan(h, plan, source="upload", table_name=tname, table_sha=hashlib.sha256(tbytes).hexdigest())
            plan["plan_id"] = pid
            plan["plan_sha"] = psha
            plan["plan_expires_in_s"] = int(_PLAN_TTL_S) if pid else 0
            return h.send(plan)
        if route == "/personal/intake/scan-local":
            # Invalidate any prior active plan & batch consent immediately on ANY new scan attempt (52-C/52-D).
            with lock:
                revision = _begin_plan(h, "new_local_scan_started")
            body = _read_json(h, n, limit=_MAX_JSON_PLAN)
            raw_dir = str(body.get("folder") or "").strip().strip('"').strip("'")
            t.require(bool(raw_dir), "请输入本机归档文件夹路径")
            try:
                root = Path(raw_dir).expanduser().resolve(strict=True)
            except OSError:
                raise ValueError("未找到该本机文件夹，请核对路径") from None
            t.require(root.is_dir() and not root.is_symlink(), "路径不是有效文件夹")
            tables = _scan_tables_depth2(root)
            if body.get("table_b64") and body.get("table_name"):
                tname = str(body["table_name"])
                try:
                    tbytes = base64.b64decode(str(body["table_b64"]), validate=True)
                except Exception:
                    raise ValueError("表格内容解码失败") from None
                t.require(len(tbytes) <= 10 * 1024 * 1024, "表格文件超过 10 MiB 上限")
                sel_table = tname
            else:
                t.require(bool(tables), "该文件夹内未找到 CSV 或 XLSX 平台表，请在上方手动选择表格")
                req_t = str(body.get("table_rel") or "").strip().replace("\\", "/")
                if req_t:
                    t.require(req_t in tables, "所选平台表不在当前目录扫描结果中，请重新选择")
                    sel_table = req_t
                else:
                    sel_table = _pick_default_table(tables)
                tp = (root / sel_table).resolve()
                t.require(tp.is_file() and tp.is_relative_to(root) and tp.stat().st_size <= 10 * 1024 * 1024, "所选表格无效或超过 10 MiB")
                tbytes = tp.read_bytes()
                tname = sel_table
            confirm_order = _strict_bool(body, "confirm_order", False)
            allow_same_ts = _strict_bool(body, "allow_same_timestamp", False)
            skip_missing = _strict_bool(body, "skip_missing_video", False)
            skip_zero = _strict_bool(body, "skip_zero_placeholder", False)
            vids = intake.scan_video_dir(root)
            plan = intake.plan_intake(
                tbytes,
                tname,
                vids,
                sheet=body.get("sheet") or None,
                unit_mode=str(body.get("unit_mode") or "auto"),
                confirm_order=confirm_order,
                allow_same_timestamp=allow_same_ts,
                skip_missing_video=skip_missing,
                skip_zero_placeholder=skip_zero,
                overrides=body.get("overrides") if isinstance(body.get("overrides"), dict) else None,
                root_dir=root,
            )
            with lock:
                _current_plan_request(h, revision)
                tok = _register_scan_root(h, root)
                pid, psha, _prev = _register_plan(h, plan, source="local", table_name=tname, table_sha=hashlib.sha256(tbytes).hexdigest(), scan_token=tok, root_dir=root)
            plan["scan_token"] = tok
            plan["available_tables"] = tables
            plan["selected_table"] = sel_table
            plan["plan_id"] = pid
            plan["plan_sha"] = psha
            plan["plan_expires_in_s"] = int(_PLAN_TTL_S) if pid else 0
            return h.send(plan)
        if route == "/personal/build/authorize":
            body = _read_json(h, n, limit=262144)
            plan_id = str(body.get("plan_id") or "").strip()
            clean_track, mode = t.validate_track_mode(str(body.get("track") or "talk"), str(body.get("mode") or ""))
            window = str(body.get("window") or "").strip()
            t.require(len(window) <= 120, "请将统计时间说明缩短到 120 个字内")
            consent_str = str(body.get("consent") or "")
            grant = consent_str == "build-google-batch"
            req_max = _strict_int(body, "max_requests", default=None)
            sel_rels = body.get("selected_rels")
            if sel_rels is not None:
                t.require(isinstance(sel_rels, list) and all(isinstance(x, str) for x in sel_rels), "selected_rels 须为字符串列表")

            with lock:
                st = _state(h)
                plan_obj = _require_active_plan(st, plan_id)
                if (t.DATA / "history.json").exists():
                    raise _HttpError(409, "已有旧片库，请换一个新目录建库", err_code="bank_exists")
                if sel_rels is None:
                    selected_rows = list(plan_obj["rows"])
                else:
                    selected_rows = []
                    seen_sel: set[str] = set()
                    last_idx = -1
                    for raw_rel in sel_rels:
                        norm_r = raw_rel.strip().replace("\\", "/")
                        r_obj = plan_obj["by_rel"].get(norm_r) or plan_obj["by_client_rel"].get(norm_r)
                        t.require(r_obj is not None, "所选条目不在已通过预检的计划中")
                        t.require(r_obj["rel"] not in seen_sel, "所选条目存在重复")
                        t.require(r_obj["order_index"] > last_idx, "所选条目顺序与预检时间顺序不一致")
                        seen_sel.add(r_obj["rel"])
                        last_idx = r_obj["order_index"]
                        selected_rows.append(r_obj)
                t.require(5 <= len(selected_rows) <= 120, "支持 5 至 120 条参照")

                if mode in ("noQ", "F1y", "HX-F1"):
                    msg = t.ready([], mode, api_key=api_key, for_build=True)
                    t.require(not msg, msg)
                if mode in t.CLOUD_MODES:
                    t.require(grant is True, "云端建库须明确勾选本次逐片授权")
                    t.require(req_max is not None and 0 <= req_max <= len(selected_rows), "云端建库须明确设置 0 至条数范围内的外部请求上限")
                    budget_total = int(req_max)
                else:
                    budget_total = 0

                # Revoke any earlier active batch so only one authorized batch can consume budget at a time
                for prev_b in st["batches"].values():
                    if prev_b.get("status") == "active":
                        prev_b["status"] = "revoked"
                        prev_b["revoked_reason"] = "superseded_by_new_batch"

                batch_id = secrets.token_hex(16)
                now = time.time()
                st["batches"][batch_id] = {
                    "batch_id": batch_id,
                    "plan_id": plan_id,
                    "plan_sha": plan_obj["plan_sha"],
                    "source": plan_obj["source"],
                    "scan_token": plan_obj["scan_token"],
                    "root_dir": plan_obj["root_dir"],
                    "track": clean_track,
                    "mode": mode,
                    "window": window,
                    "rows": selected_rows,
                    "by_rel": {r["rel"]: r for r in selected_rows},
                    "by_client_rel": {r["client_rel"]: r for r in selected_rows},
                    "grant": grant,
                    "budget_total": budget_total,
                    "budget_used": 0,
                    "budget_reserved": 0,
                    "cached_reused": 0,
                    "completed": {},
                    "seen_src": {},
                    "seen_op": {},
                    "seen_vis": {},
                    "status": "active",
                    "created_at": now,
                    "expires_at": plan_obj["expires_at"],
                }
                _prune_old(st["batches"], 16)

            return h.send(
                dict(
                    ok=True,
                    batch_id=batch_id,
                    plan_id=plan_id,
                    plan_sha=plan_obj["plan_sha"],
                    track=clean_track,
                    mode=mode,
                    window=window,
                    total=len(selected_rows),
                    budget_total=budget_total,
                    budget_used=0,
                    budget_remaining=budget_total,
                    rows=[
                        {
                            "order_index": r["order_index"],
                            "rel": r["rel"],
                            "client_rel": r["client_rel"],
                            "actual_pct": r["actual_pct"],
                        }
                        for r in selected_rows
                    ],
                )
            )
        if route == "/personal/build/preflight-local":
            body = _read_json(h, n, limit=16384)
            plan_id = str(body.get("plan_id") or "").strip()
            batch_id = str(body.get("batch_id") or "").strip()
            tok = str(body.get("scan_token") or "").strip()
            with lock:
                st = _state(h)
                _p, batch_obj = _require_active_batch(st, plan_id, batch_id)
                t.require(batch_obj["source"] == "local" and tok == batch_obj.get("scan_token"), "目录扫描会话已失效，请重新扫描")
                root = batch_obj["root_dir"]
                mode = batch_obj["mode"]
                rows_snap = list(batch_obj["rows"])
            seen_s: set[str] = set()
            seen_o: set[str] = set()
            seen_v: set[str] = set()
            checked = {}
            for r in rows_snap:
                try:
                    vp = (root / r["rel"]).resolve(strict=True)
                except OSError:
                    raise ValueError("未找到对应视频文件") from None
                t.require(vp.is_file() and not vp.is_symlink() and vp.is_relative_to(root), "视频路径越界或为符号链接")
                with tempfile.TemporaryDirectory() as td_p:
                    loc = t.m.extract_local_2s(vp, Path(td_p))
                    f0 = t.describe_hx(vp, loc) if mode in t.HX_MODES else t.describe(loc)
                if r.get("expected_sha256"):
                    t.require(f0["src"] == str(r["expected_sha256"]).strip().lower(), "视频文件 SHA-256 与导入表记录不一致，已停止（0 次外部请求）")
                if f0["src"] in seen_s or f0["op"] in seen_o or f0["vis"] in seen_v:
                    raise _HttpError(409, "库中存在重复文件或相同开头画面，请分组后保留一条（0 次外部请求）", err_code="duplicate_opening")
                seen_s.add(f0["src"])
                seen_o.add(f0["op"])
                seen_v.add(f0["vis"])
                checked[r["rel"]] = f0["src"]
            with lock:
                _p, batch_obj = _require_active_batch(st, plan_id, batch_id)
                prior = batch_obj.get("checked_sources")
                if prior is not None and prior != checked:
                    raise _HttpError(409, "预检时原片已变化，请重新选择目录", err_code="plan_invalidated")
                batch_obj["checked_sources"] = checked
            return h.send({"ok": True, "checked": len(rows_snap), "plan_id": plan_id, "batch_id": batch_id})
        if route == "/personal/build/step":
            ext = get("ext").lower()
            t.require(ext in ("mp4", "mov", "mkv", "webm") and n > 0, "请选择有效视频")
            plan_id = get("plan_id").strip()
            batch_id = get("batch_id").strip()
            row_rel = (get("rel") or get("row_rel")).strip().replace("\\", "/")
            mode = get("mode").strip()
            net_value = get("allow_network")
            t.require(net_value in ("", "0", "1", "true", "false"), "请确认是否允许本次联网")
            allow_net_flag = net_value not in ("0", "false")
            with lock:
                _p, batch_obj = _require_active_batch(_state(h), plan_id, batch_id)
                t.require(batch_obj["source"] == "upload", "当前计划为本机路径模式，请使用本机步骤接口")
                t.require(mode == batch_obj["mode"], "当前步骤模式与已授权建库模式不一致")
                _resolve_batch_row(batch_obj, row_rel)
            with tempfile.TemporaryDirectory() as d:
                video = Path(d) / ("item." + ext)
                with video.open("xb") as fp:
                    remaining = n
                    while remaining:
                        part = h._read_body(min(remaining, 1024 * 1024))
                        t.require(len(part) > 0, "文件读取不完整")
                        fp.write(part)
                        remaining -= len(part)
                res = _execute_authorized_step(
                    h, plan_id, batch_id, row_rel, mode, video,
                    api_key=api_key, allow_net_flag=allow_net_flag,
                )
                return h.send(res)
        if route == "/personal/build/step-local":
            body = _read_json(h, n, limit=16384)
            plan_id = str(body.get("plan_id") or "").strip()
            batch_id = str(body.get("batch_id") or "").strip()
            tok = str(body.get("scan_token") or "").strip()
            row_rel = str(body.get("rel") or body.get("row_rel") or "").strip().replace("\\", "/")
            mode = str(body.get("mode") or "").strip()
            allow_net_flag = _strict_bool(body, "allow_network", True)
            with lock:
                st = _state(h)
                _p, batch_obj = _require_active_batch(st, plan_id, batch_id)
                t.require(batch_obj["source"] == "local", "当前计划非本机路径模式")
                t.require(tok == batch_obj.get("scan_token"), "目录扫描会话已失效，请重新扫描")
                root = st["scan_roots"].get(tok)
                t.require(root is not None, "目录扫描会话已失效，请重新扫描")
                row_info = _resolve_batch_row(batch_obj, row_rel)
                canonical_rel = row_info["rel"]
            t.require(bool(canonical_rel) and ".." not in Path(canonical_rel).parts, "视频相对路径无效")
            try:
                vp = (root / canonical_rel).resolve(strict=True)
            except OSError:
                raise ValueError("未找到对应视频文件") from None
            t.require(vp.is_file() and not vp.is_symlink() and vp.is_relative_to(root), "视频路径越界或为符号链接")
            res = _execute_authorized_step(
                h, plan_id, batch_id, canonical_rel, mode, vp,
                api_key=api_key, allow_net_flag=allow_net_flag,
            )
            return h.send(res)
        if route == "/personal/build/finalize":
            body = _read_json(h, n, limit=262144)
            plan_id = str(body.get("plan_id") or "").strip()
            batch_id = str(body.get("batch_id") or "").strip()
            with lock:
                st = _state(h)
                plan_obj, batch_obj = _require_active_batch(st, plan_id, batch_id)
                req_mode = str(body.get("mode") or batch_obj["mode"]).strip()
                req_track = str(body.get("track") or batch_obj["track"]).strip()
                t.require(req_mode == batch_obj["mode"], "封存模式与已授权建库模式不一致")
                t.require(req_track == batch_obj["track"], "封存赛道与已授权建库赛道不一致")
                t.require(
                    len(batch_obj["completed"]) == len(batch_obj["rows"]),
                    "尚有条目未完成预处理缓存，无法封存历史库",
                )
                server_items = [
                    {
                        "src": batch_obj["completed"][r["rel"]]["src"],
                        "actual_pct": float(r["actual_pct"]),
                    }
                    for r in batch_obj["rows"]
                ]
                client_items = body.get("items")
                if client_items is not None:
                    t.require(
                        isinstance(client_items, list) and len(client_items) == len(server_items),
                        "提交条目与已授权导入计划不一致，请重新预检",
                    )
                    for ci, si in zip(client_items, server_items):
                        t.require(isinstance(ci, dict), "建库条目格式无效")
                        c_src = str(ci.get("src") or "").strip().lower()
                        c_y = t.value(ci.get("actual_pct"), 0, 100)
                        t.require(
                            c_src == si["src"] and abs(c_y - si["actual_pct"]) <= 1e-6,
                            "提交条目与已授权导入计划不一致，请重新预检",
                        )
                win = batch_obj["window"]
                if "window" in body and str(body["window"] or "").strip() != win:
                    raise _HttpError(409, "统计时间已变化，请重新确认建库", err_code="plan_invalidated")
                res = b.finalize_bank(
                    server_items,
                    batch_obj["mode"],
                    window=win,
                    track=batch_obj["track"],
                )
                batch_obj["status"] = "completed"
                plan_obj["status"] = "completed"
                st["active_plan_id"] = None
            res["plan_id"] = plan_id
            res["batch_id"] = batch_id
            return h.send(res)
        if route == "/personal/pk":
            body = _read_json(h, n, limit=65536)
            t.require("candidates" in body, "PK 请求须为含 candidates 的 JSON 对象")
            candidates = body["candidates"]
            t.require(isinstance(candidates, list) and all(isinstance(x, dict) for x in candidates), "请先选择要对照的开头")
            with lock:
                meta = t.bank_meta()
                rows = meta["rows"]
                bank_sha = t.m.canonical_sha256(rows) if rows else None
                known = {str(r["op"]).lower() for r in rows}
                if rows:
                    known.update(feedback.settled_openings(meta, bank_sha))
                # Never echo a caller-supplied ID as the current bank. Preserve unscoped
                # manual comparisons with no local bank, without inventing provenance.
                for item in (body, *candidates):
                    if "bank_sha" in item and (not bank_sha or item["bank_sha"] != bank_sha):
                        raise _HttpError(409, "旧片库已变化，请用当前库重新试映候选片", err_code="bank_mismatch")
                    if rows and item.get("track") is not None and item["track"] != meta["track"]:
                        raise _HttpError(409, "候选片赛道与旧片库不一致，请用同一赛道重新试映", err_code="bank_mismatch")
                if rows:
                    # Historic previews were computed with a different training set per item.
                    # Never compare them as unseen cuts scored against one shared bank.
                    # Data read under the same lock as settlement and replacement.
                    for candidate in candidates:
                        ids = {str(candidate[k]).strip().lower() for k in ("op", "opening") if candidate.get(k)}
                        if candidate.get("historical") or any(
                            op == prev or (8 <= len(op) < len(prev) and prev.startswith(op))
                            for op in ids for prev in known
                        ):
                            raise _HttpError(409, "这条已在历史里。请用历史回放核对，选片时请放入新片。",
                                             err_code="historical_candidate")
                        if len(ids) != 1 or not next(iter(ids)):
                            raise _HttpError(409, "开头信息缺失或不一致，请重新试映后再选片。",
                                             err_code="opening_required")
                scope = meta["track"] if rows else body.get("track")
                if scope is not None and body.get("primary_mode") is not None:
                    t.validate_track_mode(scope, body["primary_mode"])
                verdict = t.dual_head_pk(
                    body["candidates"],
                    risk_margin_pp=body.get("risk_margin_pp", 1.5),
                    best_margin_pp=body.get("best_margin_pp", 1.5),
                    track=body.get("track"),
                    primary_mode=body.get("primary_mode"),
                    bank_sha=bank_sha,
                )
                feedback.issue_pk(meta, body, verdict, _state(h).setdefault("pk_tokens", {}))
            return h.send(verdict)
        if route == "/personal/tiers":
            return h.send({
                "version": mm_engine.VERSION,
                "tiers": mm_engine.public_tiers(),
                "gemini_key_loaded": bool(api_key or os.environ.get("GEMINI_API_KEY")),
                "ark_key_loaded": bool(os.environ.get("ARK_API_KEY") or os.environ.get("DOUBAO_API_KEY")),
                "deepseek_key_loaded": bool(os.environ.get("DEEPSEEK_API_KEY")),
            })
        if route in ("/personal/loop/move-reference","/personal/loop/trial-status"):
            body = _read_json(h, n, limit=16384)
            move = route.endswith("move-reference")
            keys = {"account_scope", "track"} | ({"dest", "kind", "revisions"} if move else {"id","op","shelve"})
            t.require(set(body) == keys and all(isinstance(body[k],str) and body[k].strip()
                      for k in keys - {"shelve","revisions"}), "请确认要操作的记录。")
            with lock:
                if move:
                    t.require(body["kind"] in ("other","lifestyle","animation","talk","shop","huaguxi"),"请选择目标类型。")
                    changed = loop_memory.move_reference(t.DATA,body["account_scope"],body["track"],
                                                       body["revisions"],body["dest"],body["kind"])
                else:
                    t.require(type(body["shelve"]) is bool,"请确认是否已发布。")
                    changed = loop_memory.trial_status(t.DATA,body["account_scope"],body["track"],
                                                     body["id"],body["op"],body["shelve"])
                if not changed:
                    raise _HttpError(409,"记录已变化，请刷新后重试。",err_code="entry_changed")
            return h.send({"updated":True,"outbound_calls":0})
        if route == "/personal/pk/follow":
            body = _read_json(h, n, limit=8192)
            with lock:
                row = loop_memory.follow_pk(t.DATA, body)
                if row is None:
                    raise _HttpError(409, "选片记录已变化或已核对，请重新打开我的观众。", err_code="pk_changed")
            return h.send({"plan": row, "outbound_calls": 0})
        if route == "/personal/loop/reference-status":
            body = _read_json(h, n, limit=16384)
            t.require(set(body) == {"account_scope", "track", "revisions", "action"}
                      and body["action"] in ("withdraw", "restore")
                      and all(isinstance(body[k], str) and body[k].strip() for k in ("account_scope", "track")),
                      "请从旧片档案确认本次操作。")
            with lock:
                if not loop_memory.reference_status(t.DATA, body["account_scope"], body["track"],
                                                    body["revisions"], withdraw=body["action"] == "withdraw"):
                    raise _HttpError(409, "档案已变化，请刷新后重新确认。", err_code="reference_changed")
            return h.send({"updated": True, "outbound_calls": 0})
        if route == "/personal/loop/correct-reference":
            body = _read_json(h, n, limit=8192)
            req_keys = {"account_scope", "track", "revision", "actual_pct", "consent"}
            t.require(req_keys.issubset(set(body)) and set(body).issubset(req_keys | {"actual_5s_pct"})
                      and body["consent"] == "correct-reference"
                      and all(isinstance(body[k], str) and body[k].strip() for k in ("account_scope", "track")),
                      "请在旧片档案中确认修改。")
            with lock:
                kw = dict(account_scope=body["account_scope"], track=body["track"],
                          revision=body["revision"], actual_pct=body["actual_pct"])
                if "actual_5s_pct" in body:
                    kw["actual_5s_pct"] = body["actual_5s_pct"]
                changed = loop_memory.correct_reference(t.DATA, **kw)
                if changed is None:
                    raise _HttpError(409, "档案已变化，请刷新后重新确认。", err_code="reference_changed")
            return h.send({"updated": changed, "outbound_calls": 0})
        if route == "/personal/loop/dashboard":
            body = _read_json(h, n, limit=8192) if n > 0 else {}
            scope = str(body.get("account_scope") or "default").strip()
            trk = body.get("track")
            with lock:
                dash = loop_memory.get_loop_dashboard(t.DATA, account_scope=scope, track=str(trk) if trk else None)
                if body.get("include_references") is True:
                    t.require(isinstance(trk, str) and trk.strip() and isinstance(body.get("account_scope"), str)
                              and body["account_scope"].strip(), "请指定账号和内容类型。")
                    dash["references"] = loop_memory.reference_archive(t.DATA, scope, trk)
                    dash["withdrawn"] = loop_memory.reference_archive(t.DATA, scope, trk, withdrawn=True)
                    dash["pk_plans"] = loop_memory.pk_plans(t.DATA, scope, trk)
                    if body.get("include_trials") is True:
                        dash["trials"] = loop_memory.trial_list(t.DATA,scope,trk)
            return h.send(dash)
        if route == "/personal/loop/backtest":
            body = _read_json(h, n, limit=16384) if n > 0 else {}
            scope = str(body.get("account_scope") or "default").strip() or "default"
            trk = str(body.get("track") or "other").strip() or "other"
            req_tier = str(body.get("tier") or "").strip() or None
            req_model = str(body.get("model_id") or "").strip() or None
            req_mod = str(body.get("modality") or "").strip() or None
            req_aud = body.get("source_has_audio") if type(body.get("source_has_audio")) is bool else None
            req_bank = body.get("bank_sha") if ("bank_sha" in body) else None
            min_w = body.get("min_warmup", 5)
            lam_v = body.get("lam", 15.0)
            t.require(isinstance(min_w, int) and not isinstance(min_w, bool) and 5 <= min_w <= 20, "min_warmup 须为 5 到 20 的整数。")
            t.require(isinstance(lam_v, (int, float)) and not isinstance(lam_v, bool) and math.isfinite(float(lam_v)) and 1.0 <= float(lam_v) <= 200.0, "lam 须在 1 到 200 之间。")
            with lock:
                led = loop_memory.load_ledger(t.DATA)
                # Discover exact same-config cohorts that have 18d vectors in (scope, trk)
                cohort_counts: dict[tuple, int] = {}
                for rec in led.get("records") or []:
                    if rec.get("account_scope") != scope or rec.get("track") != trk:
                        continue
                    if rec.get("provenance") != "server_sealed" or rec.get("is_experimental"):
                        continue
                    if rec.get("status") != "settled" or rec.get("maturity") != "settled_24h" or not loop_memory._explicit_mature(rec):
                        continue
                    if not isinstance(rec.get("vec"), list) or len(rec.get("vec")) != 18:
                        continue
                    key = (
                        str(rec.get("tier") or ""),
                        str(rec.get("model_id") or ""),
                        str(rec.get("modality") or ""),
                        bool(rec.get("source_has_audio")),
                        loop_memory._norm_opt_bank(rec.get("bank_sha")),
                    )
                    cohort_counts[key] = cohort_counts.get(key, 0) + 1
                for ref in led.get("imported_references") or []:
                    if ref.get("account_scope") != scope or ref.get("track") != trk:
                        continue
                    if ref.get("withdrawn_at") or ref.get("provenance") != "imported_history_reference":
                        continue
                    if not isinstance(ref.get("vec"), list) or len(ref.get("vec")) != 18:
                        continue
                    key = (
                        str(ref.get("tier") or ""),
                        str(ref.get("model_id") or ""),
                        str(ref.get("modality") or ""),
                        bool(ref.get("source_has_audio")),
                        loop_memory._norm_opt_bank(ref.get("bank_sha")),
                    )
                    cohort_counts[key] = cohort_counts.get(key, 0) + 1

                def _matches(k: tuple) -> bool:
                    if req_tier is not None and k[0] != req_tier:
                        return False
                    if req_model is not None and k[1] != req_model:
                        return False
                    if req_mod is not None and k[2] != req_mod:
                        return False
                    if req_aud is not None and k[3] is not req_aud:
                        return False
                    if "bank_sha" in body and k[4] != loop_memory._norm_opt_bank(req_bank):
                        return False
                    return True

                avail = sorted(
                    [(k, cnt) for k, cnt in cohort_counts.items() if _matches(k)],
                    key=lambda x: (-x[1], x[0]),
                )
                if not avail:
                    bt = mm_engine.run_causal_backtest_stdlib([], min_warmup=min_w, lam=float(lam_v))
                    return h.send({
                        "account_scope": scope,
                        "track": trk,
                        "cohort": None,
                        "available_cohorts": [],
                        "backtest": bt,
                        "outbound_calls": 0,
                    })
                best_key = avail[0][0]
                rows = loop_memory.load_settled_mm_history(
                    t.DATA,
                    account_scope=scope,
                    track=trk,
                    tier=best_key[0],
                    model_id=best_key[1],
                    modality=best_key[2],
                    source_has_audio=best_key[3],
                    bank_sha=best_key[4],
                    dim=18,
                    include_imported_refs=True,
                )
            bt = mm_engine.run_causal_backtest_stdlib(rows, min_warmup=min_w, lam=float(lam_v))
            return h.send({
                "account_scope": scope,
                "track": trk,
                "cohort": {
                    "tier": best_key[0],
                    "model_id": best_key[1],
                    "modality": best_key[2],
                    "source_has_audio": best_key[3],
                    "bank_sha": best_key[4],
                    "n_rows": len(rows),
                },
                "available_cohorts": [
                    {
                        "tier": k[0],
                        "model_id": k[1],
                        "modality": k[2],
                        "source_has_audio": k[3],
                        "bank_sha": k[4],
                        "n_rows": cnt,
                    }
                    for k, cnt in avail
                ],
                "backtest": bt,
                "outbound_calls": 0,
            })
        if route == "/personal/loop/diagnose-ai":
            body = _read_json(h, n, limit=16384)
            return h.send(_diagnose_ai(h, body, api_key))
        if route == "/personal/script/analyze":
            body = _read_json(h, n, limit=65536)
            return h.send(_script_analyze(body))
        if route == "/personal/script/review-ai":
            body = _read_json(h, n, limit=65536)
            return h.send(_script_review_ai(h, body, api_key))
        if route == "/personal/loop/record":
            # Direct caller-supplied record is strictly tagged `manual_replay_unverified`
            # and excluded from official 24h Loop metrics & hypothesis promotion (P0-4!).
            body = _read_json(h, n, limit=65536)
            with lock:
                res = loop_memory.record_prepublish(
                    t.DATA,
                    opening_sha16=str(body.get("opening_sha16") or ""),
                    tier=str(body.get("tier") or "tier2_multimodal"),
                    predicted_pct=body.get("predicted_pct"),
                    account_scope=str(body.get("account_scope") or "default"),
                    track=str(body.get("track") or "other"),
                    model_id=str(body.get("model_id") or "manual_replay"),
                    provenance="manual_replay_unverified",
                    anchor_pct=body.get("anchor_pct"),
                    controls=body.get("controls"),
                    top_neighbors=body.get("top_neighbors"),
                    edit_advice=str(body.get("edit_advice") or ""),
                    vec=body.get("vec"),
                    bank_sha=body.get("bank_sha"),
                )
            return h.send(res)
        if route == "/personal/loop/settle":
            body = _read_json(h, n, limit=16384)
            tid = str(body.get("ticket_id") or "").strip()
            scope = str(body.get("account_scope") or "").strip()
            op16 = str(body.get("opening_sha16") or "").strip()
            t.require(bool(tid and scope and len(op16) >= 8), "正式结账必须同时提供 ticket_id、account_scope 与 opening_sha16。")
            with lock:
                res = loop_memory.settle_actual(
                    t.DATA,
                    opening_sha16=op16,
                    actual_pct=body.get("actual_pct"),
                    actual_5s_pct=body.get("actual_5s_pct"),
                    ticket_id=tid,
                    account_scope=scope,
                    published_at_epoch=body.get("published_at_epoch"),
                    observed_at_epoch=body.get("observed_at_epoch"),
                    require_ticket_id=True,
                )
            return h.send(res)
        if route == "/personal/loop/reflect":
            body = _read_json(h, n, limit=32768)
            tid = str(body.get("ticket_id") or "").strip()
            scope = str(body.get("account_scope") or "").strip()
            op16 = str(body.get("opening_sha16") or "").strip()
            t.require(bool(tid and scope and len(op16) >= 8), "沉淀经验必须同时提供 ticket_id、account_scope 与 opening_sha16。")
            with lock:
                res = loop_memory.commit_reflection(
                    t.DATA,
                    opening_sha16=op16,
                    lesson_text=str(body.get("lesson_text") or ""),
                    falsifiable_check=str(body.get("falsifiable_check") or ""),
                    ticket_id=tid,
                    account_scope=scope,
                    support_openings=body.get("support_openings"),
                    require_ticket_id=True,
                )
            return h.send(res)
        if route == "/personal/loop/evaluate":
            # Codex R96 P0-5: Promotion disabled until real server-bound paired treatment exists!
            body = _read_json(h, n, limit=16384)
            if "out_of_sample_gain_pp" in body:
                raise ValueError("增益必须由服务端计算，拒绝客户端自报。")
            scope = str(body.get("account_scope") or "").strip()
            hid = str(body.get("hypothesis_id") or "").strip()
            t.require(bool(scope and hid), "请提供 account_scope 与 hypothesis_id。")
            with lock:
                res = loop_memory.evaluate_hypothesis_server(
                    t.DATA,
                    hypothesis_id=hid,
                    account_scope=scope,
                )
            return h.send(res)
        if route == "/personal/mm/predict":
            # Strictly a client-supplied sandbox calculation route (Codex R94 P0-3 & P0-4):
            # - Requires explicit `scale` ("raw_0_10" or "norm_0_1"), NEVER infers from field shape!
            # - When `seal_to_loop=True`, ALWAYS tags provenance="client_sandbox_unverified" (NEVER `server_sealed`!).
            body = _read_json(h, n, limit=262144)
            q_scale = str(body.get("scale") or "").strip()
            t.require(q_scale in ("raw_0_10", "norm_0_1"), "必须显式声明 scale（raw_0_10 或 norm_0_1），拒绝自动猜测量纲。")
            q_raw = body.get("query_vec") if "query_vec" in body else body.get("query_18d")
            t.require(q_raw is not None, "缺少待测片多模态特征向量")
            q_vec = mm_engine.vector_from_18d(q_raw, scale=q_scale) if isinstance(q_raw, dict) else mm_engine.validate_vector(q_raw, scale=q_scale)
            hist = body.get("history_rows")
            if hist is None:
                hist = []
            t.require(isinstance(hist, list), "历史样本列表格式无效")
            clean_hist = []
            for item in hist:
                t.require(isinstance(item, dict) and "actual_pct" in item, "历史条目缺少 actual_pct")
                h_scale = str(item.get("scale") or "").strip()
                t.require(h_scale in ("raw_0_10", "norm_0_1"), "每条历史样本均必须显式声明 scale（raw_0_10 或 norm_0_1）。")
                v_raw = item.get("vec") if "vec" in item else item.get("raw_18d")
                t.require(v_raw is not None, "历史条目缺少特征向量")
                v = mm_engine.vector_from_18d(v_raw, scale=h_scale) if isinstance(v_raw, dict) else mm_engine.validate_vector(v_raw, scale=h_scale)
                clean_hist.append({
                    "op16": str(item.get("op16") or item.get("opening_sha16") or ""),
                    "actual_pct": mm_engine._check_finite_number(item["actual_pct"], "actual_pct", 0.0, 100.0),
                    "base_pred": item.get("base_pred"),
                    "vec": v,
                })
            seal_flag = _strict_bool(body, "seal_to_loop", False)
            trk = str(body.get("track") or "other").strip()
            q_op = str(body.get("opening_sha16") or "").strip().lower() or None
            res = mm_engine.mm_rap_predict(
                clean_hist,
                q_vec,
                track=trk,
                base_pred=body.get("base_pred"),
                temp=body.get("temp", 0.40),
                shrink_alpha=body.get("shrink_alpha", 0.45),
                query_op16=q_op,
            )
            res["provenance"] = "client_sandbox_unverified"
            if seal_flag:
                t.require(bool(q_op) and len(q_op) >= 8, "封存票据必须提供有效 opening_sha16")
                with lock:
                    sealed = loop_memory.record_prepublish(
                        t.DATA,
                        opening_sha16=q_op,
                        tier=str(body.get("tier") or "tier2_multimodal"),
                        predicted_pct=float(res["predicted_pct"]),
                        account_scope=str(body.get("account_scope") or "default"),
                        track=trk,
                        model_id=str(body.get("model_id") or res["mode"]),
                        provenance="client_sandbox_unverified",
                        base_pred=body.get("base_pred"),
                        anchor_pct=res.get("anchor_pct"),
                        controls=res.get("controls"),
                        top_neighbors=res.get("top_neighbors"),
                        edit_advice=str(body.get("edit_advice") or ""),
                        vec=q_vec,
                        bank_sha=body.get("bank_sha"),
                    )
                res["loop_sealed"] = True
                res["ticket_id"] = sealed["record"]["ticket_id"]
                res["ledger_sha"] = sealed["ledger_sha"]
                res["reused"] = sealed["reused"]
            return h.send(res)
        if route == "/personal/flagship/preview":
            # End-to-end real video upload route (Codex R94 P0-2, P0-4, P0-5, P0-6, P0-7 FIXED!):
            # - Strict <2.000s boundary-invariant slice (shared display origin, zero metadata)
            # - Loads REAL same-account, same-track, server-sealed, 24h-settled history from ledger!
            # - Single-use preview_token bound to (account_scope, track, tier, model_id, opening_sha16, payload_sha, bank_sha, expiry, max_requests=1)
            # - Atomically consumes token & deduplicates in-flight/repeat requests -> EXACTLY 1 provider call!
            # - NEVER injects advisory/experience text into external scoring prompt (`history_text_sent: False`)!
            ext = get("ext").lower()
            t.require(ext in ("mp4", "mov", "mkv", "webm") and n > 0, "请选择有效视频")
            tier = get("tier") or "tier1_local"
            t.require(tier in ("tier1_local", "tier2_multimodal", "tier3_flagship"), "档位仅支持 tier1_local、tier2_multimodal 或 tier3_flagship")
            trk = (get("track") or "other").strip()
            scope = (get("account_scope") or "default").strip() or "default"
            consent = get("consent") or ""
            ptok = (get("preview_token") or "").strip()
            bank_sha = (get("bank_sha") or "").strip() or None
            pred_profile = (get("prediction_profile") or "official_strict").strip() or "official_strict"
            t.require(pred_profile in ("official_strict", "history_trained"), "prediction_profile 仅支持 official_strict 或 history_trained")
            t.require(
                not (tier == "tier1_local" and pred_profile == "history_trained"),
                "本机免费档不提取 18 维内容特征，无法运行 history_trained 模式；请切换至豆包或 Gemini 档位。",
            )
            applied_hyp = (get("applied_hypothesis_id") or "").strip() or None
            if applied_hyp:
                raise ValueError("当前版本未开启服务端干预对照试验，暂不接受客户端自报 applied_hypothesis_id。")

            with tempfile.TemporaryDirectory() as d:
                video = Path(d) / ("upload." + ext)
                with video.open("xb") as fp:
                    remaining = n
                    while remaining:
                        part = h._read_body(min(remaining, 1024 * 1024))
                        t.require(len(part) > 0, "文件读取不完整")
                        fp.write(part)
                        remaining -= len(part)
                clip_dst = Path(d) / "strict_2s.mp4"
                sliced = mm_engine.slice_strict_2s_mp4(video, clip_dst)
                payload_sha = sliced["sha256"]
                op16 = payload_sha[:16]
                clip_bytes = clip_dst.read_bytes()
                src_has_aud = bool(sliced["has_audio"])

                if tier == "tier1_local":
                    t1_mod = "local_strict_2s_slice"
                    t1_model = "tier1_local_baseline"
                    t1_card = mm_engine.build_local_tier1_audience_card()
                    with lock:
                        existing_t1 = loop_memory.find_existing_ticket(
                            t.DATA,
                            account_scope=scope, track=trk, tier=tier, model_id=t1_model,
                            bank_sha=bank_sha, opening_sha16=op16, provenance="server_sealed",
                        )
                        if existing_t1 is not None and existing_t1.get("source_has_audio") is not src_has_aud:
                            raise _HttpError(409, "这条旧记录的声音标注与本次不一致。原记录已保留，本次没有发送。", err_code="legacy_audio_mismatch")
                        if existing_t1 is not None:
                            snap = dict(existing_t1.get("prediction_snapshot") or {})
                            if existing_t1.get("shadow_challenger") is not None and "shadow_challenger" not in snap:
                                snap["shadow_challenger"] = existing_t1.get("shadow_challenger")
                            ctl = existing_t1.get("controls") or {}
                            return h.send({
                                "dry_run": False,
                                "reused": True,
                                "account_scope": scope,
                                "tier": tier,
                                "track": trk,
                                "opening_sha16": op16,
                                "payload_sha": payload_sha,
                                "outbound_calls": 0,
                                "algorithm_version": existing_t1.get("algorithm_version") or mm_engine.VERSION,
                                "modality": existing_t1.get("modality") or t1_mod,
                                "source_has_audio": bool(existing_t1.get("source_has_audio")),
                                "sent_audio_to_cloud": False,
                                "silence_padded": bool(existing_t1.get("silence_padded")),
                                "includes_audio": False,
                                "includes_audio_to_cloud": False,
                                "history_text_sent": False,
                                "settled_history_count": ctl.get("n_settled", 0),
                                "imported_reference_count": ctl.get("n_imported_ref", 0),
                                "settled_prepublish_count": ctl.get("n_prepublish_settled", ctl.get("n_settled", 0)),
                                "effective_reference_count": ctl.get("n_settled", 0),
                                "prior_applied": False,
                                "prior_version": None,
                                "prediction": snap,
                                "audience_card": existing_t1.get("audience_card") or t1_card,
                                "sliced_bytes": sliced["bytes"],
                                "has_audio": src_has_aud,
                                "audio_offset_s": sliced["audio_offset_s"],
                                "ticket_id": existing_t1["ticket_id"],
                                "ledger_sha": loop_memory._canonical_sha(loop_memory.load_ledger(t.DATA)),
                            })
                        hist_t1 = loop_memory.load_settled_mm_history(
                            t.DATA, account_scope=scope, track=trk, tier=tier, model_id=t1_model,
                            modality=t1_mod, bank_sha=bank_sha, source_has_audio=src_has_aud, dim=0, exclude_opening=op16,
                            include_imported_refs=True,
                        )
                        ys = [r["actual_pct"] for r in hist_t1]
                        n_s = len(ys)
                        n_imp_t1 = sum(1 for r in hist_t1 if r.get("source_kind") == "imported_history_reference")
                        n_pre_t1 = n_s - n_imp_t1
                        fs_t1 = mm_engine.fixed_share_level_base_stdlib(ys)
                        pred_val = round(float(fs_t1["base_pred"]), 1) if n_s >= 5 else 35.0
                        est_t1 = {
                            "ready": (n_s >= 5),
                            "mode": "tier1_local_history_mean" if n_s >= 5 else "tier1_cold_start_constant35",
                            "is_cold_start_fixed_baseline": (n_s < 5),
                            "display_suppress_primary_number": (n_s < 5),
                            "cold_start_headline": ("同类参考不足，暂不给这条片估数" if n_s < 5 else None),
                            "prediction_mode": "base_only",
                            "prediction_mode_note": (
                                "本机免费档仅按历史水平基线估算（prediction_mode=base_only），未分析单条新片内容。"
                                if n_s >= 5
                                else "本机免费档同类参考不足 5 条，暂不对单条内容估数；票据详情内仅保留系统固定对照 35.0%（prediction_mode=base_only）。"
                            ),
                            "loop_learning_state": "activated_warming" if n_s >= 5 else "cold_start",
                            "algorithm_version": mm_engine.VERSION,
                            "track_class": mm_engine.TRACK_CLASS.get(trk, "unknown"),
                            "prior_applied": False,
                            "prior_version": None,
                            "predicted_pct": pred_val,
                            "final_predicted_pct": pred_val,
                            "raw_pred": round(float(pred_val), 4),
                            "base_pred": pred_val,
                            "level_reference_pct": round(float(fs_t1["base_pred"]), 2) if n_s >= 5 else None,
                            "level_reference_kind": ("dynamic_fixed_share" if fs_t1["active"] else "account_mean") if n_s >= 5 else "cold_start_fixed_35",
                            "anchor_pct": round(sum(ys) / n_s, 2) if n_s else None,
                            "delta_pp": 0.0,
                            "content_adjustment_enabled": False,
                            "content_adjustment_status": "disabled_local_tier",
                            "content_adjustment_pp": 0.0,
                            "reference_count": n_s,
                            "imported_reference_count": n_imp_t1,
                            "official_settled_count": n_pre_t1,
                            "matured_error_steps_used": 0,
                            "level_base_info": fs_t1,
                            "top_neighbors": [],
                            "shadow_challenger": {
                                "challenger_id": "joint_ridge_all_eligible_v1",
                                "visibility": "research_shadow_only",
                                "replaces_official_prediction": False,
                                "status": "disabled_local_tier",
                                "reason": "本机免费版不提取多模态内容向量，不运行联合回归旁路。",
                                "predicted_pct": None,
                            },
                            "controls": {
                                "n_settled": n_s,
                                "n_imported_ref": n_imp_t1,
                                "n_prepublish_settled": n_pre_t1,
                                "mean": round(sum(ys) / n_s, 2) if n_s else None,
                                "recent5": round(sum(ys[-5:]) / 5.0, 2) if n_s >= 5 else None,
                            },
                        }
                        loop_memory.freeze_sources(t.DATA,est_t1,hist_t1,scope,trk,op16)
                        sealed_t1 = loop_memory.record_prepublish(
                            t.DATA,
                            opening_sha16=op16, tier=tier, predicted_pct=float(est_t1["predicted_pct"]),
                            account_scope=scope, track=trk, model_id=t1_model,
                            algorithm_version=mm_engine.VERSION, provenance="server_sealed",
                            base_pred=est_t1["base_pred"], anchor_pct=est_t1["anchor_pct"],
                            controls=est_t1["controls"], prediction_snapshot=est_t1,
                            audience_card=t1_card,
                            modality=t1_mod, source_has_audio=src_has_aud, sent_audio_to_cloud=False,
                            silence_padded=(not src_has_aud), includes_audio=False,
                            prior_applied=False, prior_version=None, bank_sha=bank_sha,
                            opening_content_id_v1=sliced.get("opening_content_id_v1"),
                        )
                    return h.send({
                        "dry_run": False,
                        "reused": False,
                        "account_scope": scope,
                        "tier": tier,
                        "track": trk,
                        "opening_sha16": op16,
                        "payload_sha": payload_sha,
                        "outbound_calls": 0,
                        "algorithm_version": mm_engine.VERSION,
                        "modality": t1_mod,
                        "source_has_audio": src_has_aud,
                        "sent_audio_to_cloud": False,
                        "silence_padded": (not src_has_aud),
                        "includes_audio": False,
                        "includes_audio_to_cloud": False,
                        "history_text_sent": False,
                        "settled_history_count": n_s,
                        "imported_reference_count": n_imp_t1,
                        "settled_prepublish_count": n_pre_t1,
                        "effective_reference_count": n_s,
                        "prior_applied": False,
                        "prior_version": None,
                        "prediction": est_t1,
                        "audience_card": t1_card,
                        "sliced_bytes": sliced["bytes"],
                        "has_audio": src_has_aud,
                        "audio_offset_s": sliced["audio_offset_s"],
                        "ticket_id": sealed_t1["record"]["ticket_id"],
                        "ledger_sha": sealed_t1["ledger_sha"],
                    })

                need_consent = "flagship-one-clip" if tier == "tier3_flagship" else "tier2-one-clip"
                target_model = "gemini-4-neon" if tier == "tier3_flagship" else "doubao-seed-2-2-turbo-261215"
                provider_target = "google_gemini_api" if tier == "tier3_flagship" else "volcengine_ark_api"
                will_audio = bool(tier == "tier3_flagship" and src_has_aud)
                will_modality = (
                    ("native_video_audio_2s" if src_has_aud else "native_video_silent_2s")
                    if tier == "tier3_flagship"
                    else "vision_6frame_strip_no_audio"
                )
                will_silence_pad = bool(tier == "tier3_flagship" and not src_has_aud)

                # Dry-run preview (missing consent -> 0 outbound calls, mints bound preview_token!)
                if consent != need_consent:
                    with lock:
                        hist = loop_memory.load_settled_mm_history(
                            t.DATA, account_scope=scope, track=trk, tier=tier,
                            model_id=target_model, modality=will_modality, bank_sha=bank_sha,
                            source_has_audio=src_has_aud,
                            dim=18, exclude_opening=op16, include_imported_refs=True,
                        )
                        n_imp_dry = sum(1 for r in hist if r.get("source_kind") == "imported_history_reference")
                        n_pre_dry = len(hist) - n_imp_dry
                        previews = _state(h).setdefault("flagship_previews", {})
                        tok_id = secrets.token_hex(16)
                        previews[tok_id] = {
                            "account_scope": scope,
                            "track": trk,
                            "tier": tier,
                            "model_id": target_model,
                            "opening_sha16": op16,
                            "payload_sha": payload_sha,
                            "bank_sha": bank_sha,
                            "prediction_profile": pred_profile,
                            "max_requests": 1,
                            "used": False,
                            "expires_at": time.time() + 600.0,
                        }
                        _prune_old(previews, 32)
                    return h.send({
                        "dry_run": True,
                        "preview_token": tok_id,
                        "consent_required": need_consent,
                        "account_scope": scope,
                        "tier": tier,
                        "track": trk,
                        "prediction_profile": pred_profile,
                        "opening_sha16": op16,
                        "payload_sha": payload_sha,
                        "settled_history_count": len(hist),
                        "imported_reference_count": n_imp_dry,
                        "settled_prepublish_count": n_pre_dry,
                        "effective_reference_count": len(hist),
                        "outbound_calls": 0,
                        "algorithm_version": mm_engine.VERSION,
                        "provider_target": provider_target,
                        "model_id": target_model,
                        "will_send_modality": will_modality,
                        "source_has_audio": src_has_aud,
                        "sent_audio_to_cloud": will_audio,
                        "silence_padded": will_silence_pad,
                        "includes_audio_to_cloud": will_audio,
                        "history_text_sent": False,
                        "max_requests": 1,
                        "expires_in_s": 600,
                        "sliced_bytes": sliced["bytes"],
                        "metadata_stripped": True,
                        "note": "尚未收到明确外发授权，已完成本地严格前 2 秒裁剪预检（0 次云端请求）。确认后请携带 consent 与 preview_token 重试。",
                    })

                inflight_key = (scope, trk, tier, target_model, bank_sha or "", op16, pred_profile)
                with lock:
                    existing = loop_memory.find_existing_ticket(
                        t.DATA,
                        account_scope=scope,
                        track=trk,
                        tier=tier,
                        model_id=target_model,
                        bank_sha=bank_sha,
                        opening_sha16=op16,
                        provenance="server_sealed",
                    )
                    if existing is not None and existing.get("source_has_audio") is not src_has_aud:
                        raise _HttpError(409, "这条旧记录的声音标注与本次不一致。原记录已保留，本次没有发送。", err_code="legacy_audio_mismatch")
                    ht_ckey = _ht_cache_key(
                        account_scope=scope, track=trk, tier=tier, model_id=target_model,
                        modality=will_modality, source_has_audio=src_has_aud, opening_sha16=op16,
                    )
                    cached_ht_src = None
                    if pred_profile == "history_trained":
                        if existing is not None and isinstance(existing.get("vec"), list) and len(existing["vec"]) == 18:
                            cached_ht_src = existing
                        else:
                            cached_ht_src = _load_ht_cached_feature(ht_ckey)
                    if cached_ht_src is not None and pred_profile == "history_trained":
                        # Zero-extra-API-cost reuse: recompute history_trained content prediction from cached 18d vec!
                        hist_ht = loop_memory.load_settled_mm_history(
                            t.DATA, account_scope=scope, track=trk, tier=tier,
                            model_id=target_model, modality=cached_ht_src.get("modality") or will_modality,
                            bank_sha=bank_sha, source_has_audio=bool(cached_ht_src.get("source_has_audio", src_has_aud)),
                            dim=18, exclude_opening=op16, include_imported_refs=True,
                        )
                        n_imp_ht = sum(1 for r in hist_ht if r.get("source_kind") == "imported_history_reference")
                        n_pre_ht = len(hist_ht) - n_imp_ht
                        est_ht = mm_engine.predict_complete_stdlib(
                            hist_ht,
                            cached_ht_src["vec"],
                            track=trk,
                            query_op16=op16,
                            use_fixed_share_base=True,
                            expected_config={
                                "tier": tier,
                                "model_id": target_model,
                                "modality": cached_ht_src.get("modality") or will_modality,
                                "source_has_audio": bool(cached_ht_src.get("source_has_audio", src_has_aud)),
                            },
                            prediction_profile="history_trained",
                        )
                        est_ht.pop("expert_raw_18_internal", None)
                        est_ht.setdefault("controls", {})
                        est_ht["controls"]["n_imported_ref"] = n_imp_ht
                        est_ht["controls"]["n_prepublish_settled"] = n_pre_ht
                        est_ht["controls"]["n_settled"] = len(hist_ht)
                        reused_card = cached_ht_src.get("audience_card")
                        reused_brief = (
                            mm_engine.build_shot_revision_brief_stdlib(
                                audience_card=reused_card,
                                shortboard_alert=est_ht.get("shortboard_alert_2s"),
                                source_has_audio=bool(cached_ht_src.get("source_has_audio", src_has_aud)),
                                audio_observed=bool(cached_ht_src.get("includes_audio")),
                                predicted_pct=est_ht.get("predicted_pct"),
                                shadow_pct=(est_ht.get("shadow_challenger") or {}).get("predicted_pct"),
                                track=trk,
                            )
                            if (isinstance(reused_card, dict) and reused_card.get("feedback_present"))
                            else None
                        )
                        return h.send({
                            "dry_run": False,
                            "reused": True,
                            "account_scope": scope,
                            "tier": tier,
                            "track": trk,
                            "prediction_profile": "history_trained",
                            "counts_toward_official_prepublish": False,
                            "opening_sha16": op16,
                            "payload_sha": payload_sha,
                            "outbound_calls": 0,
                            "algorithm_version": mm_engine.VERSION,
                            "modality": cached_ht_src.get("modality") or will_modality,
                            "source_has_audio": bool(cached_ht_src.get("source_has_audio", src_has_aud)),
                            "sent_audio_to_cloud": bool(cached_ht_src.get("sent_audio_to_cloud")),
                            "silence_padded": bool(cached_ht_src.get("silence_padded")),
                            "includes_audio": bool(cached_ht_src.get("includes_audio")),
                            "history_text_sent": False,
                            "settled_history_count": len(hist_ht),
                            "imported_reference_count": n_imp_ht,
                            "settled_prepublish_count": n_pre_ht,
                            "effective_reference_count": len(hist_ht),
                            "prior_applied": False,
                            "prior_version": None,
                            "prediction": est_ht,
                            "seen_0_1s": cached_ht_src.get("seen_0_1s", ""),
                            "seen_1_2s": cached_ht_src.get("seen_1_2s", ""),
                            "one_line_edit_tip": cached_ht_src.get("edit_advice", "") or cached_ht_src.get("one_line_edit_tip", ""),
                            "edit_advice_present": bool(cached_ht_src.get("edit_advice_present")),
                            "audience_card": reused_card,
                            "shot_revision_brief": reused_brief,
                            "ticket_id": None,
                            "ledger_sha": loop_memory._canonical_sha(loop_memory.load_ledger(t.DATA)),
                        })
                    if existing is not None and pred_profile == "official_strict":
                        if ptok:
                            previews = _state(h).setdefault("flagship_previews", {})
                            rec_tok = previews.get(ptok)
                            if rec_tok is not None and (
                                rec_tok["account_scope"] != scope
                                or rec_tok["track"] != trk
                                or rec_tok["tier"] != tier
                                or rec_tok["payload_sha"] != payload_sha
                                or rec_tok["bank_sha"] != bank_sha
                            ):
                                raise _HttpError(409, "预览令牌与当前账号、赛道或视频内容不匹配，请重新预检。", err_code="preview_token_mismatch")
                        snap = dict(existing.get("prediction_snapshot") or {
                            "ready": ((existing.get("controls") or {}).get("n_settled", 0) >= 5),
                            "predicted_pct": existing["predicted_pct"],
                            "base_pred": existing.get("base_pred"),
                            "anchor_pct": existing.get("anchor_pct"),
                            "controls": existing.get("controls") or {},
                            "top_neighbors": existing.get("top_neighbors") or [],
                        })
                        if existing.get("shadow_challenger") is not None and "shadow_challenger" not in snap:
                            snap["shadow_challenger"] = existing.get("shadow_challenger")
                        snap.setdefault("prediction_profile", "official_strict")
                        snap.setdefault("counts_toward_official_prepublish", True)
                        if (
                            snap.get("prediction_mode") == "base_only"
                            and (snap.get("shadow_challenger") or {}).get("status") == "ready"
                            and "history_trained" not in str(snap.get("prediction_mode_note") or "")
                        ):
                            snap["prediction_mode_note"] = (
                                str(snap.get("prediction_mode_note") or "").rstrip("。")
                                + "。如需基于已导入旧片直接按新片内容区分预测（含防漂移护栏、独立于 24h 正式票），"
                                "请显式传入 prediction_profile=history_trained（已试映片段 0 额外 API 费用）。"
                            )
                        reused_card = existing.get("audience_card")
                        reused_brief = (
                            mm_engine.build_shot_revision_brief_stdlib(
                                audience_card=reused_card,
                                shortboard_alert=snap.get("shortboard_alert_2s"),
                                source_has_audio=bool(existing.get("source_has_audio")),
                                audio_observed=bool(existing.get("includes_audio")),
                                predicted_pct=snap.get("predicted_pct"),
                                shadow_pct=(snap.get("shadow_challenger") or {}).get("predicted_pct"),
                                track=trk,
                            )
                            if (tier != "tier1_local" and isinstance(reused_card, dict) and reused_card.get("feedback_present"))
                            else None
                        )
                        return h.send({
                            "dry_run": False,
                            "reused": True,
                            "account_scope": scope,
                            "tier": tier,
                            "track": trk,
                            "prediction_profile": "official_strict",
                            "counts_toward_official_prepublish": True,
                            "opening_sha16": op16,
                            "payload_sha": payload_sha,
                            "outbound_calls": 0,
                            "algorithm_version": existing.get("algorithm_version") or mm_engine.VERSION,
                            "modality": existing.get("modality") or will_modality,
                            "source_has_audio": bool(existing.get("source_has_audio")),
                            "sent_audio_to_cloud": bool(existing.get("sent_audio_to_cloud")),
                            "silence_padded": bool(existing.get("silence_padded")),
                            "includes_audio": bool(existing.get("includes_audio")),
                            "history_text_sent": False,
                            "settled_history_count": (existing.get("controls") or {}).get("n_settled", 0),
                            "imported_reference_count": (existing.get("controls") or {}).get("n_imported_ref", 0),
                            "settled_prepublish_count": (existing.get("controls") or {}).get("n_prepublish_settled", (existing.get("controls") or {}).get("n_settled", 0)),
                            "effective_reference_count": (existing.get("controls") or {}).get("n_settled", 0),
                            "prior_applied": bool(existing.get("prior_applied")),
                            "prior_version": existing.get("prior_version"),
                            "prediction": snap,
                            "seen_0_1s": existing.get("seen_0_1s", ""),
                            "seen_1_2s": existing.get("seen_1_2s", ""),
                            "one_line_edit_tip": existing.get("edit_advice", ""),
                            "edit_advice_present": bool(existing.get("edit_advice_present")),
                            "audience_card": reused_card,
                            "shot_revision_brief": reused_brief,
                            "ticket_id": existing["ticket_id"],
                            "ledger_sha": loop_memory._canonical_sha(loop_memory.load_ledger(t.DATA)),
                        })

                    previews = _state(h).setdefault("flagship_previews", {})
                    rec_tok = previews.get(ptok) if ptok else None
                    if rec_tok is None:
                        raise _HttpError(409, "外发云端模型前必须先完成预检并携带有效 preview_token。", err_code="preview_token_required")
                    if (
                        rec_tok["account_scope"] != scope
                        or rec_tok["track"] != trk
                        or rec_tok["tier"] != tier
                        or rec_tok["model_id"] != target_model
                        or rec_tok["opening_sha16"] != op16
                        or rec_tok["payload_sha"] != payload_sha
                        or rec_tok["bank_sha"] != bank_sha
                        or rec_tok.get("prediction_profile", "official_strict") != pred_profile
                    ):
                        raise _HttpError(409, "账号、赛道或视频已变动，原预览令牌已失效，请重新预检。", err_code="preview_token_mismatch")
                    if rec_tok.get("used"):
                        raise _HttpError(409, "该预览令牌已使用，请重新预检后再发起新请求。", err_code="preview_token_used")
                    if time.time() > float(rec_tok.get("expires_at") or 0.0):
                        raise _HttpError(409, "预览令牌已过期，请重新预检。", err_code="preview_token_expired")

                    inflight = _state(h).setdefault("flagship_inflight", set())
                    if inflight_key in inflight:
                        raise _HttpError(409, "同一开头的云端试映请求正在执行中，请勿重复提交。", err_code="request_in_flight")

                    if tier == "tier3_flagship":
                        gkey = api_key or os.environ.get("GEMINI_API_KEY", "").strip()
                        t.require(bool(gkey), "未配置 Gemini 密钥，进阶旗舰版拒绝静默降级。")
                    else:
                        ark = os.environ.get("ARK_API_KEY", "").strip() or os.environ.get("DOUBAO_API_KEY", "").strip()
                        t.require(bool(ark), "未配置主力版多模态密钥，拒绝静默降级。")

                    rec_tok["used"] = True
                    inflight.add(inflight_key)

                try:
                    if tier == "tier3_flagship":
                        cloud = mm_engine.call_gemini_neon_native_mp4(gkey, clip_bytes, source_has_audio=src_has_aud)
                    else:
                        strip_p = Path(d) / "strip.jpg"
                        mm_engine.subprocess.run([
                            "ffmpeg", "-v", "error", "-y", "-nostdin", "-i", str(clip_dst),
                            "-vf", "fps=3,scale=216:384:force_original_aspect_ratio=decrease,pad=216:384:(ow-iw)/2:(oh-ih)/2:black,tile=6x1",
                            "-frames:v", "1", "-q:v", "3", str(strip_p),
                        ], check=True, timeout=30)
                        cloud = mm_engine.call_openai_compat_18d(
                            ark, "https://ark.cn-beijing.volces.com/api/v3",
                            target_model, strip_p.read_bytes(), source_has_audio=src_has_aud,
                        )
                    with lock:
                        # Codex R98 P0 + R102 history-reference bridge:
                        # Strictly same-config (account, track, tier, model, modality, audio, exact bank_sha)!
                        hist = loop_memory.load_settled_mm_history(
                            t.DATA, account_scope=scope, track=trk, tier=tier,
                            model_id=cloud["model"], modality=cloud["modality"], bank_sha=bank_sha,
                            source_has_audio=bool(cloud["source_has_audio"]),
                            dim=18, exclude_opening=op16, include_imported_refs=True,
                        )
                        n_imp = sum(1 for r in hist if r.get("source_kind") == "imported_history_reference")
                        n_pre = len(hist) - n_imp
                        est = mm_engine.predict_complete_stdlib(
                            hist,
                            cloud["vec"],
                            track=trk,
                            query_op16=op16,
                            use_fixed_share_base=True,
                            expected_config={
                                "tier": tier,
                                "model_id": cloud["model"],
                                "modality": cloud["modality"],
                                "source_has_audio": bool(cloud["source_has_audio"]),
                            },
                            prediction_profile=pred_profile,
                        )
                        expert_raw_18 = est.pop("expert_raw_18_internal", None)
                        est.setdefault("controls", {})
                        est["controls"]["n_imported_ref"] = n_imp
                        est["controls"]["n_prepublish_settled"] = n_pre
                        est["controls"]["n_settled"] = len(hist)
                        if pred_profile == "official_strict":
                            loop_memory.freeze_sources(t.DATA,est,hist,scope,trk,op16)
                            sealed = loop_memory.record_prepublish(
                                t.DATA,
                                opening_sha16=op16,
                                tier=tier,
                                predicted_pct=float(est["predicted_pct"]),
                                account_scope=scope,
                                track=trk,
                                model_id=cloud["model"],
                                algorithm_version=mm_engine.VERSION,
                                provenance="server_sealed",
                                base_pred=est.get("base_pred"),
                                anchor_pct=est.get("anchor_pct"),
                                controls=est.get("controls"),
                                top_neighbors=est.get("top_neighbors"),
                                prediction_snapshot=est,
                                audience_card=cloud.get("audience_card"),
                                expert_raw_18=expert_raw_18,
                                prior_applied=bool(est["prior_applied"]),
                                prior_version=est["prior_version"],
                                edit_advice=cloud.get("one_line_edit_tip", ""),
                                edit_advice_present=bool(cloud.get("edit_advice_present")),
                                seen_0_1s=cloud.get("seen_0_1s", ""),
                                seen_1_2s=cloud.get("seen_1_2s", ""),
                                modality=cloud["modality"],
                                source_has_audio=bool(cloud["source_has_audio"]),
                                sent_audio_to_cloud=bool(cloud["sent_audio_to_cloud"]),
                                silence_padded=bool(cloud["silence_padded"]),
                                includes_audio=bool(cloud["includes_audio"]),
                                vec=cloud["vec"],
                                bank_sha=bank_sha,
                                shadow_challenger=est.get("shadow_challenger"),
                                opening_content_id_v1=sliced.get("opening_content_id_v1"),
                            )
                            sealed_tid = sealed["record"]["ticket_id"]
                            sealed_sha = sealed["ledger_sha"]
                        else:
                            _save_ht_cached_feature(ht_ckey, {
                                "opening_sha16": op16,
                                "account_scope": scope,
                                "track": trk,
                                "tier": tier,
                                "model_id": cloud["model"],
                                "modality": cloud["modality"],
                                "source_has_audio": bool(cloud["source_has_audio"]),
                                "sent_audio_to_cloud": bool(cloud["sent_audio_to_cloud"]),
                                "silence_padded": bool(cloud["silence_padded"]),
                                "includes_audio": bool(cloud["includes_audio"]),
                                "vec": cloud["vec"],
                                "seen_0_1s": cloud.get("seen_0_1s", ""),
                                "seen_1_2s": cloud.get("seen_1_2s", ""),
                                "edit_advice": cloud.get("one_line_edit_tip", ""),
                                "edit_advice_present": bool(cloud.get("edit_advice_present")),
                                "audience_card": cloud.get("audience_card"),
                                "cached_at_epoch": time.time(),
                            })
                            sealed_tid = None
                            sealed_sha = loop_memory._canonical_sha(loop_memory.load_ledger(t.DATA))
                finally:
                    with lock:
                        _state(h).setdefault("flagship_inflight", set()).discard(inflight_key)

                live_card = cloud.get("audience_card")
                live_brief = (
                    mm_engine.build_shot_revision_brief_stdlib(
                        audience_card=live_card,
                        shortboard_alert=est.get("shortboard_alert_2s"),
                        source_has_audio=bool(cloud["source_has_audio"]),
                        audio_observed=bool(cloud["includes_audio"]),
                        predicted_pct=est.get("predicted_pct"),
                        shadow_pct=(est.get("shadow_challenger") or {}).get("predicted_pct"),
                        track=trk,
                    )
                    if (tier != "tier1_local" and isinstance(live_card, dict) and live_card.get("feedback_present"))
                    else None
                )
                return h.send({
                    "dry_run": False,
                    "reused": False,
                    "account_scope": scope,
                    "tier": tier,
                    "track": trk,
                    "prediction_profile": pred_profile,
                    "counts_toward_official_prepublish": (pred_profile == "official_strict"),
                    "opening_sha16": op16,
                    "payload_sha": payload_sha,
                    "outbound_calls": 1,
                    "algorithm_version": mm_engine.VERSION,
                    "modality": cloud["modality"],
                    "source_has_audio": bool(cloud["source_has_audio"]),
                    "sent_audio_to_cloud": bool(cloud["sent_audio_to_cloud"]),
                    "silence_padded": bool(cloud["silence_padded"]),
                    "includes_audio": bool(cloud["includes_audio"]),
                    "history_text_sent": False,
                    "settled_history_count": len(hist),
                    "imported_reference_count": n_imp,
                    "settled_prepublish_count": n_pre,
                    "effective_reference_count": len(hist),
                    "prior_applied": bool(est["prior_applied"]),
                    "prior_version": est["prior_version"],
                    "prediction": est,
                    "seen_0_1s": cloud["seen_0_1s"],
                    "seen_1_2s": cloud["seen_1_2s"],
                    "one_line_edit_tip": cloud["one_line_edit_tip"],
                    "edit_advice_present": bool(cloud["edit_advice_present"]),
                    "audience_card": live_card,
                    "shot_revision_brief": live_brief,
                    "ticket_id": sealed_tid,
                    "ledger_sha": sealed_sha,
                })
        if route == "/personal/pk/stage":
            # Hero Pillar 1 (step 0): Stream raw candidate video -> strict <2.000s local slice (0 cloud calls!)
            ext = get("ext").lower()
            t.require(ext in ("mp4", "mov", "mkv", "webm") and n > 0, "请选择有效候选视频")
            scope = (get("account_scope") or "default").strip() or "default"
            with tempfile.TemporaryDirectory() as d:
                video = Path(d) / ("cand." + ext)
                with video.open("xb") as fp:
                    remaining = n
                    while remaining:
                        part = h._read_body(min(remaining, 1024 * 1024))
                        t.require(len(part) > 0, "文件读取不完整")
                        fp.write(part)
                        remaining -= len(part)
                clip_dst = Path(d) / "strict_2s.mp4"
                sliced = mm_engine.slice_strict_2s_mp4(video, clip_dst)
                clip_bytes = clip_dst.read_bytes()
                audio_probe_wav_2s = None
                if sliced.get("has_audio"):
                    try:
                        ap2 = mm_engine.extract_native_audio_probe_wav(video, Path(d) / "probe_audio_2s.wav", window_sec=2.0)
                    except Exception:
                        ap2 = None
                    audio_probe_wav_2s = ap2 if ap2 else pk_fact_verify.NATIVE_AUDIO_PROBE_FAILED
                from urllib.parse import parse_qs, urlsplit
                qs_5s = (parse_qs(urlsplit(h.path).query).get("include_5s") or [""])[0].strip().lower()
                want_5s = (get("include_5s").lower() in ("1", "true", "yes")) or (qs_5s in ("1", "true", "yes"))
                sliced_5s = None
                clip_bytes_5s = None
                audio_probe_wav_5s = None
                five_sec_unavail = None
                if want_5s:
                    clip_dst_5s = Path(d) / "strict_5s.mp4"
                    try:
                        sliced_5s = mm_engine.slice_strict_5s_mp4(video, clip_dst_5s)
                        clip_bytes_5s = clip_dst_5s.read_bytes()
                        if sliced_5s.get("has_audio"):
                            try:
                                ap5 = mm_engine.extract_native_audio_probe_wav(
                                    video, Path(d) / "probe_audio_5s.wav", window_sec=5.0
                                )
                            except Exception:
                                ap5 = None
                            audio_probe_wav_5s = ap5 if ap5 else pk_fact_verify.NATIVE_AUDIO_PROBE_FAILED
                    except ValueError as exc5:
                        # P1-1: Never break valid 2s staging when clip is shorter than 5s!
                        five_sec_unavail = str(exc5)
            sid = secrets.token_hex(12)
            with lock:
                staged = _state(h).setdefault("pk_staged", {})
                staged[sid] = {
                    "account_scope": scope,
                    "opening_sha16": sliced["sha256"][:16],
                    "opening_content_id_v1": sliced.get("opening_content_id_v1"),
                    "payload_sha": sliced["sha256"],
                    "has_audio": bool(sliced["has_audio"]),
                    "bytes": clip_bytes,
                    "audio_probe_wav_2s": audio_probe_wav_2s,
                    "bytes_5s": clip_bytes_5s,
                    "audio_probe_wav_5s": audio_probe_wav_5s,
                    "payload_sha_5s": sliced_5s["sha256"] if sliced_5s else None,
                    "has_audio_5s": bool(sliced_5s["has_audio"]) if sliced_5s else False,
                    "duration_5s": sliced_5s["video_duration_s"] if sliced_5s else None,
                    "five_sec_unavailable_reason": five_sec_unavail,
                    "strip_5s_jpg": None,
                    "strip_5s_sha": None,
                    "expires_at": time.time() + 1800.0,
                }
                _prune_old(staged, 16)
            return h.send({
                "stage_id": sid,
                "account_scope": scope,
                "opening_sha16": sliced["sha256"][:16],
                "payload_sha": sliced["sha256"],
                "source_has_audio": bool(sliced["has_audio"]),
                "sliced_bytes": len(clip_bytes),
                "has_5s_slice": bool(clip_bytes_5s),
                "payload_sha_5s": sliced_5s["sha256"] if sliced_5s else None,
                "duration_5s": sliced_5s["video_duration_s"] if sliced_5s else None,
                "five_sec_unavailable_reason": five_sec_unavail,
                "metadata_stripped": True,
                "outbound_calls": 0,
            })
        if route == "/personal/mm/diagnose-5s":
            body = _read_json(h, n, limit=16384)
            t.require(type(body.get("dry_run")) is bool, "请明确指定本次是否为预检确认。")
            is_dry = body["dry_run"]
            scope = str(body.get("account_scope") or "default").strip() or "default"
            trk = str(body.get("track") or "other").strip() or "other"
            sid = str(body.get("stage_id") or "").strip()
            t.require(bool(sid), "请先选择视频并完成本机前五秒切片。")
            gkey = _session_gemini_key(h) or os.environ.get("GEMINI_API_KEY", "").strip()
            ark = os.environ.get("ARK_API_KEY", "").strip() or os.environ.get("DOUBAO_API_KEY", "").strip()
            req_prov = body.get("provider")
            t.require(req_prov in (None, "gemini", "openai_compat"), "请选择有效模型服务。")
            use_gemini = req_prov == "gemini" or (not req_prov and not ark)
            key = gkey if use_gemini else ark
            t.require(bool(key), "未配置所选 AI 密钥（支持豆包或 Gemini）。")
            provider = "gemini" if use_gemini else "openai_compat"
            model = "gemini-4-neon" if use_gemini else (os.environ.get("ARK_MODEL", "").strip() or "doubao-seed-2-2-turbo-261215")
            base_url = os.environ.get("ARK_BASE_URL", "https://ark.cn-beijing.volces.com/api/v3").strip().rstrip("/")
            endpoint = "https://generativelanguage.googleapis.com" if use_gemini else base_url
            from urllib.parse import urlsplit
            dest = urlsplit(endpoint)
            t.require(
                dest.scheme == "https" and dest.hostname and not (dest.username or dest.password or dest.query or dest.fragment),
                "模型服务地址无效，请核对配置（须为合法 HTTPS 地址且不含凭证）。",
            )
            dest_host = dest.hostname
            is_custom_ep = (not use_gemini) and (dest_host.lower() != "ark.cn-beijing.volces.com")
            # Ensure actual sent payload is built & frozen BEFORE preview/billing (P0-1)
            with lock:
                st = _state(h)
                ca = (st.get("pk_staged") or {}).get(sid)
                t.require(ca is not None, "前五秒切片不存在或已过期，请重新选择视频。")
                if time.time() > float(ca.get("expires_at") or 0.0):
                    raise _HttpError(410, "切片已过期，请重新选择视频。", err_code="staged_clip_expired")
                t.require(ca["account_scope"] == scope, "视频账号不匹配。")
                if ca.get("bytes_5s") is None:
                    raise _HttpError(400, ca.get("five_sec_unavailable_reason") or "视频画面不足五秒，无法做前五秒完整诊断。", err_code="short_clip_under_5s")
                bytes_5s_cur = ca["bytes_5s"]
                cached_strip = ca.get("strip_5s_jpg")
                cached_strip_sha = ca.get("strip_5s_sha")
                has_aud_5s = bool(ca.get("has_audio_5s"))
                dur_5s = ca.get("duration_5s")
                op16 = ca["opening_sha16"]
                mp4_sha_5s = ca["payload_sha_5s"]
            if not use_gemini and cached_strip is None:
                with tempfile.TemporaryDirectory() as td:
                    mp = Path(td) / "c5.mp4"
                    mp.write_bytes(bytes_5s_cur)
                    cached_strip = mm_engine.make_visual_strip_jpg(mp, Path(td) / "s5.jpg", start_s=0.0, dur_s=5.0, fps=2.0, tile="5x2")
                    cached_strip_sha = hashlib.sha256(cached_strip).hexdigest()
                with lock:
                    ca2 = (_state(h).get("pk_staged") or {}).get(sid)
                    if ca2 is not None and ca2.get("payload_sha_5s") == mp4_sha_5s:
                        ca2["strip_5s_jpg"] = cached_strip
                        ca2["strip_5s_sha"] = cached_strip_sha
            sent_bytes = bytes_5s_cur if use_gemini else cached_strip
            sent_sha = mp4_sha_5s if use_gemini else cached_strip_sha
            modality = ("native_video_audio_5s" if (use_gemini and has_aud_5s) else ("native_video_silent_5s" if use_gemini else "vision_10frame_strip_5s_no_audio"))
            sig = (scope, trk, provider, model, endpoint, modality, sent_sha, key)
            inflight_key = ("diagnose-5s", scope, trk, provider, model, endpoint, sent_sha)
            with lock:
                st = _state(h)
                previews = st.setdefault("diag5s_previews", {})
                running = st.setdefault("five_sec_running", set())
                now_ts = time.time()
                for old_k in [k for k, v in previews.items() if v[1] <= now_ts]:
                    previews.pop(old_k, None)
                if is_dry:
                    tok = secrets.token_hex(20)
                    previews[tok] = (sig, now_ts + 180.0, sent_bytes, has_aud_5s)
                    _prune_old(previews, 32)
                    return h.send({
                        "dry_run": True,
                        "preview_token": tok,
                        "provider": provider,
                        "model": model,
                        "destination_host": dest_host,
                        "is_custom_endpoint": is_custom_ep,
                        "modality": modality,
                        "source_has_audio": has_aud_5s,
                        "audio_sent": bool(use_gemini and has_aud_5s),
                        "sent_payload_sha": sent_sha,
                        "duration_5s": dur_5s,
                        "max_requests": 1,
                        "outbound_calls": 0,
                        "notice": (
                            f"将向 {dest_host} 发送严格截断的前五秒原生视频（{'含已有原声' if has_aud_5s else '片段静音'}）诊断 2–5 秒续看。" if use_gemini
                            else f"将向 {dest_host} 发送前五秒 10 格关键帧拼图（不含原声）诊断 2–5 秒续看。"
                        ) + "最多 1 次请求，可能计费，不修改前两秒官方账本。",
                    })
                if inflight_key in running:
                    raise _HttpError(
                        409,
                        "正在执行相同素材的前五秒续看诊断，请稍候，未重复发送请求。",
                        err_code="five_sec_in_flight",
                        extra={"attempted_requests": 0, "may_have_billed": False, "destination_host": dest_host, "call_status": "rejected_before_send"},
                    )
                ptok = str(body.get("preview_token") or "").strip()
                rec_tok = previews.pop(ptok, None) if ptok else None
                if not rec_tok or rec_tok[0] != sig or rec_tok[1] <= now_ts or body.get("consent") != "diagnose-5s-once":
                    raise _HttpError(
                        409,
                        "预览已过期或参数变化，请重新预览确认。",
                        err_code="preview_token_mismatch",
                        extra={"attempted_requests": 0, "may_have_billed": False, "destination_host": dest_host, "call_status": "rejected_before_send"},
                    )
                frozen_bytes, frozen_aud = rec_tok[2], rec_tok[3]
                running.add(inflight_key)
            attempts = [0]
            try:
                card_5s = mm_engine.call_continuity_2_5s(
                    key, provider=provider, model=model, base_url=base_url,
                    mp4_5s_bytes=(frozen_bytes if use_gemini else None),
                    strip_5s_jpg=(None if use_gemini else frozen_bytes),
                    source_has_audio=frozen_aud,
                    attempt_counter=attempts,
                )
            except Exception as exc:
                att_n = attempts[0]
                billed = att_n > 0
                if isinstance(exc, TimeoutError) or "超时" in str(exc):
                    raise _HttpError(
                        504,
                        "前五秒续看诊断超时，服务商可能已计费。没有自动重试。" if billed else "前五秒续看诊断未发出即中断，未产生调用。",
                        err_code="five_sec_timeout",
                        extra={"attempted_requests": att_n, "may_have_billed": billed, "destination_host": dest_host, "call_status": "timeout"},
                    ) from None
                raise _HttpError(
                    502,
                    "前五秒续看诊断未完成，服务商可能已计费。没有自动重试。" if billed else "前五秒续看诊断未发出请求即失败，未产生调用。",
                    err_code="five_sec_provider_error",
                    extra={"attempted_requests": att_n, "may_have_billed": billed, "destination_host": dest_host, "call_status": "provider_error"},
                ) from None
            finally:
                with lock:
                    (_state(h).get("five_sec_running") or set()).discard(inflight_key)
            with lock:
                dash = loop_memory.get_loop_dashboard(t.DATA, account_scope=scope, track=trk)
                led_5s = loop_memory.load_ledger(t.DATA)
                matched_ac = None
                for rec in reversed(led_5s.get("records") or []):
                    if (
                        rec.get("account_scope") == scope
                        and rec.get("track") == trk
                        and str(rec.get("opening_sha16") or "").lower() == str(op16 or "").lower()
                        and isinstance(rec.get("audience_card"), dict)
                        and rec["audience_card"].get("feedback_present")
                    ):
                        matched_ac = rec["audience_card"]
                        break
            brief_5s = mm_engine.build_shot_revision_brief_stdlib(
                audience_card=matched_ac,
                five_sec_card=card_5s,
                source_has_audio=bool(frozen_aud),
                audio_observed=bool(use_gemini and frozen_aud),
                track=trk,
            )
            return h.send({
                "dry_run": False,
                "op_id": secrets.token_hex(6),
                "call_status": "ok",
                "opening_sha16": op16,
                "sent_payload_sha": sent_sha,
                "destination_host": dest_host,
                "is_custom_endpoint": is_custom_ep,
                "five_sec_card": card_5s,
                "five_sec_summary": dash.get("five_sec_summary"),
                "shot_revision_brief": brief_5s,
                "attempted_requests": attempts[0],
                "may_have_billed": attempts[0] > 0,
                "outbound_calls": attempts[0],
            })
        if route == "/personal/mm/jev-xray-demo":
            return h.send(jev_xray.build_demo_xray_sample())
        if route == "/personal/mm/jev-xray":
            ct = (h.headers.get("Content-Type") or "").split(";", 1)[0].strip().lower()
            is_json_confirm = ct == "application/json"
            gkey = _session_gemini_key(h) or os.environ.get("GEMINI_API_KEY", "").strip()
            stage_root = Path(tempfile.gettempdir()) / "shine_jev_xray_stage"

            def _cleanup_expired_xray(previews_map: dict, now_val: float) -> None:
                for old_tok in [k for k, v in list(previews_map.items()) if v[1] <= now_val]:
                    rec_old = previews_map.pop(old_tok, None)
                    if rec_old and len(rec_old) >= 3:
                        try:
                            Path(rec_old[2]).unlink(missing_ok=True)
                        except OSError:
                            pass
                while len(previews_map) > 12:
                    oldest_tok = next(iter(previews_map))
                    rec_old = previews_map.pop(oldest_tok, None)
                    if rec_old and len(rec_old) >= 3:
                        try:
                            Path(rec_old[2]).unlink(missing_ok=True)
                        except OSError:
                            pass

            if not is_json_confirm:
                # Step 1 (dry_run preview): accept raw local video upload via X-Fields, probe & freeze
                ext = get("ext").lower()
                t.require(ext in ("mp4", "mov", "mkv", "webm") and n > 0, "请选择本地 MP4、MOV、MKV 或 WebM 视频。")
                scope = (get("account_scope") or "default").strip() or "default"
                trk = (get("track") or "other").strip() or "other"
                profile = (get("profile") or "universal_short").strip() or "universal_short"
                scan_scope = (get("scan_scope") or "5s").strip() or "5s"
                label = (get("label") or "").strip()[:80]
                t.require(profile in jev_xray.PROFILE_DEFAULT_CPS, "不支持的场景尺子（可选 universal_short / narrative_drama / long_form）。")
                t.require(scan_scope in ("5s", "full"), "扫描范围仅支持 5s 或 full。")
                stage_root.mkdir(parents=True, exist_ok=True)
                tmp_mp4 = stage_root / f"xray_{secrets.token_hex(12)}.{ext}"
                try:
                    with tmp_mp4.open("xb") as fp:
                        remaining = n
                        while remaining:
                            part = h._read_body(min(remaining, 1024 * 1024))
                            t.require(len(part) > 0, "视频文件读取不完整。")
                            fp.write(part)
                            remaining -= len(part)
                    info = jev_xray.probe_video_info(tmp_mp4)
                    valid_cps = jev_xray.resolve_scope_checkpoints(
                        float(info["duration_s"]), profile=profile, scan_scope=scan_scope
                    )
                    prev = jev_xray.analyze_video_xray(
                        tmp_mp4, profile=profile, checkpoints=valid_cps, dry_run=True, label=label or "local_clip"
                    )
                except Exception:
                    tmp_mp4.unlink(missing_ok=True)
                    raise
                tok = secrets.token_hex(20)
                sig = (scope, trk, profile, scan_scope, prev["video_sha256"], tuple(valid_cps))
                with lock:
                    st = _state(h)
                    previews = st.setdefault("xray_previews", {})
                    now_ts = time.time()
                    _cleanup_expired_xray(previews, now_ts)
                    previews[tok] = (sig, now_ts + 240.0, str(tmp_mp4), valid_cps, label or "local_clip")
                prev["preview_token"] = tok
                prev["scan_scope"] = scan_scope
                prev["gemini_key_loaded"] = bool(gkey)
                prev["notice"] = (
                    f"将向 generativelanguage.googleapis.com（{jev_xray.DECISION_MODEL_ID}，0 输出 token）"
                    f"发送 {len(valid_cps)} 个严格因果截断前缀（{', '.join(f'{c:.1f}s' for c in valid_cps)}），"
                    f"最多 {len(valid_cps)} 次请求、无自动重试、估算约 ${prev['estimated_cost_usd']:.5f}，"
                    "不写入也不改写 24h 官方账本。"
                )
                return h.send(prev)

            # Step 2 (confirm execute): JSON with preview_token + consent == 'jev-xray-once'
            body = _read_json(h, n, limit=131072)
            t.require(body.get("dry_run") is False, "请先完成本机预检，再确认发送逐秒 X 光扫描。")
            scope = str(body.get("account_scope") or "default").strip() or "default"
            trk = str(body.get("track") or "other").strip() or "other"
            profile = str(body.get("profile") or "universal_short").strip() or "universal_short"
            scan_scope = str(body.get("scan_scope") or "5s").strip() or "5s"
            ptok = str(body.get("preview_token") or "").strip()
            t.require(profile in jev_xray.PROFILE_DEFAULT_CPS, "不支持的场景尺子。")
            t.require(scan_scope in ("5s", "full"), "扫描范围仅支持 5s 或 full。")
            if not gkey:
                raise _HttpError(
                    400,
                    "尚未配置 Gemini API Key（逐秒 X 光需要 Gemini 密钥）。请点右上角「设置」填入，或先免费查看交互示例。",
                    err_code="gemini_key_missing",
                    extra={"attempted_requests": 0, "may_have_billed": False},
                )
            with lock:
                st = _state(h)
                previews = st.setdefault("xray_previews", {})
                running = st.setdefault("xray_running", set())
                now_ts = time.time()
                _cleanup_expired_xray(previews, now_ts)
                rec_tok = previews.pop(ptok, None) if ptok else None
                if not rec_tok or rec_tok[1] <= now_ts or body.get("consent") != "jev-xray-once":
                    if rec_tok and len(rec_tok) >= 3:
                        try:
                            Path(rec_tok[2]).unlink(missing_ok=True)
                        except OSError:
                            pass
                    raise _HttpError(
                        409,
                        "预检已过期或授权口令不匹配，请重新点击「拍一张逐秒 X 光」确认。",
                        err_code="preview_token_mismatch",
                        extra={"attempted_requests": 0, "may_have_billed": False},
                    )
                sig_saved, _, frozen_path_str, valid_cps, label_saved = rec_tok
                if sig_saved[:4] != (scope, trk, profile, scan_scope):
                    try:
                        Path(frozen_path_str).unlink(missing_ok=True)
                    except OSError:
                        pass
                    raise _HttpError(
                        409,
                        "扫描参数已变更，请重新预检确认。",
                        err_code="preview_token_mismatch",
                        extra={"attempted_requests": 0, "may_have_billed": False},
                    )
                inflight_key = ("jev-xray", sig_saved)
                if inflight_key in running:
                    try:
                        Path(frozen_path_str).unlink(missing_ok=True)
                    except OSError:
                        pass
                    raise _HttpError(
                        409,
                        "正在扫描同一条视频的逐秒 X 光，请稍候，未重复外发请求。",
                        err_code="xray_in_flight",
                        extra={"attempted_requests": 0, "may_have_billed": False},
                    )
                running.add(inflight_key)
            frozen_mp4 = Path(frozen_path_str)
            try:
                xray_res = jev_xray.analyze_video_xray(
                    frozen_mp4,
                    api_key=gkey,
                    profile=profile,
                    checkpoints=list(valid_cps),
                    dry_run=False,
                    label=label_saved,
                )
            except Exception as exc:
                msg = str(exc) or "逐秒 X 光扫描失败，未自动重试。"
                raise _HttpError(
                    502,
                    f"逐秒 X 光扫描未完成：{msg}",
                    err_code="xray_provider_error",
                    extra={"attempted_requests": len(valid_cps), "may_have_billed": True},
                ) from None
            finally:
                try:
                    frozen_mp4.unlink(missing_ok=True)
                except OSError:
                    pass
                with lock:
                    (_state(h).get("xray_running") or set()).discard(inflight_key)
            s2_in = body.get("score_2s_result") if isinstance(body.get("score_2s_result"), dict) else None
            s5_in = body.get("score_5s_result") if isinstance(body.get("score_5s_result"), dict) else None
            # Verify slow-brain hash matches current video when present; drop mismatched slow-brain cleanly
            cur_sha16 = str(xray_res.get("video_sha256") or "")[:16]
            slow_mismatch = False
            for nm, obj in (("2s", s2_in), ("5s", s5_in)):
                if isinstance(obj, dict):
                    h_cand = str(obj.get("video_sha256") or obj.get("source_video_sha16") or "")[:16]
                    if h_cand and cur_sha16 and h_cand != cur_sha16:
                        slow_mismatch = True
                        if nm == "2s":
                            s2_in = None
                        else:
                            s5_in = None
            dual = jev_xray.combine_dual_brain_gate(
                xray_result=xray_res,
                score_2s_result=s2_in,
                score_5s_result=s5_in,
            )
            xray_res["scan_scope"] = scan_scope
            xray_res["slow_brain_mismatch_ignored"] = slow_mismatch
            xray_res["dual_brain"] = dual
            xray_res["op_id"] = secrets.token_hex(6)
            xray_res["call_status"] = "ok"
            xray_res["attempted_requests"] = int(xray_res.get("outbound_calls") or 0)
            xray_res["may_have_billed"] = xray_res["attempted_requests"] > 0
            return h.send(xray_res)
        if route == "/personal/pk/compare-5s":
            body = _read_json(h, n, limit=32768)
            t.require(type(body.get("dry_run")) is bool, "请明确指定本次是否为预检确认。")
            t.require(
                "human_prior" not in body or body.get("human_prior") is None,
                "前 5 秒双窗比较不接收 2 秒发前初选。",
            )
            is_dry = body["dry_run"]
            scope = str(body.get("account_scope") or "default").strip() or "default"
            trk = str(body.get("track") or "other").strip() or "other"
            sa_id = str(body.get("stage_a") or "").strip()
            sb_id = str(body.get("stage_b") or "").strip()
            t.require(bool(sa_id and sb_id and sa_id != sb_id), "请先上传两条不同的候选视频。")
            gkey = _session_gemini_key(h) or os.environ.get("GEMINI_API_KEY", "").strip()
            ark = os.environ.get("ARK_API_KEY", "").strip() or os.environ.get("DOUBAO_API_KEY", "").strip()
            req_prov = body.get("provider")
            t.require(req_prov in (None, "gemini", "openai_compat"), "请选择有效模型服务。")
            use_gemini = req_prov == "gemini" or (not req_prov and not ark)
            key = gkey if use_gemini else ark
            t.require(bool(key), "未配置所选 AI 密钥（支持豆包或 Gemini）。")
            provider = "gemini" if use_gemini else "openai_compat"
            model = "gemini-4-neon" if use_gemini else (os.environ.get("ARK_MODEL", "").strip() or "doubao-seed-2-2-turbo-261215")
            base_url = os.environ.get("ARK_BASE_URL", "https://ark.cn-beijing.volces.com/api/v3").strip().rstrip("/")
            endpoint = "https://generativelanguage.googleapis.com" if use_gemini else base_url
            from urllib.parse import urlsplit
            dest = urlsplit(endpoint)
            t.require(
                dest.scheme == "https" and dest.hostname and not (dest.username or dest.password or dest.query or dest.fragment),
                "模型服务地址无效，请核对配置（须为合法 HTTPS 地址且不含凭证）。",
            )
            dest_host = dest.hostname
            is_custom_ep = (not use_gemini) and (dest_host.lower() != "ark.cn-beijing.volces.com")
            with lock:
                st = _state(h)
                staged = st.get("pk_staged") or {}
                ca, cb = staged.get(sa_id), staged.get(sb_id)
                t.require(ca is not None and cb is not None, "两条候选视频的前五秒切片不存在或已过期，请重新选择。")
                if time.time() > float(ca.get("expires_at") or 0.0) or time.time() > float(cb.get("expires_at") or 0.0):
                    raise _HttpError(410, "切片已过期，请重新选择视频。", err_code="staged_clip_expired")
                t.require(ca["account_scope"] == scope and cb["account_scope"] == scope, "两条候选视频须属于同一账号。")
                if ca.get("bytes_5s") is None or cb.get("bytes_5s") is None:
                    reason_short = ca.get("five_sec_unavailable_reason") or cb.get("five_sec_unavailable_reason") or "有视频画面不足五秒，无法做前五秒双窗选片。"
                    raise _HttpError(400, reason_short, err_code="short_clip_under_5s")
                ba_cur, bb_cur = ca["bytes_5s"], cb["bytes_5s"]
                ap_a_5s, ap_b_5s = ca.get("audio_probe_wav_5s"), cb.get("audio_probe_wav_5s")
                sha_a_mp4, sha_b_mp4 = ca["payload_sha_5s"], cb["payload_sha_5s"]
                sha_a_2s, sha_b_2s = ca["payload_sha"], cb["payload_sha"]
                aud_a, aud_b = bool(ca.get("has_audio_5s")), bool(cb.get("has_audio_5s"))
                strip_a, strip_a_sha = ca.get("strip_5s_jpg"), ca.get("strip_5s_sha")
                strip_b, strip_b_sha = cb.get("strip_5s_jpg"), cb.get("strip_5s_sha")
            # P0-1: Freeze ACTUAL sent payload (strips for vision-only, MP4s for Gemini) BEFORE preview/billing!
            if not use_gemini and (strip_a is None or strip_b is None):
                with tempfile.TemporaryDirectory() as td:
                    if strip_a is None:
                        pa = Path(td) / "a5.mp4"; pa.write_bytes(ba_cur)
                        strip_a = mm_engine.make_visual_strip_jpg(pa, Path(td) / "a5.jpg", start_s=0.0, dur_s=5.0, fps=2.0, tile="5x2")
                        strip_a_sha = hashlib.sha256(strip_a).hexdigest()
                    if strip_b is None:
                        pb = Path(td) / "b5.mp4"; pb.write_bytes(bb_cur)
                        strip_b = mm_engine.make_visual_strip_jpg(pb, Path(td) / "b5.jpg", start_s=0.0, dur_s=5.0, fps=2.0, tile="5x2")
                        strip_b_sha = hashlib.sha256(strip_b).hexdigest()
                with lock:
                    staged2 = _state(h).get("pk_staged") or {}
                    if sa_id in staged2 and staged2[sa_id].get("payload_sha_5s") == sha_a_mp4:
                        staged2[sa_id]["strip_5s_jpg"] = strip_a
                        staged2[sa_id]["strip_5s_sha"] = strip_a_sha
                    if sb_id in staged2 and staged2[sb_id].get("payload_sha_5s") == sha_b_mp4:
                        staged2[sb_id]["strip_5s_jpg"] = strip_b
                        staged2[sb_id]["strip_5s_sha"] = strip_b_sha
            sent_a = ba_cur if use_gemini else strip_a
            sent_b = bb_cur if use_gemini else strip_b
            sent_sha_a = sha_a_mp4 if use_gemini else strip_a_sha
            sent_sha_b = sha_b_mp4 if use_gemini else strip_b_sha
            if sent_sha_a == sent_sha_b:
                msg_same = (
                    "两条视频的前五秒原生片段完全相同，无需选片。" if use_gemini
                    else "两条视频的前五秒画面关键帧完全相同（纯视觉档不读原声），无需选片；如需对比原声差异请使用含声模型。"
                )
                raise _HttpError(400, msg_same, err_code="equivalent_5s_inputs")
            modality = ("native_video_5s" if use_gemini else "vision_10frame_strip_5s_no_audio")
            # P0-3: Bind ordered source clip identity + full 2s & 5s digests + actual sent payload digests + audio!
            sig = (
                scope, trk, provider, model, endpoint, modality,
                sa_id, sb_id, sha_a_2s, sha_b_2s, sha_a_mp4, sha_b_mp4,
                sent_sha_a, sent_sha_b, aud_a, aud_b, key,
            )
            pair_unordered = tuple(sorted((sent_sha_a, sent_sha_b)))
            inflight_key = ("compare-5s", scope, trk, provider, model, endpoint, pair_unordered)
            cross_5s_lease_key = pk_prior.lease_key_for_5s_pk(
                account_scope=scope, track=trk, provider=provider, model=model, endpoint=endpoint,
                modality=modality, sent_sha_a=sent_sha_a, sent_sha_b=sent_sha_b,
            )
            lease_5s_owner_token = secrets.token_hex(12)
            with lock:
                st = _state(h)
                previews = st.setdefault("pk5s_previews", {})
                running = st.setdefault("five_sec_running", set())
                now_ts = time.time()
                for old_k in [k for k, v in previews.items() if v[1] <= now_ts]:
                    previews.pop(old_k, None)
                if is_dry:
                    tok = secrets.token_hex(20)
                    previews[tok] = (
                        sig, now_ts + 180.0, sent_a, sent_b, aud_a, aud_b,
                        sent_sha_a, sent_sha_b, sha_a_2s, sha_b_2s, sha_a_mp4, sha_b_mp4,
                        ba_cur, bb_cur, ap_a_5s, ap_b_5s,
                    )
                    _prune_old(previews, 32)
                    return h.send({
                        "dry_run": True,
                        "preview_token": tok,
                        "provider": provider,
                        "model": model,
                        "destination_host": dest_host,
                        "is_custom_endpoint": is_custom_ep,
                        "modality": modality,
                        "source_has_audio_a": aud_a,
                        "source_has_audio_b": aud_b,
                        "audio_sent_a": bool(use_gemini and aud_a),
                        "audio_sent_b": bool(use_gemini and aud_b),
                        "sent_payload_sha_a": sent_sha_a,
                        "sent_payload_sha_b": sent_sha_b,
                        "protocol_version": "shine-pk-5s-swapped-v1",
                        "max_requests": 2,
                        "outbound_calls": 0,
                        "notice": (
                            f"将向 {dest_host} 发送两条严格截断的前五秒原生片段（A{'含原声' if aud_a else '静音'}、B{'含原声' if aud_b else '静音'}），正反换序各读 1 次（最多 2 次请求）。" if use_gemini
                            else f"将向 {dest_host} 发送两条前五秒 10 格关键帧拼图（不含原声），正反换序各读 1 次（最多 2 次请求）。"
                        ) + "可能计费，没有自动重试，不写入前两秒官方账本。",
                    })
                # Consume & validate preview_token BEFORE concurrency checks so a rejected loser token cannot be replayed!
                ptok = str(body.get("preview_token") or "").strip()
                rec_tok = previews.pop(ptok, None) if ptok else None
                if not rec_tok or rec_tok[0] != sig or rec_tok[1] <= now_ts or body.get("consent") != "pk-5s-once":
                    raise _HttpError(
                        409,
                        "预览已过期或源视频/参数已变化，请重新预览确认。",
                        err_code="preview_token_mismatch",
                        extra={"attempted_requests": 0, "may_have_billed": False, "destination_host": dest_host, "call_status": "rejected_before_send"},
                    )
                if inflight_key in running:
                    raise _HttpError(
                        409,
                        "同一组视频正在进行前五秒双窗比较，请稍候，未重复发送请求。",
                        err_code="five_sec_in_flight",
                        extra={"attempted_requests": 0, "may_have_billed": False, "destination_host": dest_host, "call_status": "rejected_before_send"},
                    )
                try:
                    lease_5s = pk_prior.claim_5s_inflight_lease(
                        t.DATA,
                        lease_key=cross_5s_lease_key,
                        owner_token=lease_5s_owner_token,
                        account_scope=scope,
                    )
                except pk_prior.PriorStorageError as exc:
                    raise _HttpError(
                        503,
                        str(exc),
                        err_code="pk_prior_storage_error",
                        extra={"attempted_requests": 0, "may_have_billed": False, "destination_host": dest_host, "call_status": "rejected_before_send"},
                    ) from None
                if lease_5s.get("role") != "owner":
                    raise _HttpError(
                        409,
                        "同一组视频正在进行前五秒双窗比较，请稍候，未重复发送请求。",
                        err_code="five_sec_in_flight",
                        extra={"attempted_requests": 0, "may_have_billed": False, "destination_host": dest_host, "call_status": "rejected_before_send"},
                    )
                fr_a, fr_b, fr_aud_a, fr_aud_b = rec_tok[2], rec_tok[3], rec_tok[4], rec_tok[5]
                fr_sha_a, fr_sha_b = rec_tok[6], rec_tok[7]
                fr_sha_2s_a, fr_sha_2s_b = rec_tok[8], rec_tok[9]
                fr_sha_5s_a, fr_sha_5s_b = rec_tok[10], rec_tok[11]
                fr_raw_mp4_a = rec_tok[12] if len(rec_tok) > 12 else fr_a
                fr_raw_mp4_b = rec_tok[13] if len(rec_tok) > 13 else fr_b
                fr_ap_a = rec_tok[14] if len(rec_tok) > 14 else None
                fr_ap_b = rec_tok[15] if len(rec_tok) > 15 else None
                try:
                    ok5_pre = pk_prior.record_5s_exposure(
                        t.DATA,
                        account_scope=scope,
                        full_sha_2s_a=fr_sha_2s_a,
                        full_sha_2s_b=fr_sha_2s_b,
                        full_sha_5s_a=fr_sha_5s_a,
                        full_sha_5s_b=fr_sha_5s_b,
                        state="requested",
                        request_token=ptok,
                    )
                except pk_prior.PriorStorageError as exc:
                    pk_prior.release_5s_inflight_lease(t.DATA, lease_key=cross_5s_lease_key, owner_token=lease_5s_owner_token, status="failed")
                    raise _HttpError(
                        503,
                        str(exc),
                        err_code="pk_prior_storage_error",
                        extra={"attempted_requests": 0, "may_have_billed": False, "destination_host": dest_host, "call_status": "rejected_before_send"},
                    ) from None
                if not ok5_pre or (isinstance(ok5_pre, dict) and ok5_pre.get("ok") is False):
                    pk_prior.release_5s_inflight_lease(t.DATA, lease_key=cross_5s_lease_key, owner_token=lease_5s_owner_token, status="failed")
                    raise _HttpError(
                        503,
                        "本机 5 秒暴露留痕预写失败，已拒绝外发请求。",
                        err_code="pk_prior_storage_error",
                        extra={"attempted_requests": 0, "may_have_billed": False, "destination_host": dest_host, "call_status": "rejected_before_send"},
                    )
                running.add(inflight_key)
            attempts = [0]
            lease_5s_final_status = "failed"
            try:
                raw_5s = mm_engine.call_pk_5s_swapped_pair(
                    key, provider=provider, model=model, base_url=base_url,
                    mp4_a_5s=(fr_a if use_gemini else None), mp4_b_5s=(fr_b if use_gemini else None),
                    strip_a_5s=(None if use_gemini else fr_a), strip_b_5s=(None if use_gemini else fr_b),
                    has_audio_a=fr_aud_a, has_audio_b=fr_aud_b,
                    attempt_counter=attempts,
                    probe_media_a=(None if use_gemini else fr_raw_mp4_a),
                    probe_media_b=(None if use_gemini else fr_raw_mp4_b),
                    audio_probe_media_a=(fr_ap_a if use_gemini else None),
                    audio_probe_media_b=(fr_ap_b if use_gemini else None),
                )
                comb = mm_engine.combine_swapped_pk(
                    float(raw_5s["p_a_when_first"]), float(raw_5s["p_b_when_first"]),
                    id_a="A", id_b="B",
                    opening_a=fr_sha_a[:16], opening_b=fr_sha_b[:16],
                    min_margin=mm_engine.OFFICIAL_PK_MIN_MARGIN,
                    window_label="前 5 秒",
                )
                if isinstance(raw_5s.get("fact_verification"), dict):
                    comb = pk_fact_verify.adjudicate_combined_verdict(
                        comb,
                        raw_5s["fact_verification"],
                        diff_reason_ab=str(raw_5s.get("diff_reason_ab") or ""),
                        diff_reason_ba=str(raw_5s.get("diff_reason_ba") or ""),
                        id_a="A",
                        id_b="B",
                    )
                else:
                    ca_cur = raw_5s.get("card_a") if isinstance(raw_5s.get("card_a"), dict) else {}
                    cb_cur = raw_5s.get("card_b") if isinstance(raw_5s.get("card_b"), dict) else {}
                    fv5 = pk_fact_verify.reconcile_bidirectional_pk(
                        window_sec=5.0,
                        id_a="A",
                        id_b="B",
                        card_a_ab=ca_cur,
                        card_a_ba=ca_cur,
                        card_b_ab=cb_cur,
                        card_b_ba=cb_cur,
                        diff_reason_ab=str(raw_5s.get("diff_reason_ab") or ""),
                        diff_reason_ba=str(raw_5s.get("diff_reason_ba") or ""),
                        combined=comb,
                        media_a=fr_raw_mp4_a,
                        media_b=fr_raw_mp4_b,
                        audio_probe_media_a=(fr_ap_a if use_gemini else None),
                        audio_probe_media_b=(fr_ap_b if use_gemini else None),
                        audio_observed_a=bool(fr_aud_a),
                        audio_observed_b=bool(fr_aud_b),
                    )
                    if isinstance(raw_5s.get("card_a"), dict):
                        raw_5s["card_a"] = pk_fact_verify.apply_card_patch(ca_cur, fv5["card_a_patch"], fv5["sanitized_tip_a"])
                    if isinstance(raw_5s.get("card_b"), dict):
                        raw_5s["card_b"] = pk_fact_verify.apply_card_patch(cb_cur, fv5["card_b_patch"], fv5["sanitized_tip_b"])
                    raw_5s["fact_verification"] = fv5["fact_verification"]
                    if isinstance(fv5.get("combined"), dict):
                        comb = fv5["combined"]
                _hydrate_pk_fact_verification_status(raw_5s)
                post_5s_storage_failed = False
                try:
                    ok5_ret = pk_prior.record_5s_exposure(
                        t.DATA,
                        account_scope=scope,
                        full_sha_2s_a=fr_sha_2s_a,
                        full_sha_2s_b=fr_sha_2s_b,
                        full_sha_5s_a=fr_sha_5s_a,
                        full_sha_5s_b=fr_sha_5s_b,
                        state="returned",
                        request_token=ptok,
                        require_existing=True,
                    )
                    if not ok5_ret or (isinstance(ok5_ret, dict) and ok5_ret.get("ok") is False):
                        post_5s_storage_failed = True
                except Exception:
                    post_5s_storage_failed = True
                if post_5s_storage_failed:
                    att_n = int(attempts[0])
                    raise _HttpError(
                        503,
                        f"前五秒模型已返回结果（已实际尝试 {att_n} 次请求，可能已计费，未自动重试），但本机 5 秒暴露留痕写入失败，请检查存储权限。",
                        err_code="pk_5s_post_write_failed",
                        extra={
                            "attempted_requests": att_n,
                            "outbound_calls": att_n,
                            "may_have_billed": att_n > 0,
                            "destination_host": dest_host,
                            "call_status": "storage_sync_failed_after_send",
                            "error_category": "storage_error_after_send",
                            "auto_retried": False,
                            "result_received": True,
                            "prior_state_sync_failed": True,
                        },
                    )
                lease_5s_final_status = "completed"
            except _HttpError:
                raise
            except Exception as exc:
                post_fail_sync_err = False
                try:
                    ok5_fail = pk_prior.record_5s_exposure(
                        t.DATA,
                        account_scope=scope,
                        full_sha_2s_a=fr_sha_2s_a,
                        full_sha_2s_b=fr_sha_2s_b,
                        full_sha_5s_a=fr_sha_5s_a,
                        full_sha_5s_b=fr_sha_5s_b,
                        state="technical_failed",
                        request_token=ptok,
                        require_existing=True,
                    )
                    if not ok5_fail or (isinstance(ok5_fail, dict) and ok5_fail.get("ok") is False):
                        post_fail_sync_err = True
                except Exception:
                    post_fail_sync_err = True
                att_n = int(attempts[0])
                billed = att_n > 0
                call_st, http_code, _ec2, zh_reason = mm_engine.classify_provider_exception(exc)
                ec5 = "five_sec_" + call_st
                raise _HttpError(
                    http_code,
                    (
                        f"前五秒双窗选片未完成：{zh_reason}（已实际尝试 {att_n} 次请求，可能已计费，未自动重试）。"
                        if billed
                        else f"前五秒双窗选片未发出请求即中止：{zh_reason}（未计费）。"
                    ),
                    err_code=ec5,
                    extra={
                        "attempted_requests": att_n,
                        "outbound_calls": att_n,
                        "may_have_billed": billed,
                        "destination_host": dest_host,
                        "call_status": call_st,
                        "error_category": "technical_error",
                        "auto_retried": False,
                        "prior_state_sync_failed": post_fail_sync_err,
                    },
                ) from None
            finally:
                pk_prior.release_5s_inflight_lease(
                    t.DATA, lease_key=cross_5s_lease_key, owner_token=lease_5s_owner_token, status=lease_5s_final_status
                )
                with lock:
                    (_state(h).get("five_sec_running") or set()).discard(inflight_key)
            return h.send({
                "dry_run": False,
                "op_id": secrets.token_hex(6),
                "call_status": "ok",
                "sent_payload_sha_a": fr_sha_a,
                "sent_payload_sha_b": fr_sha_b,
                "source_has_audio_a": fr_aud_a,
                "source_has_audio_b": fr_aud_b,
                "destination_host": dest_host,
                "is_custom_endpoint": is_custom_ep,
                "official_recommendation": bool(comb.get("verdict") == "decided"),
                "attempted_requests": attempts[0],
                "may_have_billed": attempts[0] > 0,
                **comb,
                **raw_5s,
                "outbound_calls": attempts[0],
            })
        if route == "/personal/pk/prior-displayed":
            body = _read_json(h, n, limit=4096)
            scope = str(body.get("account_scope") or "default").strip() or "default"
            sha_a = str(body.get("payload_sha_a") or "").strip().lower()
            sha_b = str(body.get("payload_sha_b") or "").strip().lower()
            disp_tok = str(body.get("display_token") or "").strip()
            try:
                ack_res = pk_prior.update_2s_exposure_state(
                    t.DATA,
                    account_scope=scope,
                    full_sha_a=sha_a,
                    full_sha_b=sha_b,
                    state="displayed",
                    require_ack_token=disp_tok,
                )
            except pk_prior.PriorValidationError as exc:
                raise _HttpError(400, str(exc), err_code="invalid_prior_display_ack") from None
            except pk_prior.PriorStorageError as exc:
                raise _HttpError(
                    503,
                    str(exc),
                    err_code="prior_display_storage_error",
                    extra={"updated": False, "reason": "storage_error", "outbound_calls": 0},
                ) from None
            if not ack_res.get("ok"):
                if ack_res.get("reason") in ("storage_error", "storage_lock_error", "store_missing"):
                    raise _HttpError(
                        503,
                        "本机独立初选状态库读写失败，请检查存储状态后重试。",
                        err_code="prior_display_storage_error",
                        extra={"updated": False, "reason": ack_res.get("reason"), "outbound_calls": 0},
                    )
                raise _HttpError(
                    409,
                    "展示确认凭证无效或当前并非已返回可展示状态，已拒绝更新展示态。",
                    err_code="prior_display_ack_rejected",
                    extra={"updated": False, "reason": ack_res.get("reason"), "outbound_calls": 0},
                )
            return h.send({
                "ok": True,
                "updated": bool(ack_res.get("updated")),
                "already_displayed": bool(ack_res.get("already_displayed")),
                "outbound_calls": 0,
            })
        if route == "/personal/pk/compare":
            # Hero Pillar 1 (Codex R100 P0-A/P0-B/P0-C/P1 Hardened:
            #  - Server-fixed min_margin in [0.03, 0.45] validated BEFORE preview or spend!
            #  - Staged clip expiry enforced BEFORE preview or spend!
            #  - preview_token binds exact rules_digest + exact rule texts + min_margin + audio + model!
            #  - Full-scope pk_id isolation (account, track, model, protocol, exact bank_sha, rules_digest, openings)!
            #  - Per-pk_id in-flight lock/Event deduplication prevents concurrent double-billing & opposite winners!)
            body = _read_json(h, n, limit=32768)
            scope = str(body.get("account_scope") or "default").strip() or "default"
            trk = str(body.get("track") or "other").strip()
            bank_sha = str(body.get("bank_sha") or "").strip() or None
            sa_id = str(body.get("stage_a") or "").strip()
            sb_id = str(body.get("stage_b") or "").strip()
            consent = str(body.get("consent") or "").strip()
            ptok = str(body.get("preview_token") or "").strip()
            human_prior_raw = body.get("human_prior")
            if human_prior_raw is not None:
                if not isinstance(human_prior_raw, str) or human_prior_raw.strip() not in pk_prior.VALID_PRIOR_CHOICES:
                    raise _HttpError(
                        400,
                        "个人初选只允许选择：A、B、both_weak、unsure 或 skipped。",
                        err_code="invalid_human_prior",
                    )
                human_prior_raw = human_prior_raw.strip()
            raw_margin = body.get("min_margin", mm_engine.OFFICIAL_PK_MIN_MARGIN)
            try:
                margin_val = round(
                    mm_engine._check_finite_number(
                        raw_margin, "min_margin", mm_engine.OFFICIAL_PK_MIN_MARGIN, mm_engine.OFFICIAL_PK_MAX_MARGIN
                    ),
                    4,
                )
            except ValueError:
                raise _HttpError(
                    400,
                    f"正式选片最小置信边际 min_margin 由服务端锁定在 [{mm_engine.OFFICIAL_PK_MIN_MARGIN}, {mm_engine.OFFICIAL_PK_MAX_MARGIN}]，拒绝降阈或越界参数。",
                    err_code="invalid_min_margin",
                ) from None
            t.require(bool(sa_id and sb_id and sa_id != sb_id), "请先上传两条不同的候选视频（stage_a 与 stage_b）。")
            target_model = "gemini-4-neon"
            pver = mm_engine.PK_PROTOCOL_VERSION

            with lock:
                now_ts = time.time()
                staged = _state(h).setdefault("pk_staged", {})
                ca = staged.get(sa_id)
                cb = staged.get(sb_id)
                t.require(ca is not None and cb is not None, "候选切片已过期或不存在，请重新上传两条视频。")
                if now_ts > float(ca.get("expires_at") or 0.0) or now_ts > float(cb.get("expires_at") or 0.0):
                    if now_ts > float(ca.get("expires_at") or 0.0):
                        staged.pop(sa_id, None)
                    if now_ts > float(cb.get("expires_at") or 0.0):
                        staged.pop(sb_id, None)
                    raise _HttpError(410, "候选视频切片已过期，请重新上传并裁剪前 2 秒。", err_code="staged_clip_expired")
                t.require(ca["account_scope"] == scope and cb["account_scope"] == scope, "两条候选视频必须属于当前同一账号。")
                t.require(ca["opening_sha16"] != cb["opening_sha16"], "两条视频的前 2 秒开头指纹完全相同，无需 PK。")
                op_a, op_b = ca["opening_sha16"], cb["opening_sha16"]
                gepa_prof = loop_memory.load_gepa_profile(t.DATA, account_scope=scope, track=trk, bank_sha=bank_sha)
                gepa_qs = mm_engine.normalize_gepa_criteria(
                    [q.get("instructions", "") for q in (gepa_prof or {}).get("accepted_questions", [])]
                )
                rules_digest = loop_memory.gepa_rules_digest(gepa_qs)

                def _apply_margin_to_pk_record(
                    ev_rec: dict, *, req_margin: float, reused_flag: bool, out_calls: int,
                    aud_a_flag: bool | None = None, aud_b_flag: bool | None = None,
                    media_a_bytes: bytes | None = None, media_b_bytes: bytes | None = None,
                    audio_probe_a: bytes | str | None = None, audio_probe_b: bytes | str | None = None,
                ) -> dict:
                    """Re-evaluate verdict strictly against THIS request's confirmed min_margin,
                    current native local probe evidence (0 extra paid calls!), and read-time grounding filter.
                    """
                    out = mm_engine.sanitize_pk_payload_read(
                        dict(ev_rec["payload"]),
                        has_audio_a=aud_a_flag,
                        has_audio_b=aud_b_flag,
                        window_sec=2.0,
                    )
                    raw_pa = out.get("raw_p_a_when_first")
                    raw_pb = out.get("raw_p_b_when_first")
                    if raw_pa is not None and raw_pb is not None:
                        # P0-01: Always clear stale derived fields BEFORE recomputing margin & fact adjudication!
                        out.pop("tentative_winner", None)
                        out["fact_review_required"] = False
                        recomb = mm_engine.combine_swapped_pk(
                            float(raw_pa),
                            float(raw_pb),
                            id_a="A",
                            id_b="B",
                            opening_a=out.get("opening_a"),
                            opening_b=out.get("opening_b"),
                            min_margin=req_margin,
                        )
                        fv_stored = out.get("fact_verification")
                        if isinstance(fv_stored, dict) and fv_stored.get("schema"):
                            cur_ap_sha_a = pk_fact_verify.compute_audio_probe_fingerprint(audio_probe_a)
                            cur_ap_sha_b = pk_fact_verify.compute_audio_probe_fingerprint(audio_probe_b)
                            stored_ap_sha_a = str(fv_stored.get("audio_probe_sha256_a") or "")
                            stored_ap_sha_b = str(fv_stored.get("audio_probe_sha256_b") or "")
                            need_local_reverify = (
                                (stored_ap_sha_a != cur_ap_sha_a)
                                or (stored_ap_sha_b != cur_ap_sha_b)
                            )
                            if need_local_reverify and (
                                media_a_bytes is not None
                                or media_b_bytes is not None
                                or audio_probe_a is not None
                                or audio_probe_b is not None
                            ):
                                # P0-RC10-01: Model slice matched cache (0 extra paid calls!), but local native
                                # probe evidence changed -> re-run zero-API local fact reconciliation on CURRENT media
                                # without mutating the cached disk ledger row!
                                cards_cur = out.get("side_by_side_cards") if isinstance(out.get("side_by_side_cards"), dict) else {}
                                ca_cur = dict(cards_cur.get("A") or {}) if isinstance(cards_cur.get("A"), dict) else {}
                                cb_cur = dict(cards_cur.get("B") or {}) if isinstance(cards_cur.get("B"), dict) else {}
                                po_a = ca_cur.get("pass_observations") if isinstance(ca_cur.get("pass_observations"), dict) else {}
                                po_b = cb_cur.get("pass_observations") if isinstance(cb_cur.get("pass_observations"), dict) else {}
                                etp_a = ca_cur.get("edit_tips_by_pass") if isinstance(ca_cur.get("edit_tips_by_pass"), dict) else {}
                                etp_b = cb_cur.get("edit_tips_by_pass") if isinstance(cb_cur.get("edit_tips_by_pass"), dict) else {}
                                ca_base = dict(ca_cur)
                                cb_base = dict(cb_cur)
                                if etp_a.get("ab") or etp_a.get("ba"):
                                    ca_base["one_line_edit_tip"] = etp_a.get("ab") or etp_a.get("ba") or ""
                                if etp_b.get("ab") or etp_b.get("ba"):
                                    cb_base["one_line_edit_tip"] = etp_b.get("ab") or etp_b.get("ba") or ""
                                eff_aud_a = bool(out.get("source_has_audio_a") if aud_a_flag is None else aud_a_flag)
                                eff_aud_b = bool(out.get("source_has_audio_b") if aud_b_flag is None else aud_b_flag)
                                fv_fresh = pk_fact_verify.reconcile_bidirectional_pk(
                                    window_sec=2.0,
                                    id_a="A",
                                    id_b="B",
                                    card_a_ab=(po_a.get("ab") if isinstance(po_a.get("ab"), dict) else ca_base),
                                    card_a_ba=(po_a.get("ba") if isinstance(po_a.get("ba"), dict) else ca_base),
                                    card_b_ab=(po_b.get("ab") if isinstance(po_b.get("ab"), dict) else cb_base),
                                    card_b_ba=(po_b.get("ba") if isinstance(po_b.get("ba"), dict) else cb_base),
                                    diff_reason_ab=str(out.get("diff_reason_ab") or ""),
                                    diff_reason_ba=str(out.get("diff_reason_ba") or ""),
                                    combined=recomb,
                                    media_a=media_a_bytes,
                                    media_b=media_b_bytes,
                                    audio_probe_media_a=audio_probe_a,
                                    audio_probe_media_b=audio_probe_b,
                                    audio_observed_a=eff_aud_a,
                                    audio_observed_b=eff_aud_b,
                                )
                                out["side_by_side_cards"] = {
                                    "A": pk_fact_verify.apply_card_patch(ca_base, fv_fresh["card_a_patch"], fv_fresh["sanitized_tip_a"]),
                                    "B": pk_fact_verify.apply_card_patch(cb_base, fv_fresh["card_b_patch"], fv_fresh["sanitized_tip_b"]),
                                }
                                out["fact_verification"] = fv_fresh["fact_verification"]
                                if isinstance(fv_fresh.get("combined"), dict):
                                    recomb = fv_fresh["combined"]
                            else:
                                fv_copy = json.loads(json.dumps(fv_stored, ensure_ascii=False))
                                recomb = pk_fact_verify.adjudicate_combined_verdict(
                                    recomb,
                                    fv_copy,
                                    diff_reason_ab=str(out.get("diff_reason_ab") or ""),
                                    diff_reason_ba=str(out.get("diff_reason_ba") or ""),
                                    id_a="A",
                                    id_b="B",
                                )
                                out["fact_verification"] = fv_copy
                        out.update(recomb)
                        out["official_recommendation"] = bool(recomb.get("verdict") == "decided")
                        out["min_margin"] = req_margin
                        out["decision_recomputed_for_margin"] = True
                    elif round(float(out.get("min_margin", mm_engine.OFFICIAL_PK_MIN_MARGIN)), 4) != req_margin:
                        raise _HttpError(
                            409,
                            "旧版账本记录未保留未舍入原始两票，更改门槛时无法安全重算，请重新确认比对。",
                            err_code="legacy_pk_reconfirm_required",
                        )
                    _hydrate_pk_fact_verification_status(out)
                    out["reused"] = bool(reused_flag)
                    out["outbound_calls"] = int(out_calls)
                    out["pk_id"] = ev_rec["pk_id"]
                    return out

                if consent != "pk-two-clips":
                    prior_preview = pk_prior.inspect_2s_exposure(
                        t.DATA,
                        account_scope=scope,
                        full_sha_a=ca["payload_sha"],
                        full_sha_b=cb["payload_sha"],
                        op16_a=op_a,
                        op16_b=op_b,
                    )
                    pk_previews = _state(h).setdefault("pk_previews", {})
                    tok_id = secrets.token_hex(16)
                    pk_previews[tok_id] = {
                        "account_scope": scope,
                        "track": trk,
                        "bank_sha": bank_sha,
                        "model_id": target_model,
                        "protocol_version": pver,
                        "opening_a": op_a,
                        "opening_b": op_b,
                        "payload_sha_a": ca["payload_sha"],
                        "payload_sha_b": cb["payload_sha"],
                        "source_has_audio_a": bool(ca["has_audio"]),
                        "source_has_audio_b": bool(cb["has_audio"]),
                        "rules_digest": rules_digest,
                        "gepa_criteria_preview": list(gepa_qs),
                        "min_margin": margin_val,
                        "max_requests": 2,
                        "used": False,
                        "expires_at": now_ts + 600.0,
                    }
                    _prune_old(pk_previews, 32)
                    return h.send({
                        "dry_run": True,
                        "preview_token": tok_id,
                        "consent_required": "pk-two-clips",
                        "account_scope": scope,
                        "track": trk,
                        "bank_sha": bank_sha,
                        "opening_a": op_a,
                        "opening_b": op_b,
                        "payload_sha_a": ca["payload_sha"],
                        "payload_sha_b": cb["payload_sha"],
                        "source_has_audio_a": ca["has_audio"],
                        "source_has_audio_b": cb["has_audio"],
                        "includes_audio_to_cloud": bool(ca["has_audio"] or cb["has_audio"]),
                        "gepa_criteria_count": len(gepa_qs),
                        "gepa_criteria_preview": list(gepa_qs),
                        "gepa_rules_digest": rules_digest,
                        "min_margin": margin_val,
                        "provider_target": "google_gemini_api",
                        "model_id": target_model,
                        "protocol_version": pver,
                        "max_requests": 2,
                        "outbound_calls": 0,
                        "prior_status": prior_preview,
                        "note": "已完成两条视频严格前 2 秒裁剪预检（0 次云端调用）。确认后将执行正反两次双向互换盲比（最多 2 次请求）。",
                    })

                # Validate preview token & config/rules binding BEFORE checking cache, locking prior, or spending!
                pk_previews = _state(h).setdefault("pk_previews", {})
                rt = pk_previews.get(ptok) if ptok else None
                if rt is None:
                    raise _HttpError(409, "发起双向选片 PK 前必须先预检并携带 preview_token。", err_code="preview_token_required")
                if (
                    rt["account_scope"] != scope
                    or rt["track"] != trk
                    or rt["bank_sha"] != bank_sha
                    or rt["model_id"] != target_model
                    or rt["protocol_version"] != pver
                    or rt["payload_sha_a"] != ca["payload_sha"]
                    or rt["payload_sha_b"] != cb["payload_sha"]
                    or rt["source_has_audio_a"] != bool(ca["has_audio"])
                    or rt["source_has_audio_b"] != bool(cb["has_audio"])
                    or rt["min_margin"] != margin_val
                ):
                    raise _HttpError(409, "候选视频、账号、赛道、历史库或阈值已变动，原 PK 预览令牌已失效，请重新预检。", err_code="preview_token_mismatch")
                if rt["rules_digest"] != rules_digest:
                    raise _HttpError(409, "本号专属留人规律在预检后已更新，为防止未披露文本外发，请重新预检确认。", err_code="preview_token_rules_changed")
                if now_ts > float(rt.get("expires_at") or 0.0):
                    raise _HttpError(409, "PK 预览令牌已过期，请重新预检。", err_code="preview_token_expired")

                existing_pk = loop_memory.get_pk_evidence(
                    t.DATA,
                    account_scope=scope,
                    opening_a=op_a,
                    opening_b=op_b,
                    track=trk,
                    model_id=target_model,
                    protocol_version=pver,
                    bank_sha=bank_sha,
                    rules_digest=rules_digest,
                )
                if existing_pk is None and rt.get("used"):
                    raise _HttpError(409, "该 PK 预览令牌已使用，请重新预检。", err_code="preview_token_used")
                if existing_pk is None:
                    gkey_check = api_key or os.environ.get("GEMINI_API_KEY", "").strip()
                    t.require(bool(gkey_check), "未配置 Gemini 密钥，无法执行双向有声选片 PK。")

                # Atomically acquire or verify independent 2s prior lock BEFORE cache return or outbound call!
                # NEVER enters model prompt/payload or official ledger!
                try:
                    prior_lock_res = pk_prior.acquire_or_verify_2s_prior(
                        t.DATA,
                        account_scope=scope,
                        full_sha_a=ca["payload_sha"],
                        full_sha_b=cb["payload_sha"],
                        op16_a=op_a,
                        op16_b=op_b,
                        human_prior_raw=human_prior_raw,
                        preview_token=ptok,
                    )
                except pk_prior.PriorValidationError as exc:
                    raise _HttpError(400, str(exc), err_code="invalid_human_prior", extra={"attempted_requests": 0, "may_have_billed": False, "outbound_calls": 0}) from None
                except pk_prior.PriorConflictError as exc:
                    ex_extra = {"attempted_requests": 0, "may_have_billed": False, "outbound_calls": 0}
                    if exc.existing is not None:
                        ex_extra["human_prior_summary"] = exc.existing
                    raise _HttpError(
                        409,
                        str(exc),
                        err_code=exc.code,
                        extra=ex_extra,
                    ) from None
                except pk_prior.PriorStorageError as exc:
                    raise _HttpError(
                        503,
                        str(exc),
                        err_code="pk_prior_storage_error",
                        extra={"attempted_requests": 0, "may_have_billed": False, "outbound_calls": 0},
                    ) from None

                prior_summary_out = prior_lock_res["summary"]
                prior_rec_cur = prior_lock_res["record"]
                full_sha_a_cur = ca["payload_sha"]
                full_sha_b_cur = cb["payload_sha"]

                def _sync_reused_prior_summary(cur_summary: dict, cur_rec: dict) -> tuple[dict, str | None]:
                    s_out = dict(cur_summary)
                    exp_now = cur_rec.get("exposure_state")
                    tok_now = cur_rec.get("return_ack_token")
                    try:
                        st_now = pk_prior.get_2s_prior_state(
                            t.DATA, account_scope=scope, full_sha_a=full_sha_a_cur, full_sha_b=full_sha_b_cur
                        )
                        if st_now:
                            exp_now = st_now.get("exposure_state") or exp_now
                            tok_now = st_now.get("return_ack_token") or tok_now
                    except pk_prior.PriorStorageError:
                        pass
                    if exp_now in ("requested", "technical_failed") or (exp_now in ("returned", "displayed") and not tok_now):
                        new_tok = tok_now or secrets.token_hex(16)
                        try:
                            rep = pk_prior.update_2s_exposure_state(
                                t.DATA,
                                account_scope=scope,
                                full_sha_a=full_sha_a_cur,
                                full_sha_b=full_sha_b_cur,
                                state="returned",
                                return_ack_token=new_tok,
                                raise_on_storage_error=False,
                            )
                            if rep.get("ok"):
                                exp_now = rep.get("exposure_state") or ("displayed" if rep.get("already_displayed") else "returned")
                                tok_now = rep.get("return_ack_token") or new_tok
                                try:
                                    st_ref = pk_prior.get_2s_prior_state(
                                        t.DATA, account_scope=scope, full_sha_a=full_sha_a_cur, full_sha_b=full_sha_b_cur
                                    )
                                    if st_ref:
                                        exp_now = st_ref.get("exposure_state") or exp_now
                                        tok_now = st_ref.get("return_ack_token") or tok_now
                                except pk_prior.PriorStorageError:
                                    pass
                        except Exception:
                            pass
                    if exp_now:
                        s_out["exposure_state"] = exp_now
                    return s_out, tok_now

                if existing_pk is not None:
                    reused_out = _apply_margin_to_pk_record(
                        existing_pk, req_margin=margin_val, reused_flag=True, out_calls=0,
                        aud_a_flag=bool(ca["has_audio"]), aud_b_flag=bool(cb["has_audio"]),
                        media_a_bytes=ca["bytes"], media_b_bytes=cb["bytes"],
                        audio_probe_a=ca.get("audio_probe_wav_2s"), audio_probe_b=cb.get("audio_probe_wav_2s"),
                    )
                    reused_summary, reused_tok = _sync_reused_prior_summary(prior_summary_out, prior_rec_cur)
                    reused_out["payload_sha_a"] = full_sha_a_cur
                    reused_out["payload_sha_b"] = full_sha_b_cur
                    reused_out["source_has_audio_a"] = bool(ca["has_audio"])
                    reused_out["source_has_audio_b"] = bool(cb["has_audio"])
                    reused_out["human_prior_summary"] = reused_summary
                    reused_out["prior_display_token"] = reused_tok
                    reused_out["call_status"] = "ok"
                    reused_out["attempted_requests"] = 0
                    reused_out["may_have_billed"] = False
                    return h.send(reused_out)

                # P0-1: Consume preview token BEFORE dispatching to owner OR waiter,
                # so a failed/timed-out waiter token can NEVER be resubmitted to trigger new calls!
                rt["used"] = True

                # Canonical order-insensitive & cross-process lease key per full config & pair!
                pair_canon = tuple(sorted((op_a, op_b)))
                bank_key = tuple(loop_memory._encode_opt_bank(bank_sha))
                inflight_key = (scope, trk, target_model, pver, bank_key, rules_digest, pair_canon[0], pair_canon[1])
                cross_lease_key = pk_prior.lease_key_for_2s_pk(
                    account_scope=scope, track=trk, model_id=target_model, protocol_version=pver,
                    bank_sha=bank_sha, rules_digest=rules_digest, opening_a=op_a, opening_b=op_b,
                )
                lease_owner_token = secrets.token_hex(12)
                pk_inflight = _state(h).setdefault("pk_inflight", {})
                wait_ev = pk_inflight.get(inflight_key)
                if wait_ev is None:
                    # Also claim cross-process SQLite execution lease before allowing upstream calls!
                    try:
                        lease_res = pk_prior.claim_2s_inflight_lease(
                            t.DATA,
                            lease_key=cross_lease_key,
                            owner_token=lease_owner_token,
                            account_scope=scope,
                            pair_key=prior_rec_cur["pair_key"],
                        )
                    except pk_prior.PriorStorageError as exc:
                        raise _HttpError(
                            503,
                            str(exc),
                            err_code="pk_prior_storage_error",
                            extra={"attempted_requests": 0, "may_have_billed": False, "outbound_calls": 0},
                        ) from None
                    if lease_res["role"] == "owner":
                        # Re-check evidence once more right after winning cross-process lease!
                        existing_after_claim = loop_memory.get_pk_evidence(
                            t.DATA,
                            account_scope=scope,
                            opening_a=op_a,
                            opening_b=op_b,
                            track=trk,
                            model_id=target_model,
                            protocol_version=pver,
                            bank_sha=bank_sha,
                            rules_digest=rules_digest,
                        )
                        if existing_after_claim is not None:
                            pk_prior.release_2s_inflight_lease(t.DATA, lease_key=cross_lease_key, owner_token=lease_owner_token, status="completed")
                            reused_out2 = _apply_margin_to_pk_record(
                                existing_after_claim, req_margin=margin_val, reused_flag=True, out_calls=0,
                                aud_a_flag=bool(ca["has_audio"]), aud_b_flag=bool(cb["has_audio"]),
                                media_a_bytes=ca["bytes"], media_b_bytes=cb["bytes"],
                                audio_probe_a=ca.get("audio_probe_wav_2s"), audio_probe_b=cb.get("audio_probe_wav_2s"),
                            )
                            reused_summary2, reused_tok2 = _sync_reused_prior_summary(prior_summary_out, prior_rec_cur)
                            reused_out2["payload_sha_a"] = full_sha_a_cur
                            reused_out2["payload_sha_b"] = full_sha_b_cur
                            reused_out2["source_has_audio_a"] = bool(ca["has_audio"])
                            reused_out2["source_has_audio_b"] = bool(cb["has_audio"])
                            reused_out2["human_prior_summary"] = reused_summary2
                            reused_out2["prior_display_token"] = reused_tok2
                            reused_out2["call_status"] = "ok"
                            reused_out2["attempted_requests"] = 0
                            reused_out2["may_have_billed"] = False
                            return h.send(reused_out2)
                        gkey = api_key or os.environ.get("GEMINI_API_KEY", "").strip()
                        if not gkey:
                            pk_prior.release_2s_inflight_lease(t.DATA, lease_key=cross_lease_key, owner_token=lease_owner_token, status="failed")
                            t.require(False, "未配置 Gemini 密钥，无法执行双向有声选片 PK。")
                        my_ev = threading.Event()
                        pk_inflight[inflight_key] = my_ev
                        bytes_a, bytes_b, aud_a, aud_b = ca["bytes"], cb["bytes"], ca["has_audio"], cb["has_audio"]
                        ap_a_2s, ap_b_2s = ca.get("audio_probe_wav_2s"), cb.get("audio_probe_wav_2s")
                        is_waiter = False
                    else:
                        my_ev = None
                        is_waiter = True
                else:
                    my_ev = None
                    is_waiter = True

            if is_waiter:
                deadline = time.monotonic() + 120.0
                if wait_ev is not None:
                    wait_ev.wait(timeout=120.0)
                else:
                    err_streak = 0
                    while time.monotonic() < deadline:
                        try:
                            st_l = pk_prior.check_2s_inflight_lease(t.DATA, lease_key=cross_lease_key)
                            err_streak = 0
                            if not st_l.get("running"):
                                break
                        except Exception:
                            err_streak += 1
                            if err_streak >= 5:
                                break
                        time.sleep(0.05)
                with lock:
                    existing_after = loop_memory.get_pk_evidence(
                        t.DATA,
                        account_scope=scope,
                        opening_a=op_a,
                        opening_b=op_b,
                        track=trk,
                        model_id=target_model,
                        protocol_version=pver,
                        bank_sha=bank_sha,
                        rules_digest=rules_digest,
                    )
                if existing_after is not None:
                    after_out = _apply_margin_to_pk_record(
                        existing_after, req_margin=margin_val, reused_flag=True, out_calls=0,
                        aud_a_flag=bool(ca["has_audio"]), aud_b_flag=bool(cb["has_audio"]),
                        media_a_bytes=ca["bytes"], media_b_bytes=cb["bytes"],
                        audio_probe_a=ca.get("audio_probe_wav_2s"), audio_probe_b=cb.get("audio_probe_wav_2s"),
                    )
                    after_summary, after_tok = _sync_reused_prior_summary(prior_summary_out, prior_rec_cur)
                    after_out["payload_sha_a"] = full_sha_a_cur
                    after_out["payload_sha_b"] = full_sha_b_cur
                    after_out["source_has_audio_a"] = bool(ca["has_audio"])
                    after_out["source_has_audio_b"] = bool(cb["has_audio"])
                    after_out["human_prior_summary"] = after_summary
                    after_out["prior_display_token"] = after_tok
                    after_out["call_status"] = "ok"
                    after_out["attempted_requests"] = 0
                    after_out["may_have_billed"] = False
                    return h.send(after_out)
                raise _HttpError(
                    409,
                    "同对视频的并发双向 PK 首轮未成功，原确认令牌已作废，请重新预检后重试（本次未新增外发请求）。",
                    err_code="pk_concurrent_failed",
                    extra={"attempted_requests": 0, "may_have_billed": False, "outbound_calls": 0, "auto_retried": False},
                )

            calls_executed = 0
            pk_attempts = [0]
            lease_final_status = "failed"
            try:
                raw_pk = mm_engine.call_gemini_pk_swapped_pair(
                    gkey, bytes_a, bytes_b,
                    has_audio_a=aud_a, has_audio_b=aud_b, gepa_criteria=gepa_qs, model=target_model,
                    attempt_counter=pk_attempts,
                    audio_probe_media_a=ap_a_2s,
                    audio_probe_media_b=ap_b_2s,
                )
                calls_executed = int(pk_attempts[0] or raw_pk.get("outbound_calls", 2))
                raw_pa = float(raw_pk["p_a_when_first"])
                raw_pb = float(raw_pk["p_b_when_first"])
                comb = mm_engine.combine_swapped_pk(
                    raw_pa, raw_pb,
                    id_a="A", id_b="B", opening_a=op_a, opening_b=op_b, min_margin=margin_val,
                )
                card_a_out = raw_pk.get("card_a")
                card_b_out = raw_pk.get("card_b")
                if not isinstance(card_a_out, dict) or "feedback_status" not in card_a_out:
                    card_a_out = mm_engine._build_audience_card(
                        card_a_out if isinstance(card_a_out, dict) else {},
                        audio_observed=aud_a,
                        audio_note="本条源片无音轨，未听原声（仅看画面）。",
                        window_sec=2.0,
                    )
                if not isinstance(card_b_out, dict) or "feedback_status" not in card_b_out:
                    card_b_out = mm_engine._build_audience_card(
                        card_b_out if isinstance(card_b_out, dict) else {},
                        audio_observed=aud_b,
                        audio_note="本条源片无音轨，未听原声（仅看画面）。",
                        window_sec=2.0,
                    )
                fv_2s = raw_pk.get("fact_verification")
                if isinstance(fv_2s, dict):
                    comb = pk_fact_verify.adjudicate_combined_verdict(
                        comb,
                        fv_2s,
                        diff_reason_ab=str(raw_pk.get("diff_reason_ab") or ""),
                        diff_reason_ba=str(raw_pk.get("diff_reason_ba") or ""),
                        id_a="A",
                        id_b="B",
                    )
                else:
                    fv2_res = pk_fact_verify.reconcile_bidirectional_pk(
                        window_sec=2.0,
                        id_a="A",
                        id_b="B",
                        card_a_ab=card_a_out,
                        card_a_ba=card_a_out,
                        card_b_ab=card_b_out,
                        card_b_ba=card_b_out,
                        diff_reason_ab=str(raw_pk.get("diff_reason_ab") or ""),
                        diff_reason_ba=str(raw_pk.get("diff_reason_ba") or ""),
                        combined=comb,
                        media_a=bytes_a,
                        media_b=bytes_b,
                        audio_probe_media_a=ap_a_2s,
                        audio_probe_media_b=ap_b_2s,
                        audio_observed_a=bool(aud_a),
                        audio_observed_b=bool(aud_b),
                    )
                    card_a_out = pk_fact_verify.apply_card_patch(card_a_out, fv2_res["card_a_patch"], fv2_res["sanitized_tip_a"])
                    card_b_out = pk_fact_verify.apply_card_patch(card_b_out, fv2_res["card_b_patch"], fv2_res["sanitized_tip_b"])
                    fv_2s = fv2_res["fact_verification"]
                    if isinstance(fv2_res.get("combined"), dict):
                        comb = fv2_res["combined"]
                payload_out = {
                    "dry_run": False,
                    "reused": False,
                    "outbound_calls": calls_executed,
                    "provenance": "server_bidirectional_pk",
                    "official_recommendation": (comb["verdict"] == "decided"),
                    "account_scope": scope,
                    "track": trk,
                    "bank_sha": bank_sha,
                    "model_id": target_model,
                    "protocol_version": pver,
                    "gepa_rules_digest": rules_digest,
                    "min_margin": margin_val,
                    "opening_a": op_a,
                    "opening_b": op_b,
                    "source_has_audio_a": bool(aud_a),
                    "source_has_audio_b": bool(aud_b),
                    "raw_p_a_when_first": raw_pa,
                    "raw_p_b_when_first": raw_pb,
                    **comb,
                    "diff_reason_ab": raw_pk.get("diff_reason_ab", ""),
                    "diff_reason_ba": raw_pk.get("diff_reason_ba", ""),
                    "gepa_criteria_used": raw_pk.get("gepa_criteria_used", list(gepa_qs)),
                    "side_by_side_cards": {"A": card_a_out, "B": card_b_out},
                    "fact_verification": fv_2s,
                }
                _hydrate_pk_fact_verification_status(payload_out)
                try:
                    with lock:
                        rec_pk = loop_memory.record_pk_evidence(
                            t.DATA,
                            account_scope=scope,
                            track=trk,
                            model_id=target_model,
                            protocol_version=pver,
                            bank_sha=bank_sha,
                            rules_digest=rules_digest,
                            opening_a=op_a,
                            opening_b=op_b,
                            verdict_payload=payload_out,
                        )
                except (OSError, ValueError, RuntimeError):
                    ev_fail_sync = False
                    try:
                        upd_ev_fail = pk_prior.update_2s_exposure_state(
                            t.DATA,
                            account_scope=scope,
                            full_sha_a=full_sha_a_cur,
                            full_sha_b=full_sha_b_cur,
                            state="technical_failed",
                            raise_on_storage_error=False,
                        )
                        if upd_ev_fail.get("ok"):
                            prior_summary_out["exposure_state"] = upd_ev_fail.get("exposure_state") or "technical_failed"
                        else:
                            ev_fail_sync = True
                    except Exception:
                        ev_fail_sync = True
                    raise _HttpError(
                        503,
                        f"双向选片模型已返回结果（已实际尝试 {calls_executed} 次请求，可能已计费，未自动重试），但正式证据写入失败，请检查磁盘与权限。",
                        err_code="pk_evidence_post_write_failed",
                        extra={
                            "attempted_requests": calls_executed,
                            "attempted_max_outbound_calls": 2,
                            "outbound_calls": calls_executed,
                            "may_have_billed": calls_executed > 0,
                            "call_status": "storage_sync_failed_after_send",
                            "error_category": "storage_error_after_send",
                            "auto_retried": False,
                            "evidence_preserved": False,
                            "prior_state_sync_failed": ev_fail_sync,
                            "human_prior_summary": prior_summary_out,
                        },
                    ) from None
                lease_final_status = "completed"
                winning = _apply_margin_to_pk_record(
                    rec_pk["record"],
                    req_margin=margin_val,
                    reused_flag=bool(rec_pk.get("reused")),
                    out_calls=calls_executed,
                    aud_a_flag=bool(aud_a),
                    aud_b_flag=bool(aud_b),
                    media_a_bytes=bytes_a,
                    media_b_bytes=bytes_b,
                    audio_probe_a=ap_a_2s,
                    audio_probe_b=ap_b_2s,
                )
                # P0-4: Secondary prior-DB update MUST be checked for BOTH exceptions AND False return!
                # Never silently claim exposure_state="returned", lose attempted_requests/may_have_billed, or leak raw exception text!
                disp_tok = secrets.token_hex(16)
                prior_sync_ok = False
                prior_sync_reason = ""
                final_exposure_state = "returned"
                try:
                    upd_res = pk_prior.update_2s_exposure_state(
                        t.DATA,
                        account_scope=scope,
                        full_sha_a=full_sha_a_cur,
                        full_sha_b=full_sha_b_cur,
                        state="returned",
                        return_ack_token=disp_tok,
                        raise_on_storage_error=True,
                    )
                    prior_sync_ok = bool(
                        isinstance(upd_res, dict)
                        and upd_res.get("ok")
                        and (upd_res.get("updated") or upd_res.get("already_displayed"))
                    )
                    if prior_sync_ok:
                        final_exposure_state = upd_res.get("exposure_state") or ("displayed" if upd_res.get("already_displayed") else "returned")
                        disp_tok = upd_res.get("return_ack_token") or disp_tok
                    else:
                        raw_r = str((upd_res.get("reason") if isinstance(upd_res, dict) else None) or "update_returned_false")
                        prior_sync_reason = raw_r if raw_r in (
                            "storage_error", "storage_lock_error", "store_missing", "not_found", "update_returned_false"
                        ) else "prior_storage_error"
                except Exception:
                    prior_sync_ok = False
                    prior_sync_reason = "prior_storage_exception"

                if not prior_sync_ok:
                    prior_summary_out["storage_sync_failed"] = True
                    raise _HttpError(
                        503,
                        f"双向选片结果已写入正式证据（已实际尝试 {calls_executed} 次请求，可能已计费，未自动重试），但本机独立初选状态同步失败；恢复存储后可直接免外发复看。",
                        err_code="pk_prior_post_write_failed",
                        extra={
                            "attempted_requests": calls_executed,
                            "attempted_max_outbound_calls": 2,
                            "outbound_calls": calls_executed,
                            "may_have_billed": calls_executed > 0,
                            "call_status": "storage_sync_failed_after_send",
                            "error_category": "storage_error_after_send",
                            "auto_retried": False,
                            "evidence_preserved": True,
                            "pk_id": rec_pk["record"]["pk_id"],
                            "ledger_sha": rec_pk["ledger_sha"],
                            "prior_state_sync_failed": True,
                            "prior_sync_reason": prior_sync_reason,
                            "human_prior_summary": prior_summary_out,
                        },
                    )

                prior_summary_out["exposure_state"] = final_exposure_state
                winning["ledger_sha"] = rec_pk["ledger_sha"]
                winning["payload_sha_a"] = full_sha_a_cur
                winning["payload_sha_b"] = full_sha_b_cur
                winning["source_has_audio_a"] = bool(aud_a)
                winning["source_has_audio_b"] = bool(aud_b)
                winning["human_prior_summary"] = prior_summary_out
                winning["prior_display_token"] = disp_tok
                winning["call_status"] = "ok"
                winning["attempted_requests"] = calls_executed
                winning["may_have_billed"] = calls_executed > 0
                # Send only after finally releases the inflight lease. HTTP writes
                # are unbuffered, so returning h.send() here lets the client see
                # completion while .shine_data_write.lock is still open.
            except _HttpError:
                raise
            except Exception as exc:
                # P0-4: NEVER let secondary prior-DB failure mask the real upstream error or attempt count!
                fail_sync_err = False
                try:
                    upd_fail = pk_prior.update_2s_exposure_state(
                        t.DATA,
                        account_scope=scope,
                        full_sha_a=full_sha_a_cur,
                        full_sha_b=full_sha_b_cur,
                        state="technical_failed",
                        raise_on_storage_error=False,
                    )
                    if isinstance(upd_fail, dict) and upd_fail.get("ok"):
                        prior_summary_out["exposure_state"] = upd_fail.get("exposure_state") or "technical_failed"
                    else:
                        fail_sync_err = True
                except Exception:
                    fail_sync_err = True
                att_n = int(pk_attempts[0])
                billed = att_n > 0
                call_st, http_code, ecode, zh_reason = mm_engine.classify_provider_exception(exc)
                raise _HttpError(
                    http_code,
                    (
                        f"双向选片 PK 未完成：{zh_reason}（已实际尝试 {att_n} 次请求，可能已计费，未自动重试）。"
                        if billed
                        else f"双向选片 PK 未发出模型请求即中止：{zh_reason}（未计费）。"
                    ),
                    err_code=ecode,
                    extra={
                        "attempted_requests": att_n,
                        "attempted_max_outbound_calls": 2,
                        "outbound_calls": att_n,
                        "may_have_billed": billed,
                        "call_status": call_st,
                        "error_category": "technical_error",
                        "auto_retried": False,
                        "prior_state_sync_failed": fail_sync_err,
                        "human_prior_summary": prior_summary_out,
                    },
                ) from None
            finally:
                pk_prior.release_2s_inflight_lease(
                    t.DATA, lease_key=cross_lease_key, owner_token=lease_owner_token, status=lease_final_status
                )
                with lock:
                    _state(h).setdefault("pk_inflight", {}).pop(inflight_key, None)
                    my_ev.set()
            return h.send(winning)
        if route == "/personal/loop/import-reference":
            # Codex R102 next-layer bridge: import historical videos as strictly isolated reference memory!
            body = _read_json(h, n, limit=1048576)
            scope = str(body.get("account_scope") or "default").strip() or "default"
            trk = str(body.get("track") or "other").strip()
            tier = str(body.get("tier") or "tier1_local").strip()
            t.require(tier in ("tier1_local", "tier2_multimodal", "tier3_flagship"), "tier 必须为 tier1_local / tier2_multimodal / tier3_flagship。")
            default_model = (
                "tier1_local_baseline" if tier == "tier1_local"
                else ("gemini-4-neon" if tier == "tier3_flagship" else "doubao-seed-2-2-turbo-261215")
            )
            if "stage_id" in body:
                return _import_staged(h, body, scope, trk, tier, default_model, api_key)
            mod_in = str(body.get("modality") or "").strip()
            has_aud = body.get("source_has_audio", False)
            t.require(type(has_aud) is bool, "音轨状态须为布尔值。")
            if not mod_in:
                mod_in = (
                    "local_strict_2s_slice" if tier == "tier1_local"
                    else (("native_video_audio_2s" if has_aud else "native_video_silent_2s") if tier == "tier3_flagship" else "vision_6frame_strip_no_audio")
                )
            model_in = str(body.get("model_id") or default_model).strip()
            bank_sha = loop_memory._norm_opt_bank(body.get("bank_sha"))
            items = body.get("items")
            with lock:
                res_imp = loop_memory.import_history_references(
                    t.DATA,
                    account_scope=scope,
                    track=trk,
                    tier=tier,
                    model_id=model_in,
                    modality=mod_in,
                    source_has_audio=has_aud,
                    bank_sha=bank_sha,
                    items=items,
                )
            return h.send(res_imp)
        if route == "/personal/gepa/profile":
            body = _read_json(h, n, limit=8192) if n > 0 else {}
            scope = str(body.get("account_scope") or "default").strip() or "default"
            trk = str(body.get("track") or "other").strip()
            bank_sha = str(body.get("bank_sha") or "").strip() or None
            with lock:
                prof = loop_memory.load_gepa_profile(t.DATA, account_scope=scope, track=trk, bank_sha=bank_sha)
            return h.send({"account_scope": scope, "track": trk, "bank_sha": bank_sha, "profile": prof})
        if route == "/personal/gepa/validate":
            # Codex R100 P0-C hardened:
            #  - Server locks min_gap_hours >= 25.0 (rejects client lowering!).
            #  - Client-submitted raw `rows` run STRICTLY as `sandbox_dry_run` (NEVER written into formal `gepa_profiles`!).
            #  - Formal rule promotion requires server-traceable matured tickets (`source="server_ledger_tickets"`).
            body = _read_json(h, n, limit=524288)
            scope = str(body.get("account_scope") or "default").strip() or "default"
            trk = str(body.get("track") or "other").strip()
            bank_sha = str(body.get("bank_sha") or "").strip() or None
            rows_in = body.get("rows")
            cands_in = body.get("candidates")
            raw_gap = body.get("min_gap_hours", mm_engine.MIN_GEPA_GAP_HOURS)
            try:
                gap_req = mm_engine._check_finite_number(raw_gap, "min_gap_hours", mm_engine.MIN_GEPA_GAP_HOURS, 720.0)
            except ValueError:
                raise _HttpError(
                    400,
                    f"GEPA 验证最小间隔由服务端强制锁定为 ≥{mm_engine.MIN_GEPA_GAP_HOURS:.0f} 小时，禁止客户端下调。",
                    err_code="invalid_min_gap_hours",
                ) from None
            t.require(isinstance(rows_in, list) and isinstance(cands_in, list) and len(cands_in) > 0, "请提供时间递增的历史样本与候选 GEPA 问题列表。")
            val_res = mm_engine.gepa_validate_candidates_stdlib(
                rows_in, cands_in,
                dev_end_idx=int(body.get("dev_end_idx", 0)),
                val_start_idx=int(body.get("val_start_idx", 0)),
                min_gap_hours=gap_req,
            )
            return h.send({
                "mode": "sandbox_dry_run",
                "saved_to_formal_profile": False,
                "formal_promotion_allowed": False,
                "notice": "客户端自报样本仅用于离线沙盒试算，不会写入正式本号专属留人规律库或影响正式选片外发；本号专属留人规律须来自服务端封存且满 24h 回流核对的票据。",
                "validation": val_res,
                "profile": None,
            })
        if route == "/personal/pk/swapped":
            # Codex R96/R98/R100 P0-B hardened:
            #  - NEVER trust client-supplied probabilities as official server_tickets_pk!
            #  - Both tickets must belong to the EXACT same (account_scope, track, bank_sha, model_id)!
            #  - Only reuses server-sealed bidirectional PK evidence matching full scope + current rules_digest,
            #    and ALWAYS marks replay `reused=True, outbound_calls=0`!
            body = _read_json(h, n, limit=32768)
            scope = str(body.get("account_scope") or "default").strip()
            ta_id = str(body.get("ticket_a") or "").strip()
            tb_id = str(body.get("ticket_b") or "").strip()
            if ta_id or tb_id:
                t.require(bool(ta_id and tb_id and ta_id != tb_id), "使用票号选片必须同时提供两个不同的服务端封存票号。")
                with lock:
                    ra = loop_memory.get_ticket(t.DATA, ta_id)
                    rb = loop_memory.get_ticket(t.DATA, tb_id)
                t.require(ra is not None and rb is not None, "未找到对应的服务端封存票据。")
                t.require(ra.get("provenance") == "server_sealed" and rb.get("provenance") == "server_sealed", "正式选片仅接受服务端真实封存票据。")
                t.require(ra.get("account_scope") == scope and rb.get("account_scope") == scope, "两张待选票据必须属于当前同一账号。")
                op_a, op_b = ra["opening_sha16"], rb["opening_sha16"]
                t.require(op_a != op_b, "两条待比较视频的前 2 秒开头指纹完全相同，无需选片 PK。")
                trk_a, trk_b = ra.get("track"), rb.get("track")
                bank_a, bank_b = (ra.get("bank_sha") or None), (rb.get("bank_sha") or None)
                mod_a, mod_b = ra.get("model_id"), rb.get("model_id")
                compatible = (trk_a == trk_b and bank_a == bank_b and mod_a == mod_b)
                ev = None
                if compatible:
                    with lock:
                        gp = loop_memory.load_gepa_profile(t.DATA, account_scope=scope, track=str(trk_a or "other"), bank_sha=bank_a)
                        rd = loop_memory.gepa_rules_digest([q["instructions"] for q in (gp or {}).get("accepted_questions", [])][:4])
                        ev = loop_memory.get_pk_evidence(
                            t.DATA,
                            account_scope=scope,
                            opening_a=op_a,
                            opening_b=op_b,
                            track=str(trk_a or "other"),
                            model_id=str(mod_a or ""),
                            protocol_version=mm_engine.PK_PROTOCOL_VERSION,
                            bank_sha=bank_a,
                            rules_digest=rd,
                        )
                if ev is not None:
                    out = mm_engine.sanitize_pk_payload_read(dict(ev["payload"]), window_sec=2.0)
                    _hydrate_pk_fact_verification_status(out)
                    out["reused"] = True
                    out["outbound_calls"] = 0
                    out["decision_display_mode"] = "stored_original_decision"
                    out["ticket_a"] = ta_id
                    out["ticket_b"] = tb_id
                    out["pk_id"] = ev["pk_id"]
                    return h.send(out)
                return h.send({
                    "verdict": "abstain_no_server_evidence",
                    "winner": None,
                    "official_recommendation": False,
                    "confidence_band": "abstain",
                    "provenance": "server_tickets_no_bidirectional_evidence",
                    "outbound_calls": 0,
                    "track": trk_a if trk_a == trk_b else None,
                    "bank_sha": bank_a if bank_a == bank_b else None,
                    "opening_a": op_a,
                    "opening_b": op_b,
                    "ticket_a": ta_id,
                    "ticket_b": tb_id,
                    "reason": "两张票据对应范围内尚未封存服务端真实双向互换（AB/BA）对比证据，已强制弃权；请通过 /personal/pk/compare 执行双向盲比或并排回看。",
                })
            op_a = str(body.get("opening_a") or "").strip().lower()
            op_b = str(body.get("opening_b") or "").strip().lower()
            t.require(len(op_a) >= 8 and len(op_b) >= 8, "试算选片必须提供两条视频的有效开头指纹 opening_a 与 opening_b。")
            verdict = mm_engine.combine_swapped_pk(
                body.get("p_a_when_first"),
                body.get("p_b_when_first"),
                id_a=str(body.get("id_a") or ""),
                id_b=str(body.get("id_b") or ""),
                opening_a=op_a,
                opening_b=op_b,
                min_margin=body.get("min_margin", 0.03),
            )
            verdict["provenance"] = "client_sandbox_unverified"
            verdict["official_recommendation"] = False
            verdict["opening_a"] = op_a
            verdict["opening_b"] = op_b
            return h.send(verdict)
        if route != "/personal/predict":
            return h.send({}, code=404)
        ext = get("ext").lower()
        t.require(ext in ("mp4", "mov", "mkv", "webm") and n > 0, "请选择有效视频")
        with tempfile.TemporaryDirectory() as d:
            video = Path(d) / ("opening." + ext)
            with video.open("xb") as fp:
                remaining = n
                while remaining:
                    part = h._read_body(min(remaining, 1024 * 1024))
                    t.require(len(part) > 0, "文件读取不完整")
                    fp.write(part)
                    remaining -= len(part)
            with lock:
                meta = t.bank_meta()
                bank = feedback.check_bank(meta, get("bank_sha"), optional=True)
                feedback.check_mode(meta, get("mode"))
                rows = meta["rows"]
                ans = t.submit(
                    video,
                    rows,
                    get("mode"),
                    get("consent") == "one-google-request",
                    api_key=api_key,
                    meta=meta,
                )
                # Match the answer to the snapshot that was actually used,
                # including exact replays that do not create a new ticket.
                ans = dict(ans, bank_sha=bank)
                if not ans.get("historical"):
                    try:
                        tokens = _state(h).setdefault("lock_tokens", {})
                        ans.update(feedback.preview(meta, ans, tokens))
                        if ans.get("lock_token") and not ans["shadow"].get("ready"):
                            ref = calibrate.reference(rows, ans["mode"])
                            if ref is not None:
                                ans["history_reference"] = ref
                    except (KeyError, ValueError, TypeError, OSError):
                        # The original ticket exists. Do not retry a potentially billable request.
                        ans.update(lock_token=None, feedback_error="试映结果已保留，本机记录暂时无法核对。")
            return h.send(ans)
    except (feedback.Conflict, loop_memory.TicketConflict) as err:
        return h.send({"error": str(err), "code": err.code}, code=409)
    except pk_prior.PriorStorageError as err:
        safe = str(err)
        if not re.match(r"^[\u4e00-\u9fff]", safe) or len(safe) > 180 or "\\" in safe or "/" in safe:
            safe = "本机独立初选状态库异常，请检查存储状态后重试。"
        return h.send({
            "error": safe,
            "code": "pk_prior_storage_error",
            "attempted_requests": 0,
            "may_have_billed": False,
            "outbound_calls": 0,
        }, code=503)
    except _HttpError as err:
        safe = err.message
        if not re.match(r"^[\u4e00-\u9fff]", safe) or len(safe) > 180 or "\\" in safe or "/" in safe:
            safe = "当前操作状态已冲突或失效，请重新预检"
        payload = {"error": safe}
        if err.err_code:
            payload["code"] = err.err_code
        payload.update(err.extra)
        return h.send(payload, code=err.code)
    except ValueError as err:
        safe = str(err)
        if not re.match(r"^[\u4e00-\u9fff]", safe) or len(safe) > 180 or "\\" in safe or "/" in safe:
            safe = "输入或历史库不符合要求，请核对文件"
        return h.send({"error": safe}, code=400)
    except (ImportError, ModuleNotFoundError):
        return h.send({"error": "当前模式缺少扩展依赖，请按说明安装后重启。未改用其他公式。"}, code=400)
    except Exception:
        return h.send({"error": "本次未出数。请检查历史库、空间及模型依赖。"}, code=400)
