import json
import re
from datetime import date, datetime, timedelta

from journal import api, db, health, prices, process

SETTING_KEY = "stop_rule"
GROUPS = ("레버리지·인버스", "해외 주식", "국내 ETF")
DEFAULT_RULE = {"base": None, "groups": {"레버리지·인버스": {"on": True, "pct": 7}, "해외 주식": {"on": False, "pct": 12}, "국내 ETF": {"on": False, "pct": 8}},
                "near": 3, "waiver": 14, "skip_regular": True}
WAIVER_MAX_DAYS = 30
WAIVER_REASON_MIN = 15
DECISIONS = {"정리": "청산", "줄이기": "축소", "유보": "보유"}
STATUS_ORDER = ("넘음", "유보 만료", "근거 훼손", "가까움", "선 없음", "시세 없음", "유보 중", "정리 예정", "줄이기 예정", "괜찮음", "적립 중")
OVER = ("넘음", "유보 만료", "근거 훼손")
LINE_KINDS = ("고정", "지지선", "추적")
LIVE_PLAN = ("초안", "유효", "보류")
BELOW_STOP_REASONS = ("계획한 가격대", "근거가 강해짐", "새 정보", "그냥 떨어져서", "본전 찾기", "기타")
BELOW_STOP_WARN = ("그냥 떨어져서", "본전 찾기")
ETF_RX = re.compile(r"^(KODEX|TIGER|SOL|ACE|KBSTAR|RISE|HANARO|ARIRANG|KOSEF|PLUS|TIMEFOLIO|KIWOOM|WON|1Q|BNK|HK|KoAct|UNICORN|FOCUS|TREX|"
                    r"KINDEX|KTOP|DAISHIN343|TRUSTON|VITA|WOORI|ITF|SMART|마이티|히어로즈|파워|에셋플러스)\b", re.I)
QTY_RX = re.compile(r"줄이기 예정 ([\d.,]+)주")
EPS = 1e-9
SPLIT_REASON = re.compile(r"^[\d.]+:[\d.]+ (분할|병합) 반영$")


def group_of(name, currency):
    if process.LEV_RX.search(name or ""):
        return "레버리지·인버스"
    if currency != "KRW":
        return "해외 주식"
    if ETF_RX.search(name or ""):
        return "국내 ETF"
    return None


def _norm_rule(raw):
    if not isinstance(raw, dict):
        return None
    r = json.loads(json.dumps(DEFAULT_RULE))
    base = raw["pct"] if raw.get("pct") not in (None, "") else raw.get("base")
    r["base"] = float(base) if base not in (None, "") else None
    for g in GROUPS:
        x = (raw.get("groups") or {}).get(g)
        if isinstance(x, dict):
            r["groups"][g] = {"on": bool(x.get("on")), "pct": float(x.get("pct") or r["groups"][g]["pct"])}
    if raw.get("near") not in (None, ""):
        r["near"] = float(raw["near"])
    if raw.get("waiver") not in (None, ""):
        r["waiver"] = int(raw["waiver"])
    if "skip_regular" in raw:
        r["skip_regular"] = bool(raw["skip_regular"]) if not isinstance(raw["skip_regular"], str) else raw["skip_regular"] not in ("0", "false", "")
    return r


def rule(conn):
    raw = api.get_setting(conn, SETTING_KEY)
    if not raw:
        return None
    try:
        r = _norm_rule(json.loads(raw))
    except (ValueError, TypeError):
        return None
    return r if r and r["base"] else None


def rule_pct(r, group):
    g = r["groups"].get(group) if group else None
    if g and g["on"]:
        return g["pct"], f"{group} 묶음 −{g['pct']:g}%"
    return r["base"], f"기본 −{r['base']:g}%"


def _held(conn):
    return [dict(e) for e in api.memoized(conn, "stoploss._held", lambda: _held_rows(conn))]


def _held_rows(conn):
    rows = db.rows(conn.execute(
        """SELECT w.id, w.instrument_id, w.stage, w.mode, w.reason, i.name, i.code, i.market, i.currency, i.is_manual,
                  q.close AS price, q.date AS quote_date
           FROM watchlist_entries w JOIN instruments i ON i.id = w.instrument_id
           LEFT JOIN price_bars q ON q.instrument_id = i.id AND q.date = (SELECT MAX(date) FROM price_bars x WHERE x.instrument_id = i.id)
           WHERE w.status = '활성' ORDER BY w.id"""))
    if not rows:
        return []
    trades = api._group(db.rows(conn.execute(
        "SELECT * FROM trades WHERE watchlist_entry_id IN (SELECT id FROM watchlist_entries WHERE status = '활성') ORDER BY traded_on, id")), "watchlist_entry_id")
    out = []
    for e in rows:
        pos = api._position(trades.get(e["id"], []), conn)
        if pos["quantity"] <= EPS:
            continue
        e["qty"], e["avg"], e["trades"] = pos["quantity"], pos["avg_cost"], trades.get(e["id"], [])
        e["group"] = group_of(e["name"], e["currency"])
        out.append(e)
    return out


def _active_lines(conn):
    return {l["watchlist_entry_id"]: l for l in db.rows(conn.execute("SELECT * FROM stop_lines WHERE ended_at IS NULL ORDER BY id"))}


def _lower(prev, line, splits):
    a = api.unit_price(prev["price"], prev["set_at"], splits)
    b = api.unit_price(line["price"], line["set_at"], splits)
    return a > b + EPS * max(1.0, abs(b))


def _prev_lines(conn):
    out = {}
    for l in db.rows(conn.execute("SELECT * FROM stop_lines WHERE ended_at IS NOT NULL ORDER BY id")):
        out[l["watchlist_entry_id"]] = l
    return out


def _end_line(conn, line, when=None):
    conn.execute("UPDATE stop_lines SET ended_at = COALESCE(?, datetime('now', 'localtime')) WHERE id = ?", (when, line["id"]))


def _insert_line(conn, entry_id, price, source, reason=None, set_at=None, kind=None, trail_pct=None, basis=None, peak_price=None, peak_on=None):
    kind = None if kind in (None, "고정") else kind
    cur = conn.execute(
        """INSERT INTO stop_lines (watchlist_entry_id, price, source, reason, set_at, kind, trail_pct, basis, peak_price, peak_on)
           VALUES (?, ?, ?, ?, COALESCE(?, datetime('now', 'localtime')), ?, ?, ?, ?, ?)""",
        (entry_id, price, source, reason, set_at, kind, trail_pct if kind == "추적" else None, basis if kind == "지지선" else None, peak_price, peak_on))
    return db.row(conn.execute("SELECT * FROM stop_lines WHERE id = ?", (cur.lastrowid,)))


