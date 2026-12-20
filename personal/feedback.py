"""Local, optional personal follow-up. No media, network or edits to the original bank/tickets."""
from __future__ import annotations

from contextlib import contextmanager, closing
from datetime import datetime, timedelta, timezone
import json
import math
import re
import secrets
import sqlite3
from statistics import mean
import time

from . import track as t
from . import calibrate

_SCHEMA = "personal-feedback-1"
_MAX_AGE = 7200
_MIN_SEEDS = 3
_MIN_TESTS = 3
_MARGIN = 1.5
_sha = t.m.canonical_sha256
_RANK_NOTE = "选片和差距使用同一批参照下的原始排序分。每条片的跳出率预测保持不变。"
_REF_ERROR = "候选片使用了不同的参照或试映版本，请用同一批参照比较。"


class Conflict(ValueError):
    def __init__(self, code: str, text: str):
        super().__init__(text)
        self.code = code


def _check(ok, code="history_changed", msg="这份回流记录无法核对，请先检查本机记录。"):
    if not ok:
        raise Conflict(code, msg)


def _now() -> datetime:
    return datetime.now(timezone.utc)


def _stamp(dt):
    return dt.astimezone(timezone.utc).isoformat(timespec="microseconds")


def _time(s) -> datetime:
    iso = r"[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}(?::[0-9]{2}(?:\.[0-9]{1,6})?)?(?:Z|[+-][0-9]{2}:[0-5][0-9])"
    t.require(type(s) is str and re.fullmatch(iso, s), "请填写含日期和时区的时间。")
    try:
        dt = datetime.fromisoformat(s.replace("Z", "+00:00"))
        t.require(dt.tzinfo is not None)
        return dt.astimezone(timezone.utc)
    except (ValueError, OverflowError):
        raise ValueError("时间格式不正确，请按本机时区重新选择。") from None


def _number(x):
    return type(x) in (int, float) and 0 <= x <= 100 and math.isfinite(x)


def ranking_score(result):
    """Read only a server-side forecast or verified lock, never a candidate's claimed raw score."""
    loop = result.get("account_loop", {})
    return result.get("ranking_score", loop.get("rank_score",loop.get("raw", result["pred"])))


def _same_reference(rows):
    return len({(r.get("scope_sha"), r.get("reference_sha")) for r in rows}) == 1


def _rank_gap(a, b):
    # dual_head_pk compares values at four decimals before applying the margin.
    return round(abs(round(a, 4) - round(b, 4)), 4)


def _scope(meta, bank):
    # Include version, creation and window metadata, but never write raw free text.
    # The database is relative to this installation's own personal-data directory.
    return _sha([_SCHEMA, t.RECIPE, bank, meta["track"], meta["mode"], meta["window"], meta["created"]])


def check_bank(meta, claimed, *, optional=False):
    actual = _sha(meta["rows"]) if meta["rows"] else None
    if not (optional and claimed in ("", None)):
        _check(actual and claimed == actual, "bank_mismatch", "旧片库已变化，请刷新后重新选择。")
    return actual


def check_mode(meta, mode):
    t.require(mode in t.TRACKS[meta["track"]]["modes"], "这个模式和旧片库的赛道不匹配，请刷新后重选。")


@contextmanager
def _journal(write: bool):
    path = t.DATA / "feedback.sqlite3"
    _check(not path.is_symlink() and not t.DATA.is_symlink())
    if not write and not path.exists():
        yield None
        return
    try:
        if write:
            t.DATA.mkdir(exist_ok=True, parents=True)
        uri = path.resolve().as_uri() + ("?mode=rwc" if write else "?mode=ro")
        with closing(sqlite3.connect(uri, uri=True, timeout=5)) as db, db:
            db.execute("PRAGMA trusted_schema=OFF")
            if write:
                db.execute("BEGIN IMMEDIATE")
                db.execute("""CREATE TABLE IF NOT EXISTS events(
                    seq INTEGER PRIMARY KEY, scope TEXT NOT NULL, id TEXT NOT NULL, phase INTEGER NOT NULL,
                    event TEXT NOT NULL, digest TEXT NOT NULL, UNIQUE(scope, id, phase))""")
                for verb in ("UPDATE", "DELETE"):
                    db.execute(f"""CREATE TRIGGER IF NOT EXISTS no_{verb} BEFORE {verb} ON events
                                   BEGIN SELECT RAISE(ABORT,'append only'); END""")
            yield db
    except sqlite3.Error:
        raise Conflict("history_changed", "本机回流记录暂不可用，请检查目录后再试。") from None


