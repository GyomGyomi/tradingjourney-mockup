import json
import random
from datetime import date, datetime, timedelta

from journal import api, db, stoploss, tidy, tradereason, watchreview

CHANCE = 0.45
AFTER = ("reason", "event", "retro")
AFTER_FIX = AFTER + ("review", "watch", "plan")
OFF_KEY, ROLL_KEY = "interview_past_off", "interview_past_roll"
BATCH = 10
EPS = 1e-6
KEY = "past:"
YET_DAYS, START_DAYS = 30, 7
FIX = ("missing", "short")
RANK = ("trade", "why", "cond", "stop", "target", "watch", "retro")
GROUPS = {"보유": ("why", "cond", "stop", "target"), "관심": ("watch",), "매매": ("trade",), "복기": ("retro",)}
TARGET_REASON = "지난 기록 질문에서 목표가만 적음"
FIELDS = ("key", "entry_id", "name", "currency", "date", "side", "kind", "first_of_entry", "qty", "price", "amount", "pnl", "pnl_pct", "account")


def is_old(day, today=None):
    return (date.fromisoformat(today or date.today().isoformat()) - date.fromisoformat(day)).days > tradereason.OLD_DAYS


def enabled(conn):
    return api.get_setting(conn, OFF_KEY) != "1"


def _set(conn, key, value):
    conn.execute("INSERT INTO settings (key, value, updated_at) VALUES (?, ?, datetime('now', 'localtime')) ON CONFLICT(key) DO UPDATE SET value = excluded.value, updated_at = excluded.updated_at", (key, value))


def save_enabled(conn, on):
    if not isinstance(on, bool):
        raise ValueError("past는 true · false로 보내세요")
    _set(conn, OFF_KEY, "" if on else "1")


def _asked(conn):
    out = {r[0]: False for r in conn.execute("SELECT key FROM todo_snooze WHERE key LIKE ? AND until > ?", (KEY + "%", date.today().isoformat()))}
    out.update({r[0]: True for r in conn.execute("SELECT key FROM todo_done WHERE key LIKE ?", (KEY + "%",))})
    return out


def _q(v):
    return f"{v:,.4f}".rstrip("0").rstrip(".") + "주"


def _day(d):
    return d[:10].replace("-", ".")


def _long(d):
    return f"{int(d[:4])}년 {int(d[5:7])}월 {int(d[8:10])}일"


def _item(type_, key, entry_id, name, currency, sub, lead, ask, facts, **kw):
    return {"type": type_, "key": KEY + key, "entry_id": entry_id, "name": name, "currency": currency, "sub": sub, "lead": lead, "ask": ask, "facts": facts,
            "choices": [], "save": None, "yet": None, "hint": "", "file": False, "num": False, "steps": None, **kw}


MOVED = {"value": "다른 계좌에서 옮겼어요", "label": "다른 계좌에서 옮겼어요"}


def _missing(conn):
    from journal import transfers
    got = {}
    try:
        for c in transfers.candidates(conn):
            if c["kind"] == "기록 없음":
                got[c["instrument_id"] or c["code"]] = c
    except (ValueError, KeyError):
        pass
    rows = db.rows(conn.execute(
        """SELECT w.id, w.instrument_id, w.stage, w.status, i.name, i.currency, (SELECT COUNT(*) FROM trades t WHERE t.watchlist_entry_id = w.id) AS n
           FROM watchlist_entries w JOIN instruments i ON i.id = w.instrument_id ORDER BY w.status = '활성', w.id"""))
    entry = {r["instrument_id"]: r for r in rows}
    out = []

    def add(key, r, name, cur, facts):
        out.append(_item("missing", key, r and r["id"], name, cur, "빠진 거래내역", "가지고 계신데 산 기록이 모자라요." if r and r["n"] else "가지고 계신데 매매 기록이 없어요.",
                         "거래내역이 빠진 것 같아요. 어떻게 가지게 되셨는지 여쭤봐도 될까요?", facts, file=True, hint="언제쯤 사셨는지 기억나면 먼저 적어 주세요 (예: 2025년 3월쯤)",
                         choices=[{"value": "직접 샀어요", "label": "직접 샀어요"}, MOVED, {"value": "공모주나 무상으로 받았어요", "label": "공모주 · 무상으로 받았어요"}]))
    for k, c in got.items():
        r = entry.get(c["instrument_id"])
        add(f"missing:b{c['code']}:{c['quantity']:g}", r, c["name"] or c["code"], c["currency"],
            [["잔고에만 있는 수량", _q(c["quantity"])], ["잔고를 받은 날", _day(c["as_of"]) if c["as_of"] else "모름"], ["매매 기록", f"{r['n']}건" if r else "없음"]])
    for r in rows:
        if r["status"] == "활성" and r["stage"] == "보유" and not r["n"] and r["instrument_id"] not in got:
            add(f"missing:{r['id']}", r, r["name"], r["currency"], [["단계", "보유"], ["매매 기록", "없음"]])
    return out


