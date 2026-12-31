from datetime import date, datetime, timedelta

from journal import api, db, tidy

SETTING_KEY = "watch_review_days"
DEFAULT_DAYS = 90
DAYS_MIN, DAYS_MAX = 7, 730
LOW_FACTOR = 2
BATCH = 5
BATCH_MAX = 30
WEEKEND = (5, 6)
SOON_DAYS = 7
RANKS = ("근거 훼손", "계획 기한", "나머지")
BROKEN_KINDS = ("근거 훼손", "근거 깨짐")
DECISIONS = ("계속 본다", "관심 낮춤", "관심 종료")
THESIS_STILL = ("아직 맞다", "바뀌었다", "기억 안 남")
WAITING = ("가격", "사건·공시", "실적", "없다")
REVIEW_IN = {"2주": 14, "1달": 30, "3달": 90, "조건이 올 때": None}
PREMISE = "전제 깨짐"
TARGET_STATES = (PREMISE, "이유 없음", "오래 안 봄")
STATE_ORDER = {PREMISE: 0, "이유 없음": 1, "오래 안 봄": 2, "괜찮음": 3}
KEEP_CONCLUSION = {"관심": "조사 중", "조사": "조사 중", "판단": "판단 보류", "대기": "조건 대기"}
LOG_PREFIX = "관심 점검 결정"
BULK_REASON = "관심 점검: 가져오기 뒤 기록 없음"
EPS = 1e-9


def days_setting(conn):
    v = api.get_setting(conn, SETTING_KEY)
    try:
        return int(v) if v else DEFAULT_DAYS
    except ValueError:
        return DEFAULT_DAYS


def _parse_days(v):
    try:
        n = int(str(v).strip())
    except (TypeError, ValueError):
        raise ValueError(f"점검 기준은 {DAYS_MIN}에서 {DAYS_MAX} 사이의 날수로 입력하세요")
    if not DAYS_MIN <= n <= DAYS_MAX:
        raise ValueError(f"점검 기준은 {DAYS_MIN}에서 {DAYS_MAX} 사이의 날수로 입력하세요")
    return n


def _today():
    return date.today().isoformat()


def rest_days(conn, today=None):
    today = today or _today()
    last = conn.execute("SELECT MAX(at) FROM activity_log WHERE origin = '사용자' AND at < ?", (today,)).fetchone()[0]
    return max(1, (date.fromisoformat(today) - date.fromisoformat(last[:10])).days) if last else 1


def batch(conn, today=None):
    today = today or _today()
    rest = rest_days(conn, today)
    weekend = date.fromisoformat(today).weekday() in WEEKEND
    return {"n": BATCH_MAX if weekend else min(rest * BATCH, BATCH_MAX), "rest_days": rest, "weekend": weekend, "unit": BATCH, "max": BATCH_MAX}


def _no_thesis(reason):
    return tidy.is_placeholder(reason) or (reason or "").strip() == tidy.UNKNOWN_REASON


def _money(v, cur):
    return api._money(v, cur) if v is not None else "없음"