def _history(db, scope, saved=None):
    """Validate the append log and fold one settlement or void marker into each lock."""
    items = {}
    used = set()
    previous = ""
    # The first failed write may leave an empty SQLite file after the schema is rolled back.
    # A read must not initialize it. A nonempty file without our table still fails closed.
    if db is None or db.execute("PRAGMA page_count").fetchone()[0] == 0:
        return items, previous
    rows = db.execute("SELECT id,phase,event,digest FROM events WHERE scope=? ORDER BY seq", (scope,))
    for uid, phase, data, digest in rows:
        _check(_sha([scope, previous, uid, phase, data]) == digest)
        previous = digest
        try:
            event = json.loads(data)
            _check(event["id"] == uid)
            if phase == 0:
                _check(uid not in items and event["status"] == "pending")
                items[uid] = event
            elif phase == 2:
                _validate_pair(event, items, used)
                if saved is not None:
                    saved.append(event)
            else:
                _check(phase == 1 and event["status"] in ("settled", "void"))
                _check(items[uid]["status"] == "pending")
                items[uid].update(event)
        except (ValueError, KeyError, TypeError):
            raise Conflict("history_changed", "本机回流记录无法核对，请先检查完整性。") from None
    return items, previous


def _append(db, scope, previous, event, phase):
    body = json.dumps(event, sort_keys=True, separators=(",", ":"), allow_nan=False)
    digest = _sha([scope, previous, event["id"], phase, body])
    db.execute("INSERT INTO events(scope, id, phase, event, digest) VALUES(?,?,?,?,?)",
               (scope, event["id"], phase, body, digest))
    return digest


def _public(row):
    keys = ("id", "mode", "status", "locked_at", "pred", "actual_pct", "observed_at",
            "published_at", "recorded_at", "shadow_pred", "unstable")
    out = {k: row.get(k) for k in keys}
    out["op_short"] = row["op"][:10]
    out["error_pp"] = abs(row["actual_pct"] - row["pred"]) if row["status"] == "settled" else None
    return out


def _same(rows, token):
    return next((r for r in rows.values() if any(r[k] == token[k] for k in ("src", "op", "vis"))), None)


def _estimate(rows, mode, at, pred=None, unstable=False):
    """Test a frozen residual offset on later outcomes only. No later answer enters an old estimate."""
    settled = [r for r in rows.values() if r["mode"] == mode and r["status"] == "settled"
               and r["recorded_at"] < at and not r["unstable"]]
    tested = [r for r in settled if r["candidate"] is not None]
    raw = mean(abs(r["pred"] - r["actual_pct"]) for r in tested) if tested else None
    alt = mean(abs(r["candidate"] - r["actual_pct"]) for r in tested) if tested else None
    gain = raw - alt if tested else None
    wins = sum(abs(r["candidate"] - r["actual_pct"]) < abs(r["pred"] - r["actual_pct"]) - 1e-9 for r in tested)
    n = len(settled)
    if unstable:
        reason = "unstable"
    elif n < _MIN_SEEDS:
        reason = "need_more"
    elif len(tested) < _MIN_TESTS:
        reason = "testing"
    elif gain >= .25 and wins * 2 > len(tested):
        reason = "ready"
    else:
        reason = "no_gain"
    candidate = None
    if n >= _MIN_SEEDS and pred is not None and not unstable:
        offset = sum(r["actual_pct"] - r["pred"] for r in settled) / (n + 3)
        candidate = round(max(0., min(100., pred + max(-5., min(5., offset)))), 4)
    result = dict(n=n, tested=len(tested), wins=wins, mae=alt, raw_mae=raw, gain_pp=gain,
                  ready=reason == "ready", reason=reason, pred=candidate if reason == "ready" else None)
    return result, candidate


