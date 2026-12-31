from datetime import date, datetime, timedelta

from journal import api, db, stoploss

LIVE = stoploss.LIVE_PLAN
EXPIRE_SOON_DAYS = 7
EXTEND_MAX_DAYS = 3650
LIST_MAX = 100
EPS = 1e-9
WHY = {
    "thesis_wrong": "손절 점검에서 처음 산 이유가 틀렸다고 답했어요.",
    "evidence_broken": "추가 매수 때 근거 상태를 '깨짐'으로 적었어요.",
    "counter_gt_support": "마지막 판단의 반박 근거가 지지 근거보다 많아요.",
    "evidence_marked": "근거 상태를 '깨짐'으로 표시했어요.",
    "event_negative": "방향이 부정이고 중요도가 높음인 이벤트가 있어요.",
}


def days_left(p, today=None):
    if not p.get("valid_until"):
        return None
    return (date.fromisoformat(p["valid_until"]) - date.fromisoformat(today or date.today().isoformat())).days


def expired(p, today=None, held=False):
    left = days_left(p, today)
    return bool(not held and p.get("status") in LIVE and left is not None and left < 0)


def _md(day):
    return f"{int(day[5:7])}.{day[8:10]}" if day else "기한 없음"


def _live_plans(conn):
    rows = db.rows(conn.execute(
        """SELECT p.*, w.instrument_id, i.name, i.code, i.currency,
                  (SELECT close FROM price_bars b WHERE b.instrument_id = i.id ORDER BY date DESC LIMIT 1) AS price,
                  (SELECT COALESCE(SUM(CASE side WHEN '매수' THEN quantity ELSE -quantity END), 0) FROM trades t WHERE t.watchlist_entry_id = w.id) AS qty
           FROM plan_versions p JOIN watchlist_entries w ON w.id = p.watchlist_entry_id JOIN instruments i ON i.id = w.instrument_id
           WHERE w.status = '활성' AND p.status IN ('초안', '유효', '보류')
             AND p.version = (SELECT MAX(version) FROM plan_versions x WHERE x.watchlist_entry_id = p.watchlist_entry_id AND x.status IN ('초안', '유효', '보류'))
           ORDER BY p.watchlist_entry_id"""))
    for r in rows:
        r["held"] = (r["qty"] or 0) > EPS
    return rows


def _head(p):
    return {"entry_id": p["watchlist_entry_id"], "name": p["name"], "code": p["code"], "cur": p["currency"]}


