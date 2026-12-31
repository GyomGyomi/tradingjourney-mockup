import bisect

from journal import api, db, prices

AFTER_N = 60
CAL_PER_TRADING = 1.45
YAHOO_YEARS = 5
RETRY_DAYS = 30
MAX_PER_RUN = 30
STATE_KEY = "after_sell.backfill"


AFTER_DAYS = (5, 20, 60)


def closes_after(conn, items, ns=AFTER_DAYS):
    keys = {(int(i), d) for i, d in items if i is not None and d}
    if not keys:
        return {}
    first = {}
    for i, d in keys:
        first[i] = min(first.get(i, d), d)
    bars = {}
    ids = sorted(first)
    for k in range(0, len(ids), 500):
        part = ids[k:k + 500]
        for r in conn.execute(f"""SELECT instrument_id, date, close FROM price_bars
                                  WHERE instrument_id IN ({",".join("?" * len(part))}) AND close IS NOT NULL AND date > ? ORDER BY date""",
                              (*part, min(first[i] for i in part))):
            ds, cs = bars.setdefault(r["instrument_id"], ([], []))
            ds.append(r["date"][:10])
            cs.append(r["close"])
    top, out = max(ns), {}
    for i, d in keys:
        ds, cs = bars.get(i, ([], []))
        j = bisect.bisect_right(ds, d[:10])
        have = min(len(ds) - j, top)
        out[(i, d)] = {"have": have, **{n: ({"on": ds[j + n - 1], "close": cs[j + n - 1]} if have >= n else None) for n in ns}}
    return out


def pct_after(c, price, ns=AFTER_DAYS):
    return {n: ((c[n]["close"] / price - 1) * 100 if c and c.get(n) and price else None) for n in ns}