def _short(conn):
    by, splits, out = {}, api._splits(conn), {}
    for t in db.rows(conn.execute(
            """SELECT t.*, w.instrument_id, w.status, i.name, i.currency FROM trades t JOIN watchlist_entries w ON w.id = t.watchlist_entry_id
               JOIN instruments i ON i.id = w.instrument_id ORDER BY t.traded_on, t.id""")):
        by.setdefault(t["instrument_id"], []).append(t)
    for iid, ts in by.items():
        held = low = 0.0
        first = None
        for t, u in api.order_trades(ts, api._unit_trades(ts, splits.get(iid))):
            held += u["quantity"] * (1 if t["side"] == "매수" else -1)
            if held < low - EPS:
                low, first = held, first or t
        if first is None:
            continue
        units = api._unit_trades(ts, splits.get(iid))
        bought, sold = (sum(u["quantity"] for u in units if u["side"] == s) for s in ("매수", "매도"))
        what = f"{_long(first['traded_on'])}에 파신 기록이 있는데, 산 기록이 " + ("없어요." if bought <= EPS else f"{_q(-low)} 모자라요.")
        out[iid] = _item("short", f"short:{iid}:{-low:g}", first["watchlist_entry_id"], first["name"], first["currency"], "산 기록 확인", what,
                         f"{what}\n언제 사셨는지 기억나세요? 가격도 기억나면 같이 적어 주세요.",
                         [["산 수량", _q(bought) if bought > EPS else "없음"], ["판 수량", _q(sold)], ["모자란 수량", _q(-low)], ["처음 모자란 날", _day(first["traded_on"])]],
                         file=True, save="적은 내용 저장", hint="예: 2025년 3월쯤, 5만 원 정도에 샀어요",
                         choices=[MOVED, {"value": "분할이나 병합이 있었어요", "label": "분할 · 병합이 있었어요"}])
    return out