def _ticket(meta, answer):
    op, mode, bank = answer["op"], answer["mode"], answer["bank_sha"]
    check_mode(meta, mode)
    _check(mode in t.MODES and type(op) is str and re.fullmatch("[a-f0-9]{64}", op))
    name = answer.get("ticket")
    _check(name in (f"{op}-{mode}-{bank[:12]}.json", f"{op}-{mode}.json"))
    fp = t.DATA / "tickets" / name
    _check(not fp.is_symlink() and not fp.parent.is_symlink() and fp.is_file())
    try:
        packet = t.load(fp)
        result, f = packet["result"], packet["f"]
    except (OSError, TypeError, KeyError, ValueError, AttributeError):
        raise Conflict("history_changed", "原试映记录无法核对，未保存。") from None
    _check(isinstance(result, dict) and isinstance(f, dict))
    _check("scope_sha" not in result or result["scope_sha"] == _scope(meta, bank),
           "reference_mismatch", _REF_ERROR)
    _check(result.get("bank_sha", bank) == bank and result.get("op", op) == op)
    _check(packet.get("bank") == bank and result.get("mode") == mode and f.get("op") == op)
    _check(result.get("historical") is False and _number(result.get("pred")) and result["pred"] == answer["pred"])
    for key, length in (("src", 64), ("vis", 16)):
        _check(isinstance(f.get(key), str) and re.fullmatch(rf"[0-9a-f]{{{length}}}", f[key]))
    _check(not any(r["op"] == op or r["vis"] == f["vis"] or r["src"] == f["src"] for r in meta["rows"]))
    ranking = {}
    if "scope_sha" in result:
        ranking["scope_sha"] = result["scope_sha"]
    if "account_loop" in result or "reference_sha" in result:
        ref, loop = result.get("reference_sha"), result.get("account_loop")
        _check(isinstance(ref, str) and re.fullmatch("[a-f0-9]{64}", ref)
               and isinstance(loop, dict) and _number(loop.get("raw")), "reference_mismatch", _REF_ERROR)
        ranking.update(reference_sha=ref, ranking_score=loop["raw"])
        if "rank_score" in loop:
            _check(_number(loop["rank_score"]) and loop.get("rank_mode") == t.account.ranking_mode(meta["rows"],meta["track"],mode))
            ranking.update(ranking_score=loop["rank_score"])
        if "controls" in loop:
            ranking["controls"] = t.account.check_controls(loop["controls"])
    return dict(op=op, mode=mode, pred=result["pred"], src=f["src"], vis=f["vis"], **ranking,
                predicted_at=_stamp(_time(result["created"])), ticket_sha=_sha(packet),
                unstable=bool(result.get("account_loop",{}).get("rank_unstable",
                              result.get("ill_conditioned") or result.get("combined_sd") == 0)))


def preview(meta, answer, tokens):
    """Issue an in-memory capability tied to one verified ticket. Historical replays are ineligible."""
    if answer.get("historical"):
        return {}
    bank = check_bank(meta, answer["bank_sha"])
    scope = _scope(meta, bank)
    info = _ticket(meta, answer)
    with _journal(False) as db:
        records, _ = _history(db, scope)
    shadow, alt = _estimate(records, info["mode"], info["predicted_at"], info["pred"], info["unstable"])
    locked = _same(records, info)
    if locked:
        same_file = locked["src"] == info["src"]
        shadow["pred"] = locked["shadow_pred"] if same_file and locked["mode"] == info["mode"] else None
        return dict(lock_token=None, locked=_public(locked), same_file=same_file, shadow=shadow)
    stamp = time.monotonic()
    for k in list(tokens):
        if stamp >= tokens[k]["expires"]:
            del tokens[k]
    while len(tokens) >= 128:
        del tokens[next(iter(tokens))]
    token = secrets.token_urlsafe(24)
    tokens[token] = dict(scope=scope, expires=stamp+_MAX_AGE, info=info,
                         answer={k:answer[k] for k in ("op","mode","ticket","bank_sha","pred")},
                         candidate=alt, shadow_pred=shadow["pred"], prior_n=shadow["n"])
    return dict(lock_token=token, locked=None, shadow=shadow)