def _candidates(conn, plans):
    if not plans:
        return []
    ids = [p["watchlist_entry_id"] for p in plans]
    q = ",".join("?" * len(ids))
    reviews = stoploss._latest_reviews(conn, ids)
    trades = api._group(db.rows(conn.execute(f"SELECT * FROM trades WHERE watchlist_entry_id IN ({q}) ORDER BY traded_on, id", ids)), "watchlist_entry_id")
    balance = {}
    rids = [r["id"] for r in reviews.values()]
    if rids:
        for rid, stance, n in conn.execute(f"SELECT review_id, stance, COUNT(*) FROM review_evidence WHERE review_id IN ({','.join('?' * len(rids))}) GROUP BY review_id, stance", rids):
            balance.setdefault(rid, {})[stance] = n
    dismissed = {r[0] for r in conn.execute("SELECT key FROM todo_done WHERE key LIKE 'broken-cand:%'")}
    marked = api._group(db.rows(conn.execute(
        f"SELECT id, watchlist_entry_id, observation, checked_at FROM evidence WHERE check_status = '깨짐' AND watchlist_entry_id IN ({q}) ORDER BY checked_at DESC, id DESC", ids)),
        "watchlist_entry_id")
    from journal import evcheck
    neg = {}
    for v in evcheck.event_rows(conn, sorted({p["instrument_id"] for p in plans}), lambda _: ""):
        if v["방향"] == "부정" and v["중요도"] == "높음":
            neg.setdefault(v["instrument_id"], []).append(v)
    out = []
    for p in plans:
        eid, since = p["watchlist_entry_id"], p["created_at"]
        ts = trades.get(eid, [])
        rv = reviews.get(eid)
        if stoploss._decision_of(rv, ts):
            continue
        why = []

        def add(code, ref, at, text=None):
            key = f"broken-cand:{eid}:{ref}"
            if key not in dismissed:
                why.append({"code": code, "text": text or WHY[code], "ref_id": int(ref[1:]), "at": at[:10], "key": key})

        if rv and rv["created_at"] >= since and rv["id"] > (p["review_id"] or 0):
            if rv["thesis_still"] == "틀렸다":
                add("thesis_wrong", f"r{rv['id']}", rv["created_at"])
            b = balance.get(rv["id"], {})
            if b.get("반박", 0) > b.get("지지", 0):
                add("counter_gt_support", f"r{rv['id']}", rv["created_at"], f"{WHY['counter_gt_support'][:-1]} (반박 {b.get('반박', 0)} · 지지 {b.get('지지', 0)}).")
        adds = [t for t in ts if t["side"] == "매수" and t.get("add_evidence")]
        if adds and adds[-1]["add_evidence"] == "깨짐" and adds[-1]["created_at"] >= since:
            add("evidence_broken", f"t{adds[-1]['id']}", adds[-1]["traded_on"])
        for ev in marked.get(eid, []):
            if ev["checked_at"] and ev["checked_at"] >= since:
                add("evidence_marked", f"e{ev['id']}", ev["checked_at"], f"근거 '{(ev['observation'] or '')[:30]}'을 깨짐으로 표시했어요.")
        for v in neg.get(p["instrument_id"], []):
            if v["day"] >= since[:10]:
                add("event_negative", f"v{v['id']}", v["day"], f"이벤트 '{v['title'][:30]}'의 방향이 부정이고 중요도가 높음이에요.")
        if why:
            out.append({**_head(p), "plan": {"id": p["id"], "version": p["version"], "invalidation_rule": p["invalidation_rule"]}, "why": why})
    out.sort(key=lambda c: max(w["at"] for w in c["why"]), reverse=True)
    return out


def policy(conn, today=None):
    today = today or date.today().isoformat()
    plans = _live_plans(conn)
    exp, soon = [], []
    for p in plans:
        left = days_left(p, today)
        if p["held"] or left is None or left > EXPIRE_SOON_DAYS:
            continue
        row = {**_head(p), "plan": {"id": p["id"], "version": p["version"], "status": p["status"], "valid_until": p["valid_until"], "extended_n": p["extended_n"] or 0},
               "band": {"low": p["entry_low"], "high": p["entry_high"]}, "price": p["price"]}
        if left < 0:
            exp.append({**row, "days_over": -left})
        else:
            soon.append({**row, "days_left": left})
    exp.sort(key=lambda r: -r["days_over"])
    soon.sort(key=lambda r: r["days_left"])
    cands = _candidates(conn, [p for p in plans if p["held"] and not p["broken_at"]])
    return {"today": today, "soon_days": EXPIRE_SOON_DAYS,
            "expired": exp[:LIST_MAX], "expiring": soon[:LIST_MAX], "broken_candidates": cands[:LIST_MAX],
            "time_over": [], "target_hit": [],
            "summary": {"expired": len(exp), "expiring": len(soon), "broken_candidates": len(cands), "time_over": 0, "target_hit": 0}}


def todo_items(conn, today=None):
    P = policy(conn, today)
    s = P["summary"]
    out = []
    if s["expired"] or s["expiring"]:
        title = "계획 " + " · ".join(x for x in (f"만료 {s['expired']}건" if s["expired"] else "", f"임박 {s['expiring']}건" if s["expiring"] else "") if x)
        first = (P["expired"] or P["expiring"])[0]
        out.append(dict(key=f"plan-exp:{s['expired']}:{s['expiring']}", group="진입", entry_id=None, kind="계획", score=-41, owner="journal",
                        link=api.todo_link("journal", "planpolicy", tab="expired" if s["expired"] else "expiring", entry_id=first["entry_id"]),
                        title=title, desc="종목마다 연장하거나 종료하세요.", expired=s["expired"], expiring=s["expiring"],
                        entry_ids=[r["entry_id"] for r in (P["expired"] + P["expiring"])[:20]]))
    if s["broken_candidates"]:
        first = P["broken_candidates"][0]
        out.append(dict(key=f"broken-cand:{s['broken_candidates']}", group="위험", entry_id=None, kind="판단", score=-56, owner="journal",
                        link=api.todo_link("journal", "planpolicy", tab="broken", entry_id=first["entry_id"]),
                        title=f"근거 훼손 확인 {s['broken_candidates']}종목", desc="가설 폐기 조건에 닿았는지 확인하세요.", total=s["broken_candidates"],
                        entry_ids=[r["entry_id"] for r in P["broken_candidates"][:20]]))
    return out