def _held_items(conn, first_buy):
    rows, _ = stoploss._rows(conn, stoploss.rule(conn))
    rule = {r[0] for r in conn.execute("SELECT watchlist_entry_id FROM plan_versions WHERE status IN ('초안', '유효', '보류') AND TRIM(COALESCE(invalidation_rule, '')) <> ''")}
    plans = {p["watchlist_entry_id"]: p for p in db.rows(conn.execute("SELECT * FROM plan_versions WHERE status IN ('초안', '유효', '보류') ORDER BY version"))}
    out = {}
    for r in rows:
        e, name, cur, its = r["id"], r["name"], r["cur"], []
        rv = r["last_review"]
        facts = [["보유 수량", _q(r["qty"])], ["평균단가", stoploss._px(r["avg"], cur)], ["종가", stoploss._px(r["price"], cur) if r["price"] is not None else "없음"]]
        if e not in first_buy and _no_reason(r["reason"]) and (not rv or rv["thesis"] == tidy.UNKNOWN_REASON):
            forgot = r["reason"] == tidy.UNKNOWN_REASON
            its.append(_item("why", f"why:{e}", e, name, cur, "들고 계신 이유", "들고 계신 이유가 비어 있어요.",
                             ("산 이유는 기억나지 않는다고 하셨어요.\n" if forgot else "") + "지금 이 주식을 들고 계신 이유가 있으세요? 한 줄이면 충분해요.", facts, save="적은 내용 저장", hint="예: 배당을 보고 오래 들고 가려고 해요"))
        if not r["key_fact"] and e not in rule and r["stage"] == "보유" and not r["decision"]:
            its.append(_item("cond", f"cond:{e}", e, name, cur, "생각을 바꿀 조건", "생각을 바꿀 조건이 비어 있어요.",
                             "어떤 일이 생기면 이 주식에 대한 생각을 바꾸실 것 같으세요?", facts, save="적은 내용 저장", yet="아직 정하지 않았어요", hint="예: 두 분기 이어서 매출이 줄면"))
        if not r["line"] and r["mode"] != "적립식" and not r["decision"]:
            its.append(_item("stop", f"stop:{e}", e, name, cur, "손절선", "손절선이 아직 없어요.",
                             "이 주식은 어느 가격 아래로 내려가면 다시 생각해 보실 건가요? 정해 두신 가격이 있으면 적어 주세요.", facts, save="이 가격으로 저장", yet="아직 정하지 않았어요",
                             choices=[{"value": "손절선을 두지 않아요", "label": "손절선을 두지 않아요"}], hint="가격만 적으세요", num=True, close=r["price"]))
        p = plans.get(e)
        if r["mode"] != "적립식" and not r["decision"] and not (p and (p["target_price"] is not None or p["broken_at"] or (p["valid_until"] or "9") < date.today().isoformat())):
            its.append(_item("target", f"target:{e}", e, name, cur, "목표가", "목표가가 아직 없어요.",
                             "이 주식은 어느 가격까지 오르면 팔지 생각해 보실 건가요? 정해 두신 가격이 있으면 적어 주세요.", facts, save="이 가격으로 저장", yet="아직 정하지 않았어요",
                             choices=[{"value": "목표가를 두지 않아요", "label": "목표가를 두지 않아요"}], hint="가격만 적으세요", num=True, close=r["price"]))
        if its:
            out[e] = its
    return out


def old_watch(row):
    return row["state"] == "이유 없음" and is_old(row["last_on"])


WAIT = {"key": "WAIT", "ask": "무엇을 기다리고 계세요?", "choices": [{"value": w, "label": w} for w in watchreview.WAITING], "hint": "덧붙일 말이 있으면 먼저 적고 고르세요"}


def _watch_items(conn):
    sold = {r[0]: r[1] for r in conn.execute("SELECT watchlist_entry_id, MAX(traded_on) FROM trades WHERE side = '매도' GROUP BY 1")}
    out = []
    for r in watchreview.items(conn):
        if not old_watch(r) or r["decided"]:
            continue
        e, on = r["entry_id"], sold.get(r["entry_id"])
        stop = {"value": "관심 종료", "label": "그만 볼게요", "end": True}
        if on:
            first = {"key": "DECISION", "ask": f"{_long(on)}에 모두 파셨고 관심 목록에 남아 있어요. 계속 지켜볼까요?", "hint": "눈여겨보는 이유가 있으면 먼저 적고 고르세요",
                     "choices": [{"value": "계속 본다", "label": "다시 살 생각이 있어요"}, {"value": "관심 낮춤", "label": "지켜만 볼게요"}, stop]}
        else:
            first = {"key": "WHY", "ask": f"{_long(r['opened_on'])}에 관심 목록에 넣으셨어요. 그때 무엇이 눈에 띄었나요?", "hint": "덧붙일 말이 있으면 먼저 적고 고르세요",
                     "choices": [*({"value": v, "label": v} for v in ("실적 · 성장", "싸 보임", "산업 · 테마", "뉴스 · 추천")), {"value": "기타", "label": "다른 이유", "need": True}, stop]}
        out.append(_item("watch", f"watch:{e}", e, r["name"], r["currency"], "관심 이유", "관심 이유가 비어 있어요.", first["ask"],
                         [["관심 등록", _day(r["opened_on"])], ["마지막 기록", f"{_day(r['last_on'])} · {r['last_kind']}"], ["매매", f"{r['trades']}건" if r["trades"] else "없음"]],
                         yet="아직 모르겠어요" if on else None, steps=[first, WAIT], date=r["last_on"]))
    return out


