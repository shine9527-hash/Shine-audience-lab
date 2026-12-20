"""Read-only, verified additions to the current personal bank for new local forecasts."""
from __future__ import annotations

import re

from . import feedback as fb
from . import track as t


def _features(meta, bank, row):
    """Match the original ticket to the lock, including the features actually consumed."""
    op, mode = row["op"], row["mode"]
    fb._check(isinstance(op, str) and re.fullmatch("[0-9a-f]{64}", op))
    folder = t.DATA / "tickets"
    name = f"{op}-{mode}-{bank[:12]}.json"
    if not (folder / name).exists():
        name = f"{op}-{mode}.json"
    info = fb._ticket(meta, dict(mode=mode, op=op, bank_sha=bank, ticket=name, pred=row["pred"]))
    fb._check(all(row[key] == value for key, value in info.items()))
    # _ticket verifies the lock but intentionally returns no private feature fields.
    # Bind this second read to the same immutable payload.
    packet = t.load(folder / name)
    fb._check(fb._sha(packet) == row["ticket_sha"] and packet["result"]["ticket"] == name)
    features = packet["f"]
    fb._check("mem" in features and "y" not in features)
    fb._check(mode != "noQ" or ("e" in features and "speech" in features))
    fb._check(mode != "HX-M5" or "hx" in features)
    return dict(features, y=row["actual_pct"])


def settled(meta: dict, mode: str, *, exclude=None) -> list[dict]:
    """Return the newest eligible outcomes in publication order without editing the bank."""
    rows = meta["rows"]
    limit = 120 - len(rows)
    if (not rows or (limit <= 0 and exclude is None) or not all("mem" in r for r in rows)
            or mode not in ("M4e", "noQ", "HX-M5")
            or mode not in t.TRACKS.get(meta["track"], {}).get("modes", ())):
        return []
    bank = fb._sha(rows)
    cutoff = fb._now()
    with fb._journal(False) as db:
        records, _ = fb._history(db, fb._scope(meta, bank))
    try:
        eligible = []
        seen = set()
        for row in records.values():
            if row["status"] != "settled" or row["mode"] != mode:
                continue
            recorded = fb._time(row["recorded_at"])
            fb._check(fb._time(row["predicted_at"]) <= fb._time(row["locked_at"]))
            fb._check(recorded < cutoff)
            # Reuse the journal's 24-hour observation window and prepublication rule.
            state = fb._settlement(row, row, recorded)
            fb._check(all(row[key] == value for key, value in state.items()))
            keys = {(key, row[key]) for key in ("src", "op", "vis")}
            fb._check(seen.isdisjoint(keys))
            seen.update(keys)
            eligible.append((fb._time(row["published_at"]), row))
        if exclude and any((k, exclude[k]) in seen for k in ("src", "op", "vis")):
            raise fb.Conflict("duplicate_opening", "这个开头已经回流，请换一条新片。")
        if limit <= 0:
            return []
        eligible.sort(key=lambda pair: pair[0])
        additions = [_features(meta, bank, row) for _, row in eligible[-limit:]]
        return t.validate(additions)
    except fb.Conflict:
        raise
    except (KeyError, ValueError, TypeError, AttributeError, OSError, OverflowError):
        raise fb.Conflict("history_changed", "已结算的试映记录与原票据无法核对，请检查本机记录。") from None