def _plan(conn, plan_id, live=True):
    p = db.row(conn.execute("SELECT * FROM plan_versions WHERE id = ?", (plan_id,)))
    if not p:
        raise api.NotFound("계획을 찾을 수 없습니다")
    e = api._entry(conn, p["watchlist_entry_id"])
    api._require_active(e)
    if live and p["status"] not in LIVE:
        raise ValueError("이미 끝난 계획입니다")
    return p, e


def _held(conn, entry_id):
    q = conn.execute("SELECT COALESCE(SUM(CASE side WHEN '매수' THEN quantity ELSE -quantity END), 0) FROM trades WHERE watchlist_entry_id = ?", (entry_id,)).fetchone()[0]
    return q > EPS


def _extend_result(conn, plan_id, prev):
    p = db.row(conn.execute("SELECT * FROM plan_versions WHERE id = ?", (plan_id,)))
    return {"id": plan_id, "valid_until": p["valid_until"], "prev_until": prev, "extended_n": p["extended_n"] or 0,
            "expired": expired(p, None, _held(conn, p["watchlist_entry_id"])), "days_left": days_left(p)}


@api.route("POST", r"/plans/(\d+)/extend")
def extend_plan(conn, plan_id, query, body):
    p, e = _plan(conn, plan_id)
    today = date.today()
    until = api._day(body, "valid_until", default_today=False)
    if not until:
        d = api._num(body, "days")
        if d is None or d != int(d) or not 1 <= d <= EXTEND_MAX_DAYS:
            raise ValueError(f"유효기간을 날짜로 보내세요. 또는 days를 1에서 {EXTEND_MAX_DAYS} 사이로 보내세요")
        until = (today + timedelta(days=int(d))).isoformat()
    if until < today.isoformat():
        raise ValueError("유효기간은 오늘이나 그 뒤의 날짜로 입력하세요")
    prev, n = p["valid_until"], (p["extended_n"] or 0) + 1
    if until == prev:
        raise ValueError("유효기간이 지금과 같습니다")
    conn.execute("UPDATE plan_versions SET valid_until = ?, extended_n = ? WHERE id = ?", (until, n, plan_id))
    db.log(conn, "plan_versions", plan_id, "update", f"계획 v{p['version']} 유효기간 연장: {_md(prev)} → {_md(until)} ({n}번째)", e["id"],
           {"before": {"valid_until": prev, "extended_n": n - 1}, "after": {"valid_until": until, "extended_n": n}})
    return _extend_result(conn, plan_id, prev)


@api.route("POST", r"/plans/(\d+)/broken")
def mark_broken(conn, plan_id, query, body):
    p, e = _plan(conn, plan_id)
    if not _held(conn, e["id"]):
        raise ValueError("보유 중인 종목만 근거 훼손을 표시할 수 있습니다")
    note = api._text(body, "note", limit=300)
    at = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    conn.execute("UPDATE plan_versions SET broken_at = ?, broken_note = ? WHERE id = ?", (at, note, plan_id))
    db.log(conn, "plan_versions", plan_id, "update", f"계획 v{p['version']} 근거 훼손 표시" + (f": {note[:60]}" if note else ""), e["id"],
           {"before": {"broken_at": p["broken_at"], "broken_note": p["broken_note"]}, "after": {"broken_at": at, "broken_note": note}})
    return {"id": plan_id, "broken_at": at, "broken_note": note}