def retro_missing(conn):
    ids = "SELECT id FROM watchlist_entries WHERE status = '활성'"
    group = lambda t, o: api._group(db.rows(conn.execute(f"SELECT * FROM {t} WHERE watchlist_entry_id IN ({ids}) ORDER BY {o}")), "watchlist_entry_id")
    eps, trades, retros, start = group("episodes", "no"), group("trades", "traded_on, id"), group("retrospectives", "id"), api.get_setting(conn, "journal_start")
    mode = {r[0]: r[1] for r in conn.execute("SELECT id, mode FROM watchlist_entries WHERE status = '활성'")}
    out = {}
    for e, xs in eps.items():
        bought = {t["episode_id"] for t in trades.get(e, []) if t["side"] == "매수"}
        need = [x for x in api._episode_list(xs, trades.get(e, []), retros.get(e, []), mode[e], start, conn) if x["retro_needed"] and x["id"] in bought]
        if need:
            out[e] = need
    return out


def _retro_items(conn):
    said = {r[0] for r in conn.execute("SELECT key FROM todo_done WHERE key LIKE 'retro:%'")}
    info = {r["id"]: r for r in db.rows(conn.execute("SELECT w.id, w.reason, i.name, i.currency FROM watchlist_entries w JOIN instruments i ON i.id = w.instrument_id"))}
    why = {r[0]: r[1] for r in conn.execute("SELECT episode_id, buy_reason || COALESCE(' · ' || NULLIF(reason_text, ''), '') FROM trades WHERE side = '매수' AND COALESCE(buy_reason, '') <> '' ORDER BY traded_on DESC, id DESC")}
    planned = {}
    for r in conn.execute("SELECT watchlist_entry_id, MIN(substr(created_at, 1, 10)) FROM plan_versions GROUP BY 1"):
        planned[r[0]] = r[1]
    out = []
    for e, eps in retro_missing(conn).items():
        w = info[e]
        for x in eps:
            if not is_old(x["closed_on"]) or f"retro:{e}" in said:
                continue
            reason = w["reason"] if x["no"] == 1 and not _no_reason(w["reason"]) else why.get(x["id"])
            had = planned.get(e, "9") <= x["closed_on"]
            kept = [("지킴", "지켰어요"), ("일부", "일부만 지켰어요"), ("안 지킴", "안 지켰어요")]
            pick = lambda *ps: [{"value": v, "label": n} for v, n in ps]
            steps = [
                {"key": "RESULT", "ask": f"{_long(x['opened_on'])}에 사서 {_long(x['closed_on'])}에 모두 파셨어요." + (f"\n사신 이유는 '{reason[:80]}'였어요." if reason else "") + "\n처음 생각은 맞았나요?",
                 "choices": pick(("맞음", "맞았어요"), ("틀림", "틀렸어요"), ("판단 불가", "판단하기 어려워요"))},
                {"key": "KEPT", "ask": "계획은 지키셨나요?" if had else "살 때 정해 둔 계획이 있었나요?",
                 "choices": pick(*kept) if had else pick(("지킴", "있었고 지켰어요"), ("일부", "있었고 일부만 지켰어요"), ("안 지킴", "있었지만 안 지켰어요"), ("없음", "계획이 없었어요"))},
                {"key": "CAUSE", "ask": "결과를 만든 것은 무엇이었나요?", "choices": pick(("판단", "내 판단"), ("운", "운"), ("둘 다", "둘 다"), ("모름", "모르겠어요"))},
                {"key": "LESSON", "ask": "다음에 기억할 것을 한 줄로 적어 주시겠어요?", "choices": [], "save": "복기 저장", "hint": "예: 나눠서 팔면 덜 흔들린다"}]
            out.append(_item("retro", f"retro:{e}:{x['closed_on']}:{x['no']}", e, w["name"], w["currency"], "복기", "모두 파신 매매의 복기가 아직 없어요. 짧은 질문 네 개예요.", steps[0]["ask"],
                             [["처음 산 날", _day(x["opened_on"])], ["모두 판 날", _day(x["closed_on"])], ["매매", f"{x['n_trades']}건"]], steps=steps, date=x["closed_on"], episode_no=x["no"]))
    return out