def settled_openings(meta, bank):
    """Recheck the current bank, including outcomes recorded from another tab."""
    with _journal(False) as db:
        rows, _ = _history(db, _scope(meta, bank))
        return {r["op"].lower() for r in rows.values() if r["status"] == "settled"}


def _live_pairs(records, mode):
    """Freeze pairs by insertion order in the local event log, never by the outcome.

    Keep every slot, including withdrawals and missing outcomes. Only evaluate
    two original tickets saved before the earlier publication. The advisory
    residual shift is a separate forecast, not a re-ranking of these cuts.
    """
    seq = [r for r in records.values() if r["mode"] == mode]
    counts = dict(total=len(seq)//2, unpaired=len(seq) % 2, pending=0, skipped=0,
                  eligible=0, abstained=0, ties=0, wins=0, losses=0)
    rows = []
    for i in range(0, len(seq) - 1, 2):
        a, b = pair = seq[i:i+2]
        if not _same_reference(pair):
            counts["skipped"] += 1
            rows.append(dict(left=a["id"], right=b["id"], status="reference_mismatch",
                             gap_pp=None, pick=None, note=_REF_ERROR))
            continue
        left, right = map(ranking_score, pair)
        gap = _rank_gap(left, right)
        pick = None
        if not any(r["unstable"] for r in pair) and gap >= _MARGIN - 1e-9:
            pick = (a if left < right else b)["id"]
        known = [r for r in pair if r["status"] == "settled"]
        if any(r["status"] == "void" for r in pair):
            status = "unpublished"
            counts["skipped"] += 1
        elif known and max(_time(r["locked_at"]) for r in pair) >= min(_time(r["published_at"]) for r in known):
            status = "late_pair"
            counts["skipped"] += 1
        elif len(known) < 2:
            status = "pending"
            counts["pending"] += 1
        else:
            counts["eligible"] += 1
            if pick is None:
                status = "unsure"
                counts["abstained"] += 1
            elif abs(a["actual_pct"] - b["actual_pct"]) < 1e-9:
                status = "tie"
                counts["ties"] += 1
            elif pick == min(pair, key=lambda r: r["actual_pct"])["id"]:
                status = "win"
                counts["wins"] += 1
            else:
                status = "loss"
                counts["losses"] += 1
        rows.append(dict(left=a["id"], right=b["id"], status=status, gap_pp=round(gap, 4),
                         pick=None if status in {"unpublished", "late_pair"} else pick))
    return dict(**counts, rows=rows, margin_pp=_MARGIN, ranking_basis="raw", note=_RANK_NOTE)


_PK_TTL = 900


def _trusted_info(meta, bank, mode, op, pred):
    name = f"{op}-{mode}-{bank[:12]}.json"
    if not (t.DATA / "tickets" / name).exists():
        name = f"{op}-{mode}.json"
    return _ticket(meta, dict(mode=mode, op=op, bank_sha=bank, ticket=name, pred=pred))


