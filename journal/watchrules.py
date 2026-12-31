import json
from datetime import date, timedelta

from journal import api, db, planpolicy

KINDS = ("진입", "돌파", "이탈", "거래대금", "거래량", "신고가", "골든크로스", "재검토")
LEVEL_KINDS = ("돌파", "이탈")
MULT_KINDS = ("거래대금", "거래량")
DEFAULT_KINDS = ("진입", "재검토")
DEFAULT_MULT = 3.0
MULT_MAX = 100.0
VOL_WINDOW = 20
HIGH_WINDOW = 250
MA_FAST, MA_SLOW = 20, 60
LOOKBACK_DAYS = 420
NOTE_LIMIT = 200
SEEN_KEY = "watch_rules_seen"
DEFAULTS_KEY = "watch_rules_defaults"
TODO_SCORE = -40
EPS = 1e-9


def _json_setting(conn, key):
    try:
        v = json.loads(api.get_setting(conn, key) or "null")
    except ValueError:
        return None
    return v if isinstance(v, dict) else None


def defaults(conn):
    raw = _json_setting(conn, DEFAULTS_KEY) or {}
    return {k: bool(raw.get(k, True)) for k in DEFAULT_KINDS}


def seen_ids(conn, today):
    xs = (_json_setting(conn, SEEN_KEY) or {}).get(today)
    return {int(x) for x in xs} if isinstance(xs, list) else set()


def _px(v, cur):
    return f"{v:,.2f}" if cur == "USD" else f"{round(v):,}"


def _md(day):
    return f"{int(day[5:7])}/{int(day[8:10])}"


def _hit(kind, text, value, level, rule_id=None, **extra):
    return {"kind": kind, "text": text, "value": value, "level": level, "rule_id": rule_id, **extra}


def _load_bars(conn, today, first=None):
    since = (date.fromisoformat(first or today) - timedelta(days=LOOKBACK_DAYS)).isoformat()
    out = {}
    for iid, d, c, v in conn.execute(
            """SELECT instrument_id, date, close, volume FROM price_bars
               WHERE instrument_id IN (SELECT instrument_id FROM watchlist_entries WHERE status = '활성') AND date >= ? AND date <= ? AND close IS NOT NULL
               ORDER BY instrument_id, date""", (since, today)):
        out.setdefault(iid, []).append((d, c, v or None))
    return out


def _check_price(rule, bars, cur):
    kind, n = rule["kind"], len(bars)
    close = bars[-1][1]
    rid = rule.get("id")
    if kind == "돌파":
        if close > rule["level"] + EPS:
            return _hit(kind, f"종가가 선을 넘었어요 ({_px(close, cur)} › {_px(rule['level'], cur)})", close, rule["level"], rid)
    elif kind == "이탈":
        if close < rule["level"] - EPS:
            return _hit(kind, f"종가가 선 아래로 내려왔어요 ({_px(close, cur)} ‹ {_px(rule['level'], cur)})", close, rule["level"], rid)
    elif kind in MULT_KINDS:
        if n <= VOL_WINDOW:
            return None
        prior = [b for b in bars[n - 1 - VOL_WINDOW:n - 1] if b[2]]
        if not bars[-1][2] or len(prior) < VOL_WINDOW // 2:
            return None
        if kind == "거래대금":
            avg, today_v = sum(b[1] * b[2] for b in prior) / len(prior), close * bars[-1][2]
        else:
            avg, today_v = sum(b[2] for b in prior) / len(prior), bars[-1][2]
        mult = rule["mult"] or DEFAULT_MULT
        if avg > 0 and today_v >= mult * avg - EPS:
            ratio = today_v / avg
            return _hit(kind, f"{kind}이 {VOL_WINDOW}일 평균의 {ratio:.1f}배예요", ratio, mult, rid)
    elif kind == "신고가":
        if n > HIGH_WINDOW:
            top = max(b[1] for b in bars[n - 1 - HIGH_WINDOW:n - 1])
            if close > top:
                prev_hi = n - 1 > HIGH_WINDOW and bars[-2][1] > max(b[1] for b in bars[n - 2 - HIGH_WINDOW:n - 2])
                if not prev_hi:
                    return _hit(kind, f"52주 신고가예요 ({_px(close, cur)} › {_px(top, cur)})", close, top, rid)
    elif kind == "골든크로스":
        if n > MA_SLOW:
            f1, s1 = _ma(bars, n, MA_FAST), _ma(bars, n, MA_SLOW)
            f0, s0 = _ma(bars, n - 1, MA_FAST), _ma(bars, n - 1, MA_SLOW)
            if f0 <= s0 and f1 > s1:
                return _hit(kind, f"{MA_FAST}일선이 {MA_SLOW}일선 위로 올라왔어요", f1, s1, rid)
    return None


def _ma(bars, end, k):
    return sum(b[1] for b in bars[end - k:end]) / k


def entry_hit(p, close, cur, held, today, rule_id=None):
    if close is None or held or not p or (p["entry_low"] is None and p["entry_high"] is None) or planpolicy.expired(p, today):
        return None
    lo, hi = p["entry_low"], p["entry_high"]
    if (lo is None or close >= lo) and (hi is None or close <= hi):
        band = f"{_px(lo, cur) if lo is not None else ''}~{_px(hi, cur) if hi is not None else ''}"
        return _hit("진입", f"진입 구간에 들어왔어요 ({_px(close, cur)} · {band})", close, hi if hi is not None else lo, rule_id, low=lo, high=hi)
    return None


