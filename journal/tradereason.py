import json
import sqlite3
from datetime import date, datetime, timedelta

from journal import api, db, filings, stoploss, tidy

KINDS = ("첫 매수", "추가 매수", "부분 매도", "전량 매도")
BUY_REASONS = ("실적 · 성장", "싸 보임", "산업 · 테마", "뉴스 · 추천", "계획대로", "기타")
SELL_REASONS = ("목표 도달", "손절", "근거 훼손", "비중 조절", "현금 필요", "기타")
REASONS = {"첫 매수": BUY_REASONS, "추가 매수": stoploss.BELOW_STOP_REASONS, "부분 매도": SELL_REASONS, "전량 매도": SELL_REASONS}
REASONS_WARN = {"추가 매수": stoploss.BELOW_STOP_WARN}
STATES = ("적음", "기억 안 남", "나중에")
OLD_DAYS = 30
RUN_DAYS = 7
CLUE_DAYS = 14
CLUE_MAX = 3
EPS = 1e-9


def _today(today=None):
    return today or date.today().isoformat()


def _days(a, b):
    return (date.fromisoformat(b) - date.fromisoformat(a)).days


def parse_key(key):
    try:
        eid, day, side = str(key).split(":")
        date.fromisoformat(day)
        if side not in ("매수", "매도"):
            raise ValueError
        return int(eid), day, side
    except ValueError:
        raise ValueError("key는 '관심 등록 id:매매일:매수|매도'로 보내세요") from None


def _entries(conn, entry_id=None, closed=False):
    sql = """SELECT w.id, w.reason, w.mode, w.instrument_id, i.name, i.code, i.market, i.currency
             FROM watchlist_entries w JOIN instruments i ON i.id = w.instrument_id WHERE """ + ("1" if closed else "w.status = '활성'")
    return db.rows(conn.execute(sql + (" AND w.id = ?" if entry_id else "") + " ORDER BY w.id", (entry_id,) if entry_id else ()))


def _first(ts, k):
    return next((t[k] for t in ts if t.get(k)), None)


def _state_of(ts):
    states = [t.get("reason_state") for t in ts]
    for s in (None, "나중에", "기억 안 남", "적음"):
        if s in states:
            return s
    return None


def _all_trades(conn):
    out = {}
    for t in db.rows(conn.execute("SELECT * FROM trades ORDER BY traded_on, id")):
        out.setdefault(t["watchlist_entry_id"], []).append(t)
    return out


RECENT_DAYS = 7


def capital_of(conn, today=None):
    from journal import plancheck
    import bisect
    today = today or date.today().isoformat()
    cut = (date.fromisoformat(today) - timedelta(days=RECENT_DAYS)).isoformat()
    box = {}

    def load():
        if "series" not in box:
            r = api.memoized(conn, "returns", lambda: api._returns(conn))
            pts = [(p["date"], p["total"]) for p in ((r or {}).get("series") or []) if p.get("total")]
            box["series"], box["days"] = dict(pts), [d for d, _ in pts]
            box["now"] = plancheck.capital(conn)
        return box

    def at(day):
        b = load()
        if b["days"]:
            i = bisect.bisect_right(b["days"], day) - 1
            if i >= 0:
                return b["series"][b["days"][i]]
        return b["now"] if day >= cut else None
    return at