def issue_pk(meta, body, verdict, pk_tokens):
    """Re-rank verified candidates from disk. Never mint a proof for a manual score."""
    candidates = body["candidates"]
    bank = verdict["bank_sha"]
    common = verdict["all_shared_modes"]
    verdict.pop("pk_token", None)
    verdict.update(ranking_basis="manual", note=verdict.get("note", "") + "手填或未核对的分数仅供对照，不能保存选片建议。")
    if not bank:
        return
    check_bank(meta, bank)
    ops = [str(c.get("op") or c.get("opening") or "").strip().lower() for c in candidates]
    ranked = [dict(c, scores=dict(c["scores"])) for c in candidates]
    verified = {}
    for mode in common:
        infos = []
        for op, c, dest in zip(ops, candidates, ranked):
            if not re.fullmatch("[0-9a-f]{64}", op) or c.get("historical"):
                continue
            try:
                info = _trusted_info(meta, bank, mode, op, c["scores"][mode])
            except Conflict as err:
                if err.code == "reference_mismatch":
                    raise
                continue
            except (ValueError, OSError, KeyError, TypeError):
                continue
            infos.append(info)
            dest["scores"][mode] = ranking_score(info)
        if infos:
            _check(_same_reference(infos), "reference_mismatch", _REF_ERROR)
        if len(infos) == len(candidates):
            verified[mode] = infos
    if len(verified) != len(common):
        return
    margin = body.get("best_margin_pp", _MARGIN)
    risk = body.get("risk_margin_pp", _MARGIN)
    verdict.update(t.dual_head_pk(ranked, best_margin_pp=margin, risk_margin_pp=risk, bank_sha=bank,
                                  track=body.get("track"), primary_mode=body.get("primary_mode")))
    ids = [str(c.get("id") or c.get("label") or "").strip()[:80] for c in candidates]
    predictions = {name: {md: verified[md][i]["pred"] for md in common} for i,name in enumerate(ids)}
    verdict.update(ranking_basis="raw", note=verdict.get("note", "") + _RANK_NOTE,
                   ranking_note=_RANK_NOTE, ticket_predictions_pct=predictions)
    if body.get("bank_sha") != bank or len(candidates) != 2 or len(common) != 1 or verdict["conflict"]:
        return
    mode = common[0]
    if not _margin(margin) or not _margin(risk) or risk != margin:
        return
    if not all(c.get("op") == op for c, op in zip(candidates, ops)):
        return
    best = verdict["best_head"]["pick"]
    pick = ops[ids.index(best)] if best is not None else None
    try:
        infos = verified[mode]
        if _same({0: infos[0]}, infos[1]):
            return
        scope = _scope(meta, bank)
        with _journal(False) as db:
            records, _ = _history(db, scope)
        for info in infos:
            row = _same(records, info)
            if row and (row["status"] != "pending" or row["ticket_sha"] != info["ticket_sha"]):
                return
    except (ValueError, KeyError, TypeError, OSError):
        return
    now = time.monotonic()
    for k in list(pk_tokens):
        if now >= pk_tokens[k]["expires"]:
            del pk_tokens[k]
    while len(pk_tokens) >= 128:
        del pk_tokens[next(iter(pk_tokens))]
    token = secrets.token_urlsafe(24)
    # No labels, filenames or media retained in the session.
    pk_tokens[token] = dict(
        scope=scope, expires=now + _PK_TTL, issued_at=_stamp(_now()), mode=mode, ops=ops, best=margin,
        risk=risk, pick=pick, tickets=[r["ticket_sha"] for r in infos], scores=[r["pred"] for r in infos],
    )
    verdict["pk_token"] = token


def _proof(pk_tokens, body, scope):
    token = body.get("pk_token")
    proof = pk_tokens.get(token) if pk_tokens and isinstance(token, str) else None
    _check(proof and time.monotonic() < proof["expires"], "pk_expired", "比较凭证已失效，请重新比较。")
    _check(proof["scope"] == scope, "bank_mismatch", "旧片库已变化，请刷新后重试。")
    _check(body["mode"] == proof["mode"] and body["ops"] == proof["ops"]
           and body["margin_pp"] == proof["best"] == proof["risk"] and body["pick"] == proof["pick"],
           "pick_mismatch", "候选、模式或差距已变化，请重新比较。")
    return proof


def _margin(value):
    return type(value) in (int, float) and 0 <= value <= 50 and float(value * 2).is_integer()


def _validate_pair(event, items, used):
    """Validate the link *at its own log position*, before merging later outcomes."""
    _check(set(event) == {"id", "right", "saved_at", "margin_pp", "pick"})
    a, b = event["id"], event["right"]
    _check(a != b and a not in used and b not in used)
    _check(event["pick"] in (None, a, b) and _margin(event["margin_pp"]))
    left, right = items[a], items[b]
    _check(left["mode"] == right["mode"] and left["status"] == right["status"] == "pending")
    _check(not _same({a: left}, right))
    _check(_time(event["saved_at"]) >= max(_time(r["locked_at"]) for r in (left, right)))
    used.update((a, b))


