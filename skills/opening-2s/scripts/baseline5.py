"""Strict recent-5 baseline helper (recent5-native24-v1). Zero network, DB, or I/O.

Percentage points, timezone-aware ISO datetimes.
Use a full release registry as known BEFORE predictions are shown. Missing releases must be
represented as rows without outcomes. Settled records alone cannot establish a complete
release history unless `complete=True` is explicitly attested by the caller.
"""
import datetime as dt
import hashlib
import json
import math
from statistics import fmean


def timestamp(s):
    t = dt.datetime.fromisoformat(s)
    if t.utcoffset() is None:
        raise ValueError("timezone missing")
    return t.astimezone(dt.timezone.utc)


def valid(x):
    return type(x) in (float, int) and 0 <= x <= 100 and math.isfinite(x)


def freeze(registry, series, locked_at, complete=False):
    """One release row per post. series identifies account, series and entry condition.
    Each row uses ONLY the first valid strict-window observation, if available.
    The caller attests release completeness, same-version checks and absence of promotion.
    """
    cutoff = timestamp(locked_at)
    obj = dict(protocol="recent5-native24-v1", series=series, locked_at=locked_at, mean_pct=None, rows=[])

    def finish(reason):
        obj["reason"] = reason
        out = json.dumps(obj, ensure_ascii=False, allow_nan=False, sort_keys=True, separators=(",", ":")).encode()
        return dict(obj, sha256=hashlib.sha256(out).hexdigest())

    if complete is not True:
        return finish("release_history_unverified")
    rows = []
    for r in registry:
        if r["series"] != series:
            continue
        p = timestamp(r["published"])
        if p < cutoff:
            rows.append((p, r))
    rows.sort(key=lambda pair: pair[0], reverse=True)
    if len(rows) < 5:
        return finish("less_than_5")
    if len(rows) > 5 and rows[4][0] == rows[5][0]:
        return finish("ordering_ambiguous")
    posts = set()
    openings = set()
    for p, r in rows[:5]:
        k = r.get("post")
        opening = r.get("opening")
        if not k or not opening or k in posts or opening in openings:
            return finish("duplicate_or_unidentified")
        posts.add(k)
        openings.add(opening)
        if r.get("verified_native_organic_same_cut") is not True:
            return finish("eligibility_unverified")
        if not valid(r.get("jump")) or not r.get("captured") or not r.get("entered"):
            return finish("outcome_missing")
        t = timestamp(r["captured"])
        e = timestamp(r["entered"])
        if not (86400 <= (t - p).total_seconds() < 90000 and t <= e < cutoff):
            return finish("time_ineligible")
        obj["rows"].append({k: r[k] for k in ("post", "opening", "published", "captured", "entered", "jump")})
    obj["mean_pct"] = fmean(x["jump"] for x in obj["rows"])
    return finish("ok")


def paired(receipt, forecast, actual):
    if not (valid(actual) and valid(forecast)):
        raise ValueError("percentage out of range")
    b = receipt["mean_pct"]
    if b is None:
        return None
    if not valid(b):
        raise ValueError("invalid baseline")
    return abs(actual - b) - abs(actual - forecast)