def entry_groups(conn, e, capital=None, usd=None, ts=None, splits=None):
    if ts is None:
        ts = db.rows(conn.execute("SELECT * FROM trades WHERE watchlist_entry_id = ? ORDER BY traded_on, id", (e["id"],)))
    fx = (usd or api._fx(conn)["usdkrw"]) if e["currency"] == "USD" else 1.0
    splits = (api._splits(conn) if splits is None else splits).get(e.get("instrument_id")) if e.get("instrument_id") else None
    units = api._unit_trades(ts, splits) if splits else ts
    order, by = [], {}
    for t, u in api.order_trades(ts, units):
        k = (t["traded_on"], t["side"])
        if k not in by:
            by[k] = []
            order.append(k)
        by[k].append((t, u))
    out, done, run, last = [], [], 0, None
    state, tail = (0.0, 0.0, 0.0), None
    order_of = lambda t: (t["traded_on"], t["id"])
    snap = lambda s: {"quantity": s[0], "avg_cost": s[1] / s[0] if s[0] else None, "realized": s[2]}
    for i, (day, side) in enumerate(order):
        pairs = by[(day, side)]
        g, gu = [t for t, _ in pairs], [u for _, u in pairs]
        ks = sorted(map(order_of, gu))
        if tail is None or ks[0] > tail:
            before = snap(state)
            state = api._position_run(state, sorted(gu, key=order_of))
            after, tail = snap(state), ks[-1]
            done += gu
        else:
            before, after = api._position(done), api._position(done + gu)
            done += gu
            state, tail = api._position_run((0.0, 0.0, 0.0), [u for _, u in api.order_trades(done)]), max(tail, ks[-1])
        qty = sum(t["quantity"] for t in g)
        price = sum(t["price"] * t["quantity"] for t in g) / qty
        f = sum(u["quantity"] for u in gu) / qty
        q0, q1 = before["quantity"], after["quantity"]
        kind = ("첫 매수" if q0 <= EPS else "추가 매수") if side == "매수" else ("전량 매도" if q1 <= EPS else "부분 매도")
        if last is None or last[1] != side or _days(last[0], day) > RUN_DAYS:
            run += 1
        last = (day, side)
        cap = capital(day) if callable(capital) else capital
        w = (lambda q: round(q * (price / f) * fx / cap * 100, 1) if cap else None)
        avg_day = (lambda a: a * f if a is not None else None)
        out.append({
            "key": f"{e['id']}:{day}:{side}", "entry_id": e["id"], "name": e["name"], "code": e["code"], "market": e["market"],
            "currency": e["currency"], "mode": e["mode"], "date": day, "side": side, "kind": kind, "first_of_entry": i == 0 or not any(k[1] == "매수" for k in order[:i]),
            "qty": qty, "price": price, "amount": qty * price, "amount_krw": qty * price * fx, "fills": len(g), "trade_ids": [t["id"] for t in g],
            "account": _first(g, "account"), "source": _first(g, "source"),
            "w0": w(q0), "w1": w(q1), "avg0": avg_day(before["avg_cost"]), "avg1": avg_day(after["avg_cost"]),
            "pnl": after["realized"] - before["realized"] if side == "매도" else None,
            "pnl_pct": ((price / f) / before["avg_cost"] - 1) * 100 if side == "매도" and before["avg_cost"] else None,
            "series": f"{e['id']}:{run}", "state": _state_of(g), "later_until": _first(g, "reason_later_until"),
            "add_reason": _first(g, "add_reason"), "buy_reason": _first(g, "buy_reason"), "sell_reason": _first(g, "sell_reason"),
            "reason_text": _first(g, "reason_text"),
        })
    return out


def status(g, e, today=None):
    today = _today(today)
    if g["state"] in ("적음", "기억 안 남"):
        return "done"
    if e["mode"] == "적립식" and g["kind"] in ("추가 매수", "부분 매도"):
        return "skip"
    if g["kind"] == "추가 매수" and g["add_reason"]:
        return "done"
    if g["kind"] == "첫 매수" and (g["buy_reason"] or (g["first_of_entry"] and not tidy.is_placeholder(e["reason"]))):
        return "done"
    if g["state"] == "나중에" and (g["later_until"] or "") > today:
        return "later"
    return "need"


def _run_info(gs):
    by = {}
    for g in gs:
        by.setdefault(g["series"], []).append(g["key"])
    return {k: (i + 1, len(ks)) for ks in by.values() if len(ks) > 1 for i, k in enumerate(ks)}


def queue(conn, today=None, entry_id=None):
    if today is None and entry_id is None:
        return api.memoized(conn, "tradereason.queue", lambda: _queue(conn, None, None))
    return _queue(conn, today, entry_id)