def _pair_result(event, records):
    left, right = event["id"], event["right"]
    pair = (records[left], records[right])
    pick = event["pick"]
    known = [r for r in pair if r["status"] == "settled"]
    cutoff = max(_time(event["saved_at"]), *(_time(r["locked_at"]) for r in pair))
    if any(r["status"] == "void" for r in pair):
        status = "unpublished"
    elif known and cutoff >= min(_time(r["published_at"]) for r in known):
        status = "late_pair"
    elif len(known) < 2:
        status = "pending"
    elif pick is None:
        status = "unsure"
    elif abs(pair[0]["actual_pct"] - pair[1]["actual_pct"]) < 1e-9:
        status = "tie"
    else:
        status = "win" if pick == min(pair, key=lambda r: r["actual_pct"])["id"] else "loss"
    return dict(left=left, right=right, pick=pick, status=status, margin_pp=event["margin_pp"])


def _make_lock(meta, scope, records, tokens, token, when):
    item = tokens.get(token) if isinstance(token, str) else None
    _check(item and time.monotonic() < item["expires"], "prediction_expired", "试映凭证已过期，请重新试映这条片。")
    _check(item["scope"] == scope, "bank_mismatch", "旧片库已切换，请重新试映。")
    info = _ticket(meta, item["answer"])
    _check(info == item["info"])
    _check(not _same(records, info), "already_locked", "这个开头已经保存过，请查看已有记录。")
    t.require(when >= info["predicted_at"], "本机时间早于试映记录，请检查时钟。")
    return dict(info, id=secrets.token_hex(6), status="pending", locked_at=when, prior_n=item["prior_n"],
                candidate=item["candidate"], shadow_pred=item["shadow_pred"])


def _recheck_pending(meta, bank, row):
    info = _trusted_info(meta, bank, row["mode"], row["op"], row["pred"])
    _check(all(row.get(k) == v for k, v in info.items()))


def _check_pick_body(meta, body):
    # Missing proof is a recoverable 409, so the UI only needs to repeat the comparison.
    required = (_FIELDS["save-pick"] - {"pk_token"}) | {"bank_sha"}
    t.require(required <= set(body) <= required | {"pk_token"}, "请完整提交两条试映记录。")
    check_mode(meta, body["mode"])
    ops, caps = body["ops"], body["tokens"]
    t.require(isinstance(ops, list) and len(ops) == 2 and
              all(isinstance(op, str) and re.fullmatch("[0-9a-f]{64}", op) for op in ops)
              and ops[0] != ops[1], "请选择两条不同的新片。")
    t.require(isinstance(caps, list) and len(caps) == 2 and
              all(x is None or (isinstance(x, str) and 0 < len(x) <= 128) for x in caps),
              "试映凭证格式不正确，请重新试映。")
    t.require(body["pick"] is None or body["pick"] in ops, "选中项与本组不匹配。")
    t.require(_margin(body["margin_pp"]), "最小差距应在 0 至 50 之间，每次调整半点。")