def _held_ids(conn, inst_of):
    splits = api._splits(conn)
    out = set()
    for eid, ts in api._group(db.rows(conn.execute("SELECT id, watchlist_entry_id, side, quantity, price, traded_on FROM trades")), "watchlist_entry_id").items():
        sp = splits.get(inst_of.get(eid))
        us = api._unit_trades(ts, sp) if sp else ts
        if sum(t["quantity"] if t["side"] == "매수" else -t["quantity"] for t in us) > EPS:
            out.add(eid)
    return out


def _same_pct(conn):
    from journal import stoploss
    return float((stoploss.rule(conn) or stoploss.DEFAULT_RULE)["near"])


def _same_line(level, line, pct):
    return bool(level and line) and abs(level / line - 1) * 100 <= pct + EPS


def context(conn, today, first=None):
    entries = db.rows(conn.execute(
        """SELECT w.id, w.instrument_id, w.stage, i.name, i.code, i.market, i.currency, i.tv_symbol FROM watchlist_entries w
           JOIN instruments i ON i.id = w.instrument_id WHERE w.status = '활성' ORDER BY w.id"""))
    rules = {}
    off = {}
    for r in conn.execute("SELECT * FROM watch_rules ORDER BY id"):
        r = dict(r)
        if r["active"]:
            rules.setdefault(r["watchlist_entry_id"], []).append(r)
        else:
            off.setdefault(r["watchlist_entry_id"], set()).add(r["kind"])
    has_line = {(r["watchlist_entry_id"], r["kind"]) for r in conn.execute("SELECT watchlist_entry_id, kind FROM watch_rules")}
    dflt = defaults(conn)
    held = _held_ids(conn, {e["id"]: e["instrument_id"] for e in entries})
    plans = {r["watchlist_entry_id"]: dict(r) for r in conn.execute(
        """SELECT * FROM plan_versions p WHERE status = '유효' AND version = (
               SELECT MAX(version) FROM plan_versions x WHERE x.watchlist_entry_id = p.watchlist_entry_id AND x.status = '유효')""")}
    reviews = {r[0]: r[1] for r in conn.execute(
        """SELECT watchlist_entry_id, review_on FROM reviews r WHERE r.id = (SELECT MAX(id) FROM reviews x WHERE x.watchlist_entry_id = r.watchlist_entry_id)""")}
    order = {k: i for i, k in enumerate(KINDS)}
    mine = {}
    for e in entries:
        eid = e["id"]
        xs = list(rules.get(eid, []))
        for k in DEFAULT_KINDS:
            if (eid, k) not in has_line and dflt[k]:
                xs.append({"id": None, "kind": k})
        mine[eid] = sorted(xs, key=lambda r: order[r["kind"]])
    return {"entries": entries, "rules": mine, "held": held, "plans": plans, "reviews": reviews,
            "bars": _load_bars(conn, today, first) if entries else {}}


def evaluate(conn, today=None, ctx=None):
    today = today or date.today().isoformat()
    ctx = ctx or context(conn, today)
    if not ctx["entries"]:
        return []
    held, plans, reviews, bars = ctx["held"], ctx["plans"], ctx["reviews"], ctx["bars"]
    seen = seen_ids(conn, today)
    lines = {r[0]: r[1] for r in conn.execute("SELECT watchlist_entry_id, price FROM stop_lines WHERE ended_at IS NULL")}
    waived = {r[0] for r in conn.execute("SELECT watchlist_entry_id FROM stop_waivers WHERE ended_at IS NULL AND until >= ?", (today,))}
    same_pct = _same_pct(conn)
    out = []
    for e in ctx["entries"]:
        eid, cur = e["id"], e["currency"]
        mine = ctx["rules"][eid]
        if not mine:
            continue
        b = bars.get(e["instrument_id"], [])
        if b and b[-1][0] > today:
            b = [x for x in b if x[0] <= today]
        close = b[-1][1] if b else None
        hits = []
        for r in mine:
            k = r["kind"]
            if k == "진입":
                h = entry_hit(plans.get(eid), close, cur, eid in held, today, r["id"])
                if h:
                    hits.append(h)
            elif k == "재검토":
                due = reviews.get(eid)
                if due and due <= today:
                    n = (date.fromisoformat(today) - date.fromisoformat(due)).days
                    hits.append(_hit(k, f"재검토일이에요 ({_md(due)})" if n == 0 else f"재검토일이 {n}일 지났어요 ({_md(due)})", n, due, r["id"]))
            elif close is not None:
                h = _check_price(r, b, cur)
                if h:
                    line = lines.get(eid)
                    if k == "이탈" and eid in held and eid not in waived and _same_line(h["level"], line, same_pct) and close < line:
                        h["same_stop"] = True
                        h["text"] += " · 손절 점검과 같아요"
                    hits.append(h)
        if hits:
            out.append({"entry_id": eid, "name": e["name"], "code": e["code"], "currency": cur, "price": close, "as_of": b[-1][0] if b else None,
                        "hits": hits, "seen": eid in seen})
    return out


def todo_item(conn, today=None):
    rows = [x for x in evaluate(conn, today) if not x["seen"] and any(not h.get("same_stop") for h in x["hits"])]
    if not rows:
        return None
    n = len(rows)
    first = rows[0]
    kinds = []
    for x in rows:
        for h in x["hits"]:
            if not h.get("same_stop") and h["kind"] not in kinds:
                kinds.append(h["kind"])
    return dict(key=f"watch-rule:{n}", group="진입", entry_id=first["entry_id"], kind="판단", score=TODO_SCORE, owner="journal",
                link=api.todo_link("journal", "stock", entry_id=first["entry_id"]),
                title=f"감시 규칙 {n}종목", desc=f"{' · '.join(kinds)}. 종목마다 확인하고 '오늘은 봤어요'를 누르세요.",
                total=n, entry_ids=[x["entry_id"] for x in rows[:20]])