def items(conn, days=None, today=None):
    days = days or days_setting(conn)
    today = today or _today()
    since = (datetime.now() - timedelta(hours=api.EDIT_WINDOW_HOURS)).isoformat(sep=" ", timespec="seconds")
    entries = db.rows(conn.execute(
        """SELECT w.id, w.instrument_id, w.reason, w.stage, w.low_priority, w.mode, w.opened_at, i.name, i.market, i.code, i.currency
           FROM watchlist_entries w JOIN instruments i ON i.id = w.instrument_id WHERE w.status = '활성' ORDER BY w.id"""))
    if not entries:
        return []
    active = "SELECT id FROM watchlist_entries WHERE status = '활성'"
    trades = api._group(db.rows(conn.execute(f"SELECT * FROM trades WHERE watchlist_entry_id IN ({active}) ORDER BY traded_on, id")), "watchlist_entry_id")
    ev_last = dict(conn.execute(f"SELECT watchlist_entry_id, MAX(as_of) FROM evidence WHERE watchlist_entry_id IN ({active}) GROUP BY watchlist_entry_id").fetchall())
    reviews = api._group(db.rows(conn.execute(f"SELECT * FROM reviews WHERE watchlist_entry_id IN ({active}) ORDER BY id")), "watchlist_entry_id")
    plans = api._group(db.rows(conn.execute(f"SELECT * FROM plan_versions WHERE watchlist_entry_id IN ({active}) ORDER BY version")), "watchlist_entry_id")
    retros = api._group(db.rows(conn.execute(
        f"SELECT id, watchlist_entry_id, episode_id, thesis_result, created_at FROM retrospectives WHERE watchlist_entry_id IN ({active})")), "watchlist_entry_id")
    eps = api._group(db.rows(conn.execute(f"SELECT * FROM episodes WHERE watchlist_entry_id IN ({active}) ORDER BY no")), "watchlist_entry_id")
    broken_ev = api._group(db.rows(conn.execute(
        f"SELECT watchlist_entry_id, id, observation, checked_at FROM evidence WHERE check_status = '깨짐' AND watchlist_entry_id IN ({active}) ORDER BY checked_at DESC")), "watchlist_entry_id")
    issues = api._group(db.rows(conn.execute(
        """SELECT ii.instrument_id, ii.review_on, ii.resolution_condition, iss.title FROM instrument_issues ii JOIN issues iss ON iss.id = ii.issue_id
           WHERE ii.review_on IS NOT NULL OR ii.resolution_condition IS NOT NULL""")), "instrument_id")
    decided = {}
    for r in conn.execute("""SELECT a.watchlist_entry_id, a.entity_id, a.summary, a.at FROM activity_log a JOIN reviews r ON r.id = a.entity_id
                             WHERE a.action = 'create' AND a.entity = 'reviews' AND a.summary LIKE ? AND a.at >= ? ORDER BY a.id""",
                          (LOG_PREFIX + ": %", since)):
        decided[r["watchlist_entry_id"]] = {"type": r["summary"][len(LOG_PREFIX) + 2:].split(" · ")[0], "review_id": r["entity_id"], "at": r["at"]}
    start = api.get_setting(conn, "journal_start")
    out = []
    for e in entries:
        eid, cur = e["id"], e["currency"]
        ts = trades.get(eid, [])
        pos = api._position(ts, conn)
        if pos["quantity"] > EPS or e["mode"] == "적립식":
            continue
        rv = reviews.get(eid, [])
        last_rv = rv[-1] if rv else None
        valid = [p for p in plans.get(eid, []) if p["status"] in ("초안", "유효", "보류")]
        plan = valid[-1] if valid else None
        band = plan and (plan["entry_low"] is not None or plan["entry_high"] is not None)
        waiting = (f"진입 구간 {_money(plan['entry_low'], cur)}~{_money(plan['entry_high'], cur)}" if band
                   else f"다음 확인: {last_rv['next_action']}" if last_rv and last_rv["next_action"]
                   else next((f"이슈 재검토 조건: {x['resolution_condition']}" for x in issues.get(e["instrument_id"], []) if x["resolution_condition"]), None))
        review_on = max([x for x in ([last_rv["review_on"] if last_rv else None] + [x["review_on"] for x in issues.get(e["instrument_id"], [])]) if x], default=None)
        thesis = last_rv["thesis"] if last_rv else None
        has_interest = not _no_thesis(e["reason"]) or bool(thesis) or bool(waiting) or bool(review_on)
        marks = [(e["opened_at"][:10], "등록")]
        if ev_last.get(eid):
            marks.append((ev_last[eid], "근거"))
        if last_rv:
            marks.append((last_rv["created_at"][:10], "판단"))
        if plans.get(eid):
            marks.append((plans[eid][-1]["created_at"][:10], "계획"))
        if retros.get(eid):
            marks.append((max(x["created_at"] for x in retros[eid])[:10], "복기"))
        if ts:
            marks.append((max(t["traded_on"] for t in ts), "매매"))
        last_on, last_kind = max(marks)
        n_days = (date.fromisoformat(today) - date.fromisoformat(last_on)).days
        limit = days * (LOW_FACTOR if e["low_priority"] else 1)
        premise = _premise(plan, last_rv, broken_ev.get(eid, []), today)
        state = PREMISE if premise else "이유 없음" if not has_interest else "오래 안 봄" if n_days > limit else "괜찮음"
        eplist = api._episode_list(eps.get(eid, []), ts, retros.get(eid, []), e["mode"], start, conn)
        out.append({"entry_id": eid, "name": e["name"], "market": e["market"], "code": e["code"], "currency": cur, "stage": e["stage"],
                    "low_priority": bool(e["low_priority"]), "state": state, "days": n_days, "limit": limit, "last_on": last_on, "last_kind": last_kind,
                    "opened_on": e["opened_at"][:10], "reason": e["reason"], "reason_auto": _no_thesis(e["reason"]), "thesis": thesis, "waiting": waiting,
                    "review_on": review_on, "trades": len(ts), "realized": round(pos["realized"], 2) if ts else None, "episodes": len(eplist),
                    "retro_missing": api._episode_state(eplist)[2], "decided": decided.get(eid), "premise": premise,
                    "rank": _rank(state, premise, plan, today), "plan_until": plan["valid_until"] if plan else None})
    return sorted(out, key=lambda x: (bool(x["decided"]), x["rank"], -x["days"], STATE_ORDER[x["state"]], x["entry_id"]))