def _kind(x):
    return x if x in LINE_KINDS else "고정"


def _same_policy(line, plan):
    k = _kind(plan["stop_kind"])
    return (abs(line["price"] - plan["stop_price"]) < EPS and _kind(line["kind"]) == k
            and (k != "추적" or abs((line["trail_pct"] or 0) - (plan["stop_trail_pct"] or 0)) < EPS)
            and (k != "지지선" or (line["basis"] or "") == (plan["stop_basis"] or "")))


def _plan_kind(p):
    kind = _kind(p["stop_kind"])
    return "고정" if kind == "추적" and not (p["stop_trail_pct"] and 0 < p["stop_trail_pct"] < 90) else kind


def _sync_plan_lines(conn, held, lines):
    if not held:
        return
    ids = [e["id"] for e in held]
    plans = {}
    for p in conn.execute(f"SELECT watchlist_entry_id, stop_price, created_at, version, stop_kind, stop_trail_pct, stop_basis, change_reason FROM plan_versions "
                          f"WHERE watchlist_entry_id IN ({','.join('?' * len(ids))}) ORDER BY version", ids):
        plans[p["watchlist_entry_id"]] = dict(p)
    for e in held:
        p = plans.get(e["id"])
        if not p or p["stop_price"] is None or p["stop_price"] <= 0:
            continue
        cur = lines.get(e["id"])
        if cur and SPLIT_REASON.match(p["change_reason"] or ""):
            continue
        kind = _plan_kind(p)
        if cur and (cur["set_at"] > p["created_at"] or (cur["source"] == "직접" and cur["set_at"] == p["created_at"])
                    or (cur["source"] == "계획" and _same_policy(cur, {**p, "stop_kind": kind}))
                    or (cur["source"] == "계획" and kind == "추적" and cur["kind"] == "추적" and cur["set_at"] >= p["created_at"])):
            continue
        if cur:
            _end_line(conn, cur, p["created_at"])
        lines[e["id"]] = _insert_line(conn, e["id"], p["stop_price"], "계획", None, p["created_at"], kind=kind, trail_pct=p["stop_trail_pct"], basis=p["stop_basis"])
        db.log(conn, "stop_lines", lines[e["id"]]["id"], "create",
               f"손절선 {_px(p['stop_price'], e['currency'])} (계획 v{p['version']}{_kind_text(lines[e['id']])})", e["id"], origin="자동")


def sync_plan_lines(conn):
    _sync_plan_lines(conn, _held(conn), _active_lines(conn))


def drop_plan_lines(conn, pv):
    if pv["stop_price"] is None or SPLIT_REASON.match(pv["change_reason"] or ""):
        return []
    eid = pv["watchlist_entry_id"]
    lines = db.rows(conn.execute("SELECT * FROM stop_lines WHERE watchlist_entry_id = ? ORDER BY id", (eid,)))
    plan = {**pv, "stop_kind": _plan_kind(pv)}
    start = [l for l in lines if l["source"] == "계획" and l["set_at"] == pv["created_at"]
             and l["peak_on"] is None and l["reason"] is None and _same_policy(l, plan)]
    if not start:
        return []
    first = start[-1]["id"]
    made = [l for l in lines if l["id"] >= first and l["source"] == "계획"]
    ids = [l["id"] for l in made]
    rest = [l for l in lines if l["id"] not in ids]
    before = [l for l in rest if l["id"] < first]
    after = [l for l in rest if l["id"] > first]
    prev = before[-1] if before and before[-1]["ended_at"] == pv["created_at"] else None
    live = next((l for l in made if l["ended_at"] is None), None)
    info = db.row(conn.execute("""SELECT w.instrument_id, i.currency FROM watchlist_entries w JOIN instruments i ON i.id = w.instrument_id
                                  WHERE w.id = ?""", (eid,)))
    if live and prev and api.unit_price(1.0, prev["set_at"], api._splits(conn).get(info["instrument_id"])) != 1.0:
        raise ValueError("분할을 기록하기 전의 손절선이라 되돌릴 수 없어요. 새 버전을 작성하세요.")
    now_line = prev if live else next((l for l in after if l["ended_at"] is None), None)
    q = ",".join("?" * len(ids))
    conn.execute(f"UPDATE stop_waivers SET stop_line_id = ? WHERE stop_line_id IN ({q})", (now_line and now_line["id"], *ids))
    conn.execute(f"DELETE FROM stop_lines WHERE id IN ({q})", ids)
    if live and prev:
        conn.execute("UPDATE stop_lines SET ended_at = NULL WHERE id = ?", (prev["id"],))
    elif prev and after:
        conn.execute("UPDATE stop_lines SET ended_at = ? WHERE id = ?", (after[0]["set_at"], prev["id"]))
    cur = info["currency"]
    what = (f"손절선 되돌리기: {_px(live['price'], cur)} → {_px(prev['price'], cur) if prev else '없음'}" if live else f"손절선 기록 {len(ids)}줄 지움")
    db.log(conn, "stop_lines", (prev or made[0])["id"], "update", f"{what} (계획 v{pv['version']} 되돌림)", eid,
           {"before": [{k: l[k] for k in ("price", "source", "kind", "set_at", "ended_at")} for l in made], "after": {}})
    return ids


def _kind_text(line):
    if line["kind"] == "추적":
        return f" · 추적 −{line['trail_pct']:g}%"
    if line["kind"] == "지지선":
        return " · 지지선" + (f" {line['basis']}" if line["basis"] else "")
    return ""


def _run_start(trades):
    qty, start = 0.0, None
    for t in trades:
        if t["side"] == "매수":
            if qty <= EPS:
                start = t["traded_on"]
            qty += t["quantity"]
        else:
            qty -= t["quantity"]
    return start


def _trail_chain(conn, line):
    start, steps = line, 0
    while start["peak_on"] is not None or SPLIT_REASON.match(start["reason"] or ""):
        prev = db.row(conn.execute("SELECT * FROM stop_lines WHERE watchlist_entry_id = ? AND id < ? ORDER BY id DESC LIMIT 1", (start["watchlist_entry_id"], start["id"])))
        if not prev or prev["kind"] != "추적" or prev["source"] != start["source"] or abs((prev["trail_pct"] or 0) - (start["trail_pct"] or 0)) > EPS:
            break
        start, steps = prev, steps + (0 if SPLIT_REASON.match(start["reason"] or "") else 1)
    return start, steps


