from datetime import date, timedelta

from journal import api, db

LIVE = ("진행", "완료")
IN_TRANSIT = "이체 중"
NO_ACCOUNT = "미지정"
MATCH_DAYS = 7
AVG_TOL = 0.005
EPS = api.QTY_EPS


def live(conn, instrument_id=None):
    q = "SELECT * FROM stock_transfers WHERE status IN ('진행', '완료') AND from_account IS NOT NULL AND to_account IS NOT NULL"
    args = ()
    if instrument_id is not None:
        q, args = q + " AND instrument_id = ?", (instrument_id,)
    return db.rows(conn.execute(q + " ORDER BY out_on, id", args))


def _factor(day, splits):
    f = 1.0
    for d, ratio in splits or []:
        if day < d:
            f *= ratio
    return f


def walk(trades, moves, splits=None):
    units = api._unit_trades(trades, splits) if splits else trades
    state, moved = {}, {}

    def acc(a):
        return state.setdefault(a, {"qty": 0.0, "cost": 0.0, "realized": 0.0, "no_basis": 0})

    def run(a, rows):
        s = acc(a)
        sells = [t for t in rows if t["side"] == "매도"]
        buys = [t for t in rows if t["side"] == "매수"]
        rows = sorted(rows, key=lambda t: t.get("id") or 10 ** 12)
        if sells and buys and s["qty"] + EPS >= sum(t["quantity"] for t in sells):
            rows = sells + buys
        for t in rows:
            if t["side"] == "매수":
                s["qty"] += t["quantity"]
                s["cost"] += t["price"] * t["quantity"] + api._cost(t)
                continue
            avg = s["cost"] / s["qty"] if s["qty"] else 0.0
            q = min(t["quantity"], s["qty"])
            over = t["quantity"] > s["qty"] + EPS
            s["no_basis"] += over
            s["realized"] += (t["price"] * t["quantity"] - api._cost(t)) * (s["qty"] / t["quantity"] if over else 1.0) - avg * q
            _take(s, q, avg)

    def ship(m, a, b, want):
        s = acc(a)
        q = min(want, max(0.0, s["qty"]))
        avg = s["cost"] / s["qty"] if s["qty"] else None
        if q > EPS:
            _take(s, q, avg)
            r = acc(b)
            r["qty"] += q
            r["cost"] += avg * q
        return q, avg

    days = sorted({t["traded_on"] for t in units} | {m["out_on"] for m in moves} | {m["in_on"] for m in moves if m["in_on"]})
    for day in days:
        for m in moves:
            if m["in_on"] == day and m["out_on"] < day and m["id"] in moved:
                ship(m, IN_TRANSIT, m["to_account"], moved[m["id"]]["quantity"])
        todo = {}
        for t in units:
            if t["traded_on"] == day:
                todo.setdefault(t.get("account") or NO_ACCOUNT, []).append(t)
        for m in moves:
            if m["out_on"] != day:
                continue
            a = m["from_account"]
            if a in todo:
                run(a, todo.pop(a))
            want = m["quantity"] * _factor(day, splits)
            q, avg = ship(m, a, m["to_account"] if m["in_on"] == day else IN_TRANSIT, want)
            moved[m["id"]] = {"quantity": q, "avg_cost": avg if q > EPS else None, "short": max(0.0, want - q)}
        for a, rows in todo.items():
            run(a, rows)
    return {a: {"quantity": s["qty"], "avg_cost": s["cost"] / s["qty"] if s["qty"] else None, "realized": s["realized"], "no_basis": s["no_basis"]}
            for a, s in state.items()}, moved


def _take(s, q, avg):
    s["qty"] -= q
    s["cost"] -= avg * q
    if s["qty"] < EPS:
        s["qty"] = s["cost"] = 0.0