def _rank(state, premise, plan, today):
    if state not in TARGET_STATES:
        return 2
    kinds = {p["kind"] for p in premise}
    if kinds & set(BROKEN_KINDS):
        return 0
    until = plan["valid_until"] if plan else None
    soon = (date.fromisoformat(today) + timedelta(days=SOON_DAYS)).isoformat()
    return 1 if "계획 만료" in kinds or (until and today <= until <= soon) else 2


def _md(day):
    return f"{int(day[5:7])}.{day[8:10]}"


def _premise(plan, last_rv, broken_ev, today):
    at = last_rv["created_at"] if last_rv else ""
    out = []
    if plan and plan.get("valid_until") and at[:10] <= plan["valid_until"] < today:
        out.append({"kind": "계획 만료", "text": f"계획 v{plan['version']} 만료 ({_md(plan['valid_until'])})", "plan_id": plan["id"]})
    if plan and plan.get("broken_at") and plan["broken_at"] > at:
        out.append({"kind": "근거 훼손", "text": f"계획 v{plan['version']} 근거 훼손 표시 ({_md(plan['broken_at'][:10])})", "plan_id": plan["id"]})
    bad = [x for x in broken_ev if (x["checked_at"] or "") > at]
    if bad:
        names = " · ".join((x["observation"] or "")[:20] for x in bad[:2])
        out.append({"kind": "근거 깨짐", "text": f"근거 깨짐 {len(bad)}건 ({names}{' 외' if len(bad) > 2 else ''})", "evidence_ids": [x["id"] for x in bad]})
    return out


def counts_of(rows):
    c = {s: 0 for s in STATE_ORDER}
    for x in rows:
        c[x["state"]] += 1
    return c


def pending(rows):
    return [x for x in rows if x["state"] in TARGET_STATES and not x["decided"]]


@api.route("POST", r"/watch-review/days")
def save_days(conn, query, body):
    n = _parse_days(body.get("days"))
    before = days_setting(conn)
    conn.execute("INSERT INTO settings (key, value, updated_at) VALUES (?, ?, datetime('now', 'localtime')) "
                 "ON CONFLICT(key) DO UPDATE SET value = excluded.value, updated_at = excluded.updated_at", (SETTING_KEY, str(n)))
    if before != n:
        db.log(conn, "settings", None, "update", f"관심 점검 기준 {before}일 → {n}일", None, {"before": {SETTING_KEY: before}, "after": {SETTING_KEY: n}})
    return {"ok": True, "days": n}


