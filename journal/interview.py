import hashlib
import json
import sqlite3
from datetime import date, datetime, timedelta

from journal import addbuy, api, db, evcheck, memos, pastask, plancheck, planpolicy, stoploss, tidy, tradereason, watchreview

EPS = 1e-9
ACTIVE = ("진행", "확인")
LIMIT_KEY, HOLD_KEY = "interview_limit", "interview_hold_days"
LIMITS, HOLD_DAYS = (3, 5, 8), (3, 7, 14)
SNOOZE = "iv:"
SNOOZE_DAYS = (1, 3, 7)
LABEL = {"risk": "위험 확인", "reason": "매매 이유", "event": "바뀐 사실", "plan": "계획 기한", "retro": "복기", "review": "보유 점검", "watch": "관심 점검", "free": "자유 기록"}
PRIORITY = {"risk": 0, "reason": 1, "event": 1, "plan": 2, "retro": 2, "review": 2, "watch": 3, "free": 9}
LEVEL = {0: "위험 우선", 1: "우선 확인", 2: "정기 확인", 3: "정기 확인", 9: "자유 기록"}
SELL_PENDING = ("정리 예정", "줄이기 예정")
SKIP, UNKNOWN, TEXT = "skip", "unknown", "text"
TEXT_MAX = 500


def _n(v, cur="KRW"):
    if v is None:
        return "모름"
    return f"{v:,.0f}원" if cur == "KRW" else f"${v:,.2f}" if cur == "USD" else f"{v:,.2f} {cur}"


def _q(v):
    return f"{v:,.4f}".rstrip("0").rstrip(".")


def _md(d):
    return f"{int(d[5:7])}/{int(d[8:10])}" if d else ""


def plan_text(p, cur):
    if not p:
        return None
    parts = []
    if p["entry_low"] is not None or p["entry_high"] is not None:
        parts.append("진입 " + "~".join(_n(p[k], cur) if p[k] is not None else "" for k in ("entry_low", "entry_high")))
    parts += [f"{w} {_n(p[k], cur)}" for k, w in (("stop_price", "손절"), ("target_price", "목표")) if p[k] is not None]
    parts += [p[k] for k in ("invalidation_rule", "exit_rule") if p[k]]
    if p["valid_until"]:
        parts.append(f"기한 {_md(p['valid_until'])}")
    return " · ".join(parts) or f"계획 v{p['version']} ({p['status']})"


def facts(conn, ids):
    ids = list(dict.fromkeys(i for i in ids if i))
    if not ids:
        return {}
    q = ",".join("?" * len(ids))
    rows = db.rows(conn.execute(
        f"""SELECT w.id, w.instrument_id, w.reason, w.stage, w.mode, w.status, w.low_priority, w.opened_at, i.name, i.code, i.market, i.currency
            FROM watchlist_entries w JOIN instruments i ON i.id = w.instrument_id WHERE w.id IN ({q})""", ids))
    trades = api._group(db.rows(conn.execute(f"SELECT * FROM trades WHERE watchlist_entry_id IN ({q})", ids)), "watchlist_entry_id")
    reviews = stoploss._latest_reviews(conn, ids)
    keyf = stoploss.key_facts(conn, ids)
    plans = {}
    for p in db.rows(conn.execute(f"SELECT * FROM plan_versions WHERE watchlist_entry_id IN ({q}) AND status IN ('초안', '유효', '보류') ORDER BY version", ids)):
        plans[p["watchlist_entry_id"]] = p
    out = {}
    rates = {c: plancheck._rate(conn, c) for c in {e["currency"] for e in rows}}
    for e in rows:
        bars = conn.execute("SELECT date, close FROM price_bars WHERE instrument_id = ? AND close IS NOT NULL ORDER BY date DESC LIMIT 2", (e["instrument_id"],)).fetchall()
        pos = api._position(trades.get(e["id"], []), conn)
        rv, p = reviews.get(e["id"]), plans.get(e["id"])
        price = bars[0]["close"] if bars else None
        why = None if tidy.is_placeholder(e["reason"]) or e["reason"] == tidy.UNKNOWN_REASON else e["reason"]
        out[e["id"]] = {
            "entry_id": e["id"], "instrument_id": e["instrument_id"], "name": e["name"], "code": e["code"], "market": e["market"], "currency": e["currency"], "stage": e["stage"], "mode": e["mode"],
            "active": e["status"] == "활성", "price": price, "price_on": bars[0]["date"] if bars else None,
            "change_pct": (bars[0]["close"] / bars[1]["close"] - 1) * 100 if len(bars) > 1 and bars[1]["close"] else None,
            "qty": pos["quantity"], "avg": pos["avg_cost"], "pnl_pct": (price / pos["avg_cost"] - 1) * 100 if price is not None and pos["avg_cost"] else None,
            "value": price * pos["quantity"] if price is not None and pos["quantity"] > EPS else None,
            "pnl": (price - pos["avg_cost"]) * pos["quantity"] if price is not None and pos["avg_cost"] and pos["quantity"] > EPS else None,
            "krw_rate": rates[e["currency"]],
            "thesis": rv["thesis"] if rv else why, "thesis_on": rv["created_at"][:10] if rv else e["opened_at"][:10] if why else None,
            "review_id": rv["id"] if rv else None, "review_on": rv["review_on"] if rv else None, "next_action": rv["next_action"] if rv else None,
            "condition": (keyf.get(e["id"]) or {}).get("text"), "plan_id": p["id"] if p else None, "plan": plan_text(p, e["currency"]),
            "plan_until": p["valid_until"] if p else None, "broken_at": p["broken_at"] if p else None}
    return out


def _done(conn):
    return {r[0]: r[1][:10] for r in conn.execute("SELECT trigger_key, MAX(finished_at) FROM interview_sessions WHERE status = '완료' GROUP BY trigger_key")}


def settings(conn):
    def num(key, choices, default):
        v = api.get_setting(conn, key)
        return int(v) if v.isdigit() and int(v) in choices else default
    return {"limit": num(LIMIT_KEY, LIMITS, 5), "hold_days": num(HOLD_KEY, HOLD_DAYS, 7), "watch_days": watchreview.days_setting(conn), "past": pastask.enabled(conn)}


def _risk_cards(conn):
    rows, _ = stoploss._rows(conn, stoploss.rule(conn))
    out = []
    for r in rows:
        if r["status"] not in stoploss.OVER + SELL_PENDING:
            continue
        ln, pend = r["line"], r["status"] in SELL_PENDING
        trigger = {"넘음": "손절 기준 아래로 내려갔어요", "유보 만료": "유보한 기한이 지났어요", "근거 훼손": "산 근거가 깨졌다고 표시했어요"}.get(r["status"], "팔기로 했고 매도 기록이 없어요")
        detail = " · ".join(x for x in ((f"기준 {_n(ln['price'], r['cur'])}" if ln else None), f"지금 {_n(r['price'], r['cur'])}" if r["price"] is not None else None,
                                        (f"{r['days_over']}거래일째" if r["days_over"] else None)) if x)
        out.append({"key": f"risk:{r['id']}", "kind": "risk", "entry_id": r["id"], "trigger": trigger, "detail": detail, "source": f"손절 점검 · 상태 {r['status']}",
                    "score": r["pnl_krw"] or 0, "pending_sell": pend, "status": r["status"]})
    return out