def by_account(conn, trades):
    if conn is None or not trades:
        return None
    iid = _instrument_of(conn, trades)
    moves = live(conn, iid) if iid else []
    if not moves:
        return None
    pos, _ = walk(trades, moves, api._splits(conn).get(iid))
    groups = {}
    for t in trades:
        groups.setdefault(t.get("account") or NO_ACCOUNT, []).append(t)
    out = []
    for a, p in pos.items():
        ts = groups.get(a, [])
        if not ts and p["quantity"] <= EPS:
            continue
        out.append({"account": None if a == NO_ACCOUNT else a, **p, "fee_total": sum(t.get("fee") or 0 for t in ts), "tax_total": sum(t.get("tax") or 0 for t in ts),
                    "cost_unknown": api._cost_unknown(ts), "trades": len(ts)})
    out.sort(key=lambda p: (-p["quantity"], p["account"] or "~"))
    return out


def _instrument_of(conn, trades):
    t = trades[0]
    if t.get("instrument_id"):
        return t["instrument_id"]
    r = conn.execute("SELECT instrument_id FROM watchlist_entries WHERE id = ?", (t.get("watchlist_entry_id"),)).fetchone()
    return r[0] if r else None


def _trades_of(conn, instrument_id):
    return list(api._group(db.rows(conn.execute(
        "SELECT t.*, w.instrument_id FROM trades t JOIN watchlist_entries w ON w.id = t.watchlist_entry_id WHERE w.instrument_id = ?", (instrument_id,))),
        "watchlist_entry_id").values())


def held_by_account(conn, instrument_id, moves=None):
    moves = live(conn, instrument_id) if moves is None else moves
    splits = api._splits(conn).get(instrument_id)
    total, moved = {}, {}
    for ts in _trades_of(conn, instrument_id):
        pos, mv = walk(ts, moves, splits)
        for a, p in pos.items():
            if p["quantity"] > EPS:
                cur = total.setdefault(a, {"quantity": 0.0, "cost": 0.0})
                cur["quantity"] += p["quantity"]
                cur["cost"] += p["quantity"] * p["avg_cost"]
        for i, v in mv.items():
            if v["quantity"] > EPS or i not in moved:
                moved[i] = v
    f = {m["id"]: m["quantity"] * _factor(m["out_on"], splits) for m in moves}
    for m in moves:
        got = moved.setdefault(m["id"], {"quantity": 0.0, "avg_cost": None, "short": 0.0})
        got["short"] = max(0.0, f[m["id"]] - got["quantity"])
    return {a: {"quantity": c["quantity"], "avg_cost": c["cost"] / c["quantity"]} for a, c in total.items()}, moved


def in_transit(conn):
    out = {}
    for r in conn.execute("SELECT DISTINCT s.instrument_id, i.code FROM stock_transfers s JOIN instruments i ON i.id = s.instrument_id WHERE s.status = '진행'").fetchall():
        held, _ = held_by_account(conn, r[0])
        if IN_TRANSIT in held:
            out[r[1]] = held[IN_TRANSIT]["quantity"]
    return out


def adjusted_positions(conn, positions, journal_qty):
    moves = live(conn)
    if not moves:
        return positions
    ins = {r["id"]: r for r in db.rows(conn.execute(
        f"SELECT id, code, name, market, currency FROM instruments WHERE id IN ({','.join('?' * len({m['instrument_id'] for m in moves}))})",
        tuple({m["instrument_id"] for m in moves})))}
    splits = api._splits(conn)
    as_of = {r[0]: r[1] for r in conn.execute("SELECT account, MAX(as_of) FROM broker_positions GROUP BY account")}
    sure, maybe = {}, {}
    for m in moves:
        for acct, day, sign in ((m["from_account"], m["out_on"], -1), (m["to_account"], m["in_on"], 1)):
            snap = as_of.get(acct)
            if not day or not snap or snap > day:
                continue
            q = sign * m["quantity"] * _factor(m["out_on"], splits.get(m["instrument_id"]))
            (sure if snap < day else maybe).setdefault((acct, m["instrument_id"]), []).append(q)
    rows = [dict(p) for p in positions]
    at = {(p["account"], p["code"]): p for p in rows}
    for acct, iid in {**sure, **maybe}:
        i = ins[iid]
        p = at.get((acct, i["code"]))
        base = (p["quantity"] if p else 0.0) + sum(sure.get((acct, iid), []))
        want = journal_qty.get(acct, {}).get(i["code"], 0.0)
        adj = sum(sure.get((acct, iid), []))
        sums = {0.0}
        for q in maybe.get((acct, iid), [])[:8]:
            sums |= {x + q for x in sums}
        hit = min(sums, key=lambda x: (abs(base + x - want), abs(x)))
        if abs(base + hit - want) < 1e-6:
            adj += hit
        if abs(adj) < 1e-9:
            continue
        if p is None:
            p = {"account": acct, "as_of": as_of[acct], "market": i["market"], "code": i["code"], "name": i["name"], "quantity": 0.0, "avg_price": None,
                 "current_price": None, "eval_amount": None, "currency": i["currency"], "source": "이체", "value": None, "value_by": None, "close_date": None}
            rows.append(p)
        p["snapshot_qty"], p["transfer_adj"] = p["quantity"], adj
        p["quantity"] = max(0.0, p["quantity"] + adj)
    return [p for p in rows if p["quantity"] > 1e-9]