def _no_reason(reason):
    return tidy.is_placeholder(reason) or (reason or "").strip() in ("", tidy.UNKNOWN_REASON)


def pending(conn, entry_id=None, recent=False):
    asked = _asked(conn)
    fix = _missing(conn)
    short = _short(conn)
    fix += short.values()
    broken = {iid for iid, x in short.items() if not asked.get(x["key"])}
    entries = {r[0]: (r[1], r[2]) for r in conn.execute("SELECT id, instrument_id, stage FROM watchlist_entries")}
    q = tradereason.queue(conn)
    gs = [{**g, "type": "trade"} for g, st in q if st == "need" and is_old(g["date"])]
    rest = _held_items(conn, {g["entry_id"] for g, _ in q if g["kind"] == "첫 매수"})
    newest = {}
    for g in gs:
        newest[g["entry_id"]] = max(newest.get(g["entry_id"], ""), g["date"])
    day_of = lambda d: -date.fromisoformat(d).toordinal() if d else 0

    def order(x):
        e, t = x["entry_id"], x["type"]
        core = t not in ("trade", "retro") or x.get("kind") == "첫 매수"
        rank = RANK.index(t)
        if recent:
            return (t != "trade", day_of(x.get("date")), e, rank, x["key"])
        return (e != entry_id, t == "retro", entries[e][1] != "보유", not core, *((day_of(newest.get(e) or (x["date"] if t == "watch" else None)), e, rank) if core else (day_of(x["date"]), 0, 0)), x["key"])
    items = sorted([x for x in gs + [y for v in rest.values() for y in v] + _watch_items(conn) + _retro_items(conn) if entries[x["entry_id"]][0] not in broken], key=order)
    fix.sort(key=lambda x: (x["entry_id"] != entry_id, x["type"] != "missing", x["name"]))
    return [x for x in fix + items if x["key"] not in asked]


def _light(x):
    return {"type": "trade", **{k: x[k] for k in FIELDS}} if x["type"] == "trade" else x


def offer(conn, kind, entry_id):
    today = date.today().isoformat()
    if kind not in AFTER_FIX or not enabled(conn) or api.get_setting(conn, ROLL_KEY).startswith(today):
        return None
    with api.memo(conn):
        xs = [x for x in pending(conn, entry_id) if kind in AFTER or x["type"] in FIX]
    if not xs:
        return None
    hit = random.random() < CHANCE
    _set(conn, ROLL_KEY, f"{today}:{int(hit)}")
    return _light(xs[0]) if hit else None


@api.route("GET", r"/interview/past")
def past(conn, query, body):
    raw = (query.get("entry") or [""])[0]
    group = (query.get("group") or [""])[0]
    if group and group not in GROUPS:
        raise ValueError(f"group은 {' · '.join(GROUPS)} 중 하나로 보내세요")
    with api.memo(conn):
        xs = pending(conn, int(raw) if raw.isdigit() else None, (query.get("order") or [""])[0] == "recent")
    have = {x["type"] for x in xs}
    groups = {k: bool(have & set(v)) for k, v in GROUPS.items()}
    xs = [x for x in xs if not group or x["type"] in GROUPS[group]]
    names = {r[0]: r[1] for r in conn.execute("SELECT key, name FROM accounts")}
    out = []
    for g in xs[:BATCH]:
        if g["type"] != "trade":
            out.append(g)
            continue
        same = [x["key"] for x in xs if x["type"] == "trade" and x["series"] == g["series"] and x["kind"] == g["kind"] and x["key"] != g["key"]]
        out.append({**_light(g), "account": names.get(g["account"], g["account"]), "reasons": list(tradereason.REASONS[g["kind"]]), "same": same})
    return {"items": out, "more": len(xs) > BATCH, "groups": groups}