def _reason_cards(conn):
    out, open_ = [], {r[0] for r in conn.execute("SELECT trigger_key FROM interview_sessions WHERE kind = 'reason' AND status IN ('진행', '확인')")}
    for g, st in tradereason.queue(conn):
        if st == "need" and (not pastask.is_old(g["date"]) or f"reason:{g['key']}" in open_):
            out.append({"key": f"reason:{g['key']}", "kind": "reason", "entry_id": g["entry_id"], "trigger": f"{_md(g['date'])} {g['kind']}의 이유가 없어요",
                        "detail": f"{_q(g['qty'])}주 · {_n(g['price'], g['currency'])}", "source": f"매매 기록 · {g['account'] or '계좌 미지정'}", "score": -date.fromisoformat(g["date"]).toordinal(), "sub": g["kind"]})
    return out


def _event_cards(conn, done):
    out = []
    for r in evcheck.changed(conn)["items"]:
        parts = [f"{k} {r[k]}" for k in ("공시", "단서", "이슈", "이벤트") if r.get(k)]
        out.append({"key": f"event:{r['entry_id']}:{r['latest']}:{r['open']}", "kind": "event", "entry_id": r["entry_id"], "trigger": f"마지막 판단 뒤 {r['open']}건이 바뀌었어요",
                    "detail": " · ".join(parts), "source": f"전제 점검 · 최근 {_md(r['latest'])}", "score": (0 if r["held"] else 1000000) - date.fromisoformat(r["latest"]).toordinal()})
    return out


def _plan_cards(conn, today):
    out = []
    for p in planpolicy._live_plans(conn):
        if p["valid_until"] and p["valid_until"] < today:
            out.append({"key": f"plan:{p['id']}:{p['valid_until']}", "kind": "plan", "entry_id": p["watchlist_entry_id"], "trigger": f"계획 기한이 {_md(p['valid_until'])}에 지났어요",
                        "detail": plan_text(p, p["currency"]), "source": f"계획 v{p['version']}", "score": date.fromisoformat(p["valid_until"]).toordinal()})
    return out


def _todo_cards(conn):
    checked = {r[0] for r in conn.execute("SELECT key FROM todo_done")} | {r[0] for r in conn.execute("SELECT key FROM todo_snooze WHERE until > ?", (date.today().isoformat(),))}
    out = []
    open_ = {r[0] for r in conn.execute("SELECT trigger_key FROM interview_sessions WHERE status IN ('진행', '확인')")}
    retros = pastask.retro_missing(conn)
    for t in api._todo_items(conn):
        if t["key"] in checked:
            continue
        if t["key"].startswith("retro:"):
            no = next((x["no"] for x in retros.get(t["entry_id"], []) if not pastask.is_old(x["closed_on"]) or f"retro:{t['entry_id']}:{x['no']}" in open_), None)
            if no is None:
                continue
            out.append({"key": f"retro:{t['entry_id']}:{no}", "kind": "retro", "entry_id": t["entry_id"], "trigger": f"{no}회차를 모두 팔았어요", "detail": "맞은 것과 틀린 것을 한 줄로 남기세요",
                        "source": "매매 회차", "score": 0, "episode_no": no})
        elif t["key"].startswith("due:r"):
            out.append({"key": f"review:{t['entry_id']}:{t['key'][4:]}", "kind": "review", "entry_id": t["entry_id"], "trigger": "다시 보기로 한 날이에요", "detail": t["desc"], "source": "판단 재검토일",
                        "score": -1000 + t["score"], "todo_key": t["key"]})
    return out


def _periodic_cards(conn, held, seen_on, hold_days, today):
    out = []
    cut = (date.fromisoformat(today) - timedelta(days=hold_days)).isoformat()
    for eid, (last_mark, mode) in held.items():
        last = max(last_mark, seen_on.get(eid, ""))
        if mode == "적립식" or last > cut:
            continue
        n = (date.fromisoformat(today) - date.fromisoformat(last)).days
        out.append({"key": f"review:{eid}:{last}", "kind": "review", "entry_id": eid, "trigger": f"{n}일 동안 점검하지 않았어요",
                    "detail": "산 이유가 지금도 맞는지 확인하세요", "source": f"보유 점검 · {hold_days}일마다", "score": -n})
    return out


def _watch_cards(conn, seen_on, watch_days, today):
    out = []
    open_ = {r[0] for r in conn.execute("SELECT trigger_key FROM interview_sessions WHERE status IN ('진행', '확인')")}
    for r in watchreview.items(conn):
        last = seen_on.get(r["entry_id"])
        if r["state"] not in watchreview.TARGET_STATES or r["decided"] or (last and (date.fromisoformat(today) - date.fromisoformat(last)).days <= r["limit"]):
            continue
        key = f"watch:{r['entry_id']}:{r['last_on']}:{r['state'].replace(' ', '')}"
        if pastask.old_watch(r) and key not in open_:
            continue
        out.append({"key": key, "kind": "watch", "entry_id": r["entry_id"],
                    "trigger": {"이유 없음": "관심 이유가 없어요", "오래 안 봄": f"{r['days']}일 동안 기록이 없어요"}.get(r["state"], "지켜보던 전제가 깨졌어요"),
                    "detail": r["waiting"] or "계속 볼지 정하세요", "source": f"관심 점검 · {r['state']}", "score": r["rank"] * 100000 - r["days"]})
    return out


def cards(conn, today=None):
    today = today or date.today().isoformat()
    cfg, done = settings(conn), _done(conn)
    seen_on = {r[0]: r[1][:10] for r in conn.execute("""SELECT watchlist_entry_id, MAX(finished_at) FROM interview_sessions
                                                        WHERE status = '완료' AND watchlist_entry_id IS NOT NULL AND kind IN ('review', 'watch', 'event', 'risk') GROUP BY 1""")}
    held = {r[0]: (r[2], r[1]) for r in conn.execute(
        """SELECT w.id, w.mode, COALESCE((SELECT MAX(substr(created_at, 1, 10)) FROM reviews r WHERE r.watchlist_entry_id = w.id), substr(w.opened_at, 1, 10)) FROM watchlist_entries w
           WHERE w.status = '활성' AND w.stage = '보유'""")}
    out = _risk_cards(conn) + _reason_cards(conn) + _event_cards(conn, done) + _plan_cards(conn, today)
    out += _todo_cards(conn)
    due = {c["entry_id"] for c in out if c["kind"] == "review"}
    out += _periodic_cards(conn, {k: v for k, v in held.items() if k not in due}, seen_on, cfg["hold_days"], today)
    out += _watch_cards(conn, seen_on, cfg["watch_days"], today)
    out = [c for c in out if c["kind"] == "risk" or c["key"] not in done]
    out.sort(key=lambda c: (PRIORITY[c["kind"]], c["score"]))
    snoozed = {r[0][len(SNOOZE):]: r[1] for r in conn.execute("SELECT key, until FROM todo_snooze WHERE key LIKE ? AND until > ?", (SNOOZE + "%", today))}
    open_s = {r[0]: r[1] for r in conn.execute("SELECT trigger_key, id FROM interview_sessions WHERE status IN ('진행', '확인')")}
    f = facts(conn, [c["entry_id"] for c in out])
    for c in out:
        c.update({"fact": f.get(c["entry_id"]), "label": LABEL[c["kind"]], "priority": PRIORITY[c["kind"]], "level": LEVEL[PRIORITY[c["kind"]]],
                  "snoozed_until": snoozed.get(c["key"]), "session_id": open_s.get(c["key"]), "answered_on": done.get(c["key"]) if c["kind"] == "risk" else None})
        c.pop("score")
    return [c for c in out if c["fact"]]