def _queue(conn, today, entry_id):
    from journal import plancheck
    capital, usd = capital_of(conn), api._fx(conn)["usdkrw"]
    trades = None if entry_id else _all_trades(conn)
    splits = api._splits(conn)
    out = []
    for e in _entries(conn, entry_id):
        gs = entry_groups(conn, e, capital, usd, None if trades is None else trades.get(e["id"], []), splits)
        runs = _run_info(gs)
        for g in gs:
            st = status(g, e, today)
            if st in ("need", "later"):
                g["run_pos"], g["run_len"] = runs.get(g["key"], (None, None))
                out.append((g, st))
    return out


def count(conn, today=None):
    return sum(st == "need" for _, st in queue(conn, today))


def todo_item(conn, today=None):
    q = [g for g, st in queue(conn, today) if st == "need"]
    if not q:
        return None
    by = " · ".join(f"{k} {sum(g['kind'] == k for g in q)}" for k in KINDS)
    return dict(key=f"trade_reason:{len(q)}", group="정리", entry_id=None, kind="계획", score=-5, owner="journal",
                link=api.todo_link("journal", "trade-reasons"), title=f"매매 이유 적기: 이유가 없는 매매 {len(q)}건", desc=by)


LIGHT = ("key", "entry_id", "name", "code", "currency", "kind", "date", "amount", "amount_krw", "fills", "series", "run_pos", "run_len")


@api.route("GET", r"/trade-reasons")
def list_queue(conn, query, body):
    today = _today()
    kind = (query.get("kind") or [""])[0]
    if kind and kind not in KINDS:
        raise ValueError(f"kind는 {' · '.join(KINDS)} 중 하나로 보내세요")
    sort = (query.get("sort") or ["old"])[0]
    if sort not in ("old", "amt"):
        raise ValueError("sort는 old · amt 중 하나로 보내세요")
    q = queue(conn, today)
    counts = {k: sum(g["kind"] == k for g, _ in q) for k in KINDS}
    rows = []
    for g, st in q:
        if kind and g["kind"] != kind:
            continue
        d = _days(g["date"], today)
        rows.append({**{k: g[k] for k in LIGHT}, "days": d, "old": d > OLD_DAYS, "state": "나중에" if st == "later" else "남음"})
    if sort == "amt":
        rows.sort(key=lambda r: (-r["amount_krw"], r["date"]))
    else:
        first = {}
        for r in rows:
            first[r["series"]] = min(first.get(r["series"], r["date"]), r["date"])
        rows.sort(key=lambda r: (first[r["series"]], r["series"], r["date"]))
    return {"today": today, "old_days": OLD_DAYS, "items": rows, "counts": counts, "total": len(q),
            "old": sum(r["old"] and r["state"] == "남음" for r in rows), "later": sum(r["state"] == "나중에" for r in rows)}


def _plan_at(conn, entry_id, day):
    p = db.row(conn.execute("""SELECT version, status, entry_low, entry_high, stop_price, target_price, invalidation_rule, change_reason, created_at
                               FROM plan_versions WHERE watchlist_entry_id = ? AND substr(created_at, 1, 10) <= ? ORDER BY version DESC LIMIT 1""",
                            (entry_id, day)))
    if p:
        p["on"] = p.pop("created_at")[:10]
    return p


def _review_at(conn, entry_id, day):
    r = db.row(conn.execute("""SELECT conclusion, thesis, discriminator, created_at FROM reviews
                               WHERE watchlist_entry_id = ? AND substr(created_at, 1, 10) <= ? ORDER BY created_at DESC, id DESC LIMIT 1""",
                            (entry_id, day)))
    if r:
        r["on"] = r.pop("created_at")[:10]
    return r


def _filings_near(code, day):
    conn, _ = filings._index_conn()
    if not conn:
        return []
    try:
        w, a = filings.index_where([code], date_from=(date.fromisoformat(day) - timedelta(days=CLUE_DAYS)).isoformat(), date_to=day)
        rows = conn.execute(f"SELECT * FROM dart_filings WHERE {w} ORDER BY rcept_no DESC LIMIT ?", (*a, CLUE_MAX)).fetchall()
        return [{k: x[k] for k in ("date", "title", "importance", "url")} for x in map(filings.index_row, rows)]
    except sqlite3.Error:
        return []
    finally:
        conn.close()