def _advance_trails(conn, held, lines):
    out = {}
    splits = api._splits(conn)
    for e in held:
        ln = lines.get(e["id"])
        if not ln or ln["kind"] != "추적" or not ln["trail_pct"]:
            continue
        start, steps = _trail_chain(conn, ln)
        pct, start_day = ln["trail_pct"], start["set_at"][:10]
        since = max(start_day, _run_start(e["trades"]) or start_day)
        peak, peak_on = ln["peak_price"], ln["peak_on"]
        q = ("SELECT date, close, fetched_at, source FROM price_bars WHERE instrument_id = ? AND close IS NOT NULL AND date > ? ORDER BY date" if peak_on
             else "SELECT date, close, fetched_at, source FROM price_bars WHERE instrument_id = ? AND close IS NOT NULL AND date >= ? ORDER BY date")
        for d, c, got, src in conn.execute(q, (e["instrument_id"], peak_on or since)).fetchall():
            if src == "yahoo" and not prices.bar_final(e.get("market"), d, got):
                continue
            if peak is not None and c <= peak + EPS:
                continue
            peak, peak_on = c, d
            price = c * (1 - pct / 100)
            if price <= ln["price"] + EPS:
                continue
            at = start["set_at"] if d == start_day else d
            _end_line(conn, ln, at)
            ln = lines[e["id"]] = _insert_line(conn, e["id"], price, ln["source"], None, at, kind="추적", trail_pct=pct, peak_price=c, peak_on=d)
            steps += 1
        out[e["id"]] = {"pct": pct, "peak": peak, "peak_on": peak_on, "start_price": api.unit_price(start["price"], start["set_at"], splits.get(e["instrument_id"])),
                        "start_on": start_day, "since": since, "steps": steps}
    return out


def _plan_info(conn, ids):
    if not ids:
        return {}
    q = ",".join("?" * len(ids))
    out = {}
    for p in db.rows(conn.execute(f"SELECT * FROM plan_versions WHERE watchlist_entry_id IN ({q}) AND status IN ('초안', '유효', '보류') ORDER BY version", ids)):
        out[p["watchlist_entry_id"]] = {"plan": {"id": p["id"], "version": p["version"], "status": p["status"], "invalidation_rule": p["invalidation_rule"],
                                                 "exit_rule": p["exit_rule"], "target_price": p["target_price"]},
                                        "broken": p["broken_at"] and {"at": p["broken_at"], "note": p["broken_note"], "plan_version": p["version"], "open": True}}
    for eid, x in out.items():
        b = x["broken"]
        if not b:
            continue
        decided = conn.execute("SELECT 1 FROM reviews WHERE watchlist_entry_id = ? AND conclusion IN ('청산', '축소') AND created_at >= ? LIMIT 1", (eid, b["at"])).fetchone()
        waived = conn.execute("SELECT 1 FROM stop_waivers WHERE watchlist_entry_id = ? AND created_at >= ? LIMIT 1", (eid, b["at"])).fetchone()
        b["open"] = not (decided or waived)
    return out


def _days_over(conn, instrument_id, line_price, since):
    n, first = 0, None
    for d, c in conn.execute("SELECT date, close FROM price_bars WHERE instrument_id = ? AND date >= ? ORDER BY date DESC", (instrument_id, since[:10])):
        if c is None or c >= line_price:
            break
        n, first = n + 1, d
    return n, first


def _px(v, cur):
    return f"${v:,.2f}" if cur == "USD" else f"{round(v):,}원"


def _latest_reviews(conn, ids):
    if not ids:
        return {}
    q = ",".join("?" * len(ids))
    return {r["watchlist_entry_id"]: r for r in db.rows(conn.execute(
        f"""SELECT r.* FROM reviews r WHERE r.watchlist_entry_id IN ({q})
            AND r.id = (SELECT MAX(id) FROM reviews x WHERE x.watchlist_entry_id = r.watchlist_entry_id)""", ids))}


def key_facts(conn, ids):
    if not ids:
        return {}
    q = ",".join("?" * len(ids))
    out = {}
    for r in conn.execute(
            f"""SELECT watchlist_entry_id, discriminator, created_at FROM reviews
                WHERE watchlist_entry_id IN ({q}) AND discriminator IS NOT NULL AND TRIM(discriminator) <> ''
                  AND thesis_still IS NULL AND would_buy_now IS NULL ORDER BY id""", list(ids)):
        out[r[0]] = {"text": r[1], "date": r[2][:10]}
    return out


def _decision_of(rv, trades):
    if not rv or rv["conclusion"] not in ("청산", "축소"):
        return None
    since = rv["created_at"][:10]
    sold = sum(t["quantity"] for t in trades if t["side"] == "매도" and t["traded_on"] >= since)
    if rv["conclusion"] == "청산":
        if sold > EPS:
            return None
        d = (date.today() - date.fromisoformat(since)).days
        return {"kind": "정리", "review_id": rv["id"], "at": since, "days": d, "qty": None}
    m = QTY_RX.search(rv["next_action"] or "")
    qty = float(m.group(1).replace(",", "")) if m else None
    if qty is not None and sold >= qty - EPS:
        return None
    return {"kind": "줄이기", "review_id": rv["id"], "at": since, "days": (date.today() - date.fromisoformat(since)).days, "qty": qty, "sold": sold}