def candidates(conn, by_acct=None):
    from journal import broker
    by_acct = broker.reconcile(conn, by_account=True) if by_acct is None else by_acct
    said_no = {(r[0], r[1], r[2], round(r[3], 6)) for r in conn.execute("SELECT instrument_id, COALESCE(from_account, ''), to_account, quantity FROM stock_transfers WHERE status = '아니에요'")}
    ids = {r[1]: r[0] for r in conn.execute("SELECT id, code FROM instruments")}
    out = []
    for acct, rows in by_acct.items():
        if acct in (NO_ACCOUNT, IN_TRANSIT):
            continue
        for r in rows:
            extra = r["broker_qty"] - r["journal_qty"] + r["pending_qty"]
            if r["status"] not in ("수량 다름", "계좌에만") or extra <= EPS:
                continue
            iid = ids.get(r["code"])
            held = held_by_account(conn, iid)[0] if iid else {}
            lots = []
            for a, h in held.items():
                if a in (acct, IN_TRANSIT):
                    continue
                there = next((x for x in by_acct.get(a, []) if x["code"] == r["code"]), None)
                fresh = bool(there and there.get("as_of") and r.get("as_of") and there["as_of"] >= r["as_of"])
                room = max(0.0, h["quantity"] - there["broker_qty"]) if fresh else h["quantity"]
                if room > EPS:
                    lots.append((a, room, h["avg_cost"]))
            lots.sort(key=lambda x: (abs(x[1] - extra) > 1e-6, -x[1]))
            base = {"instrument_id": iid, "code": r["code"], "name": r["name"], "currency": r["currency"], "to_account": acct, "as_of": r["as_of"],
                    "extra_qty": extra, "broker_avg": r["broker_avg"]}
            if lots:
                a, room, avg = lots[0]
                q = min(extra, room)
                if (iid, a, acct, round(q, 6)) not in said_no:
                    out.append({**base, "kind": "이체", "from_account": a, "quantity": q, "from_avg": avg, "others": [x[0] for x in lots[1:]]})
            elif (iid, "", acct, round(extra, 6)) not in said_no:
                out.append({**base, "kind": "기록 없음", "from_account": None, "quantity": extra, "from_avg": None, "others": []})
    out.sort(key=lambda c: (c["kind"] != "이체", c["name"] or ""))
    return out


def _row(conn, tid):
    r = db.row(conn.execute("SELECT s.*, i.code, i.name, i.currency, i.market FROM stock_transfers s JOIN instruments i ON i.id = s.instrument_id WHERE s.id = ?", (tid,)))
    if not r:
        raise api.NotFound("이체 기록이 없어요")
    return r