@api.route("GET", r"/trade-reasons/item")
def get_item(conn, query, body):
    eid, day, side = parse_key((query.get("key") or [""])[0])
    e = next(iter(_entries(conn, eid)), None)
    if not e:
        raise api.NotFound()
    from journal import plancheck
    gs = entry_groups(conn, e, capital_of(conn))
    g = next((x for x in gs if x["date"] == day and x["side"] == side), None)
    if not g:
        raise api.NotFound()
    runs = _run_info(gs)
    g["run_pos"], g["run_len"] = runs.get(g["key"], (None, None))
    prev = next((x for x in reversed(gs) if x["series"] == g["series"] and x["date"] < day and x["state"] == "적음"), None)
    today = _today()
    return {**g, "days": _days(day, today), "old": _days(day, today) > OLD_DAYS, "status": status(g, e),
            "reasons": list(REASONS[g["kind"]]), "reasons_warn": list(REASONS_WARN.get(g["kind"], ())),
            "prev": {"key": prev["key"], "date": prev["date"], "reason": prev["buy_reason"] or prev["add_reason"] or prev["sell_reason"], "text": prev["reason_text"]} if prev else None,
            "hint": sell_hint(conn, eid, day, g["trade_ids"]) if side == "매도" else None,
            "clues": {"plan": _plan_at(conn, eid, day), "review": _review_at(conn, eid, day),
                      "why": {"text": e["reason"], "placeholder": tidy.is_placeholder(e["reason"])}, "filings": _filings_near(e["code"], day)}}


UNDO_HOURS = 1
TEXT_MAX = 200
OTHER_MIN = 2
SAVE_STATES = ("적음", "기억 안 남", "나중에", "남음")
COLS = ("buy_reason", "sell_reason", "add_reason", "below_stop_reason", "reason_text", "reason_state", "reason_later_until", "reason_at")


def _targets(conn, keys, today):
    if not isinstance(keys, list) or not keys:
        raise ValueError("keys를 하나 이상 보내세요")
    from journal import plancheck
    capital, cache, out, seen = capital_of(conn), {}, [], set()
    for key in keys:
        eid, day, side = parse_key(key)
        if key in seen:
            continue
        seen.add(key)
        if eid not in cache:
            e = next(iter(_entries(conn, eid)), None)
            if not e:
                raise api.NotFound()
            cache[eid] = (e, entry_groups(conn, e, capital))
        e, gs = cache[eid]
        g = next((x for x in gs if x["date"] == day and x["side"] == side), None)
        if not g:
            raise api.NotFound()
        out.append((e, g, status(g, e, today)))
    return out


def _values(g, state, reason, text, now, today):
    if state == "남음":
        return {"reason_state": None, "reason_later_until": None}
    if state == "나중에":
        return {"reason_state": state, "reason_later_until": (date.fromisoformat(today) + timedelta(days=1)).isoformat(), "reason_at": now}
    v = {"reason_state": state, "reason_text": text, "reason_at": now, "reason_later_until": None}
    if state == "적음":
        v[{"첫 매수": "buy_reason", "추가 매수": "add_reason"}.get(g["kind"], "sell_reason")] = reason
    return v


def _stop_lines(conn):
    from journal import stoploss
    return stoploss._active_lines(conn)