def _rows(conn, R, preview=None, today=None):
    today = today or date.today().isoformat()
    held = _held(conn)
    lines = _active_lines(conn)
    _sync_plan_lines(conn, held, lines)
    trails = _advance_trails(conn, held, lines)
    prev_lines = _prev_lines(conn)
    splits = api._splits(conn)
    ids = [e["id"] for e in held]
    reviews = _latest_reviews(conn, ids)
    facts = key_facts(conn, ids)
    plan_info = _plan_info(conn, ids)
    waivers, waiver_n = {}, {}
    if ids:
        q = ",".join("?" * len(ids))
        for w in db.rows(conn.execute(f"SELECT * FROM stop_waivers WHERE watchlist_entry_id IN ({q}) ORDER BY id", ids)):
            waiver_n[w["watchlist_entry_id"]] = waiver_n.get(w["watchlist_entry_id"], 0) + 1
            if w["ended_at"] is None:
                waivers[w["watchlist_entry_id"]] = w
    fx = api._fx(conn)["usdkrw"]
    latest = health.latest_trading_days(conn)
    use = preview or R
    rows = []
    for e in held:
        cur = e["currency"]
        k = fx if cur == "USD" else 1
        value, cost = e["qty"] * (e["price"] if e["price"] is not None else e["avg"]) * k, e["qty"] * e["avg"] * k
        pnl_native = (e["price"] - e["avg"]) * e["qty"] if e["price"] is not None else None
        line = lines.get(e["id"])
        ln = None
        if line:
            ln = {"id": line["id"], "price": line["price"], "source": line["source"], "reason": line["reason"], "set_at": line["set_at"][:10],
                  "lowered": line["source"] == "직접" and e["id"] in prev_lines and _lower(prev_lines[e["id"]], line, splits.get(e["instrument_id"])),
                  "kind": _kind(line["kind"]), "basis": line["basis"], "trail": trails.get(e["id"]), "stepped": line["peak_on"] is not None}
            ln["label"] = _line_label(ln, e, R)
        was = dict(ln) if ln else None
        if preview and (ln is None or ln["source"] == "기본 규칙") and e["avg"]:
            pct, label = rule_pct(preview, e["group"])
            ln = {"id": None, "price": e["avg"] * (1 - pct / 100), "source": "기본 규칙", "reason": None, "set_at": today, "lowered": False, "label": label, "pct": pct,
                  "kind": "고정", "basis": None, "trail": None, "stepped": False}
        elif ln and ln["source"] == "기본 규칙" and R:
            ln["pct"] = rule_pct(R, e["group"])[0]
        w = waivers.get(e["id"])
        dec = _decision_of(reviews.get(e["id"]), e["trades"])
        info = plan_info.get(e["id"]) or {}
        broken = info.get("broken")
        w_broken = bool(w and broken and w["created_at"] >= broken["at"])
        status, days, since, below = _status(e, ln, w, dec, use, today, conn, preview is not None, broken, w_broken)
        if w and not preview and not w_broken and ln and e["price"] is not None and e["price"] >= ln["price"]:
            conn.execute("UPDATE stop_waivers SET ended_at = datetime('now', 'localtime'), end_reason = '결정' WHERE id = ?", (w["id"],))
            w = None
        rv = reviews.get(e["id"])
        region = "한국" if cur == "KRW" else "미국"
        rows.append({
            "id": e["id"], "instrument_id": e["instrument_id"], "name": e["name"], "code": e["code"], "market": e["market"], "cur": cur, "group": e["group"] or "국내 주식",
            "mode": e["mode"], "stage": e["stage"], "reason": e["reason"], "manual": bool(e["is_manual"]),
            "qty": e["qty"], "avg": e["avg"], "price": e["price"], "quote_date": e["quote_date"],
            "stale": bool(e["quote_date"] and latest.get(region) and e["quote_date"] < latest[region]),
            "value_krw": value, "cost_krw": cost, "pnl": pnl_native, "pnl_krw": value - cost if e["price"] is not None else None,
            "pnl_pct": (e["price"] / e["avg"] - 1) * 100 if e["price"] is not None and e["avg"] else None,
            "weight": None,
            "line": ln, "was_line": was if preview else None, "status": status, "days_over": days, "over_since": since,
            "below_buys": below, "below_n": len(below),
            "waiver": w and {"id": w["id"], "reason": w["reason"], "trigger": w["trigger"], "until": w["until"], "pnl_pct_at": w["pnl_pct_at"],
                             "expired": w["until"] < today, "ext": max(0, waiver_n.get(e["id"], 1) - 1), "created_at": w["created_at"][:10]},
            "decision": dec, "plan": info.get("plan"), "broken": broken,
            "last_review": rv and {"id": rv["id"], "conclusion": rv["conclusion"], "date": rv["created_at"][:10], "thesis": rv["thesis"]},
            "key_fact": facts.get(e["id"]),
        })
    total = sum(r["value_krw"] for r in rows)
    for r in rows:
        r["weight"] = r["value_krw"] / total * 100 if total else None
        if preview:
            r["was_status"] = _status(next(e for e in held if e["id"] == r["id"]), r["was_line"], waivers.get(r["id"]), r["decision"], R, today, conn, True)[0] if R else ("선 없음" if r["was_line"] is None else None)
    for r in rows:
        if r["line"]:
            r["line"].pop("stepped", None)
        if r["was_line"]:
            r["was_line"].pop("stepped", None)
    order = {s: i for i, s in enumerate(STATUS_ORDER)}
    rows.sort(key=lambda r: (order.get(r["status"], 9), r["pnl_krw"] if r["pnl_krw"] is not None else 0))
    return rows, _summary(rows, today)


def _line_label(ln, e, R):
    if ln["source"] == "계획":
        return "계획"
    if ln["source"] == "직접":
        pct = (1 - ln["price"] / e["avg"]) * 100 if e["avg"] else None
        return f"이 종목만 −{pct:.0f}%" if pct is not None and pct > 0 else "이 종목만 직접"
    return rule_pct(R, e["group"])[1] if R else "기본 규칙"


def _status(e, ln, w, dec, R, today, conn, preview, broken=None, w_broken=False):
    if e["mode"] == "적립식" and (R or DEFAULT_RULE)["skip_regular"]:
        return "적립 중", 0, None, []
    if e["price"] is None:
        return "시세 없음", 0, None, []
    if ln is None:
        return "선 없음", 0, None, []
    below_price = e["price"] < ln["price"] - EPS
    days, since = _days_over(conn, e["instrument_id"], ln["price"], ln["set_at"]) if below_price else (0, None)
    stepped = ln.get("stepped")
    below = [{"id": t["id"], "traded_on": t["traded_on"], "price": t["price"], "quantity": t["quantity"], "source": t["source"], "reason": t.get("below_stop_reason")}
             for t in e["trades"] if t["side"] == "매수" and t["price"] < ln["price"] - EPS
             and ((t["traded_on"] > ln["set_at"][:10] if stepped else t["traded_on"] >= ln["set_at"][:10]) or t.get("below_stop_reason"))]
    if dec and not preview:
        return f"{dec['kind']} 예정", days, since, below
    if w and not preview and not (broken and broken["open"]):
        if below_price or w_broken:
            return ("유보 만료" if w["until"] < today else "유보 중"), days, since, below
        return "괜찮음", 0, None, below
    if below_price:
        return "넘음", days, since, below
    if broken and broken["open"] and not preview:
        return "근거 훼손", 0, None, below
    near = (R or DEFAULT_RULE)["near"]
    if (e["price"] - ln["price"]) / e["price"] * 100 <= near:
        return "가까움", 0, None, below
    return "괜찮음", 0, None, below


def _summary(rows, today):
    over = [r for r in rows if r["status"] in OVER]
    counts = {s: 0 for s in STATUS_ORDER}
    for r in rows:
        counts[r["status"]] = counts.get(r["status"], 0) + 1
    priced = [r for r in over if r["status"] != "근거 훼손"]
    return {"held": len(rows), "lined": sum(1 for r in rows if r["line"]), "over": len(over), "expired": counts["유보 만료"], "broken": counts["근거 훼손"],
            "loss_krw": sum(r["pnl_krw"] or 0 for r in priced), "longest": max([r["days_over"] for r in over], default=0),
            "below_buys": sum(r["below_n"] for r in over), "counts": counts, "today": today,
            "todo": _todo_text(len(over), counts["유보 만료"], counts["근거 훼손"]) if over else None}