def deck(cs, limit, finished_today):
    out, seen = [], set()
    for c in cs:
        if c["kind"] == "risk" or c["snoozed_until"] or c["entry_id"] in seen:
            continue
        seen.add(c["entry_id"])
        out.append(c["key"])
    return out[:max(0, limit - finished_today)]


@api.route("GET", r"/interview/today")
def today_view(conn, query, body):
    with api.memo(conn):
        cs, past = cards(conn), pastask.pending(conn)
    cfg, today = settings(conn), date.today().isoformat()
    fin = db.rows(conn.execute("SELECT kind, resolution FROM interview_sessions WHERE status = '완료' AND substr(finished_at, 1, 10) = ?", (today,)))
    n = sum(r["kind"] not in ("risk", "free") for r in fin)
    risks = [c for c in cs if c["kind"] == "risk"]
    free = db.row(conn.execute("SELECT id FROM interview_sessions WHERE kind = 'free' AND status IN ('진행', '확인') ORDER BY id DESC LIMIT 1"))
    moves = {"candidates": 0, "waiting": 0}
    try:
        from journal import transfers
        moves = {"candidates": len(transfers.candidates(conn)), "waiting": conn.execute("SELECT COUNT(*) FROM stock_transfers WHERE status = '확인 필요'").fetchone()[0]}
    except (ValueError, KeyError):
        pass
    return {"today": today, "preset": db.active_preset(), "settings": cfg, "cards": cs, "deck": deck(cs, cfg["limit"], n), "finished_today": n, "answered_today": len(fin),
            "counts": {"risk": sum(not c["pending_sell"] for c in risks), "pending_sell": sum(c["pending_sell"] for c in risks), "all": len(cs) - len(risks),
                       "snoozed": sum(bool(c["snoozed_until"]) for c in cs)}, "past": bool(past), "start": pastask.start(conn, past), "free_session": free["id"] if free else None, "transfers": moves}


def _opt(*pairs):
    return [{"value": p[0], "label": p[1] if len(p) > 1 else p[0]} for p in pairs]


def _ask(code, text, options=(), free=False, required=False, placeholder="", num=False):
    return {"code": code, "text": text, "options": list(options), "free": free or num, "required": required, "num": num, "placeholder": placeholder or ("숫자로 적으세요" if num else "한 줄로 적으세요")}


def _val(a, code):
    x = a.get(code)
    return None if not x or x["value"] in (SKIP, UNKNOWN) else x["value"]


def _txt(a, *codes):
    return " · ".join(a[c]["text"] for c in codes if c in a and a[c]["text"]) or None


def _stopped(a, code):
    return code in a and a[code]["value"] in (SKIP, UNKNOWN)


def _missing(a, code):
    return code not in a


def next_question(kind, ctx, a):
    return {"risk": _q_risk, "reason": _q_reason, "event": _q_event, "plan": _q_plan, "retro": _q_retro, "review": _q_review, "watch": _q_watch, "free": _q_free}[kind](ctx, a)