def _clean(conn, body, old=None):
    old = old or {}
    pick = lambda k, fn: fn() if k in body else old.get(k)
    iid = pick("instrument_id", lambda: api._num(body, "instrument_id"))
    if iid is None and body.get("code"):
        r = conn.execute("SELECT id FROM instruments WHERE code = ? ORDER BY is_manual LIMIT 1", (str(body["code"]).strip().upper(),)).fetchone()
        iid = r[0] if r else None
    if not iid or not conn.execute("SELECT 1 FROM instruments WHERE id = ?", (int(iid),)).fetchone():
        raise ValueError("종목을 고르세요")
    v = {"instrument_id": int(iid), "from_account": pick("from_account", lambda: api._text(body, "from_account", limit=50) or None),
         "to_account": pick("to_account", lambda: api._text(body, "to_account", limit=50) or None),
         "out_on": pick("out_on", lambda: api._day(body, "out_on", default_today=False)), "in_on": pick("in_on", lambda: api._day(body, "in_on", default_today=False)),
         "quantity": pick("quantity", lambda: api._num(body, "quantity")), "broker_avg": pick("broker_avg", lambda: api._num(body, "broker_avg")),
         "fee": pick("fee", lambda: api._num(body, "fee")), "note": pick("note", lambda: api._text(body, "note", limit=500))}
    if not v["from_account"] or not v["to_account"]:
        raise ValueError("보낸 계좌와 받은 계좌를 고르세요")
    if v["from_account"] == v["to_account"]:
        raise ValueError("보낸 계좌와 받은 계좌가 같아요")
    if IN_TRANSIT in (v["from_account"], v["to_account"]) or v["to_account"] == NO_ACCOUNT:
        raise ValueError("받은 계좌를 고르세요" if v["to_account"] in (NO_ACCOUNT, IN_TRANSIT) else "보낸 계좌를 고르세요")
    if not v["quantity"] or v["quantity"] <= 0:
        raise ValueError("수량을 입력하세요")
    for k, what in (("fee", "이체 수수료"), ("broker_avg", "평균단가")):
        if v[k] is not None and v[k] < 0:
            raise ValueError(f"{what}는 0 이상으로 입력하세요")
    if not v["out_on"]:
        raise ValueError("출고일을 입력하세요")
    today = date.today().isoformat()
    if v["out_on"] > today or (v["in_on"] or "") > today:
        raise ValueError("이체일은 오늘까지 입력하세요")
    if v["in_on"] and v["in_on"] < v["out_on"]:
        raise ValueError("입고일이 출고일보다 빨라요")
    v["status"] = "완료" if v["in_on"] else "진행"
    return v


def _short_check(conn, v, tid=None, allow=False):
    now = live(conn, v["instrument_id"])
    before = held_by_account(conn, v["instrument_id"], now)[1]
    moves = [m for m in now if m["id"] != tid]
    me = {**v, "id": tid or 10 ** 12}
    moved = held_by_account(conn, v["instrument_id"], sorted(moves + [me], key=lambda m: (m["out_on"], m["id"])))[1]
    worse = [i for i, x in moved.items() if i != me["id"] and x["short"] > before.get(i, x)["short"] + EPS]
    short = moved[me["id"]]["short"]
    if (short > EPS or worse) and not allow:
        have = moved[me["id"]]["quantity"]
        msg = (f"{v['out_on']}에 {v['from_account']} 계좌의 일지 보유는 {have:g}주예요. {v['from_account']}의 이전 기간 거래내역을 먼저 넣으세요" if short > EPS
               else "뒤에 있는 이체의 수량이 모자라요. 날짜와 수량을 확인하세요")
        raise api.Rejected(msg, short=short, held=have, can_force=short > EPS)
    return moved[me["id"]]


def _sell_check(conn, instrument_id):
    moves, splits, bad = live(conn, instrument_id), api._splits(conn).get(instrument_id), []
    for ts in _trades_of(conn, instrument_id):
        bad += [a for a, p in walk(ts, moves, splits)[0].items() if p["no_basis"]]
    return sorted(set(bad))


FIELDS = ("instrument_id", "from_account", "to_account", "out_on", "in_on", "quantity", "broker_avg", "fee", "note", "status")