def _todo_text(n, expired, broken=0):
    if not broken:
        return f"손절 점검 {n}종목" + (f" (넘음 {n - expired} · 유보 만료 {expired})" if expired else "")
    parts = [f"{k} {v}" for k, v in (("넘음", n - expired - broken), ("유보 만료", expired), ("근거 훼손", broken)) if v]
    return f"손절 점검 {n}종목 ({' · '.join(parts)})"


def _held_entry(conn, entry_id):
    e = api._entry(conn, entry_id)
    api._require_active(e)
    row = next((h for h in _held(conn) if h["id"] == entry_id), None)
    if not row:
        raise ValueError("보유 중인 종목만 선을 정할 수 있습니다")
    return e, row


@api.route("PUT", r"/entries/(\d+)/stop")
@api.route("POST", r"/entries/(\d+)/stop")
def set_stop(conn, entry_id, query, body):
    e, h = _held_entry(conn, entry_id)
    cur = _active_lines(conn).get(entry_id)
    reason = api._text(body, "reason", limit=300) or None
    kind, pct, basis = api._text(body, "kind", limit=10) or "고정", None, None
    if kind not in LINE_KINDS:
        raise ValueError(f"선의 방식은 {' · '.join(LINE_KINDS)} 중 하나로 보내세요")
    if body.get("source") == "기본 규칙":
        R = rule(conn)
        if not R:
            raise ValueError("기본 규칙을 먼저 정하세요")
        pct, label = rule_pct(R, h["group"])
        price, source = h["avg"] * (1 - pct / 100), "기본 규칙"
        kind, pct = "고정", None
    else:
        price = api._num(body, "price")
        if kind == "추적":
            pct = api._num(body, "trail_pct")
            if pct is None or not 0 < pct < 90:
                raise ValueError("내림 폭은 0보다 크고 90보다 작은 %로 입력하세요")
            if price is None:
                if h["price"] is None:
                    raise ValueError("시세가 없습니다. 시작 선 가격을 입력하세요")
                price = h["price"] * (1 - pct / 100)
        elif kind == "지지선":
            basis = api._text(body, "basis", limit=100) or None
        if not price or price <= 0:
            raise ValueError("선 가격을 0보다 큰 숫자로 입력하세요")
        source, label = "직접", "이 종목만"
    lowered = bool(cur) and price < cur["price"] - EPS
    if lowered and not reason:
        raise ValueError("선을 내리는 이유를 적으세요")
    if cur and cur["source"] == source and _same_policy(cur, {"stop_price": price, "stop_kind": kind, "stop_trail_pct": pct, "stop_basis": basis}):
        return {"line": cur, "lowered": False, "changed": False}
    if cur:
        _end_line(conn, cur)
    ln = _insert_line(conn, entry_id, price, source, reason if lowered else reason, kind=kind, trail_pct=pct, basis=basis)
    msg = f"손절선 {_px(cur['price'], e['currency']) + ' → ' if cur else ''}{_px(price, e['currency'])} ({label}{_kind_text(ln)})" + (f" · 손절 확대: {reason}" if lowered else f" · {reason}" if reason else "")
    db.log(conn, "stop_lines", ln["id"], "create", msg, entry_id,
           {"before": cur and {"price": cur["price"], "source": cur["source"], "kind": _kind(cur["kind"])},
            "after": {"price": price, "source": source, "kind": kind, "trail_pct": pct, "basis": basis}, "lowered": lowered, "reason": reason})
    return {"line": ln, "lowered": lowered, "changed": True, "prev_id": cur["id"] if cur else None}


@api.route("POST", r"/entries/(\d+)/stop/undo")
def undo_stop(conn, entry_id, query, body):
    e = api._entry(conn, entry_id)
    cur = _active_lines(conn).get(entry_id)
    if not cur or cur["id"] != body.get("line_id") or cur["source"] != "직접":
        raise ValueError("선이 그 뒤에 바뀌어 되돌릴 수 없습니다")
    prev = None
    if body.get("prev_id") is not None:
        prev = db.row(conn.execute("SELECT * FROM stop_lines WHERE id = ? AND watchlist_entry_id = ? AND ended_at IS NOT NULL", (body["prev_id"], entry_id)))
        if not prev:
            raise ValueError("되돌릴 선을 찾을 수 없습니다")
    conn.execute("DELETE FROM stop_lines WHERE id = ?", (cur["id"],))
    if prev:
        conn.execute("UPDATE stop_lines SET ended_at = NULL WHERE id = ?", (prev["id"],))
    db.log(conn, "stop_lines", (prev or cur)["id"], "update", f"손절선 되돌리기: {_px(cur['price'], e['currency'])} → {_px(prev['price'], e['currency']) if prev else '없음'}", entry_id)
    from journal import pledges
    pledges.after_revert(conn, [cur["id"]])
    return {"line": _active_lines(conn).get(entry_id)}


def _tally_text(tally):
    if not isinstance(tally, dict):
        return None
    c, h, u = int(tally.get("cut") or 0), int(tally.get("hold") or 0), int(tally.get("unk") or 0)
    if not (c or h or u):
        return None
    return f"점검 답: 정리 쪽 {c} · 보유 쪽 {h}" + (f" · 모름 {u}" if u else "")


