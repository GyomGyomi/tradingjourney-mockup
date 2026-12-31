import re
from datetime import date

from journal import db

WEIGHT_LIMIT = 20.0
PEAK_MIN = 5.0
LEV_DAYS = 30
LOSS_DAYS = 90
LOSS_PCT = -10.0
REVIEW_STALE = 45
REBUY_DAYS = 30

LEV_RX = re.compile(r"(\b[1-9](\.\d)?X\b|\bBull\b|\bBear\b|\bShort\b|Ultra|레버리지|인버스)", re.I)


def is_leveraged(name):
    return bool(LEV_RX.search(name or ""))


def limits(conn):
    r = conn.execute("SELECT value FROM settings WHERE key = 'weight_limit'").fetchone()
    try:
        w = float(r[0]) if r and r[0] else WEIGHT_LIMIT
    except ValueError:
        w = WEIGHT_LIMIT
    return {"weight_limit": w, "peak_min": PEAK_MIN, "lev_days": LEV_DAYS, "loss_days": LOSS_DAYS, "loss_pct": LOSS_PCT,
            "review_stale": REVIEW_STALE, "rebuy_days": REBUY_DAYS, "lev_pattern": LEV_RX.pattern}


def walk(trades, splits=None):
    from journal import api
    steps = api.position_walk(trades, splits)
    buys = [s for s in steps if s["t"]["side"] == "매수"]
    downs = sum(1 for s in buys if s["held_before"] > 1e-9 and s["unit"]["price"] < s["avg_before"])
    last = steps[-1] if steps else None
    return {"buys": len(buys), "avg_downs": downs, "first_buy": buys[0]["t"]["traded_on"] if buys else None,
            "qty": last["held_after"] if last else 0.0, "avg": (last["avg_after"] or 0.0) if last else 0.0,
            "realized": sum(s["realized"] for s in steps if s["realized"] is not None)}


def path(trades, closes, splits=None):
    from journal import api
    out = {"peak_pnl": None, "peak_on": None, "peak_pct": None, "peak_pct_on": None}
    if not trades or not closes:
        return out
    steps = api.position_walk(trades, splits)
    start = steps[0]["t"]["traded_on"]
    qty = cost = realized = 0.0
    i = 0
    for day, close in closes:
        if day < start or close is None:
            continue
        while i < len(steps) and steps[i]["t"]["traded_on"] <= day:
            s = steps[i]
            realized += s["realized"] or 0.0
            qty = s["held_after"]
            cost = qty * s["avg_after"] if s["avg_after"] is not None else 0.0
            i += 1
        pnl = realized + qty * close - cost
        if out["peak_pnl"] is None or pnl > out["peak_pnl"]:
            out["peak_pnl"], out["peak_on"] = pnl, day
        if qty > 1e-9 and cost > 0:
            pct = (close * qty / cost - 1) * 100
            if out["peak_pct"] is None or pct > out["peak_pct"]:
                out["peak_pct"], out["peak_pct_on"] = pct, day
        if i >= len(steps) and qty <= 1e-9:
            break
    return out


def _closes(conn, instrument_ids, since):
    ids = sorted(set(instrument_ids))
    if not ids:
        return {}
    out = {}
    for r in conn.execute(
            f"""SELECT instrument_id, date, close FROM price_bars
                WHERE instrument_id IN ({', '.join('?' * len(ids))}) AND date >= ? AND close IS NOT NULL ORDER BY date""",
            (*ids, since)):
        out.setdefault(r["instrument_id"], []).append((r["date"], r["close"]))
    return out


def _stop_at_first_buy(plans, trades):
    buys = sorted((t for t in trades if t["side"] == "매수"), key=lambda t: (t["traded_on"], t["id"]))
    if not buys:
        return None
    by_id = {p["id"]: p for p in plans}
    pv = by_id.get(buys[0].get("plan_version_id"))
    if pv is None:
        before = [p for p in sorted(plans, key=lambda p: p["version"]) if p["created_at"][:10] <= buys[0]["traded_on"]]
        pv = before[-1] if before else None
    return bool(pv and pv["stop_price"] is not None)


def period_numbers(conn, entry_id, episode_id=None):
    e = conn.execute(
        """SELECT w.instrument_id, i.name, i.currency FROM watchlist_entries w JOIN instruments i ON i.id = w.instrument_id
           WHERE w.id = ?""", (entry_id,)).fetchone()
    trades = db.rows(conn.execute("SELECT * FROM trades WHERE watchlist_entry_id = ? AND (? IS NULL OR episode_id = ?)",
                                  (entry_id, episode_id, episode_id)))
    plans = db.rows(conn.execute("SELECT * FROM plan_versions WHERE watchlist_entry_id = ?", (entry_id,)))
    from journal import api
    sp = api._splits(conn).get(e["instrument_id"])
    w = walk(trades, sp)
    p = path(trades, _closes(conn, [e["instrument_id"]], w["first_buy"] or "9999").get(e["instrument_id"], []), sp) if trades else path([], [])
    return {"buys": w["buys"], "avg_downs": w["avg_downs"], "had_stop": _stop_at_first_buy(plans, trades),
            "peak_pnl": p["peak_pnl"], "peak_on": p["peak_on"], "leveraged": is_leveraged(e["name"]), "currency": e["currency"]}