def create(conn, body, source="수기"):
    v = _clean(conn, body)
    twin = conn.execute("""SELECT id FROM stock_transfers WHERE instrument_id = ? AND from_account = ? AND to_account = ? AND ABS(quantity - ?) < 1e-6 AND out_on = ?
                           AND status IN ('진행', '완료')""", (v["instrument_id"], v["from_account"], v["to_account"], v["quantity"], v["out_on"])).fetchone()
    if twin and not body.get("allow_same"):
        raise api.Rejected("같은 이체가 이미 있어요", duplicate=twin[0])
    _short_check(conn, v, allow=bool(body.get("allow_short")))
    tid = conn.execute(f"INSERT INTO stock_transfers ({', '.join(FIELDS)}, source) VALUES ({', '.join('?' * len(FIELDS))}, ?)",
                       [v[k] for k in FIELDS] + [source]).lastrowid
    r = _row(conn, tid)
    db.log(conn, "stock_transfers", tid, "create", f"{r['name']} {r['quantity']:g}주 이체: {r['from_account']} → {r['to_account']} ({v['status']})", _entry_of(conn, r["instrument_id"]))
    return tid


def _entry_of(conn, instrument_id):
    r = conn.execute("SELECT id FROM watchlist_entries WHERE instrument_id = ? ORDER BY status = '활성' DESC, id DESC LIMIT 1", (instrument_id,)).fetchone()
    return r[0] if r else None


def view(conn, rows):
    cache = {}
    for r in rows:
        r["moved"], r["avg_cost"], r["short"], r["avg_differs"] = None, None, 0.0, False
        r["snapshot_avg"] = None
        if r["status"] not in LIVE:
            continue
        if r["instrument_id"] not in cache:
            cache[r["instrument_id"]] = held_by_account(conn, r["instrument_id"])[1]
        m = cache[r["instrument_id"]].get(r["id"]) or {}
        r["moved"], r["avg_cost"], r["short"] = m.get("quantity"), m.get("avg_cost"), m.get("short", 0.0)
        s = conn.execute("""SELECT avg_price FROM broker_positions WHERE account = ? AND code = ? AND as_of >= ? AND avg_price IS NOT NULL ORDER BY as_of LIMIT 1""",
                         (r["to_account"], r["code"], r["in_on"] or "9999")).fetchone()
        r["snapshot_avg"] = s[0] if s else None
        theirs = r["broker_avg"] if r["broker_avg"] is not None else r["snapshot_avg"]
        r["avg_differs"] = bool(theirs is not None and r["avg_cost"] and abs(theirs - r["avg_cost"]) > r["avg_cost"] * AVG_TOL)
    return rows


@api.route("GET", r"/transfers")
def list_transfers(conn, query, body):
    rows = db.rows(conn.execute(
        """SELECT s.*, i.code, i.name, i.currency, i.market FROM stock_transfers s JOIN instruments i ON i.id = s.instrument_id
           WHERE s.status <> '아니에요' ORDER BY s.status = '확인 필요' DESC, s.status = '진행' DESC, COALESCE(s.in_on, s.out_on) DESC, s.id DESC"""))
    return {"transfers": view(conn, rows), "candidates": candidates(conn)}


@api.route("GET", r"/transfers/holdings")
def holdings(conn, query, body):
    out = []
    for r in db.rows(conn.execute("""SELECT DISTINCT i.id, i.code, i.name, i.currency FROM trades t JOIN watchlist_entries w ON w.id = t.watchlist_entry_id
                                     JOIN instruments i ON i.id = w.instrument_id ORDER BY i.name""")):
        held = {a: h for a, h in held_by_account(conn, r["id"])[0].items() if a != IN_TRANSIT}
        if held:
            out.append({"instrument_id": r["id"], "code": r["code"], "name": r["name"], "currency": r["currency"],
                        "accounts": [{"account": a, **h} for a, h in sorted(held.items(), key=lambda x: -x[1]["quantity"])]})
    return {"holdings": out}