@api.route("POST", r"/entries/(\d+)/stop-decision")
def stop_decision(conn, entry_id, query, body):
    e, h = _held_entry(conn, entry_id)
    decision = body.get("decision")
    if decision not in DECISIONS:
        raise ValueError("결정은 정리 · 줄이기 · 유보 중 하나로 보내세요")
    conclusion = DECISIONS[decision]
    allowed = api.CONCLUSION_STAGES.get(conclusion)
    if allowed and e["stage"] not in allowed:
        raise ValueError(f"결론 '{conclusion}'은(는) {'·'.join(allowed)} 단계에서만 쓸 수 있습니다 (지금 {e['stage']})")
    R = rule(conn)
    rows, _ = _rows(conn, R)
    row = next((r for r in rows if r["id"] == entry_id), None) or {}
    ln = row.get("line")
    days = row.get("days_over") or 0
    thesis_still = api._text(body, "thesis_still", limit=30) or None
    would_buy = api._text(body, "would_buy_now", limit=30) or None
    tally = _tally_text(body.get("tally"))
    qty = None
    waiver = None
    w_in = body.get("waiver") or {}
    if decision == "줄이기":
        qty = api._num(body, "qty")
        if not qty or qty <= 0:
            raise ValueError("줄일 수량을 입력하세요")
        if qty > h["qty"] + EPS:
            raise ValueError(f"보유 {h['qty']:,.10g}주보다 많이 줄일 수 없습니다")
        thesis = api._text(body, "thesis", limit=500) or f"손절 점검: 내 선 아래 {days}거래일째. {qty:g}주를 줄이기로 했다."
        next_action = f"줄이기 예정 {qty:g}주: 증권사에서 매도하세요."
    elif decision == "정리":
        thesis = api._text(body, "thesis", limit=500) or f"손절 점검: 내 선 아래 {days}거래일째. 정리하기로 했다."
        next_action = "정리 예정: 증권사에서 매도하세요."
    else:
        reason = api._text(w_in, "reason", limit=500)
        if len(reason) < WAIVER_REASON_MIN:
            raise ValueError(f"지금 두는 이유를 {WAIVER_REASON_MIN}자 이상 적으세요")
        trigger = api._text(w_in, "trigger", limit=200)
        if not trigger:
            raise ValueError("다시 볼 조건을 적으세요 (가격 또는 사건)")
        d = w_in.get("days")
        d = int(d) if d not in (None, "") else (R["waiver"] if R else DEFAULT_RULE["waiver"])
        if not 1 <= d <= WAIVER_MAX_DAYS:
            raise ValueError(f"기한은 1에서 {WAIVER_MAX_DAYS}일 사이로 정하세요")
        until = (date.today() + timedelta(days=d)).isoformat()
        thesis, next_action = reason, f"유보 {until}까지. 다시 볼 조건: {trigger}"
        waiver = {"reason": reason, "trigger": trigger, "until": until, "days": d}
    cur = conn.execute(
        """INSERT INTO reviews (watchlist_entry_id, thesis, discriminator, conclusion, next_action, price_at, thesis_still, would_buy_now)
           VALUES (?, ?, ?, ?, ?, ?, ?, ?)""",
        (entry_id, thesis, tally, conclusion, next_action, h["price"], thesis_still, would_buy))
    rid = cur.lastrowid
    old = row.get("waiver")
    if old:
        conn.execute("UPDATE stop_waivers SET ended_at = datetime('now', 'localtime'), end_reason = ? WHERE id = ?", ("만료" if old["expired"] else "결정", old["id"]))
    wid = None
    if waiver:
        wid = conn.execute("INSERT INTO stop_waivers (watchlist_entry_id, stop_line_id, reason, trigger, until, pnl_pct_at) VALUES (?, ?, ?, ?, ?, ?)",
                           (entry_id, ln and ln.get("id"), waiver["reason"], waiver["trigger"], waiver["until"], row.get("pnl_pct"))).lastrowid
    ext = (old["ext"] + 1) if old and waiver else 0
    what = {"정리": "정리 예정", "줄이기": f"줄이기 예정 {qty:g}주" if qty else "줄이기 예정", "유보": f"유보 {waiver['until']}까지" if waiver else "유보"}[decision]
    db.log(conn, "reviews", rid, "create", f"손절 점검 결정: {what} · {e['name']}" + (f" (연장 {ext}번)" if ext else ""), entry_id,
           {"decision": decision, "answers": body.get("answers"), "tally": tally, "waiver": waiver, "waiver_id": wid, "days_over": days, "pnl_pct": row.get("pnl_pct")})
    return {"review_id": rid, "waiver_id": wid, "decision": decision, "until": waiver and waiver["until"], "ext": ext, "qty": qty}


OUTCOME_DAYS = 20
AFTER_LABEL = {"정리": "판 뒤", "줄이기": "판 뒤", "유보": "둔 뒤"}


RISK_RULES = (
    {"key": "nostop", "fmt": "손절 미설정", "level": "warn", "value": None, "unit": None, "range": None, "source": None, "scope": "종목",
     "help": "선이 없는 보유 종목이에요. 적립식 · 시세 없음은 빼요."},
    {"key": "stop_near", "fmt": "손절가 {v:g}% 안", "level": "danger", "value": 3, "unit": "%", "range": (0, 20), "source": "stop_rule", "scope": "종목",
     "help": "종가가 선 위이지만 선까지 N% 안이에요. 기준은 손절 점검의 '가까움'과 같아요."},
    {"key": "loss", "fmt": "평가손실 −{v:g}%", "level": "warn", "value": 5, "unit": "%", "range": (0, 90), "source": None, "scope": "종목",
     "help": "평단 대비 평가손실이 N%를 넘어요."},
    {"key": "target_near", "fmt": "익절가 {v:g}% 안", "level": "calm", "value": 3, "unit": "%", "range": (0, 50), "source": None, "scope": "종목",
     "help": "계획 목표가까지 N% 안이에요. 넘은 종목도 넣어요."},
    {"key": "rr", "fmt": "손익비 {v:g} 미만", "level": "warn", "value": 1.5, "unit": "배", "range": (0, 10), "source": None, "scope": "종목",
     "help": "(목표가 − 평단) ÷ (평단 − 선)이 N 미만이에요. 목표가와 선이 둘 다 있을 때만 봐요."},
    {"key": "weight", "fmt": "단일 종목 {v:g}%", "level": "warn", "value": 20, "unit": "%", "range": (1, 100), "source": "weight_limit", "scope": "종목",
     "help": "한 종목 평가가 보유 평가 + 예수금의 N%를 넘어요. 기준은 설정의 비중 한도와 같아요."},
    {"key": "class", "fmt": "자산군 {v:g}%", "level": "calm", "value": 60, "unit": "%", "range": (1, 100), "source": None, "scope": "전체",
     "help": "한 자산군(국내 주식 · 국내 ETF · 해외 주식 · 레버리지·인버스)이 보유 평가의 N%를 넘어요."},
    {"key": "daily_loss", "fmt": "일일 실현손실 −{v:g}만 원", "level": "danger", "value": 100, "unit": "만 원", "range": (1, 1_000_000), "source": None, "scope": "전체",
     "help": "오늘 매도로 굳힌 손실이 N만 원을 넘어요 (달러는 오늘 환율)."},
    {"key": "count", "fmt": "보유 {v:g}개 이상", "level": "calm", "value": 10, "unit": "개", "range": (1, 999), "source": None, "scope": "전체",
     "help": "보유 종목 수가 N개 이상이에요."},
)
RISK_SETTING_KEY = "risk_rules"
RISK_LEVELS = ("danger", "warn", "calm")
RISK_LEVEL_LABEL = {"danger": "위험", "warn": "경고", "calm": "참고"}
RISK_TODO_RULES = ("stop_near", "daily_loss", "nostop", "loss", "rr")


def _risk_raw(conn):
    raw = api.get_setting(conn, RISK_SETTING_KEY)
    try:
        r = json.loads(raw) if raw else {}
    except ValueError:
        r = {}
    return r if isinstance(r, dict) else {}