def _target(conn, entry_id, rows=None):
    e = api._entry(conn, entry_id)
    api._require_active(e)
    if e["mode"] == "적립식":
        raise ValueError("적립식 종목은 관심 점검 대상이 아닙니다")
    rows = rows if rows is not None else items(conn)
    row = next((x for x in rows if x["entry_id"] == entry_id), None)
    if not row:
        raise ValueError("보유 중인 종목입니다. 손절 점검이나 보유 종목 정리에서 보세요")
    return e, row


def _answers(body):
    ts = api._text(body, "thesis_still", limit=30)
    if ts and ts not in THESIS_STILL:
        raise ValueError(f"'왜 보고 있나요'의 답은 {' · '.join(THESIS_STILL)} 중 하나입니다")
    w = api._text(body, "waiting", limit=30)
    if w and w not in WAITING:
        raise ValueError(f"'무엇을 기다리나요'의 답은 {' · '.join(WAITING)} 중 하나입니다")
    w_text = api._text(body, "waiting_text", limit=200)
    ri = api._text(body, "review_in", limit=30)
    if ri and ri not in REVIEW_IN:
        raise ValueError(f"'언제 다시 볼까요'의 답은 {' · '.join(REVIEW_IN)} 중 하나입니다")
    review_on = api._day(body, "review_on", False)
    if not review_on and ri and REVIEW_IN[ri]:
        review_on = (date.today() + timedelta(days=REVIEW_IN[ri])).isoformat()
    next_action = None
    if w and w != "없다":
        next_action = f"기다리는 것: {w}" + (f" · {w_text}" if w_text else "")
    elif w_text:
        next_action = f"기다리는 것: {w_text}"
    if ri == "조건이 올 때" and next_action:
        next_action += " (조건이 올 때 다시 본다)"
    return {"thesis_still": ts, "waiting": w, "waiting_text": w_text, "review_in": ri, "review_on": review_on, "next_action": next_action}


@api.route("POST", r"/entries/(\d+)/watch-review")
def decide(conn, entry_id, query, body):
    decision = body.get("decision")
    if decision not in DECISIONS:
        raise ValueError(f"결정은 {' · '.join(DECISIONS)} 중 하나로 보내세요")
    e, row = _target(conn, entry_id)
    if decision == "관심 낮춤" and e["low_priority"]:
        raise ValueError("이미 관심 낮춤인 종목입니다")
    a = _answers(body)
    thesis = api._text(body, "thesis", limit=500) or (e["reason"] if not row["reason_auto"] else f"관심 점검: {row['state']} · 마지막 기록 {row['days']}일 전")
    close_reason = None
    if decision == "관심 종료":
        conclusion = "관심 해제"
        close_reason = api._text(body, "close_reason", limit=500) or f"관심 점검: {row['state']} · 마지막 기록 {row['days']}일 전"
    else:
        conclusion = KEEP_CONCLUSION.get(e["stage"], "조건 대기")
    snap = api._price_snapshot(conn, e["instrument_id"], date.today().isoformat())
    cur = conn.execute(
        """INSERT INTO reviews (watchlist_entry_id, thesis, conclusion, next_action, review_on, price_at, thesis_still)
           VALUES (?, ?, ?, ?, ?, ?, ?)""",
        (entry_id, thesis, conclusion, a["next_action"], a["review_on"] if decision != "관심 종료" else None, snap.get("close"), a["thesis_still"]))
    rid = cur.lastrowid
    before = {"low_priority": e["low_priority"]}
    if decision == "관심 낮춤":
        conn.execute("UPDATE watchlist_entries SET low_priority = 1 WHERE id = ?", (entry_id,))
    db.log(conn, "reviews", rid, "create", f"{LOG_PREFIX}: {decision} · {e['name']} ({row['state']}, 마지막 기록 {row['days']}일 전)", entry_id,
           {"decision": decision, "state": row["state"], "days": row["days"], "answers": a, "before": before, "close_reason": close_reason,
            "premise": row["premise"]})
    if decision == "관심 종료":
        api._close_entry(conn, e, close_reason)
    return {"review_id": rid, "decision": decision, "state": row["state"], "review_on": a["review_on"] if decision != "관심 종료" else None,
            "close_reason": close_reason, "conclusion": conclusion}