def _snooze(conn, key, days):
    conn.execute("INSERT INTO todo_snooze (key, until) VALUES (?, ?) ON CONFLICT(key) DO UPDATE SET until = excluded.until, snoozed_at = datetime('now', 'localtime')",
                 (key, (date.today() + timedelta(days=days)).isoformat()))


def _done(conn, key, entry_id):
    conn.execute("INSERT OR IGNORE INTO todo_done (key, watchlist_entry_id) VALUES (?, ?)", (key, entry_id))


def _step_answers(x, body):
    got, out = body.get("answers"), {}
    if not isinstance(got, dict):
        raise ValueError("answers를 보내세요")
    for s in x["steps"]:
        a = got.get(s["key"])
        if not isinstance(a, dict):
            raise ValueError(f"{s['ask'].splitlines()[-1]} 답이 없어요")
        text = api._text(a, "text", limit=500) or None
        c = next((c for c in s["choices"] if c["value"] == a.get("value")), None)
        if s["choices"] and not c:
            raise ValueError(f"{s['ask'].splitlines()[-1]} 보기에서 고르세요")
        if (not c or c.get("need")) and len(text or "") < 2:
            raise ValueError("한 줄로 적고 다시 누르세요")
        out[s["key"]] = {"value": c and c["value"], "label": c and c["label"], "text": text}
        if c and c.get("end"):
            break
    return out


def _save_watch(conn, x, a):
    e, undo = x["entry_id"], {}
    first = a.get("WHY") or a["DECISION"]
    end = first["value"] == "관심 종료"
    wait = a.get("WAIT") or {}
    thesis = first["text"]
    if "WHY" in a and not end:
        thesis = first["text"] if first["value"] == "기타" else " · ".join(v for v in (first["value"], first["text"]) if v)
        w = conn.execute("SELECT reason FROM watchlist_entries WHERE id = ?", (e,)).fetchone()[0]
        undo["reason"] = [w, thesis]
        api.update_entry(conn, e, {}, {"reason": thesis})
    decision = first["value"] if "DECISION" in a else "관심 종료" if end else "계속 본다"
    if decision == "관심 낮춤" and conn.execute("SELECT low_priority FROM watchlist_entries WHERE id = ?", (e,)).fetchone()[0]:
        decision = "계속 본다"
    undo["watch"] = watchreview.decide(conn, e, {}, {"decision": decision, **({"thesis": thesis} if thesis and not end else {}), **({"close_reason": thesis} if thesis and end else {}),
                                                     "waiting": wait.get("value"), "waiting_text": wait.get("text")})["review_id"]
    return undo, " · ".join(v for v in (thesis, decision, wait.get("value") and f"기다리는 것: {wait['value']}") if v)


def _save_retro(conn, x, a):
    kept = a["KEPT"]["value"]
    r = api.create_retro(conn, x["entry_id"], {}, {"episode_no": x["episode_no"], "thesis_result": a["RESULT"]["value"], "plan_kept": "안 지킴" if kept == "없음" else kept,
                                                   "cause": a["CAUSE"]["value"], "lesson": a["LESSON"]["text"], "controllable": "살 때 정해 둔 계획이 없었음" if kept == "없음" else None})
    return {"retro": r["id"]}, a["LESSON"]["text"]