def risk_rules(conn, R=None):
    raw = _risk_raw(conn)
    R = R if R is not None else rule(conn)
    out = []
    for spec in RISK_RULES:
        x = raw.get(spec["key"]) if isinstance(raw.get(spec["key"]), dict) else {}
        v = spec["value"]
        if spec["source"] == "stop_rule":
            v = (R or DEFAULT_RULE)["near"]
        elif spec["source"] == "weight_limit":
            v = process.limits(conn)["weight_limit"]
        elif x.get("value") not in (None, ""):
            try:
                v = float(x["value"])
            except (TypeError, ValueError):
                v = spec["value"]
        out.append({"key": spec["key"], "label": spec["fmt"].format(v=v) if v is not None else spec["fmt"], "fmt": spec["fmt"], "level": spec["level"],
                    "on": bool(x.get("on", True)), "value": v, "unit": spec["unit"], "range": spec["range"], "source": spec["source"], "scope": spec["scope"], "help": spec["help"]})
    return out


def _krw(v, cur, fx):
    return v if cur == "KRW" else v * fx


def _realized_today(conn, today, fx, us_today=None):
    us_today = us_today or today
    ids = [r[0] for r in conn.execute(
        """SELECT DISTINCT t.watchlist_entry_id FROM trades t JOIN watchlist_entries w ON w.id = t.watchlist_entry_id JOIN instruments i ON i.id = w.instrument_id
           WHERE t.side = '매도' AND t.traded_on = CASE WHEN i.currency = 'KRW' THEN ? ELSE ? END""", (today, us_today))]
    if not ids:
        return 0.0, 0
    q = ",".join("?" * len(ids))
    trades = api._group(db.rows(conn.execute(
        f"""SELECT t.*, i.currency, w.instrument_id FROM trades t JOIN watchlist_entries w ON w.id = t.watchlist_entry_id JOIN instruments i ON i.id = w.instrument_id
            WHERE t.watchlist_entry_id IN ({q}) ORDER BY t.traded_on, t.id""", ids)), "watchlist_entry_id")
    splits = api._splits(conn)
    total, n = 0.0, 0
    for ts in trades.values():
        for st in api.position_walk(ts, splits.get(ts[0]["instrument_id"])):
            t = st["t"]
            if t["side"] == "매도" and t["traded_on"] == (today if t["currency"] == "KRW" else us_today) and (fx is not None or t["currency"] == "KRW"):
                total += _krw(st["realized"], t["currency"], fx)
                n += 1
    return total, n


def risk(conn, R=None, rows=None, summary=None):
    today = date.today().isoformat()
    R = R if R is not None else rule(conn)
    if rows is None:
        rows, summary = _rows(conn, R)
    rules = risk_rules(conn, R)
    on = {r["key"]: r for r in rules if r["on"]}
    fx = api._fx(conn)["usdkrw"]
    alerts = []

    def add(rule_key, level, row, brief, detail, action, rank=0, **extra):
        alerts.append({"rank": rank} | {"rule": rule_key, "level": level, "entry_id": row["id"] if row else None, "name": row["name"] if row else None,
                       "code": row["code"] if row else None, "brief": brief, "detail": detail, "action": action, **extra})

    total = sum(r["value_krw"] for r in rows)
    cash = 0.0
    for c in conn.execute("SELECT currency, cash FROM broker_cash b WHERE as_of = (SELECT MAX(as_of) FROM broker_cash x WHERE x.account = b.account AND x.currency = b.currency)"):
        cash += _krw(c["cash"], c["currency"], fx) if c["currency"] in ("KRW", "USD") else 0
    base = total + cash
    plans = {}
    if rows and ("target_near" in on or "rr" in on):
        ids = [r["id"] for r in rows]
        for p in conn.execute(f"SELECT watchlist_entry_id, target_price FROM plan_versions WHERE watchlist_entry_id IN ({','.join('?' * len(ids))}) "
                              "AND status IN ('초안', '유효', '보류') ORDER BY version", ids):
            plans[p["watchlist_entry_id"]] = p["target_price"]
    for r in rows:
        if r["status"] == "적립 중":
            continue
        cur, price, avg, ln, k = r["cur"], r["price"], r["avg"], r["line"], (fx if r["cur"] == "USD" else 1)
        if "nostop" in on and r["status"] == "선 없음":
            add("nostop", on["nostop"]["level"], r, "손절선 없음",
                f"평단 {_px(avg, cur)} · 지금 {_px(price, cur)}" + (f" ({_pct(r['pnl_pct'])})" if r["pnl_pct"] is not None else "") + ". 선이 없어요.",
                "손절 점검에서 기본 규칙으로 정하거나 이 종목만 정하세요.", amount_krw=r["pnl_krw"], rank=r["pnl_krw"] or 0)
        if price is None:
            continue
        if "loss" in on and r["pnl_pct"] is not None and r["pnl_pct"] < -on["loss"]["value"]:
            add("loss", on["loss"]["level"], r, f"평가손실 {_pct(r['pnl_pct'])}", f"평단 {_px(avg, cur)} → 지금 {_px(price, cur)} · {_won(r['pnl_krw'])}.",
                "산 이유가 아직 맞는지 판단을 적으세요.", pct=r["pnl_pct"], amount_krw=r["pnl_krw"], rank=r["pnl_krw"] or 0)
        if "weight" in on and base > 0 and r["value_krw"] / base * 100 > on["weight"]["value"]:
            wt = r["value_krw"] / base * 100
            add("weight", on["weight"]["level"], r, f"비중 {wt:.0f}%", f"평가 {_won(r['value_krw'])} · 보유 평가 + 예수금의 {wt:.1f}% (한도 {on['weight']['value']:g}%).",
                "더 사기 전에 계획 금액을 확인하세요.", pct=wt, amount_krw=r["value_krw"], rank=-wt)
        target = plans.get(r["id"])
        if "target_near" in on and target and target > 0:
            up = (target - price) / price * 100
            if up <= on["target_near"]["value"]:
                amt = (target - price) * r["qty"] * k
                add("target_near", on["target_near"]["level"], r, "익절가 넘음" if up <= 0 else f"익절가 {up:.1f}% 안",
                    f"지금 {_px(price, cur)} · 목표 {_px(target, cur)} · " + ("목표를 넘었어요." if up <= 0 else f"목표까지 +{up:.1f}% ({_won(amt)})."),
                    "계획의 축소 · 청산 조건을 확인하세요.", pct=up, amount_krw=amt, rank=up)
        if ln is None:
            continue
        if "stop_near" in on and r["status"] == "가까움":
            dist = (price - ln["price"]) / price * 100
            amt = (price - ln["price"]) * r["qty"] * k
            add("stop_near", on["stop_near"]["level"], r, f"손절가 {dist:.1f}% 안", f"지금 {_px(price, cur)} · 선 {_px(ln['price'], cur)} · 선까지 −{dist:.1f}% ({_won(amt)}).",
                "선에 닿으면 할 일을 지금 정하세요.", pct=-dist, amount_krw=-amt, rank=dist)
        if "rr" in on and target and target > 0 and avg and avg > ln["price"] + EPS:
            rr = (target - avg) / (avg - ln["price"])
            if rr < on["rr"]["value"]:
                add("rr", on["rr"]["level"], r, f"손익비 {rr:.1f}".replace("-", "−"),
                    f"목표 +{(target / avg - 1) * 100:.1f}% · 선 −{(1 - ln['price'] / avg) * 100:.1f}% (평단 기준) · 손익비 {rr:.1f} (기준 {on['rr']['value']:g}).",
                    "목표가나 선을 다시 보세요.", pct=rr, rank=rr)
    if "class" in on and total > 0:
        cls = {}
        for r in rows:
            cls[r["group"]] = cls.get(r["group"], 0) + r["value_krw"]
        name, amt = max(cls.items(), key=lambda x: x[1])
        share = amt / total * 100
        if share > on["class"]["value"]:
            add("class", on["class"]["level"], None, f"{name} {share:.0f}%", f"{name} 평가 {_won(amt)} · 보유 평가의 {share:.1f}% (기준 {on['class']['value']:g}%).",
                "한 자산군에 몰려 있어요. 비중을 나눌지 정하세요.", pct=share, amount_krw=amt, cls=name)
    if "daily_loss" in on:
        from journal import reactions
        realized, n = _realized_today(conn, today, None if api._fx(conn)["source"] == "기본값" else fx, reactions.us_session_day())
        if n and realized < -on["daily_loss"]["value"] * 10_000:
            add("daily_loss", on["daily_loss"]["level"], None, f"오늘 실현손실 {_won(realized)}", f"오늘 매도 {n}건 · 실현 {_won(realized)} (기준 −{on['daily_loss']['value']:g}만 원).",
                "오늘 더 매매하기 전에 멈추세요.", amount_krw=realized, n=n)
    if "count" in on and len(rows) >= on["count"]["value"]:
        add("count", on["count"]["level"], None, f"보유 {len(rows)}종목", f"보유 {len(rows)}종목 (기준 {on['count']['value']:g}개).", "관리할 수 있는 수인지 보세요.", n=len(rows))
    lv = {l: i for i, l in enumerate(RISK_LEVELS)}
    ro = {s["key"]: i for i, s in enumerate(RISK_RULES)}
    alerts.sort(key=lambda a: (lv[a["level"]], ro[a["rule"]], a.get("rank", 0)))
    counts = {l: sum(1 for a in alerts if a["level"] == l) for l in RISK_LEVELS}
    by_rule = {s["key"]: sum(1 for a in alerts if a["rule"] == s["key"]) for s in RISK_RULES}
    return {"today": today, "rules": rules, "alerts": alerts, "badge": counts["danger"] + counts["warn"], "counts": counts, "by_rule": by_rule,
            "held": len(rows), "levels": RISK_LEVEL_LABEL}