@api.route("POST", r"/transfers")
def create_transfer(conn, query, body):
    items = body.get("items")
    if items is not None and (not isinstance(items, list) or not 1 <= len(items) <= 200):
        raise ValueError("이체할 종목을 1~200개 고르세요")
    shared = {k: v for k, v in body.items() if k != "items"}
    ids = []
    for it in items if items is not None else [{}]:
        try:
            ids.append(create(conn, {**shared, **it}, "잔고 비교" if body.get("from_candidate") else "수기"))
        except api.Rejected as e:
            raise api.Rejected(str(e), **e.extra, item=len(ids))
    rows = view(conn, [_row(conn, i) for i in ids])
    return {"ids": ids, "id": ids[0], "transfers": rows, "oversold": sorted({a for r in rows for a in _sell_check(conn, r["instrument_id"])})}


@api.route("PATCH", r"/transfers/(\d+)")
def update_transfer(conn, tid, query, body):
    old = _row(conn, tid)
    if old["status"] in ("취소", "아니에요"):
        raise ValueError("취소한 이체예요. 되돌린 뒤 고치세요")
    v = _clean(conn, body, old)
    _short_check(conn, v, tid, allow=bool(body.get("allow_short")))
    conn.execute(f"UPDATE stock_transfers SET {', '.join(k + ' = ?' for k in FIELDS)}, updated_at = datetime('now', 'localtime') WHERE id = ?", [v[k] for k in FIELDS] + [tid])
    db.log(conn, "stock_transfers", tid, "update", f"{old['name']} 이체 고침 ({v['status']})", _entry_of(conn, v["instrument_id"]),
           detail={k: [old[k], v[k]] for k in FIELDS if old[k] != v[k]})
    return {"transfer": view(conn, [_row(conn, tid)])[0]}


@api.route("POST", r"/transfers/(\d+)/cancel")
def cancel_transfer(conn, tid, query, body):
    r = _row(conn, tid)
    if r["status"] in LIVE:
        now = held_by_account(conn, r["instrument_id"])[1]
        rest = held_by_account(conn, r["instrument_id"], [m for m in live(conn, r["instrument_id"]) if m["id"] != tid])[1]
        if any(x["short"] > now[i]["short"] + EPS for i, x in rest.items()):
            raise ValueError("뒤에 있는 이체가 이 주식을 옮겼어요. 뒤 이체를 먼저 취소하세요")
    conn.execute("UPDATE stock_transfers SET status = '취소', updated_at = datetime('now', 'localtime') WHERE id = ?", (tid,))
    db.log(conn, "stock_transfers", tid, "update", f"{r['name']} 이체 취소", _entry_of(conn, r["instrument_id"]))
    return {"ok": True, "before": r["status"]}


@api.route("POST", r"/transfers/(\d+)/restore")
def restore_transfer(conn, tid, query, body):
    r = _row(conn, tid)
    if r["status"] == "아니에요":
        conn.execute("DELETE FROM stock_transfers WHERE id = ?", (tid,))
        return {"ok": True}
    if r["status"] != "취소":
        raise ValueError("취소한 이체가 아니에요")
    if r["from_account"] and r["to_account"]:
        v = _clean(conn, {}, r)
        _short_check(conn, v, tid, allow=True)
        status = v["status"]
    else:
        status = "확인 필요"
    conn.execute("UPDATE stock_transfers SET status = ?, updated_at = datetime('now', 'localtime') WHERE id = ?", (status, tid))
    return {"ok": True, "status": status}


@api.route("POST", r"/transfers/dismiss")
def dismiss_candidate(conn, query, body):
    iid, qty, to = api._num(body, "instrument_id"), api._num(body, "quantity"), api._text(body, "to_account", True, 50)
    if not iid or not qty or qty <= 0:
        raise ValueError("후보를 고르세요")
    tid = conn.execute("INSERT INTO stock_transfers (instrument_id, from_account, to_account, quantity, status, source) VALUES (?, ?, ?, ?, '아니에요', '잔고 비교')",
                       (int(iid), api._text(body, "from_account", limit=50) or None, to, qty)).lastrowid
    return {"ok": True, "id": tid}