@api.route("POST", r"/trade-reasons")
def save(conn, query, body):
    today, now = _today(), datetime.now().isoformat(sep=" ", timespec="seconds")
    state = body.get("state")
    if state not in SAVE_STATES:
        raise ValueError(f"state는 {' · '.join(SAVE_STATES)} 중 하나로 보내세요")
    reason = api._text(body, "reason", limit=50)
    text = api._text(body, "text", limit=TEXT_MAX)
    stop = api._num(body, "stop_price")
    rule = api._text(body, "invalidation_rule", limit=500)
    ts = _targets(conn, body.get("keys"), today)
    for e, g, st in ts:
        if state == "남음":
            if st != "later":
                raise ValueError(f"{e['name']} {g['date']}: '나중에'로 둔 매매가 아니에요")
        elif st not in ("need", "later"):
            raise ValueError(f"{e['name']} {g['date']} {g['kind']}: 이미 적었거나 묻지 않는 매매예요")
        if state == "적음":
            if reason not in REASONS[g["kind"]]:
                raise ValueError(f"{g['kind']} 이유는 {' · '.join(REASONS[g['kind']])} 중 하나로 보내세요")
            if reason == "기타" and len(text or "") < OTHER_MIN:
                raise ValueError("기타는 이유를 한 줄로 적으세요")
    lines = _stop_lines(conn) if state == "적음" else {}
    trades, tidied = [], []
    for e, g, st in ts:
        v = _values(g, state, reason, text, now, today)
        line = lines.get(e["id"]) if g["kind"] == "추가 매수" else None
        for tid in g["trade_ids"]:
            row = db.row(conn.execute(f"SELECT {', '.join(COLS)} FROM trades WHERE id = ?", (tid,)))
            w = dict(v)
            if line and g["price"] < line["price"] - EPS and not row["below_stop_reason"]:
                w["below_stop_reason"] = reason
            trades.append({"id": tid, "before": row, "after": {**row, **w}})
            conn.execute(f"UPDATE trades SET {', '.join(f'{k} = ?' for k in w)} WHERE id = ?", (*w.values(), tid))
        if g["kind"] == "첫 매수" and state in ("적음", "기억 안 남"):
            cur = _entries(conn, e["id"])[0]["reason"]
            if tidy.is_placeholder(cur):
                why = (f"{reason} · {text}" if text else f"첫 매수 이유: {reason}") if state == "적음" else ""
                r = tidy.save_tidy(conn, e["id"], {}, {"reason": why, "unknown": state == "기억 안 남", "stop_price": stop, "invalidation_rule": rule})
                tidied.append({"entry_id": e["id"], "reason_before": cur, "review_id": r["review_id"], "plan_id": r["plan_id"]})
    eids = {e["id"] for e, _, _ in ts}
    label = f"{ts[0][0]['name']} {ts[0][1]['date']} {ts[0][1]['kind']}" if len(ts) == 1 else f"{len(ts)}건"
    db.log(conn, "trades", ts[0][1]["trade_ids"][0], "reason", f"매매 이유 {state}: {label}" + (f" · {reason}" if state == "적음" else ""),
           next(iter(eids)) if len(eids) == 1 else None, {"keys": [g["key"] for _, g, _ in ts], "trades": trades, "tidy": tidied})
    token = conn.execute("SELECT last_insert_rowid()").fetchone()[0]
    return {"ok": True, "saved": len(ts), "token": token, "count": count(conn, today)}


def _drop_review(conn, review_id):
    for table in ("plan_versions", "review_evidence", "forecasts", "scenarios"):
        try:
            hit = conn.execute(f"SELECT 1 FROM {table} WHERE review_id = ? LIMIT 1", (review_id,)).fetchone()
        except sqlite3.OperationalError:
            continue
        if hit:
            raise ValueError("저장한 뒤 판단에 다른 기록이 붙었어요. 되돌릴 수 없어요")
    conn.execute("DELETE FROM reviews WHERE id = ?", (review_id,))