def _save_target(conn, entry_id, price):
    p = db.row(conn.execute("SELECT * FROM plan_versions WHERE watchlist_entry_id = ? AND status IN ('초안', '유효', '보류') ORDER BY version DESC LIMIT 1", (entry_id,)))
    body = {k: p[k] for k in api.PLAN_FIELDS} if p else {"status": "유효"}
    ln = stoploss._active_lines(conn).get(entry_id)
    if ln:
        band = [body.get(k) for k in ("entry_low", "entry_high") if body.get(k) is not None]
        copy = ln["source"] != "기본 규칙" and (not band or ln["price"] < min(band))
        body.update({"stop_price": ln["price"], "stop_kind": ln["kind"], "stop_trail_pct": ln["trail_pct"], "stop_basis": ln["basis"]} if copy else
                    {"stop_price": None, "stop_kind": None, "stop_trail_pct": None, "stop_basis": None})
    body.update(target_price=price, change_reason=TARGET_REASON)
    if api._num(body, "target_price") is None:
        raise ValueError("목표가를 적으세요")
    return api.create_plan(conn, entry_id, {}, body)["id"]


@api.route("POST", r"/interview/past")
def answer(conn, query, body):
    key, value = body.get("key"), body.get("value")
    x = next((x for x in pending(conn) if x["key"] == key and x["type"] != "trade"), None)
    if not x:
        raise ValueError("이미 답했거나 채워진 기록이에요")
    e, t = x["entry_id"], x["type"]
    allowed = {"later", "unknown", *(c["value"] for c in x["choices"]), *(["save"] if x["save"] or x["steps"] else []), *(["yet"] if x["yet"] else [])}
    if value not in allowed:
        raise ValueError(f"value는 {' · '.join(sorted(allowed))} 중 하나로 보내세요")
    text = api._text(body, "text", limit=500)
    undo = {}
    if value in ("later", "yet"):
        _snooze(conn, key, 1 if value == "later" else YET_DAYS)
    elif value == "save" and t == "watch":
        undo, text = _save_watch(conn, x, _step_answers(x, body))
    elif value == "save" and t == "retro":
        undo, text = _save_retro(conn, x, _step_answers(x, body))
    elif value == "save" and t == "target":
        undo = {"plan": _save_target(conn, e, text)}
    elif value == "save" and t == "stop":
        r = stoploss.set_stop(conn, e, {}, {"price": text})
        undo = {"line_id": r["line"]["id"], "prev_id": r.get("prev_id")}
    elif value == "save":
        if len(text or "") < 2:
            raise ValueError("한 줄로 적고 다시 누르세요")
        if t in ("why", "cond"):
            w = conn.execute("SELECT reason FROM watchlist_entries WHERE id = ?", (e,)).fetchone()[0]
            rv = stoploss._latest_reviews(conn, [e]).get(e)
            if t == "why":
                undo["reason"] = [w, text]
                api.update_entry(conn, e, {}, {"reason": text})
            if t == "cond" or rv:
                thesis = text if t == "why" else rv["thesis"] if rv else w if not _no_reason(w) else "생각을 바꿀 조건만 적음"
                undo["review"] = api.create_review(conn, e, {}, {"thesis": thesis, "conclusion": "보유", **({"discriminator": text} if t == "cond" else {})})["id"]
        else:
            _done(conn, key, e)
    else:
        _done(conn, key, e)
    label = {"later": "내일 다시", "yet": "아직 정하지 않음", "unknown": "기억나지 않음", "save": text}.get(value, value)
    note = label if value in ("save", "later", "yet") or not text else f"{label} · {text}"
    db.log(conn, "pastask", None, "answer", f"지난 기록 질문 · {x['sub']}: {x['name']} · {note[:100]}", e,
           {"type": t, "key": key, "value": value, "note": note, "sub": x["sub"], "undo": undo})
    return {"ok": True, "token": conn.execute("SELECT last_insert_rowid()").fetchone()[0]}