@api.route("DELETE", r"/watch-review/decisions/(\d+)")
def undo(conn, review_id, query, body):
    r = db.row(conn.execute("SELECT * FROM reviews WHERE id = ?", (review_id,)))
    if not r:
        raise api.NotFound("판단을 찾을 수 없습니다")
    log = db.row(conn.execute("SELECT * FROM activity_log WHERE entity = 'reviews' AND entity_id = ? AND action = 'create' AND summary LIKE ? ORDER BY id DESC LIMIT 1",
                              (review_id, LOG_PREFIX + ": %")))
    if not log:
        raise ValueError("관심 점검으로 남긴 판단이 아닙니다")
    eid = r["watchlist_entry_id"]
    last = conn.execute("SELECT MAX(id) FROM reviews WHERE watchlist_entry_id = ?", (eid,)).fetchone()[0]
    if last != review_id:
        raise ValueError("그 뒤에 쓴 판단이 있어 되돌릴 수 없습니다")
    if not api._within_window(r["created_at"]):
        raise ValueError(f"{api.EDIT_WINDOW_HOURS}시간이 지났습니다. 새 판단을 기록하세요")
    import json
    detail = json.loads(log["detail"] or "{}")
    e = api._entry(conn, eid)
    if detail.get("decision") == "관심 종료" and e["status"] == "해제":
        api._undo_close(conn, e, "관심 점검 되돌리기")
    elif detail.get("decision") == "관심 낮춤":
        conn.execute("UPDATE watchlist_entries SET low_priority = ? WHERE id = ?", (detail.get("before", {}).get("low_priority", 0), eid))
    conn.execute("DELETE FROM review_evidence WHERE review_id = ?", (review_id,))
    conn.execute("DELETE FROM reviews WHERE id = ?", (review_id,))
    conn.execute("UPDATE activity_log SET summary = summary || ' (되돌림)' WHERE id = ?", (log["id"],))
    db.log(conn, "reviews", review_id, "delete", f"관심 점검 되돌리기: {detail.get('decision')} · {e['name']}", eid, {"before": dict(r), "reason": "되돌리기"})
    return {"ok": True, "entry_id": eid, "decision": detail.get("decision")}


def todo_item(conn, rows=None):
    rows = rows if rows is not None else items(conn)
    p = pending(rows)
    if not p:
        return None
    c = counts_of(p)
    size = batch(conn)["n"]
    n, k = len(p), min(size, len(p))
    return dict(key=f"watch:{n}", group="정리", entry_id=p[0]["entry_id"], kind="판단", score=-4.8, owner="journal", link=api.todo_link("journal", "watch"),
                title=f"관심 점검 {k}종목" + (f" (전체 {n})" if n > k else ""),
                desc=(f"전제 깨짐 {c[PREMISE]} · " if c[PREMISE] else "") + f"이유 없음 {c['이유 없음']} · 오래 안 봄 {c['오래 안 봄']}. "
                     + ("전제 깨짐 종목부터 보세요." if c[PREMISE] else "계획 기한이 가까운 종목부터 보세요." if p[0]["rank"] == 1 else "오래된 종목부터 보세요."),
                total=n, entry_ids=[x["entry_id"] for x in p[:size]])


def _wrap_todos():
    orig = getattr(api, "_todo_items_before_watch", None) or api._todo_items

    def with_watch(conn):
        rows = items(conn)
        targets = {x["entry_id"] for x in rows if x["state"] in TARGET_STATES}
        out = [t for t in orig(conn) if not (t["key"].startswith("ev:") and t.get("entry_id") in targets)]
        t = todo_item(conn, rows)
        if t:
            out.append(t)
        return sorted(out, key=lambda t: t["score"])

    api._todo_items_before_watch = orig
    api._todo_items = with_watch


_wrap_todos()