@api.route("POST", r"/trade-reasons/undo")
def undo(conn, query, body):
    token = api._num(body, "token")
    row = db.row(conn.execute("SELECT * FROM activity_log WHERE id = ? AND entity = 'trades' AND action = 'reason'", (int(token),))) if token else None
    if not row:
        raise api.NotFound()
    d = json.loads(row["detail"] or "{}")
    if d.get("undone"):
        raise ValueError("이미 되돌렸어요")
    if datetime.now() - datetime.fromisoformat(row["at"]) > timedelta(hours=UNDO_HOURS):
        raise ValueError(f"{UNDO_HOURS}시간이 지나 되돌릴 수 없어요")
    for t in d["trades"]:
        cur = db.row(conn.execute(f"SELECT {', '.join(COLS)} FROM trades WHERE id = ?", (t["id"],)))
        if cur is None or any(cur[k] != t["after"][k] for k in COLS):
            raise ValueError("그 뒤에 이 매매의 이유를 다시 적었어요. 되돌릴 수 없어요")
    for x in reversed(d.get("tidy", [])):
        if x["plan_id"]:
            api.revert_plan(conn, x["plan_id"], {}, {})
        if x["review_id"]:
            _drop_review(conn, x["review_id"])
        conn.execute("UPDATE watchlist_entries SET reason = ? WHERE id = ?", (x["reason_before"], x["entry_id"]))
    for t in d["trades"]:
        conn.execute(f"UPDATE trades SET {', '.join(f'{k} = ?' for k in COLS)} WHERE id = ?", (*(t["before"][k] for k in COLS), t["id"]))
    d["undone"] = True
    conn.execute("UPDATE activity_log SET detail = ? WHERE id = ?", (json.dumps(d, ensure_ascii=False), row["id"]))
    db.log(conn, "trades", row["entity_id"], "revert", f"되돌림: {row['summary']}", row["watchlist_entry_id"])
    return {"ok": True, "count": count(conn)}


def _cell(g, e):
    st = status(g, e)
    if st == "skip":
        return None
    if st == "done":
        return "unknown" if g["state"] == "기억 안 남" else "written"
    return "empty"


@api.route("GET", r"/trade-reasons/stats")
def stats(conn, query, body):
    raw = (query.get("weeks") or [""])[0]
    try:
        weeks = int(raw) if raw else None
        if weeks is not None and weeks < 1:
            raise ValueError
    except ValueError:
        raise ValueError("weeks는 1 이상의 정수로 보내세요") from None
    since = (date.today() - timedelta(days=7 * weeks)).isoformat() if weeks else None
    n = {k: {"written": 0, "unknown": 0, "empty": 0} for k in KINDS}
    trades, splits = _all_trades(conn), api._splits(conn)
    for e in _entries(conn, closed=True):
        for g in entry_groups(conn, e, capital=None, usd=1.0, ts=trades.get(e["id"], []), splits=splits):
            c = _cell(g, e) if not since or g["date"] >= since else None
            if c:
                n[g["kind"]][c] += 1
    pct = lambda a, b: round(a / b * 100) if b else None
    kinds = [{"kind": k, **v, "total": sum(v.values()), "pct": pct(v["written"], sum(v.values()))} for k, v in n.items()]
    w, t = sum(x["written"] for x in kinds), sum(x["total"] for x in kinds)
    return {"weeks": weeks, "since": since, "kinds": kinds, "total": {"written": w, "total": t, "pct": pct(w, t)},
            "sells": _sell_outcomes(conn, trades, since), "causes": _cause_outcomes(conn, since)}


OUTCOME_MIN = 5
NO_REASON = "이유 없음"
CAUSES = ("판단", "운", "둘 다", "모름")


def _outcome_rows(keys, items):
    avg = lambda xs: sum(xs) / len(xs) if xs else None
    out = []
    for k in keys:
        xs = [x for x in items if x["key"] == k]
        ps = [x["pct"] for x in xs if x["pct"] is not None]
        a20 = [x["after20"] for x in xs if x["after20"] is not None]
        out.append({"key": k, "n": len(xs), "avg_pct": avg(ps), "win_pct": round(sum(1 for v in ps if v > 0) / len(ps) * 100) if ps else None,
                    "after20_pct": avg(a20), "after20_n": len(a20)})
    return out


def _after20(conn, items):
    from journal import aftersell
    closes = aftersell.closes_after(conn, [(x["iid"], x["day"]) for x in items], ns=(20,))
    for x in items:
        x["after20"] = aftersell.pct_after(closes.get((x["iid"], x["day"])), x["price"], ns=(20,))[20]
    return items