def _q_risk(c, a):
    f = c["fact"]
    if _missing(a, "THESIS"):
        return _ask("THESIS", "처음 산 이유가 아직 맞나요?", _opt(("맞다",), ("틀렸다",)))
    if _missing(a, "BUYNOW"):
        return _ask("BUYNOW", "이 돈이 지금 현금이라면, 이 종목을 이 가격에 사겠어요?", _opt(("산다",), ("안 산다",)))
    if _missing(a, "DECISION"):
        return _ask("DECISION", "어떻게 하기로 했나요?", _opt(("정리", "모두 팔 거예요"), ("줄이기", "일부를 팔 거예요"), ("유보", "조건과 기한을 정하고 둘게요")), required=True)
    d = _val(a, "DECISION")
    if d == "줄이기" and _missing(a, "QTY"):
        whole = f["qty"] == int(f["qty"])
        cut = [(int(f["qty"] // k), w) for k, w in ((2, "절반"), (3, "3분의 1"))] if whole else []
        return _ask("QTY", f"몇 주를 줄이나요? 지금 {_q(f['qty'])}주예요.", _opt(*[(str(q), f"{w} · {q:,}주") for q, w in cut if q > 0]), num=True, required=True)
    if d == "유보":
        if _missing(a, "WHY"):
            return _ask("WHY", f"지금 두는 이유는 무엇인가요? {stoploss.WAIVER_REASON_MIN}자 이상 적으세요.", free=True, required=True)
        if _val(a, "WHY") and _missing(a, "TRIGGER"):
            return _ask("TRIGGER", "어떤 가격이나 사건이 오면 다시 보나요?", free=True, required=True)
        if _val(a, "TRIGGER") and _missing(a, "DAYS"):
            return _ask("DAYS", "언제까지 두나요?", _opt(("7", "7일"), ("14", "14일"), ("30", "30일")), required=True)
    return None


def _q_reason(c, a):
    if _missing(a, "REASON"):
        verb = "샀" if c["trade"]["side"] == "매수" else "팔았"
        return _ask("REASON", f"{_md(c['trade']['date'])}에 왜 {verb}나요?", _opt(*[(r, "다른 이유" if r == "기타" else r) for r in c["reasons"]]), required=True)
    r = _val(a, "REASON")
    if r and _missing(a, "NOTE") and not a["REASON"]["text"]:
        return _ask("NOTE", "이유를 한 줄로 적으세요." if r == "기타" else "그때 본 숫자나 사실이 있나요?", free=True, required=r == "기타")
    if r and c["trade"]["kind"] == "추가 매수" and _missing(a, "EVIDENCE"):
        return _ask("EVIDENCE", "처음 살 때와 비교해 근거는 어땠나요?", _opt(*[(x,) for x in addbuy.EVIDENCE_STATES]))
    return None


def _q_event(c, a):
    if _missing(a, "STANCE"):
        return _ask("STANCE", f"이것이 내 가설을 어떻게 바꾸나요?\n\n[{c['change']['kind']}] {c['change']['title']}", _opt(("지지", "뒷받침해요"), ("반박", "약하게 해요"), ("불명확", "아직 판단할 수 없어요"), ("관계없음", "관계없어요")), required=True)
    s = _val(a, "STANCE")
    if s in ("지지", "반박", "불명확"):
        if _missing(a, "SEEN") and not a["STANCE"]["text"]:
            return _ask("SEEN", "무엇을 확인했나요? 숫자나 사실을 적으세요.", free=True)
        if s != "불명확" and _missing(a, "CHANGE"):
            opts = [("그대로", "판단은 그대로예요"), ("바뀜", "판단을 새로 적을게요")]
            if s == "반박" and c["fact"]["qty"] > EPS and c["fact"]["plan_id"]:
                opts.append(("깨짐", "산 근거가 깨졌어요"))
            return _ask("CHANGE", "내 판단도 바뀌었나요?", _opt(*opts))
        if _val(a, "CHANGE") == "바뀜":
            return _q_new_view(c, a)
    return None


def _q_new_view(c, a):
    if _missing(a, "THESIS") and not (a.get("CHANGE") or {}).get("text"):
        return _ask("THESIS", "지금의 가설을 한 줄로 적으세요.", free=True, required=True)
    if _stopped(a, "THESIS"):
        return None
    if _missing(a, "CONCLUSION"):
        return _ask("CONCLUSION", "지금 결론은 무엇인가요?", _opt(*_conclusions(c["fact"])), required=True)
    if _val(a, "CONCLUSION") and _missing(a, "WHEN"):
        return _ask("WHEN", "언제 다시 볼까요?", _opt(("7", "7일 뒤"), ("14", "14일 뒤"), ("30", "30일 뒤"), ("0", "날짜 없이")))
    return None


def _conclusions(f):
    if f["stage"] == "보유":
        return [("보유", "계속 가지고 있어요"), ("축소", "줄이는 쪽이에요"), ("청산", "파는 쪽이에요"), ("판단 보류", "더 확인할게요")]
    return [("조사 중", "더 조사할게요"), ("판단 보류", "아직 정하지 않을게요"), ("조건 대기", "조건을 기다릴게요")]


PLAN_CHANGE = {"stop_price": "손절가", "target_price": "목표가", "entry_high": "진입 상한"}


def _q_plan(c, a):
    if _missing(a, "PLAN"):
        return _ask("PLAN", "이 계획을 어떻게 할까요?", _opt(("연장", "그대로 두고 기한만 늘려요"), ("변경", "가격을 바꿔요"), ("끝", "계획을 끝내요")), required=True)
    p = _val(a, "PLAN")
    if p == "변경":
        if _missing(a, "FIELD"):
            return _ask("FIELD", "무엇을 바꾸나요?", _opt(*PLAN_CHANGE.items()), required=True)
        if _val(a, "FIELD") and _missing(a, "PRICE"):
            return _ask("PRICE", f"새 {PLAN_CHANGE[_val(a, 'FIELD')]}는 얼마인가요?", num=True, required=True)
    if p in ("변경", "끝") and not _stopped(a, "FIELD") and not _stopped(a, "PRICE") and _missing(a, "WHY"):
        return _ask("WHY", "왜 바꾸나요?" if p == "변경" else "왜 끝내나요?", free=True, required=p == "변경")
    if p == "연장" or (p == "변경" and _val(a, "WHY")):
        if _missing(a, "DAYS"):
            return _ask("DAYS", "기한을 언제까지로 할까요?", _opt(("14", "14일 뒤"), ("30", "30일 뒤"), ("90", "90일 뒤")), required=True)
    return None


def _q_retro(c, a):
    if _missing(a, "RESULT"):
        return _ask("RESULT", "산 이유(가설)는 맞았나요?", _opt(("맞음",), ("틀림",), ("판단 불가", "아직 알 수 없어요")), required=True)
    if _val(a, "RESULT") and _missing(a, "KEPT"):
        return _ask("KEPT", "계획을 지켰나요?", _opt(("지킴",), ("일부", "일부만 지킴"), ("안 지킴",)), required=True)
    if _val(a, "KEPT") and _missing(a, "CAUSE"):
        return _ask("CAUSE", "결과를 만든 것은 무엇인가요?", _opt(("판단", "내 판단"), ("운",), ("둘 다",), ("모름", "모르겠어요")), required=True)
    if _val(a, "CAUSE") and _missing(a, "LESSON"):
        return _ask("LESSON", "배운 것을 한 줄로 적으세요.", free=True, required=True)
    if _val(a, "LESSON") and _missing(a, "RULE"):
        return _ask("RULE", "다음에 지킬 규칙이 있나요?", free=True)
    return None


def _q_review(c, a):
    if _missing(a, "CHANGE"):
        return _ask("CHANGE", "지난번 판단 뒤로 달라진 것이 있나요?", _opt(("없음", "달라진 것이 없어요"), ("강해짐", "가설이 강해졌어요"), ("약해짐", "가설이 약해졌어요"), ("틀림", "가설이 틀렸어요")), required=True)
    return _q_new_view(c, a) if _val(a, "CHANGE") not in (None, "없음") else None


def _q_watch(c, a):
    if _missing(a, "STILL"):
        return _ask("STILL", "관심을 가진 이유가 아직 맞나요?", _opt(("아직 맞다",), ("바뀌었다",), ("기억 안 남", "기억나지 않아요")))
    if _missing(a, "DECISION"):
        opts = [("계속 본다", "계속 볼게요"), ("관심 낮춤", "가끔만 볼게요"), ("관심 종료", "그만 볼게요")]
        return _ask("DECISION", "계속 볼까요?", _opt(*[o for o in opts if o[0] != "관심 낮춤" or not c.get("low")]), required=True)
    d = _val(a, "DECISION")
    if d in ("계속 본다", "관심 낮춤") and _missing(a, "WAIT"):
        return _ask("WAIT", "무엇을 기다리나요?", _opt(*[(w,) for w in watchreview.WAITING]))
    if d in ("계속 본다", "관심 낮춤") and _missing(a, "WHEN"):
        return _ask("WHEN", "언제 다시 볼까요?", _opt(*[(w,) for w in watchreview.REVIEW_IN]))
    if d == "관심 종료" and _missing(a, "WHY"):
        return _ask("WHY", "왜 그만 보나요?", free=True)
    return None


def _q_free(c, a):
    if _missing(a, "NOTE"):
        return _ask("NOTE", "무엇을 남길까요? 생각나는 대로 적으세요.", free=True, required=True)
    if _val(a, "NOTE") and _missing(a, "KIND"):
        return _ask("KIND", "어떤 기록인가요?", _opt(("아이디어",), ("반성",), ("궁금한 것",)))
    return None


def _p(key, title, text, target, apply, warn=None):
    return {"key": key, "title": title, "text": text, "target": target, "apply": apply, "warn": warn}


def _in(days):
    return (date.today() + timedelta(days=int(days))).isoformat() if days and int(days) else None


def _review_row(c, a, default, links=()):
    concl = _val(a, "CONCLUSION")
    text = _txt(a, "CHANGE", "THESIS") or default
    if not concl or not text:
        return None
    on = _in(_val(a, "WHEN"))
    label = dict(_conclusions(c["fact"])).get(concl, concl)
    note = "의향이에요. 매도한 기록은 만들지 않아요." if concl in ("축소", "청산") else None

    def go(conn, made):
        body = {"thesis": text, "conclusion": concl, "review_on": on, "next_action": _txt(a, "CONCLUSION", "WHEN"),
                "links": [{"evidence_id": made[k], "stance": s} for k, s in links if k in made]}
        return api.create_review(conn, c["fact"]["entry_id"], {}, body)["id"]
    return _p("review", "새 판단", f"{text}\n결론: {label}" + (f" · 다시 볼 날 {on}" if on else ""), "reviews", go, note)


def build(kind, ctx, a):
    rows, res, note = {"risk": _p_risk, "reason": _p_reason, "event": _p_event, "plan": _p_plan, "retro": _p_retro, "review": _p_review, "watch": _p_watch, "free": _p_free}[kind](ctx, a)
    return [r for r in rows if r], res, note


def _p_risk(c, a):
    f, d = c["fact"], _val(a, "DECISION")
    keep = "위험은 그대로 남아 있어요."
    base = {"thesis_still": _val(a, "THESIS"), "would_buy_now": _val(a, "BUYNOW"), "answers": {k: v["label"] for k, v in a.items()}}
    said = _txt(a, "THESIS", "BUYNOW", "DECISION")

    def go(extra):
        return lambda conn, made: stoploss.stop_decision(conn, f["entry_id"], {}, {**base, "decision": d, **({"thesis": said} if said and d != "유보" else {}), **extra})["review_id"]
    if d == "정리":
        return [_p("decision", "정리하기로 함", said or "모두 팔기로 했어요.", "reviews", go({}), "팔겠다는 의향이에요. 매도 기록이 들어올 때까지 위험 카드가 남아요.")], "위험 남음", keep
    if d == "줄이기" and _val(a, "QTY"):
        q = float(_val(a, "QTY"))
        return [_p("decision", f"{_q(q)}주 줄이기로 함", said or f"{_q(q)}주를 팔기로 했어요.", "reviews", go({"qty": q}), "팔겠다는 의향이에요. 매도 기록이 들어올 때까지 위험 카드가 남아요.")], "위험 남음", keep
    if d == "유보" and _val(a, "DAYS"):
        w = {"reason": a["WHY"]["text"], "trigger": a["TRIGGER"]["text"], "days": int(_val(a, "DAYS"))}
        return [_p("decision", f"{_in(w['days'])}까지 유보", f"두는 이유: {w['reason']}\n다시 볼 조건: {w['trigger']}", "reviews · stop_waivers", go({"waiver": w}))], "유보", "기한이 지나면 위험 카드가 다시 나와요."
    return [], "위험 남음", "결정하지 않았어요. 답만 남기고 위험은 그대로 둬요."


def _p_reason(c, a):
    r, t = _val(a, "REASON"), c["trade"]
    if (a.get("REASON") or {}).get("value") == UNKNOWN:
        return [_p("reason", "기억나지 않음", "이 매매는 다시 묻지 않아요.", "trades", lambda conn, made: tradereason.save(conn, {}, {"keys": [t["key"]], "state": "기억 안 남"})["token"])], "저장", None
    text = _txt(a, "REASON", "NOTE")
    if not r or (r == "기타" and not text):
        return [], "부분 확인", "이유가 없어서 답만 남겨요. 매매 기록은 그대로예요."
    ev = _val(a, "EVIDENCE")

    def go(conn, made):
        tok = tradereason.save(conn, {}, {"keys": [t["key"]], "state": "적음", "reason": r, "text": text})["token"]
        if ev:
            conn.executemany("UPDATE trades SET add_evidence = ? WHERE id = ?", [(ev, i) for i in t["trade_ids"]])
        return tok
    return [_p("reason", f"{t['kind']} 이유", r + (f" · {text}" if text else "") + (f"\n근거 상태: {ev}" if ev else ""), "trades", go)], "저장", "수량과 가격은 바꾸지 않아요."


def _p_event(c, a):
    s, ch, f = _val(a, "STANCE"), c["change"], c["fact"]
    if s == "관계없음":
        return [_p("mark", "관계없음으로 표시", ch["title"], "evidence_check_marks", lambda conn, made: evcheck.add_mark(conn, f["entry_id"], {}, {"ref": ch["ref"]})["ref"])], "저장", None
    if not s:
        return [], "부분 확인", "판단하지 않았어요. 답만 남겨요."
    seen = _txt(a, "STANCE", "SEEN")
    view = {"지지": "가설을 뒷받침함", "반박": "가설을 약하게 함", "불명확": "아직 판단할 수 없음"}[s]

    def add(conn, made):
        body = {"type": ch.get("ev_type") or "기타", "observation": ch.get("obs") or ch["title"], "interpretation": f"{view}" + (f": {seen}" if seen else ""), "as_of": ch["date"], "change_ref": ch["ref"],
                "instrument_issue_id": ch.get("instrument_issue_id")}
        if ch.get("source"):
            body["new_source"] = ch["source"]
        return api.create_evidence(conn, f["entry_id"], {}, body)["id"]
    rows = [_p("evidence", "근거", f"{ch['title']}\n{view}" + (f": {seen}" if seen else ""), "evidence", add)]
    chg = _val(a, "CHANGE")
    if chg == "바뀜":
        rows.append(_review_row(c, a, None, links=(("evidence", s),)))
    if chg == "깨짐":
        rows.append(_p("broken", "계획에 근거 훼손 표시", seen or ch["title"], "plan_versions", lambda conn, made: planpolicy.mark_broken(conn, f["plan_id"], {}, {"note": seen or ch["title"]})["id"], "위험 확인 카드로 이어져요."))
    return rows, "저장", None


def _p_plan(c, a):
    p, pid, f = _val(a, "PLAN"), c["fact"]["plan_id"], c["fact"]
    days = _val(a, "DAYS")
    if p == "연장" and days:
        return [_p("plan", "계획 기한 연장", f"{f['plan']}\n새 기한 {_in(days)}", "plan_versions", lambda conn, made: planpolicy.extend_plan(conn, pid, {}, {"days": int(days)})["id"])], "저장", None
    if p == "끝":
        why = _txt(a, "PLAN", "WHY") or "기한이 지나서 끝냄"
        return [_p("plan", "계획 종료", why, "plan_versions", lambda conn, made: (api.end_plan(conn, pid, {}, {"reason": why}), pid)[1])], "저장", None
    if p == "변경" and days and _val(a, "PRICE"):
        field, price, why = _val(a, "FIELD"), float(_val(a, "PRICE")), a["WHY"]["text"]

        def go(conn, made):
            old = db.row(conn.execute("SELECT * FROM plan_versions WHERE id = ?", (pid,)))
            return api.create_plan(conn, f["entry_id"], {}, {**{k: old[k] for k in api.PLAN_FIELDS}, field: price, "valid_until": _in(days), "change_reason": why})["id"]
        return [_p("plan", "계획 새 버전", f"{PLAN_CHANGE[field]} {_n(price, f['currency'])} · 기한 {_in(days)}\n바꾸는 이유: {why}", "plan_versions", go, "앞 버전은 그대로 남아요.")], "저장", None
    return [], "부분 확인", "계획은 그대로예요. 답만 남겨요."


def _p_retro(c, a):
    if not _val(a, "LESSON"):
        return [], "부분 확인", "배운 것이 없으면 복기를 저장하지 않아요. 답만 남겨요."
    body = {"episode_no": c["episode_no"], "thesis_result": _val(a, "RESULT"), "plan_kept": _val(a, "KEPT"), "cause": _val(a, "CAUSE"), "lesson": a["LESSON"]["text"], "next_rule": _txt(a, "RULE")}
    return [_p("retro", f"{c['episode_no']}회차 복기", f"가설 {body['thesis_result']} · 계획 {body['plan_kept']} · 원인 {body['cause']}\n{body['lesson']}" + (f"\n다음 규칙: {body['next_rule']}" if body["next_rule"] else ""),
               "retrospectives", lambda conn, made: api.create_retro(conn, c["fact"]["entry_id"], {}, body)["id"])], "저장", None


def _p_review(c, a):
    v = _val(a, "CHANGE")
    if v == "없음":
        return [], "변화 없음", "판단과 계획은 그대로예요. 점검한 날만 남겨요."
    if not v:
        return [], "부분 확인", "판단은 그대로예요. 답만 남겨요."
    row = _review_row(c, a, None)
    return [row], "저장" if row else "부분 확인", None if row else "새 가설이나 결론이 없어서 답만 남겨요."


def _p_watch(c, a):
    d, f = _val(a, "DECISION"), c["fact"]
    if not d:
        return [], "부분 확인", "관심 등록은 그대로예요. 답만 남겨요."
    still, wait, when = (a.get("STILL") or {}).get("value"), _val(a, "WAIT"), _val(a, "WHEN")
    still = still if still in watchreview.THESIS_STILL else None
    why = _txt(a, "STILL", "DECISION")
    if d == "계속 본다" and still in ("아직 맞다", None) and not wait and not when and not why:
        return [], "변화 없음", "계속 봐요. 새 판단은 만들지 않고 점검한 날만 남겨요."
    body = {"decision": d, "thesis_still": still, "waiting": wait, "waiting_text": _txt(a, "WAIT", "WHEN"), "review_in": when, "close_reason": _txt(a, "DECISION", "WHY")}
    if why:
        body["thesis"] = why
    text = " · ".join(x for x in (why, f"기다리는 것: {wait}" if wait else None, f"다시 볼 때: {when}" if when else None, body["close_reason"] if d == "관심 종료" else None) if x)
    return [_p("watch", d, text or {"관심 종료": "관심 목록에서 빠져요."}.get(d, "점검한 결과를 남겨요."), "reviews" + (" · watchlist_entries" if d != "계속 본다" else ""),
               lambda conn, made: watchreview.decide(conn, f["entry_id"], {}, body)["review_id"], "기록은 지우지 않아요." if d == "관심 종료" else None)], "저장", None


def _p_free(c, a):
    if not _val(a, "NOTE"):
        return [], "부분 확인", "적은 글이 없어요."
    kind = _val(a, "KIND") or "아이디어"
    return [_p("memo", f"메모 · {kind}", a["NOTE"]["text"], "quick_memos", lambda conn, made: memos.create_memo(conn, {}, {"kind": kind, "text": a["NOTE"]["text"]})["id"])], "저장", None


def _base_hash(conn, kind, ctx):
    eid = (ctx.get("fact") or {}).get("entry_id")
    base = [kind]
    if eid:
        f = facts(conn, [eid]).get(eid)
        base += [f[k] for k in ("review_id", "plan_id", "plan", "broken_at", "qty", "stage", "active")] if f else ["없음"]
    if kind == "reason":
        t = ctx["trade"]["trade_ids"]
        base += [tuple(r) for r in conn.execute(f"SELECT id, side, traded_on, price, quantity, reason_state, buy_reason, add_reason, sell_reason FROM trades WHERE id IN ({','.join('?' * len(t))}) ORDER BY id", t)]
    if kind == "risk":
        base += [tuple(r) for r in conn.execute("SELECT id, until FROM stop_waivers WHERE watchlist_entry_id = ? AND ended_at IS NULL", (eid,))]
    if kind == "retro":
        base.append(conn.execute("SELECT COUNT(*) FROM retrospectives WHERE watchlist_entry_id = ?", (eid,)).fetchone()[0])
    return hashlib.sha256(json.dumps(base, ensure_ascii=False, default=str).encode()).hexdigest()[:16]


def _context(conn, card):
    ctx = {k: card.get(k) for k in ("key", "kind", "entry_id", "trigger", "detail", "source", "fact", "episode_no", "todo_key", "status")}
    eid = card.get("entry_id")
    if card["kind"] == "reason":
        key = card["key"][len("reason:"):]
        g = next((g for g, _ in tradereason.queue(conn, entry_id=eid) if g["key"] == key), None)
        if not g:
            raise api.NotFound("이미 이유를 적은 매매예요")
        ctx["trade"] = {k: g[k] for k in ("key", "date", "side", "kind", "qty", "price", "trade_ids", "account")}
        ctx["reasons"] = list(tradereason.REASONS[g["kind"]])
    if card["kind"] == "event":
        open_ = [x for x in evcheck.evidence_check(conn, eid, {}, {})["changes"] if not x["state"]]
        if not open_:
            raise api.NotFound("이미 확인한 내용이에요")
        ctx["change"], ctx["more"] = open_[0], len(open_) - 1
    if card["kind"] == "watch":
        ctx["low"] = bool(conn.execute("SELECT low_priority FROM watchlist_entries WHERE id = ?", (eid,)).fetchone()[0])
    return ctx


def _session(conn, sid):
    s = db.row(conn.execute("SELECT * FROM interview_sessions WHERE id = ?", (sid,)))
    if not s:
        raise api.NotFound("점검 기록이 없어요")
    s["context"] = json.loads(s["context"])
    return s


def _turns(conn, sid, all_=False):
    return db.rows(conn.execute(f"SELECT id, code, question, value, label, text, withdrawn, created_at FROM interview_turns WHERE session_id = ? {'' if all_ else 'AND withdrawn = 0'} ORDER BY id", (sid,)))


def view(conn, sid):
    s = _session(conn, sid)
    turns = _turns(conn, sid)
    a = {t["code"]: t for t in turns}
    out = {"id": s["id"], "key": s["trigger_key"], "kind": s["kind"], "label": LABEL[s["kind"]], "title": s["title"], "entry_id": s["watchlist_entry_id"], "status": s["status"], "resolution": s["resolution"],
           "context": s["context"], "hash": s["context_hash"], "started_at": s["started_at"], "finished_at": s["finished_at"], "turns": turns, "question": None, "proposals": [], "note": None}
    if s["status"] in ("완료", "취소"):
        out["proposals"] = [{"key": p["key"], "title": p["title"], "text": p["body"], "target": p["target"], "status": p["status"], "ref_id": p["ref_id"], "error": p["error"]}
                            for p in db.rows(conn.execute("SELECT * FROM interview_proposals WHERE session_id = ? AND status <> '실패' ORDER BY id", (sid,)))]
        return out
    q = None if s["status"] == "확인" else next_question(s["kind"], s["context"], a)
    out["question"] = q and {k: q[k] for k in ("code", "text", "options", "free", "required", "num", "placeholder")}
    if q is None:
        rows, res, note = build(s["kind"], s["context"], a)
        out["proposals"] = [{k: r[k] for k in ("key", "title", "text", "target", "warn")} for r in rows]
        out["resolution"], out["note"] = res, note
    return out


def _find_card(conn, key):
    with api.memo(conn):
        return next((c for c in cards(conn) if c["key"] == key), None)


@api.route("POST", r"/interview/sessions")
def start(conn, query, body):
    if body.get("free"):
        r = conn.execute("SELECT id FROM interview_sessions WHERE kind = 'free' AND status IN ('진행', '확인') ORDER BY id DESC LIMIT 1").fetchone()
        if r:
            return view(conn, r[0])
        key = "free:" + datetime.now().strftime("%Y%m%d%H%M%S%f")
        card = {"key": key, "kind": "free", "entry_id": None, "trigger": "생각을 남겨요", "detail": "", "source": "직접 시작", "fact": None}
    else:
        key = api._text(body, "key", limit=300)
        if not key:
            eid = api._entry(conn, int(api._num(body, "entry_id") or 0))["id"]
            key = f"self:{eid}"
        r = conn.execute("SELECT id FROM interview_sessions WHERE trigger_key = ? AND status IN ('진행', '확인')", (key,)).fetchone()
        if r:
            return view(conn, r[0])
        if key.startswith("self:"):
            f = facts(conn, [int(key[5:])]).get(int(key[5:])) if key[5:].isdigit() else None
            if not f or not f["active"]:
                raise ValueError("관심 등록 중인 종목만 점검할 수 있어요")
            card = {"key": key, "kind": "review", "entry_id": f["entry_id"], "trigger": "직접 연 점검이에요", "detail": "", "source": "직접 시작", "fact": f}
        else:
            card = _find_card(conn, key)
            if not card:
                raise api.NotFound("이미 처리했거나 내용이 바뀐 카드예요. 목록을 새로 고치세요")
    ctx = _context(conn, card)
    conn.execute("INSERT OR IGNORE INTO interview_sessions (trigger_key, kind, watchlist_entry_id, title, status, context, context_hash) VALUES (?, ?, ?, ?, '진행', ?, ?)",
                 (key, card["kind"], card["entry_id"], (card["fact"] or {}).get("name") or "자유 기록", json.dumps(ctx, ensure_ascii=False), _base_hash(conn, card["kind"], ctx)))
    conn.execute("DELETE FROM todo_snooze WHERE key = ?", (SNOOZE + key,))
    return view(conn, conn.execute("SELECT id FROM interview_sessions WHERE trigger_key = ? AND status IN ('진행', '확인')", (key,)).fetchone()[0])


@api.route("GET", r"/interview/sessions/(\d+)")
def get_session(conn, sid, query, body):
    return view(conn, sid)


def _open(conn, sid):
    s = _session(conn, sid)
    if s["status"] not in ACTIVE:
        raise ValueError("이미 끝난 점검이에요")
    return s


@api.route("POST", r"/interview/sessions/(\d+)/answer")
def answer(conn, sid, query, body):
    s = _open(conn, sid)
    a = {t["code"]: t for t in _turns(conn, sid)}
    q = next_question(s["kind"], s["context"], a) if s["status"] == "진행" else None
    if not q or body.get("code") != q["code"]:
        raise api.Rejected("다른 화면에서 이미 답했어요", session=view(conn, sid))
    value, text = api._text(body, "value", limit=100), api._text(body, "text", limit=TEXT_MAX)
    opts = {o["value"]: o["label"] for o in q["options"]}
    if value in opts:
        label = opts[value]
    elif value in (SKIP, UNKNOWN):
        label = "건너뛰기" if value == SKIP else "잘 모르겠어요"
    elif value and value != TEXT:
        raise ValueError("보기 중에서 고르세요")
    elif not text:
        raise ValueError("답을 고르거나 적으세요")
    elif not q["free"]:
        raise api.Rejected("적은 글에 맞는 보기도 고르세요", need_choice=True)
    elif q["num"]:
        n = api._num({"답": text}, "답")
        if n is None or n <= 0:
            raise ValueError("0보다 큰 숫자를 적으세요")
        if q["code"] == "QTY" and n > s["context"]["fact"]["qty"] + EPS:
            raise ValueError(f"보유 {_q(s['context']['fact']['qty'])}주보다 많아요")
        value, label, text = repr(n), f"{n:,.10g}", None
    else:
        value, label = TEXT, text
    if q["code"] == "WHY" and s["kind"] == "risk" and value == TEXT and len(text) < stoploss.WAIVER_REASON_MIN:
        raise ValueError(f"이유를 {stoploss.WAIVER_REASON_MIN}자 이상 적으세요. 지금 {len(text)}자예요")
    conn.execute("INSERT INTO interview_turns (session_id, code, question, value, label, text) VALUES (?, ?, ?, ?, ?, ?)", (sid, q["code"], q["text"], value, label, text))
    return view(conn, sid)


@api.route("POST", r"/interview/sessions/(\d+)/back")
def back(conn, sid, query, body):
    s = _open(conn, sid)
    if s["status"] == "확인" and next_question(s["kind"], s["context"], {t["code"]: t for t in _turns(conn, sid)}):
        conn.execute("UPDATE interview_sessions SET status = '진행' WHERE id = ?", (sid,))
        return view(conn, sid)
    conn.execute("UPDATE interview_turns SET withdrawn = 1 WHERE id = (SELECT MAX(id) FROM interview_turns WHERE session_id = ? AND withdrawn = 0)", (sid,))
    conn.execute("UPDATE interview_sessions SET status = '진행' WHERE id = ?", (sid,))
    return view(conn, sid)


@api.route("POST", r"/interview/sessions/(\d+)/finish")
def finish_now(conn, sid, query, body):
    _open(conn, sid)
    conn.execute("UPDATE interview_sessions SET status = '확인' WHERE id = ?", (sid,))
    return view(conn, sid)


@api.route("POST", r"/interview/sessions/(\d+)/cancel")
def cancel(conn, sid, query, body):
    _open(conn, sid)
    conn.execute("UPDATE interview_sessions SET status = '취소', finished_at = datetime('now', 'localtime') WHERE id = ?", (sid,))
    return {"ok": True}


@api.route("POST", r"/interview/sessions/(\d+)/commit")
def commit(conn, sid, query, body):
    s = _session(conn, sid)
    if s["status"] == "완료":
        return {**view(conn, sid), "saved": True, "again": True}
    if s["status"] == "취소":
        raise ValueError("취소한 점검이에요")
    got = conn.execute("UPDATE interview_sessions SET status = '완료', finished_at = datetime('now', 'localtime') WHERE id = ? AND status IN ('진행', '확인')", (sid,)).rowcount
    if not got:
        return {**view(conn, sid), "saved": True, "again": True}
    a = {t["code"]: t for t in _turns(conn, sid)}
    if s["status"] == "진행" and next_question(s["kind"], s["context"], a):
        raise ValueError("아직 답하지 않은 질문이 있어요")
    now = _base_hash(conn, s["kind"], s["context"])
    if now != (body.get("hash") or s["context_hash"]):
        eid = s["watchlist_entry_id"]
        raise api.Rejected("답하는 동안 기록이 바뀌었어요. 지금 값을 보고 다시 저장하세요", stale=True, hash=now, fact=facts(conn, [eid]).get(eid) if eid else None)
    rows, res, _ = build(s["kind"], s["context"], a)
    exclude = set(body.get("exclude") or [])
    if exclude - {r["key"] for r in rows}:
        raise ValueError("없는 제안이에요")
    made, log = {}, []
    conn.execute("SAVEPOINT interview")
    try:
        for r in rows:
            if r["key"] in exclude:
                log.append((r, "뺌", None))
                continue
            made[r["key"]] = r["apply"](conn, made)
            log.append((r, "저장", made[r["key"]]))
    except (ValueError, LookupError, sqlite3.IntegrityError) as e:
        conn.execute("ROLLBACK TO interview")
        conn.execute("RELEASE interview")
        msg = "이미 있는 기록과 겹쳐요" if isinstance(e, sqlite3.IntegrityError) else str(e) or "저장할 기록을 찾지 못했어요"
        conn.execute("UPDATE interview_sessions SET status = '확인', finished_at = NULL WHERE id = ?", (sid,))
        conn.execute("INSERT INTO interview_proposals (session_id, key, title, body, target, status, error) VALUES (?, ?, ?, ?, ?, '실패', ?)", (sid, r["key"], r["title"], r["text"], r["target"], msg))
        return {**view(conn, sid), "saved": False, "error": msg}
    conn.execute("RELEASE interview")
    conn.executemany("INSERT INTO interview_proposals (session_id, key, title, body, target, status, ref_id) VALUES (?, ?, ?, ?, ?, ?, ?)",
                     [(sid, r["key"], r["title"], r["text"], r["target"], st, str(ref) if ref is not None else None) for r, st, ref in log])
    if rows and not made:
        res = "위험 남음" if s["kind"] == "risk" else "부분 확인"
    if s["context"].get("todo_key") and res == "변화 없음":
        conn.execute("INSERT OR IGNORE INTO todo_done (key, watchlist_entry_id) VALUES (?, ?)", (s["context"]["todo_key"], s["watchlist_entry_id"]))
    conn.execute("UPDATE interview_sessions SET resolution = ? WHERE id = ?", (res, sid))
    db.log(conn, "interview_sessions", sid, "create", f"투자 점검: {LABEL[s['kind']]} · {s['title']} · {res}", s["watchlist_entry_id"])
    return {**view(conn, sid), "saved": True, "past": pastask.offer(conn, s["kind"], s["watchlist_entry_id"])}


@api.route("POST", r"/interview/snooze")
def snooze(conn, query, body):
    key, days = api._text(body, "key", True, 300), body.get("days")
    if days == 0:
        conn.execute("DELETE FROM todo_snooze WHERE key = ?", (SNOOZE + key,))
        return {"ok": True, "until": None}
    if days not in SNOOZE_DAYS:
        raise ValueError(f"{' · '.join(map(str, SNOOZE_DAYS))}일 중에서 고르세요")
    if key.split(":")[0] not in PRIORITY:
        raise ValueError("미룰 카드가 아니에요")
    until = _in(days)
    conn.execute("""INSERT INTO todo_snooze (key, until) VALUES (?, ?) ON CONFLICT(key) DO UPDATE SET until = excluded.until, snoozed_at = datetime('now', 'localtime')""", (SNOOZE + key, until))
    return {"ok": True, "until": until}


@api.route("POST", r"/interview/settings")
def save_settings(conn, query, body):
    for name, key, choices in (("limit", LIMIT_KEY, LIMITS), ("hold_days", HOLD_KEY, HOLD_DAYS)):
        if name in body:
            if body[name] not in choices:
                raise ValueError(f"{' · '.join(map(str, choices))} 중에서 고르세요")
            conn.execute("INSERT INTO settings (key, value, updated_at) VALUES (?, ?, datetime('now', 'localtime')) ON CONFLICT(key) DO UPDATE SET value = excluded.value, updated_at = excluded.updated_at", (key, str(body[name])))
    if "past" in body:
        pastask.save_enabled(conn, body["past"])
    if "watch_days" in body:
        watchreview.save_days(conn, {}, {"days": body["watch_days"]})
    return settings(conn)


PAGE = 30


def _q1(query, k, default=None):
    return (query.get(k) or [default])[0]


@api.route("GET", r"/interview/history")
def history(conn, query, body):
    w, args = "status = '완료'", []
    if _q1(query, "q"):
        w, args = w + " AND title LIKE ?", [f"%{_q1(query, 'q').strip()}%"]
    total = conn.execute(f"SELECT COUNT(*) FROM interview_sessions WHERE {w}", args).fetchone()[0]
    if (_q1(query, "before") or "").isdigit():
        w, args = w + " AND id < ?", args + [int(_q1(query, "before"))]
    rows = db.rows(conn.execute(f"SELECT id, kind, title, watchlist_entry_id AS entry_id, resolution, finished_at FROM interview_sessions WHERE {w} ORDER BY id DESC LIMIT ?", (*args, PAGE + 1)))
    for r in rows:
        r["label"] = LABEL[r["kind"]]
    return {"items": rows[:PAGE], "more": len(rows) > PAGE, "total": total}


@api.route("GET", r"/interview/entries")
def entries(conn, query, body):
    q = f"%{(_q1(query, 'q') or '').strip()}%"
    rows = db.rows(conn.execute("""SELECT w.id AS entry_id, i.name, i.code, w.stage, w.status, (SELECT MAX(at) FROM activity_log a WHERE a.watchlist_entry_id = w.id) AS last_at
                                   FROM watchlist_entries w JOIN instruments i ON i.id = w.instrument_id WHERE i.name LIKE ? OR i.code LIKE ?
                                   ORDER BY w.stage = '보유' DESC, last_at DESC, w.id DESC LIMIT 51""", (q, q)))
    return {"items": rows[:50], "more": len(rows) > 50}


@api.route("GET", r"/interview/memory/(\d+)")
def memory(conn, eid, query, body):
    f = facts(conn, [eid]).get(eid)
    if not f:
        raise api.NotFound("종목이 없어요")
    cur, items = f["currency"], []

    def add(kind, at, title, text, **kw):
        items.append({"kind": kind, "at": at, "title": title, "text": text or "", **kw})
    e = db.row(conn.execute("SELECT * FROM watchlist_entries WHERE id = ?", (eid,)))
    add("관심", e["opened_at"], "관심 등록", e["reason"])
    for r in db.rows(conn.execute("SELECT * FROM evidence WHERE watchlist_entry_id = ?", (eid,))):
        add("근거", r["as_of"] if r["as_of"] < r["created_at"][:10] else r["created_at"], f"근거 · {r['type']}", "\n".join(x for x in (r["observation"], r["interpretation"]) if x))
    for r in db.rows(conn.execute("SELECT * FROM reviews WHERE watchlist_entry_id = ?", (eid,))):
        add("판단", r["created_at"], f"판단 · {r['conclusion']}", "\n".join(x for x in (r["thesis"], r["next_action"]) if x))
    for r in db.rows(conn.execute("SELECT * FROM plan_versions WHERE watchlist_entry_id = ?", (eid,))):
        add("계획", r["created_at"], f"계획 v{r['version']} · {r['status']}", "\n".join(x for x in (plan_text(r, cur), r["change_reason"]) if x))
    for r in db.rows(conn.execute("SELECT * FROM trades WHERE watchlist_entry_id = ?", (eid,))):
        why = " · ".join(x for x in (r["buy_reason"] or r["add_reason"] or r["sell_reason"], r["reason_text"]) if x)
        if why and r["reason_at"] and pastask.is_old(r["traded_on"], r["reason_at"][:10]):
            why += f" (나중에 적음 · {r['reason_at'][:10].replace('-', '.')})"
        add("매매", r["traded_on"], f"{r['side']} {_q(r['quantity'])}주 · {_n(r['price'], cur)}", "\n".join(x for x in (r["account"], why) if x))
    for r in db.rows(conn.execute("SELECT * FROM stock_transfers WHERE instrument_id = ? AND status IN ('진행', '완료')", (f["instrument_id"],))):
        add("이체", r["in_on"] or r["out_on"], f"주식 이체 {_q(r['quantity'])}주 · {r['status']}", f"{r['from_account']} → {r['to_account']}")
    for r in db.rows(conn.execute("SELECT * FROM retrospectives WHERE watchlist_entry_id = ?", (eid,))):
        add("복기", r["created_at"], f"복기 · 가설 {r['thesis_result']}", r["lesson"])
    for r in db.rows(conn.execute("SELECT * FROM interview_sessions WHERE watchlist_entry_id = ? AND status = '완료'", (eid,))):
        add("점검", r["finished_at"], f"{LABEL[r['kind']]} · {r['resolution']}", "", session_id=r["id"])
    for x in pastask.notes(conn, eid):
        add("메모", x["at"], x["title"], x["text"])
    order = {"점검": 1}
    items.sort(key=lambda x: (x["at"], order.get(x["kind"], 0)), reverse=True)
    off = int(_q1(query, "offset") or 0)
    names = {r[0]: r[1] for r in conn.execute("SELECT key, name FROM accounts")}
    for x in items[off:off + PAGE]:
        if x["kind"] in ("매매", "이체"):
            for k, v in names.items():
                x["text"] = x["text"].replace(k, v)
    return {"fact": f, "items": items[off:off + PAGE], "total": len(items), "more": len(items) > off + PAGE}