@api.route("POST", r"/interview/past/undo")
def undo(conn, query, body):
    token = api._num(body, "token")
    row = db.row(conn.execute("SELECT * FROM activity_log WHERE id = ? AND entity = 'pastask' AND action = 'answer'", (int(token),))) if token else None
    if not row:
        raise api.NotFound()
    d, e = json.loads(row["detail"]), row["watchlist_entry_id"]
    if d.get("undone"):
        raise ValueError("이미 되돌렸어요")
    if datetime.now() - datetime.fromisoformat(row["at"]) > timedelta(hours=tradereason.UNDO_HOURS):
        raise ValueError(f"{tradereason.UNDO_HOURS}시간이 지나 되돌릴 수 없어요")
    u = d["undo"]
    if "plan" in u:
        api.revert_plan(conn, u["plan"], {}, {})
    if "watch" in u:
        watchreview.undo(conn, u["watch"], {}, {})
    if "retro" in u:
        if conn.execute("DELETE FROM retrospectives WHERE id = ?", (u["retro"],)).rowcount != 1:
            raise ValueError("이미 지운 복기예요")
    if "line_id" in u:
        stoploss.undo_stop(conn, e, {}, u)
    if "review" in u:
        if conn.execute("SELECT MAX(id) FROM reviews WHERE watchlist_entry_id = ?", (e,)).fetchone()[0] != u["review"]:
            raise ValueError("그 뒤에 새 판단을 적었어요. 되돌릴 수 없어요")
        tradereason._drop_review(conn, u["review"])
    if "reason" in u:
        before, after = u["reason"]
        if conn.execute("UPDATE watchlist_entries SET reason = ? WHERE id = ? AND reason = ?", (before, e, after)).rowcount != 1:
            raise ValueError("그 뒤에 이유를 다시 적었어요. 되돌릴 수 없어요")
    for table in ("todo_done", "todo_snooze"):
        conn.execute(f"DELETE FROM {table} WHERE key = ?", (d["key"],))
    d["undone"] = True
    conn.execute("UPDATE activity_log SET detail = ? WHERE id = ?", (json.dumps(d, ensure_ascii=False), row["id"]))
    db.log(conn, "pastask", row["id"], "revert", f"되돌림: {row['summary']}", e)
    return {"ok": True}


def notes(conn, entry_id):
    out = []
    for r in db.rows(conn.execute("SELECT at, detail FROM activity_log WHERE entity = 'pastask' AND action = 'answer' AND watchlist_entry_id = ?", (entry_id,))):
        d = json.loads(r["detail"])
        if d["type"] in FIX and d["value"] != "later" and not d.get("undone"):
            out.append({"at": r["at"], "title": f"기억으로 적은 메모 · {d['sub']}", "text": d["note"]})
    return out


def start(conn, past_items):
    if not enabled(conn):
        return None
    asked, one = _asked(conn), lambda sql: conn.execute(f"SELECT EXISTS({sql})").fetchone()[0]
    if not one("SELECT 1 FROM trades"):
        what = "watch" if one("SELECT 1 FROM watchlist_entries") and not any(x["type"] == "missing" for x in past_items) else None
    else:
        told = one("SELECT 1 FROM trades WHERE reason_state IN ('적음', '기억 안 남') OR COALESCE(buy_reason, add_reason, sell_reason, '') <> ''") or \
            any(not tidy.is_placeholder(r[0]) for r in conn.execute("SELECT DISTINCT w.reason FROM watchlist_entries w JOIN trades t ON t.watchlist_entry_id = w.id"))
        what = "bare" if not told and past_items else None
    return what if what and f"{KEY}start:{what}" not in asked else None


@api.route("POST", r"/interview/past/start")
def close_start(conn, query, body):
    what = body.get("what")
    if what not in ("watch", "bare"):
        raise ValueError("what은 watch · bare로 보내세요")
    if body.get("done"):
        _done(conn, f"{KEY}start:{what}", None)
    else:
        _snooze(conn, f"{KEY}start:{what}", START_DAYS)
    return {"ok": True}
