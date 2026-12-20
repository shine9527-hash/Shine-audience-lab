"""Local, read-only replay audit. No new ticket or change to the primary score."""
from statistics import mean, median

from . import track as t


def _clip(value):
    return max(0.0, min(100.0, value))


def _offset(train):
    # Re-score the training rows only to estimate the recent level.
    # This in-sample fit is never used to count a single validation win.
    cols = [[r[key] for r in train] for key in ("a", "x")]
    y = [r["y"] for r in train]
    total = mass = 0.0
    for i, r in enumerate(reversed(train)):
        pred = t.m.unit_z_decompose(cols, y, [r["a"], r["x"]],
                                    [-1, -1], t.SHRINK["M4e"])["pred"]
        weight = 2 ** (-i / 5)
        total += weight * (r["y"] - pred)
        mass += weight
    return total / mass


def _pass(errs):
    raw, adjusted, last5, mid = map(mean, zip(*errs))
    hits = [sum(e[j] <= 3 for e in errs) for j in (0, 1)]
    return adjusted + 1e-8 < min(raw, last5, mid) and hits[1] >= hits[0]


def _errors(raw, delta, prev, y):
    return tuple(abs(v - y) for v in (raw, _clip(raw + delta),
                                      mean(prev[-5:]), median(prev)))


def _simulate(rows, results):
    # Freeze the last eight against one common earlier prefix each time.
    # No target can participate in the choice to adjust its own prediction.
    offsets, errors, trials = {}, [], []
    for i, item in enumerate(results, 5):
        train = rows[:i]
        prev = [r["y"] for r in train]
        offsets[i] = _offset(train)
        if i >= 13:
            start = i - 8
            fixed = []
            if _pass(errors):
                for r in rows[start:i]:
                    sample = {k: r[k] for k in ("op", "vis", "src", "a", "x")}
                    base = t.score_detail(rows[:start], sample, "M4e")["pred"]
                    fixed.append(_errors(base, offsets[start], prev[:start], r["y"]))
            use = bool(fixed and _pass(fixed) and not item.get("ill_conditioned")
                       and item.get("combined_sd") != 0)
        err = _errors(item["pred"], offsets[i], prev, item["y"])
        if i >= 13:
            trials.append((err[0], err[int(use)], use))
        errors.append(err)
    return dict(n=len(trials), adjusted_count=sum(x[2] for x in trials),
                wins=sum(x[1] < x[0] - 1e-9 for x in trials),
                raw=mean(x[0] for x in trials), policy=mean(x[1] for x in trials))


def audit(meta, mode, result):
    """Explain past misses. Only accepts the strictly chronological replay."""
    rows, tests = meta["rows"], result["rows"]
    if (result.get("kind") != "past" or not tests or len(tests) != len(rows)-5
            or any(x["idx"] != i+1 or x["n"] != i for i,x in enumerate(tests, 5))):
        return None
    outside, mid_errors = [], []
    for i, item in enumerate(tests, 5):
        earlier = [r["y"] for r in rows[:i]]
        mid_errors.append(abs(median(earlier) - item["y"]))
        if not min(earlier) <= item["y"] <= max(earlier):
            edge = max(earlier) if item["y"] > max(earlier) else min(earlier)
            outside.append(dict(idx=i+1, ref_idx=earlier.index(edge)+1,
                                change=item["y"]-edge, error=item["error"]))
    worst = max(tests, key=lambda x: x["error"])
    info = dict(median_mae=mean(mid_errors), outside=len(outside),
                worst_idx=worst["idx"], worst_error=worst["error"],
                extremes=sorted(outside, key=lambda v: -v["error"]))
    if not result.get("account_loop") and meta.get("track") == "talk" and mode == "M4e" and len(rows) >= 14:
        info["trial"] = _simulate(rows, tests)
    return info


def reference(rows, mode):
    """Return an optional historical reference, never a second locked forecast."""
    if mode != "M4e" or len(rows) < 13 or all("mem" in r for r in rows):
        return None

    def window(start, freeze):
        errors = []
        for i in range(start, len(rows)):
            prefix = rows[:start if freeze else i]
            y = [r["y"] for r in prefix]
            sample = {k: rows[i][k] for k in ("src", "vis", "op", "a", "x")}
            raw = t.score_detail(prefix, sample, mode)["pred"]
            errors.append(tuple(abs(p - rows[i]["y"]) for p in (raw, median(y), mean(y[-5:]))))
        a, b, c = map(mean, zip(*errors))
        if b + 1e-8 >= min(a, c):
            return None
        return dict(n=len(errors), raw=a, median=b, recent5=c)

    rolling = window(5, False)
    if rolling is None:
        return None
    frozen = window(len(rows)-8, True)
    if frozen is not None:
        return dict(value=median(r["y"] for r in rows), rolling=rolling, frozen=frozen)
    return None