def _save_pick(meta, body, tokens, pk_tokens, *, db, scope, records, saved, previous, when):
    """Validate both verified tickets and write any missing locks plus the pick in one transaction."""
    _check_pick_body(meta, body)
    proof = _proof(pk_tokens, body, scope)
    bank, mode, margin = body["bank_sha"], body["mode"], body["margin_pp"]
    used = {e[k] for e in saved for k in ("id", "right")}
    by_op = {r["op"]: r for r in records.values()}
    pair = []
    for op, token in zip(body["ops"], body["tokens"]):
        row = by_op.get(op)
        if row is not None:
            _check(row["mode"] == mode, "bank_mismatch", "请使用同一试映模式的两条记录。")
            _check(row["id"] not in used, "already_paired", "其中一条已保存过选片建议，请查看原记录。")
            _check(row["status"] == "pending", "already_settled", "仅能用还未核对、未标记为不发的新片。")
            _check(token is None, "already_locked", "这条已在其他窗口保存，请刷新后使用已有记录。")
            _recheck_pending(meta, bank, row)
        else:
            row = _make_lock(meta, scope, records, tokens, token, when)
            _check(row["op"] == op and row["mode"] == mode, "bank_mismatch", "作品或试映模式不匹配，请重新试映。")
        pair.append(row)
    left, right = pair
    _check(_same_reference(pair), "reference_mismatch", _REF_ERROR)
    _check([r["ticket_sha"] for r in pair] == proof["tickets"] and [r["pred"] for r in pair] == proof["scores"])
    t.require(not _same({left["id"]: left}, right), "两条开头画面重复，请换一个开头。")
    vote = t.dual_head_pk(
        [dict(id=r["op"], op=r["op"], scores={mode: ranking_score(r)}) for r in pair],
        risk_margin_pp=margin, best_margin_pp=margin, track=meta["track"], primary_mode=mode, bank_sha=bank,
    )
    expected = vote["best_head"]["pick"]
    _check(expected == body["pick"], "pick_mismatch", "保存的方向与本机原估计不符，请重新比较。")
    if expected is not None:
        diag = t.fit_diagnostic(meta["rows"], mode, track=meta["track"])
        _check(not any(r["unstable"] for r in pair) and not diag.get("ill_conditioned")
               and diag.get("status") not in ("mismatch", "unidentifiable"),
               "selection_unsafe", "这个模式暂时难以可靠区分两片，请先并排复看。")
    # The diagnostic may take time. Use the final write time, not the moment the user
    # opened the comparison, to test which outcomes count as prospective.
    saved_at = _stamp(_now())
    t.require(saved_at >= when >= proof["issued_at"], "本机时间早于比较记录，请检查时钟。")
    _proof(pk_tokens, body, scope)
    for row in pair:
        if row["id"] not in records:
            row["locked_at"] = saved_at
            previous = _append(db, scope, previous, row, 0)
            records[row["id"]] = row
    pick = next((r["id"] for r in pair if r["op"] == expected), None)
    event = dict(id=left["id"], right=right["id"], saved_at=saved_at, margin_pp=margin, pick=pick)
    _validate_pair(event, records, used)
    _append(db, scope, previous, event, 2)
    return dict(bank_sha=bank, pair=_pair_result(event, records), entries=[_public(r) for r in pair],
                ranking_basis="raw", note=_RANK_NOTE)


def _results(records, bank, mode, saved=()):
    t.require(mode in t.MODES, "请选择当前试映模式。")
    entries = [_public(r) for r in reversed(list(records.values()))]
    # A report may include an outcome just appended on the same clock tick.
    # A forecast always uses a strict cutoff instead.
    shadow, _ = _estimate(records, mode, _stamp(_now() + timedelta(microseconds=1)))
    picks = [_pair_result(event, records) for event in reversed(saved) if records[event["id"]]["mode"] == mode]
    return dict(bank_sha=bank, mode=mode, all_entries=entries, live_pairs=_live_pairs(records, mode),
                saved_picks=picks, account_trials=t.account.trials(list(records.values()), mode),
                entries=[r for r in entries if r["mode"] == mode], shadow=shadow)


def _settlement(row, body, now):
    rate = body.get("actual_pct")
    t.require(_number(rate), "请填后台的 2 秒跳出率，范围 0 到 100。")
    published = _time(body.get("published_at"))
    observed = _time(body["observed_at"]) if "observed_at" in body else now
    t.require(_time(row["locked_at"]) <= published, "这条记录保存时已经发布，不能计入发前对照。")
    t.require(published <= now and observed <= now, "发布时间和采集时间不能晚于本机现在。")
    t.require(observed - published >= timedelta(hours=24), "采集时还没满 24 小时，请在满 24 小时后再记录。")
    t.require(observed - published < timedelta(hours=25), "仅接收发布后满 24 小时、未满 25 小时的原始记录。已错过可保留待填。")
    return dict(status="settled", actual_pct=float(rate), published_at=_stamp(published), observed_at=_stamp(observed))


_FIELDS = {
    "lock": {"lock_token"}, "results": {"mode"},
    "save-pick": {"mode", "ops", "tokens", "margin_pp", "pick", "pk_token"},
    "settle": {"id", "actual_pct", "published_at", "observed_at"}, "void": {"id"},
}