def _pct(v):
    return f"{'−' if v < 0 else '+'}{abs(v):.1f}%"


def _won(v):
    if v is None:
        return "없음"
    s, a = ("−" if v < 0 else ""), abs(v)
    if a >= 1e8:
        return f"{s}{a / 1e8:.1f}억 원"
    if a >= 1e4:
        return f"{s}{round(a / 1e4):,}만 원"
    return f"{s}{round(a):,}원"


def risk_todo_items(conn, R, rows, summary):
    rk = risk(conn, R, rows, summary)
    out = []
    link = api.todo_link("journal", "stops")
    for key in RISK_TODO_RULES:
        xs = [a for a in rk["alerts"] if a["rule"] == key and a["level"] != "calm"]
        if not xs or (key == "nostop" and not R):
            continue
        r = next(x for x in rk["rules"] if x["key"] == key)
        lvl = xs[0]["level"]
        names = [a["name"] for a in xs if a["name"]]
        if r["scope"] == "전체":
            title, desc = f"리스크: {xs[0]['brief']}", xs[0]["detail"] + " " + xs[0]["action"]
        else:
            title = f"리스크: {r['label']} {len(xs)}종목"
            desc = " · ".join(names[:4]) + (f" 외 {len(names) - 4}종목" if len(names) > 4 else "") + ". " + xs[0]["action"]
        out.append(dict(key=f"risk:{key}:{len(xs)}", group="위험", entry_id=None, kind="판단", score=(-58 if lvl == "danger" else -50) + RISK_TODO_RULES.index(key) * 0.1,
                        owner="journal", link={**link, "entry_id": xs[0]["entry_id"]} if xs[0]["entry_id"] else link, title=title, desc=desc, level=lvl, rule=key, n=len(xs),
                        entry_ids=[a["entry_id"] for a in xs if a["entry_id"]]))
    return out


def todo_item(conn, R=None, rows=None, s=None):
    R = R if R is not None else rule(conn)
    if rows is None:
        rows, s = _rows(conn, R)
    link = api.todo_link("journal", "stops")
    if not rows:
        return None
    if s["over"]:
        return dict(key=f"stop:all:{s['over']}:{s['expired']}" + (f":{s['broken']}" if s["broken"] else ""), group="위험", entry_id=None, kind="판단", score=-60,
                    owner="journal", link=link, title=s["todo"],
                    desc="종목마다 정리 · 줄이기 · 유보 중 하나를 고르세요." if R or s["over"] == s["broken"] else "기본 규칙을 먼저 정하세요. 그다음 종목마다 결정을 고르세요.",
                    over=s["over"], expired=s["expired"], broken=s["broken"])
    if not R:
        return dict(key="stop:rule", group="위험", entry_id=None, kind="판단", score=-55, owner="journal", link=link,
                    title="손절 점검: 기본 규칙을 정하세요", desc=f"보유 {s['held']}종목 중 선이 있는 종목은 {s['lined']}종목이에요.")
    return None


def _wrap_todos():
    orig = getattr(api, "_todo_items_before_stops", None) or api._todo_items

    def with_stops(conn):
        items = [t for t in orig(conn) if not t["key"].startswith("stop:")]
        R = rule(conn)
        rows, s = _rows(conn, R)
        t = todo_item(conn, R, rows, s)
        if t:
            items.append(t)
        risks = risk_todo_items(conn, R, rows, s)
        if any(x["rule"] == "nostop" for x in risks):
            items = [t for t in items if not t["key"].startswith("nostop:")]
        items += risks
        return sorted(items, key=lambda t: t["score"])

    api._todo_items_before_stops = orig
    api._todo_items = with_stops


_wrap_todos()