def _sell_outcomes(conn, trades, since):
    items, splits = [], api._splits(conn)
    for e in _entries(conn, closed=True):
        for g in entry_groups(conn, e, capital=None, usd=1.0, ts=trades.get(e["id"], []), splits=splits):
            if g["side"] != "매도" or (since and g["date"] < since) or status(g, e) == "skip":
                continue
            key = g["sell_reason"] if g["state"] == "적음" and g["sell_reason"] in SELL_REASONS else NO_REASON
            items.append({"key": key, "pct": g["pnl_pct"], "iid": e["instrument_id"], "day": g["date"], "price": g["price"]})
    _after20(conn, items)
    return {"min_sample": OUTCOME_MIN, "total": len(items), "rows": _outcome_rows((*SELL_REASONS, NO_REASON), items)}


def _cause_outcomes(conn, since):
    last = {}
    for r in db.rows(conn.execute(
            """SELECT r.id, r.cause, r.return_pct, substr(r.created_at, 1, 10) AS written_on, r.episode_id, ep.closed_on, w.instrument_id
               FROM retrospectives r JOIN watchlist_entries w ON w.id = r.watchlist_entry_id LEFT JOIN episodes ep ON ep.id = r.episode_id
               ORDER BY r.id""")):
        last[r["episode_id"] or -r["id"]] = r
    sold = {(x["episode_id"], x["traded_on"]): x["amount"] / x["qty"] for x in db.rows(conn.execute(
        """SELECT episode_id, traded_on, SUM(price * quantity) AS amount, SUM(quantity) AS qty FROM trades
           WHERE side = '매도' AND episode_id IS NOT NULL GROUP BY episode_id, traded_on""")) if x["qty"]}
    items = []
    for r in last.values():
        day = r["closed_on"] or r["written_on"]
        if r["cause"] not in CAUSES or (since and day < since):
            continue
        items.append({"key": r["cause"], "pct": r["return_pct"], "iid": r["instrument_id"], "day": r["closed_on"],
                      "price": sold.get((r["episode_id"], r["closed_on"]))})
    _after20(conn, [x for x in items if x["day"] and x["price"]])
    for x in items:
        x.setdefault("after20", None)
    return {"min_sample": OUTCOME_MIN, "total": len(items), "rows": _outcome_rows(CAUSES, items)}


def sell_hint(conn, entry_id, day, skip_ids=()):
    pid = api._plan_on(conn, entry_id, day)
    p = conn.execute("SELECT version, broken_at FROM plan_versions WHERE id = ?", (pid,)).fetchone() if pid else None
    if p and p["broken_at"] and p["broken_at"][:10] <= day:
        at = p["broken_at"][:10]
        return {"reason": "근거 훼손", "why": f"계획 v{p['version']}에 근거 훼손을 표시했어요 ({at}).", "at": at}
    rv = db.row(conn.execute("""SELECT id, conclusion, next_action, created_at FROM reviews
                                WHERE watchlist_entry_id = ? AND substr(created_at, 1, 10) <= ? ORDER BY created_at DESC, id DESC LIMIT 1""",
                             (entry_id, day)))
    if not rv or rv["conclusion"] not in ("청산", "축소") or not conn.execute(
            "SELECT 1 FROM activity_log WHERE entity = 'reviews' AND entity_id = ? AND action = 'create' AND summary LIKE '손절 점검 결정:%'",
            (rv["id"],)).fetchone():
        return None
    since, skip = rv["created_at"][:10], set(skip_ids)
    qty = sold = 0.0
    emptied = False
    for t in conn.execute("SELECT id, side, quantity, traded_on FROM trades WHERE watchlist_entry_id = ? AND traded_on <= ? ORDER BY traded_on, id",
                          (entry_id, day)):
        if t["id"] in skip:
            continue
        if t["side"] == "매수":
            qty += t["quantity"]
            continue
        qty -= min(t["quantity"], qty)
        if t["traded_on"] >= since:
            sold += t["quantity"]
            emptied = emptied or qty <= EPS
    if rv["conclusion"] == "청산":
        if emptied:
            return None
        what = "정리"
    else:
        m = stoploss.QTY_RX.search(rv["next_action"] or "")
        want = float(m.group(1).replace(",", "")) if m else None
        if emptied or (want is not None and sold >= want - EPS):
            return None
        what = "줄이기"
    return {"reason": "손절", "why": f"손절 점검에서 {what}로 결정했어요 ({since}).", "at": since}