def todo_items(conn, entries, plans, trades, reviews, today, fx):
    from journal import api, tidy
    lim = limits(conn)
    sp_all = api._splits(conn)
    sp = lambda e: sp_all.get(e["instrument_id"])
    held = {}
    for e in entries:
        if e["mode"] == "적립식":
            continue
        w = walk(trades.get(e["id"], []), sp(e))
        if w["qty"] > 1e-9:
            held[e["id"]] = (e, w)
    if not held:
        return []
    def krw(v, cur):
        return v if cur == "KRW" else v * fx if cur == "USD" else None
    vals = {eid: krw(w["qty"] * (e["price"] if e["price"] is not None else w["avg"]), e["currency"]) for eid, (e, w) in held.items()}
    total = 0.0
    for e in entries:
        w = walk(trades.get(e["id"], []), sp(e)) if e["id"] not in held else held[e["id"]][1]
        v = krw(w["qty"] * (e["price"] if e["price"] is not None else w["avg"]), e["currency"]) if w["qty"] > 1e-9 else 0
        total += v or 0
    cash = 0.0
    for c in conn.execute("SELECT currency, cash FROM broker_cash b WHERE as_of = (SELECT MAX(as_of) FROM broker_cash x WHERE x.account = b.account AND x.currency = b.currency)"):
        cash += krw(c["cash"], c["currency"]) or 0
    base = total + cash
    first = min(w["first_buy"] for _, w in held.values())
    closes = _closes(conn, [e["instrument_id"] for e, _ in held.values()], first)
    t0 = date.fromisoformat(today)
    out = []
    for eid, (e, w) in held.items():
        name, cur, price = e["name"], e["currency"], e["price"]
        mine = plans.get(eid, [])
        p = mine[-1] if mine else None
        now_pct = (price / w["avg"] - 1) * 100 if price is not None and w["avg"] else None
        days = (t0 - date.fromisoformat(w["first_buy"])).days if w["first_buy"] else 0

        def item(key, group, kind, score, title, desc):
            out.append(dict(key=key, group=group, entry_id=eid, kind=kind, score=score, title=title, desc=desc, process=True,
                            owner="journal", link={"svc": "journal", "view": "stock", "entry_id": eid}))

        pk = path(trades.get(eid, []), closes.get(e["instrument_id"], []), sp(e))
        if now_pct is not None and pk["peak_pct"] is not None and pk["peak_pct"] >= lim["peak_min"] and now_pct <= 0:
            item(f"giveback:{eid}:{pk['peak_pct_on']}", "위험", "계획", 1 + now_pct / 1000, f"{name}: 이익이 손실로 바뀜",
                 f"{int(pk['peak_pct_on'][5:7])}/{int(pk['peak_pct_on'][8:10])} 최고 +{pk['peak_pct']:.1f}% → 지금 {now_pct:+.1f}%. 이익일 때 할 일을 계획에 적으세요.")
        if base > 0 and vals[eid] is not None:
            wt = vals[eid] / base * 100
            if wt > lim["weight_limit"]:
                item(f"weight:{eid}:{int(wt // 5 * 5)}", "위험", "계획", 0.5 - wt / 1000, f"{name}: 비중 {wt:.0f}% (한도 {lim['weight_limit']:g}%)",
                     f"평가 {round(vals[eid] / 1e4):,}만 원이에요. 더 사기 전에 계획 금액을 확인하세요.")
        if is_leveraged(name) and days > lim["lev_days"]:
            item(f"lev:{eid}:{w['first_buy']}", "재검토", "계획", -days / 10, f"{name}: 레버리지 {days}일 보유",
                 "오래 들수록 지수보다 손실이 커지기 쉬워요. 보유 기간 한도를 계획에 적으세요.")
        rv = reviews.get(eid)
        rv_age = (t0 - date.fromisoformat(rv["created_at"][:10])).days if rv else None
        if now_pct is not None and now_pct <= lim["loss_pct"] and days > lim["loss_days"] and (rv_age is None or rv_age > lim["review_stale"]):
            item(f"lossold:{eid}:{rv['id'] if rv else 0}", "재검토", "판단", -days / 10 - 1, f"{name}: 손실 종목 {days}일 보유",
                 f"지금 {now_pct:+.1f}%, {'판단 없음' if rv is None else f'마지막 판단 {rv_age}일 전'}이에요. 근거가 아직 맞는지 판단을 새로 적으세요.")
        if not (p and p["stop_price"] is not None) and not tidy.is_placeholder(e.get("reason"))                 and not conn.execute("SELECT 1 FROM stop_lines WHERE watchlist_entry_id = ? AND ended_at IS NULL", (eid,)).fetchone():
            item(f"nostop:{eid}:{len(mine)}", "정리", "계획", -2.4, f"{name}: 손절가 없음", "보유 중이에요. 계획에 손절가를 적으세요.")
    return out