def request(meta, action, body, tokens, pk_tokens=None):
    t.require(set(body).issubset(_FIELDS[action] | {"bank_sha"}), "提交内容有误，请刷新后重试。")
    bank = check_bank(meta, body.get("bank_sha"))
    scope = _scope(meta, bank)
    saved = []
    with _journal(action != "results") as db:
        records, previous = _history(db, scope, saved)
        if action == "results":
            check_mode(meta, body.get("mode"))
            return _results(records, bank, body.get("mode"), saved)
        now = _now()
        when = _stamp(now)
        latest = max((r.get("recorded_at", r["locked_at"]) for r in records.values()), default="")
        latest = max(latest, max((event["saved_at"] for event in saved), default=""))
        t.require(when >= latest, "本机时间早于已有记录，请先检查时钟。")
        if action == "save-pick":
            result = _save_pick(meta, body, tokens, pk_tokens, db=db, scope=scope, records=records,
                                saved=saved, previous=previous, when=when)
        elif action == "lock":
            token = body.get("lock_token")
            row = _make_lock(meta, scope, records, tokens, token, when)
            _append(db, scope, previous, row, 0)
        else:
            uid = body.get("id")
            _check(isinstance(uid, str) and uid in records, "bank_mismatch", "当前库找不到这条记录，请刷新。")
            row = records[uid]
            _check(row["status"] == "pending", "already_settled", "该记录已处理，原结果已保留。")
            state = _settlement(row, body, now) if action == "settle" else dict(status="void")
            event = dict(state, id=uid, recorded_at=when)
            _append(db, scope, previous, event, 1)
            row.update(event)
    # Consume capabilities only after a successful SQLite COMMIT.
    if action == "save-pick":
        pk_tokens.pop(body["pk_token"], None)
        for token in body["tokens"]:
            tokens.pop(token, None)
        return result
    if action == "lock":
        tokens.pop(token, None)
    return dict(bank_sha=bank, entry=_public(row))


def _pairs(rows, mode, track=None):
    """Non-overlapping adjacent pairs, both candidates scored against one frozen prefix."""
    details = []
    rank_mode = t.account.ranking_mode(rows, track, mode)
    for i in range(5, len(rows) - 1, 2):
        train = rows[:i]
        pair = rows[i:i+2]
        votes = [t.score_detail(train, {k:v for k,v in x.items() if k != "y"}, rank_mode) for x in pair]
        # score_detail already returns the raw signal. The account forecast is
        # evaluated separately in replay(), never needed to decide a pair.
        a, b = map(ranking_score, votes)
        margin = _rank_gap(a, b)
        reason = None
        if any(v["ill_conditioned"] or v["degenerate_zero_signal"] for v in votes):
            reason = "unstable"
        elif margin < _MARGIN - 1e-9:
            reason = "too_close"
        pick = None if reason else i + (1 if a < b else 2)
        left, right = pair[0]["y"], pair[1]["y"]
        best = None if abs(left - right) < 1e-9 else i + (1 if left < right else 2)
        details.append(dict(left=i+1, right=i+2, ref_n=i, left_pred=votes[0]["pred"], right_pred=votes[1]["pred"],
                            left_score=a, right_score=b,
                            pick=pick, actual_best=best, gap_pp=margin, abstain_reason=reason,
                            correct=(pick == best) if pick and best else None))
    n = len(details)
    decided = sum(x["pick"] is not None for x in details)
    wins = sum(x["correct"] is True for x in details)
    losses = sum(x["correct"] is False for x in details)
    return dict(pairs=n, decided=decided, wins=wins, losses=losses, abstained=n-decided,
                ties=decided-wins-losses, coverage=decided/n if n else None, margin_pp=_MARGIN,
                accuracy=wins/(wins+losses) if wins+losses else None, rows=details,
                ranking_basis="raw", note=_RANK_NOTE)


def replay(meta, mode, kind, split, expected=None):
    bank = check_bank(meta, expected, optional=True)
    check_mode(meta, mode)
    result = t.replay(meta["rows"], mode, kind, split, window=meta["window"], track=meta["track"])
    result["bank_sha"] = bank
    if kind == "past":
        for x in result["rows"]:
            err = abs(x["recent5_pred"] - x["y"])
            x.update(recent5_error=err, gain_vs_recent5_pp=err-x["error"])
        result["selection"] = _pairs(meta["rows"], mode, meta["track"])
        result["replay_audit"] = calibrate.audit(meta, mode, result)
    return result
