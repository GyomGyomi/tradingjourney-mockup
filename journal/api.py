import base64
import contextlib
import copy
import json
import os
import re
import sqlite3
import threading
import time
from datetime import date, datetime, timedelta

from journal import db, episodes, filings, prices, process
from journal import macro as macro_mod

PREFIX = "/api/journal"
EDIT_WINDOW_HOURS = 24
MAX_IMAGE_BYTES = 5 * 1024 * 1024

STAGE_FROM_CONCLUSION = {
    "조사 중": "조사",
    "판단 보류": "판단",
    "조건 대기": "대기",
    "진입": "대기",
}
CONCLUSION_STAGES = {
    "보유": ("보유",),
    "축소": ("보유",),
    "청산": ("보유", "대기"),
}
MODES = ("일반", "적립식")
AUTO_MIN_BUYS = 8
AUTO_DAYS = 120
AUTO_SAME_QTY = 0.6
SETTINGS = {
    "journal_start": "기록 시작일 (YYYY-MM-DD). 시작 전에 끝난 기간은 복기·통계에서 빼고, 시작 전에 열려 이어진 기간은 '기준선 적기'를 올린다. 비우면 없음",
    "weight_limit": "한 종목 비중 한도 (%, 1~100). 넘으면 오늘 확인할 것의 위험 묶음과 매수 입력의 과정 확인에 나온다. 비우면 20",
}

PLAN_FIELDS = [
    "status", "entry_low", "entry_high", "entry_rule", "stop_price", "invalidation_rule",
    "target_price", "exit_rule", "planned_amount",
    "valid_until", "stop_kind", "stop_trail_pct", "stop_basis",
]
PLAN_NUM_FIELDS = ("entry_low", "entry_high", "stop_price", "target_price", "planned_amount", "stop_trail_pct")
_ROUTES = []

_MEMO = {}
WRITES = 0


@contextlib.contextmanager
def memo(conn):
    if id(conn) in _MEMO:
        yield
        return
    _MEMO[id(conn)] = {}
    try:
        yield
    finally:
        _MEMO.pop(id(conn), None)


def memoized(conn, key, fn):
    box = _MEMO.get(id(conn))
    if box is None:
        return fn()
    if key not in box:
        box[key] = fn()
    return box[key]


class NotFound(LookupError):
    pass


class Unavailable(RuntimeError):
    pass


class Rejected(ValueError):

    def __init__(self, message, **extra):
        super().__init__(message)
        self.extra = extra


def route(method, pattern):
    def deco(fn):
        _ROUTES.append((method, re.compile("^" + pattern + "$"), fn))
        return fn
    return deco


def handle(method, path, query, body):
    sub = path[len(PREFIX):] or "/"
    for m, rx, fn in _ROUTES:
        match = rx.match(sub)
        if m == method and match:
            conn = db.connect()
            _CTX.get = method == "GET"
            _CTX.entries_changed = False
            try:
                with conn:
                    result = fn(conn, *[int(g) if g.isdigit() else g for g in match.groups()], query=query, body=body or {})
                if _CTX.entries_changed:
                    _after_entries_change()
                return 200, result
            except NotFound as e:
                return 404, {"error": str(e) or "찾을 수 없습니다"}
            except ValueError as e:
                return 400, {"error": str(e), **getattr(e, "extra", {})}
            except sqlite3.IntegrityError as e:
                return 409, {"error": _integrity_message(e)}
            except Unavailable as e:
                return 503, {"error": str(e)}
            except Exception as e:
                import traceback
                traceback.print_exc()
                return 500, {"error": f"서버 오류가 났어요. ({type(e).__name__})"}
            finally:
                _CTX.get = False
                _CTX.entries_changed = False
                conn.close()
                if method != "GET":
                    global WRITES
                    WRITES += 1
    return 404, {"error": "없는 API입니다"}


def entries_changed():
    _CTX.entries_changed = True


def _after_entries_change():
    try:
        from journal import watchsync
        watchsync.entries_changed()
    except Exception as e:
        print(f"econindex 관심 목록 맞추기를 시작하지 못했어요: {e}")


_CTX = threading.local()
_SHARED, _SHARED_LOCKS, _SHARED_GUARD = {}, {}, threading.Lock()
SHARED_TTL = 15


def _db_stamp(conn):
    path = conn.execute("PRAGMA database_list").fetchone()[2]
    out = [path, WRITES]
    for p in (path, path + "-wal"):
        try:
            st = os.stat(p)
            out += [st.st_mtime_ns, st.st_size]
        except OSError:
            out.append(None)
    return tuple(out) + (date.today().isoformat(),)


def shared(name, conn, fn):
    if not getattr(_CTX, "get", False):
        return fn()
    with _SHARED_GUARD:
        lock = _SHARED_LOCKS.setdefault(name, threading.Lock())
    with lock:
        key = _db_stamp(conn)
        hit = _SHARED.get(name)
        if hit and hit[0] == key and time.monotonic() - hit[1] < SHARED_TTL:
            return copy.deepcopy(hit[2])
        val = fn()
        _SHARED[name] = (_db_stamp(conn), time.monotonic(), val)
        return copy.deepcopy(val)


def _integrity_message(e):
    msg = str(e)
    if "ux_watchlist_one_active" in msg or "watchlist_entries.instrument_id" in msg:
        return "이미 활성 관심 등록이 있는 종목입니다"
    if "UNIQUE constraint failed: instrument_issues" in msg:
        return "이미 연결된 이슈입니다"
    if "FOREIGN KEY" in msg:
        return "연결하려는 기록이 없거나, 다른 기록이 이 항목을 참조하고 있습니다"
    if "entry_low <= entry_high" in msg:
        return "진입 하한이 상한보다 큽니다"
    if "CHECK constraint" in msg:
        return "허용되지 않는 값입니다 (선택지 또는 숫자 범위를 확인하세요)"
    return msg


FIELD_NAMES = {
    "query": "종목 코드", "reason": "관심 이유", "close_reason": "종료 사유", "observation": "관찰한 사실",
    "thesis": "가설", "conclusion": "결론", "change_reason": "변경 이유", "edit_reason": "수정·삭제 사유",
    "note": "덧붙일 내용", "title": "제목", "code": "종목 코드", "name": "종목명", "currency": "통화",
    "review_on": "재검토일", "key": "할 일 key", "lesson": "배운 점",
    "url": "주소", "media": "매체", "file": "파일 이름", "text": "노트 내용",
    "price": "가격", "quantity": "수량", "fee": "수수료", "tax": "세금", "cash": "예수금",
    "entry_low": "진입 하한", "entry_high": "진입 상한", "stop_price": "손절가", "target_price": "목표가", "planned_amount": "계획 금액",
    "valid_until": "유효기간", "stop_kind": "손절 방식", "stop_trail_pct": "내림 폭", "stop_basis": "지지선 기준", "trail_pct": "내림 폭", "basis": "지지선 기준",
    "catalyst": "촉매", "published_at": "공개", "size_amount": "규모 금액", "size_currency": "규모 통화", "size_vs_sales": "매출 대비",
    "interpretation": "해석", "counter": "반론", "model": "모델", "prompt_version": "프롬프트 버전", "size": "크기", "page": "쪽",
}


def _eul(word):
    last = word[-1]
    return "을" if "가" <= last <= "힣" and (ord(last) - 0xAC00) % 28 else "를"


def _text(body, key, required=False, limit=4000):
    v = body.get(key)
    v = "" if v is None else str(v).strip()
    name = FIELD_NAMES.get(key, key)
    if required and not v:
        raise ValueError(f"{name}{_eul(name)} 입력하세요")
    if len(v) > limit:
        raise ValueError(f"{name}이(가) 너무 깁니다 (최대 {limit}자)")
    return v or None


_NUM_RX = re.compile(r"^-?(\d+\.?\d*|\.\d+)$")


def _num(body, key):
    v = body.get(key)
    if v in (None, ""):
        return None
    bad = ValueError(f"{FIELD_NAMES.get(key, key)}은(는) 숫자와 콤마만 쓸 수 있습니다")
    if isinstance(v, bool):
        raise bad
    if isinstance(v, (int, float)):
        x = float(v)
    else:
        t = str(v).strip().replace(",", "")
        if not _NUM_RX.match(t):
            raise bad
        x = float(t)
    if x != x or x in (float("inf"), float("-inf")):
        raise bad
    return x


def _day(body, key, default_today=True):
    v = _text(body, key)
    if not v:
        return date.today().isoformat() if default_today else None
    try:
        return date.fromisoformat(v).isoformat()
    except ValueError:
        raise ValueError(f"{FIELD_NAMES.get(key, key)}은(는) YYYY-MM-DD 형식으로 입력하세요")


def _entry(conn, entry_id):
    e = db.row(conn.execute(
        """SELECT w.*, i.market, i.code, i.name, i.currency, i.tv_symbol, i.yahoo_symbol, i.is_manual
           FROM watchlist_entries w JOIN instruments i ON i.id = w.instrument_id WHERE w.id = ?""",
        (entry_id,),
    ))
    if not e:
        raise NotFound("관심 등록을 찾을 수 없습니다")
    return e


def _require_active(entry):
    if entry["status"] != "활성":
        raise ValueError("종료한 관심 기간입니다. 다시 등록하세요")


def _within_window(created_at):
    return datetime.now() - datetime.fromisoformat(created_at) <= timedelta(hours=EDIT_WINDOW_HOURS)


def _changes(before, after):
    keys = [k for k in after if before.get(k) != after[k]]
    return {"before": {k: before.get(k) for k in keys}, "after": {k: after[k] for k in keys}}


def _try_refresh(conn, instrument_id):
    try:
        prices.refresh(conn, instrument_id)
        return None
    except Exception as e:
        sym = conn.execute("SELECT yahoo_symbol FROM instruments WHERE id = ?", (instrument_id,)).fetchone()
        if "404" in str(e) or "가격 데이터가 없습니다" in str(e):
            return f"가격을 받지 못했습니다 (심볼 {sym[0] if sym else '없음'}). 기록은 쓸 수 있습니다"
        return f"가격을 받지 못했습니다 ({e}). 기록은 쓸 수 있습니다"


def _price_snapshot(conn, instrument_id, day):
    _try_refresh(conn, instrument_id)
    return prices.bar_on(conn, instrument_id, day) or {}


def _save_image(entry_id, data_url):
    m = re.match(r"^data:image/(png|jpeg|webp|gif);base64,(.+)$", data_url or "", re.S)
    if not m:
        raise ValueError("이미지는 png/jpeg/webp/gif만 붙일 수 있습니다")
    raw = base64.b64decode(m.group(2), validate=True)
    if len(raw) > MAX_IMAGE_BYTES:
        raise ValueError("이미지가 5MB를 넘습니다")
    ext = "jpg" if m.group(1) == "jpeg" else m.group(1)
    name = f"e{entry_id}_{int(time.time() * 1000)}.{ext}"
    os.makedirs(db.attach_dir(), exist_ok=True)
    with open(os.path.join(db.attach_dir(), name), "wb") as f:
        f.write(raw)
    return name


def _source_id(conn, body):
    if body.get("source_id"):
        return int(body["source_id"])
    ns = body.get("new_source") or {}
    if not _text(ns, "title"):
        return None
    cur = conn.execute(
        "INSERT INTO sources (title, kind, publisher, url, file_ref, published_on) VALUES (?, ?, ?, ?, ?, ?)",
        (_text(ns, "title", True, 300), ns.get("kind") or "기타", _text(ns, "publisher", limit=200),
         _text(ns, "url", limit=1000), _text(ns, "file_ref", limit=500), _day(ns, "published_on", False)),
    )
    db.log(conn, "sources", cur.lastrowid, "create", f"자료 등록: {ns['title']}")
    return cur.lastrowid


def get_setting(conn, key):
    r = conn.execute("SELECT value FROM settings WHERE key = ?", (key,)).fetchone()
    return (r[0] or "") if r else ""


def _period_span(e, trades, splits=None):
    days = [t["traded_on"] for t in trades]
    start = min([e["opened_at"][:10]] + days)
    end = e["closed_at"][:10] if e["closed_at"] else _liquidated_on(trades, splits)
    return {"start": start, "end": end}


def _liquidated_on(trades, splits=None):
    trades = _unit_trades(trades, splits) if splits else trades
    net = sum(t["quantity"] if t["side"] == "매수" else -t["quantity"] for t in trades)
    sells = [t["traded_on"] for t in trades if t["side"] == "매도"]
    return max(sells) if sells and net <= 1e-9 else None


def _episode_anchor(ep, ts, reviews, plans):
    rvs = sorted(reviews, key=lambda r: r["id"])
    buys = sorted((t for t in ts if t["side"] == "매수"), key=lambda t: (t["traded_on"], t["id"]))
    day = buys[0]["traded_on"] if buys else ep["opened_on"]
    end = ep["closed_on"] or "9999-12-31"
    pv = next((p for p in plans if buys and p["id"] == buys[0]["plan_version_id"]), None)
    rid = pv["review_id"] if pv and any(r["id"] == pv["review_id"] for r in rvs) else None
    if rid is None:
        before = [r for r in rvs if r["created_at"][:10] <= day]
        inside = [r for r in rvs if day <= r["created_at"][:10] <= end and r.get("conclusion") not in ("청산", "축소")]
        rid = before[-1]["id"] if before else inside[0]["id"] if inside else None
    upto = [r for r in rvs if r["created_at"][:10] <= end]
    return {"anchor_review_id": rid, "anchor_plan_id": pv["id"] if pv else None, "last_review_id": upto[-1]["id"] if upto else None}


def _episode_list(eps, trades, retros, mode, start=None, conn=None, reviews=None, plans=None):
    by_ep = {}
    for t in trades:
        by_ep.setdefault(t.get("episode_id"), []).append(t)
    retro_of = {}
    for r in sorted(retros, key=lambda r: r["id"]):
        retro_of[r.get("episode_id")] = r
    out = []
    for ep in eps:
        ts = by_ep.get(ep["id"], [])
        pos = _position(ts, conn)
        cost = sum(t["price"] * t["quantity"] + _cost(t) for t in ts if t["side"] == "매수")
        rt = retro_of.get(ep["id"])
        out.append({"id": ep["id"], "no": ep["no"], "opened_on": ep["opened_on"], "closed_on": ep["closed_on"], "n_trades": len(ts),
                    "realized": pos["realized"], "return_pct": round(pos["realized"] / cost * 100, 2) if cost and ep["closed_on"] else None,
                    "retro": rt["thesis_result"] if rt else None,
                    "retro_needed": bool(ep["closed_on"]) and not rt and mode != "적립식" and not (start and ep["closed_on"] < start)})
        if reviews is not None:
            out[-1].update(_episode_anchor(ep, ts, reviews, plans or []))
    return out


def _episode_state(eplist):
    open_no = next((x["no"] for x in eplist if not x["closed_on"]), None)
    liq = eplist[-1]["closed_on"] if eplist and open_no is None else None
    return open_no, liq, [x["no"] for x in eplist if x["retro_needed"]]


def _auto_candidate(trades, today):
    since = (date.fromisoformat(today) - timedelta(days=AUTO_DAYS)).isoformat()
    buys = [t for t in trades if t["side"] == "매수" and t["traded_on"] >= since]
    if len(buys) < AUTO_MIN_BUYS:
        return None
    counts = {}
    for t in buys:
        counts[t["quantity"]] = counts.get(t["quantity"], 0) + 1
    qty, n = max(counts.items(), key=lambda kv: kv[1])
    return {"n": len(buys), "quantity": qty} if n / len(buys) >= AUTO_SAME_QTY else None


def _cost(t):
    return (t.get("fee") or 0) + (t.get("tax") or 0)


def _cost_unknown(trades):
    return any(t.get("fee", 0) is None for t in trades)


def _position_run(state, trades):
    qty, cost, realized = state
    for t in trades:
        if t["side"] == "매수":
            cost += t["price"] * t["quantity"] + _cost(t)
            qty += t["quantity"]
        else:
            avg = cost / qty if qty else 0
            sell_q = min(t["quantity"], qty)
            share = _known_share(t, qty)
            realized += (t["price"] * t["quantity"] - _cost(t)) * share - avg * sell_q
            cost -= avg * sell_q
            qty -= sell_q
            if qty < QTY_EPS:
                qty = cost = 0.0
    return qty, cost, realized


QTY_EPS = 1e-9


def _known_share(t, held):
    if t["quantity"] <= held + QTY_EPS:
        return 1.0
    t["no_basis"] = True
    return max(0.0, held) / t["quantity"]


def _splits(conn):
    out = {}
    for r in conn.execute("SELECT instrument_id, effective_on, ratio FROM stock_splits ORDER BY effective_on"):
        out.setdefault(r[0], []).append((r[1], r[2]))
    return out


def _unit_trades(trades, splits):
    if not splits:
        return trades
    out = []
    for t in trades:
        f = 1.0
        for day, ratio in splits:
            if t["traded_on"] < day:
                f *= ratio
        out.append(t if f == 1.0 else {**t, "quantity": t["quantity"] * f, "price": t["price"] / f})
    return out


def _unit_for(conn, trades):
    if not trades or conn is None:
        return trades
    splits = _splits(conn)
    if not splits:
        return trades
    t = next((t for t in trades if t.get("instrument_id") or t.get("watchlist_entry_id")), None)
    if t is None:
        return trades
    iid = t.get("instrument_id")
    if not iid:
        row = conn.execute("SELECT instrument_id FROM watchlist_entries WHERE id = ?", (t["watchlist_entry_id"],)).fetchone()
        iid = row[0] if row else None
    return _unit_trades(trades, splits.get(iid))


def order_trades(trades, units=None):
    units = trades if units is None else units
    pairs = sorted(zip(trades, units), key=lambda p: (p[1]["traded_on"], p[1].get("id") or 10 ** 12))
    out, held, i = [], 0.0, 0
    while i < len(pairs):
        j = i
        while j < len(pairs) and pairs[j][1]["traded_on"] == pairs[i][1]["traded_on"]:
            j += 1
        day = pairs[i:j]
        sells = [p for p in day if p[1]["side"] == "매도"]
        buys = [p for p in day if p[1]["side"] == "매수"]
        if sells and buys and held + QTY_EPS >= sum(p[1]["quantity"] for p in sells):
            day = sells + buys
        for _, u in day:
            held = held + u["quantity"] if u["side"] == "매수" else max(0.0, held - u["quantity"])
        out += day
        i = j
    return out


def position_walk(trades, splits=None):
    units = _unit_trades(trades, splits) if splits else trades
    pairs = order_trades(trades, units)
    qty = cost = 0.0
    out = []
    for raw, u in pairs:
        q0, avg0 = qty, (cost / qty if qty else None)
        realized, no_basis = None, False
        if u["side"] == "매수":
            cost += u["price"] * u["quantity"] + _cost(u)
            qty += u["quantity"]
        else:
            avg = cost / qty if qty else 0
            sell_q = min(u["quantity"], qty)
            no_basis = u["quantity"] > qty + QTY_EPS
            share = max(0.0, qty) / u["quantity"] if no_basis else 1.0
            realized = (u["price"] * u["quantity"] - _cost(u)) * share - avg * sell_q
            cost -= avg * sell_q
            qty -= sell_q
            if qty < QTY_EPS:
                qty = cost = 0.0
        out.append({"t": raw, "unit": u, "held_before": q0, "avg_before": avg0, "held_after": qty, "avg_after": cost / qty if qty else None,
                    "realized": realized, "no_basis": no_basis})
    return out


def unit_price(price, day, splits):
    if price is None or not splits:
        return price
    f = 1.0
    for d, ratio in splits:
        if (day or "")[:10] < d:
            f *= ratio
    return price / f


def _position(trades, conn=None):
    for t in trades:
        t.pop("no_basis", None)
    raw, trades = trades, _unit_for(conn, trades)
    if trades is not raw:
        qty, cost, realized = _position_run((0.0, 0.0, 0.0), [u for _, u in order_trades(trades)])
        for a, b in zip(raw, trades):
            if b.get("no_basis"):
                a["no_basis"] = True
        trades = raw
    else:
        qty, cost, realized = _position_run((0.0, 0.0, 0.0), [u for _, u in order_trades(trades)])
    return {"quantity": qty, "avg_cost": cost / qty if qty else None, "realized": realized, "no_basis": sum(1 for t in trades if t.get("no_basis")),
            "fee_total": sum(t.get("fee") or 0 for t in trades), "tax_total": sum(t.get("tax") or 0 for t in trades),
            "cost_unknown": _cost_unknown(trades)}


DIVIDEND_KINDS = ("배당", "분배금")


MANUAL_MARKETS = {"KOSPI": ("KRW", "KS", "KRX"), "KOSDAQ": ("KRW", "KQ", "KRX"), "NASDAQ": ("USD", None, "NASDAQ"),
                  "NYSE": ("USD", None, "NYSE"), "AMEX": ("USD", None, "AMEX"), "기타": (None, None, None)}


_CLASS_SHARE = re.compile(r"([A-Z]{1,5})[./]([A-Z])")


SEARCH_PAGE_SIZE = 5


FIND_TOP = 5
ISSUE_HISTORY = 3
FIND_UNIVERSE_SCAN = 10_000


@route("PATCH", r"/entries/(\d+)")
def update_entry(conn, entry_id, query, body):
    e = _entry(conn, entry_id)
    _require_active(e)
    after = {}
    if body.get("stage"):
        after["stage"] = body["stage"]
    if body.get("reason"):
        after["reason"] = _text(body, "reason", True, 500)
    if "low_priority" in body:
        after["low_priority"] = 1 if body["low_priority"] else 0
    if body.get("mode"):
        if body["mode"] not in MODES:
            raise ValueError(f"방식은 {' / '.join(MODES)} 중 하나입니다")
        after["mode"] = body["mode"]
    detail = _changes(e, after)
    if not detail["after"]:
        return {"ok": True}
    for k, v in detail["after"].items():
        conn.execute(f"UPDATE watchlist_entries SET {k} = ? WHERE id = ?", (v, entry_id))
    if "mode" in detail["after"]:
        episodes.sync_entry(conn, entry_id)
    if "stage" in detail["after"]:
        summary = f"단계 {e['stage']} → {after['stage']}"
    elif "mode" in detail["after"]:
        summary = f"방식 {e['mode']} → {after['mode']}"
    elif "low_priority" in detail["after"]:
        summary = "관심 낮춤 (활성 목록 맨 아래로)" if after["low_priority"] else "관심 다시 높임"
    else:
        summary = "관심 이유 수정"
    db.log(conn, "watchlist_entries", entry_id, "update", summary, entry_id, detail)
    return {"ok": True}


def _close_entry(conn, e, reason, closed_at=None):
    entry_id = e["id"]
    if e["status"] != "활성":
        raise ValueError("이미 종료한 관심 기간입니다")
    held = _position(db.rows(conn.execute("SELECT * FROM trades WHERE watchlist_entry_id = ?", (entry_id,))), conn)["quantity"]
    if held > 0:
        raise ValueError(f"{held:g}주를 보유 중입니다. 전량 매도를 기록한 뒤 종료하세요")
    open_plans = {str(r[0]): r[1] for r in conn.execute(
        "SELECT id, status FROM plan_versions WHERE watchlist_entry_id = ? AND status IN ('초안', '유효', '보류')", (entry_id,))}
    conn.execute(
        "UPDATE watchlist_entries SET status = '해제', closed_at = COALESCE(?, datetime('now', 'localtime')), close_reason = ?, low_priority = 0 WHERE id = ?",
        (closed_at, reason, entry_id),
    )
    entries_changed()
    conn.execute(
        """UPDATE plan_versions SET status = '종료', ended_at = COALESCE(?, datetime('now', 'localtime'))
           WHERE watchlist_entry_id = ? AND status IN ('초안', '유효', '보류')""",
        (closed_at, entry_id),
    )
    db.log(conn, "watchlist_entries", entry_id, "close", f"관심 종료: {reason}", entry_id,
           {"before": {"status": "활성", "plans": open_plans, "low_priority": e["low_priority"]}, "after": {"status": "해제", "low_priority": 0}})


CARRY_STAGES = ("관심", "조사", "판단", "대기")


def _undo_close(conn, e, reason):
    latest = conn.execute("SELECT MAX(id) FROM watchlist_entries WHERE instrument_id = ?", (e["instrument_id"],)).fetchone()[0]
    if e["status"] != "해제":
        raise ValueError("종료한 관심 기간이 아닙니다")
    if e["id"] != latest:
        raise ValueError("이 종목의 마지막 관심 기간만 종료를 취소할 수 있습니다")
    closed = db.row(conn.execute(
        "SELECT detail FROM activity_log WHERE watchlist_entry_id = ? AND action = 'close' ORDER BY id DESC LIMIT 1", (e["id"],)))
    plans = (json.loads(closed["detail"]).get("before", {}).get("plans", {}) if closed and closed["detail"] else {})
    for pid, status in plans.items():
        conn.execute("UPDATE plan_versions SET status = ?, ended_at = NULL WHERE id = ? AND watchlist_entry_id = ? AND status = '종료'",
                     (status, int(pid), e["id"]))
    conn.execute("UPDATE watchlist_entries SET status = '활성', closed_at = NULL, close_reason = NULL WHERE id = ?", (e["id"],))
    entries_changed()
    db.log(conn, "watchlist_entries", e["id"], "undo_close", f"관심 종료 취소{f': {reason}' if reason else ''}", e["id"],
           {"before": {"status": "해제", "closed_at": e["closed_at"], "close_reason": e["close_reason"]},
            "after": {"status": "활성", "closed_at": None, "close_reason": None}})
    return {"id": e["id"], "undone": True}


@route("POST", r"/entries/(\d+)/evidence")
def create_evidence(conn, entry_id, query, body):
    e = _entry(conn, entry_id)
    as_of = _day(body, "as_of")
    snap = _price_snapshot(conn, e["instrument_id"], as_of)
    image = _save_image(entry_id, body["image"]) if body.get("image") else None
    cur = conn.execute(
        """INSERT INTO evidence (watchlist_entry_id, instrument_issue_id, type, observation, interpretation,
                                 source_id, source_locator, image_ref, as_of, price_at, volume_at)
           VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
        (entry_id, body.get("instrument_issue_id") or None, body.get("type") or "기타",
         _text(body, "observation", True), _text(body, "interpretation"), _source_id(conn, body),
         _text(body, "source_locator", limit=200), image, as_of, snap.get("close"), snap.get("volume")),
    )
    db.log(conn, "evidence", cur.lastrowid, "create", f"근거 추가 [{body.get('type') or '기타'}] {body['observation'][:60]}", entry_id)
    if body.get("change_ref"):
        evcheck.mark_used(conn, entry_id, body["change_ref"], cur.lastrowid)
    if e["stage"] == "관심":
        _move_stage(conn, entry_id, "관심", "조사", "근거 기록에 따라 자동")
    return {"id": cur.lastrowid}


@route("POST", r"/entries/(\d+)/reviews")
def create_review(conn, entry_id, query, body):
    e = _entry(conn, entry_id)
    conclusion = _text(body, "conclusion", True)
    allowed = CONCLUSION_STAGES.get(conclusion)
    if allowed and e["stage"] not in allowed:
        raise ValueError(f"결론 '{conclusion}'은(는) {'·'.join(allowed)} 단계에서만 쓸 수 있습니다 (지금 {e['stage']})")
    snap = _price_snapshot(conn, e["instrument_id"], date.today().isoformat())
    cur = conn.execute(
        """INSERT INTO reviews (watchlist_entry_id, thesis, counterargument, discriminator, conclusion, next_action, review_on, price_at)
           VALUES (?, ?, ?, ?, ?, ?, ?, ?)""",
        (entry_id, _text(body, "thesis", True), _text(body, "counterargument"), _text(body, "discriminator"),
         conclusion, _text(body, "next_action"), _day(body, "review_on", False), snap.get("close")),
    )
    rid = cur.lastrowid
    for link in body.get("links") or []:
        conn.execute(
            "INSERT INTO review_evidence (review_id, evidence_id, stance) VALUES (?, ?, ?)",
            (rid, int(link["evidence_id"]), link["stance"]),
        )
    db.log(conn, "reviews", rid, "create", f"판단 기록: {conclusion} · {body['thesis'][:60]}", entry_id)
    fc = forecast.save(conn, rid, entry_id, body, snap.get("close"), e["currency"])
    new_stage = STAGE_FROM_CONCLUSION.get(conclusion)
    if new_stage and new_stage != e["stage"] and e["stage"] != "보유":
        _move_stage(conn, entry_id, e["stage"], new_stage, "판단 결론에 따라 자동")
    return {"id": rid, **fc}


REVIEW_TEXT_FIELDS = ("thesis", "counterargument", "discriminator", "next_action", "review_on")


STANCES = ("지지", "반박", "불명확")


@route("POST", r"/entries/(\d+)/plans")
def create_plan(conn, entry_id, query, body):
    e = _entry(conn, entry_id)
    change_reason = _text(body, "change_reason", True, 1000)
    values = {k: (_num(body, k) if k in PLAN_NUM_FIELDS else _day(body, k, default_today=False) if k == "valid_until" else _text(body, k)) for k in PLAN_FIELDS}
    values["status"] = values["status"] or "초안"
    from journal import plancheck
    check = plancheck.validate_plan(values, plancheck._last_close(conn, e), e["currency"])
    if check["errors"]:
        raise Rejected(" · ".join(x["text"] for x in check["errors"]), errors=check["errors"], warnings=check["warnings"])
    if values["stop_kind"] != "추적":
        values["stop_trail_pct"] = None
    if values["stop_kind"] != "지지선":
        values["stop_basis"] = None
    version = conn.execute(
        "SELECT COALESCE(MAX(version), 0) + 1 FROM plan_versions WHERE watchlist_entry_id = ?", (entry_id,)
    ).fetchone()[0]
    snap = _price_snapshot(conn, e["instrument_id"], date.today().isoformat())
    conn.execute(
        """UPDATE plan_versions SET status_before_replace = status, status = '대체됨'
           WHERE watchlist_entry_id = ? AND status IN ('초안', '유효', '보류')""",
        (entry_id,),
    )
    review_id = body.get("review_id") or (conn.execute(
        "SELECT MAX(id) FROM reviews WHERE watchlist_entry_id = ?", (entry_id,)
    ).fetchone()[0])
    try:
        capital_at = plancheck.capital(conn)
    except Exception:
        capital_at = None
    cur = conn.execute(
        f"""INSERT INTO plan_versions (watchlist_entry_id, review_id, version, {", ".join(PLAN_FIELDS)}, change_reason, price_at, capital_at)
            VALUES (?, ?, ?, {", ".join("?" * len(PLAN_FIELDS))}, ?, ?, ?)""",
        (entry_id, review_id, version, *[values[k] for k in PLAN_FIELDS], change_reason, snap.get("close"), capital_at),
    )
    db.log(conn, "plan_versions", cur.lastrowid, "create", f"계획 v{version} ({values['status']}): {change_reason[:60]}", entry_id)
    if values["stop_price"] is not None and _held(conn, entry_id):
        _sync_stop_lines(conn)
        pledges.scan(conn)
    return {"id": cur.lastrowid, "version": version, "warnings": check["warnings"]}


@route("POST", r"/plans/(\d+)/end")
def end_plan(conn, plan_id, query, body):
    pv = db.row(conn.execute("SELECT * FROM plan_versions WHERE id = ?", (plan_id,)))
    if not pv:
        raise NotFound()
    _require_active(_entry(conn, pv["watchlist_entry_id"]))
    if pv["status"] not in ("초안", "유효", "보류"):
        raise ValueError("이미 끝난 계획입니다")
    reason = _text(body, "reason", limit=500) or "계획 종료"
    conn.execute("UPDATE plan_versions SET status = '종료', ended_at = datetime('now', 'localtime') WHERE id = ?", (plan_id,))
    db.log(conn, "plan_versions", plan_id, "update", f"계획 v{pv['version']} 종료: {reason}", pv["watchlist_entry_id"],
           {"before": {"status": pv["status"]}, "after": {"status": "종료"}, "reason": reason})
    return {"ok": True}


@route("POST", r"/plans/(\d+)/revert")
def revert_plan(conn, plan_id, query, body):
    pv = db.row(conn.execute("SELECT * FROM plan_versions WHERE id = ?", (plan_id,)))
    if not pv:
        raise NotFound()
    _require_active(_entry(conn, pv["watchlist_entry_id"]))
    latest = conn.execute("SELECT MAX(version) FROM plan_versions WHERE watchlist_entry_id = ?", (pv["watchlist_entry_id"],)).fetchone()[0]
    if pv["version"] != latest:
        raise ValueError("가장 최근 버전만 되돌릴 수 있습니다")
    if not _within_window(pv["created_at"]):
        raise ValueError(f"{EDIT_WINDOW_HOURS}시간이 지났습니다. 새 버전을 작성하세요")
    if conn.execute("SELECT 1 FROM trades WHERE plan_version_id = ?", (plan_id,)).fetchone():
        raise ValueError("매매가 연결된 버전입니다. 새 버전을 작성하세요")
    from journal import stoploss
    dropped = stoploss.drop_plan_lines(conn, pv)
    conn.execute("DELETE FROM plan_versions WHERE id = ?", (plan_id,))
    prev = db.row(conn.execute(
        "SELECT * FROM plan_versions WHERE watchlist_entry_id = ? AND version = ?", (pv["watchlist_entry_id"], pv["version"] - 1)
    ))
    if prev and prev["status"] == "대체됨" and prev["status_before_replace"]:
        conn.execute("UPDATE plan_versions SET status = status_before_replace, status_before_replace = NULL WHERE id = ?", (prev["id"],))
    snapshot = {k: pv[k] for k in ("version", "status", *PLAN_FIELDS[1:], "change_reason")}
    db.log(conn, "plan_versions", plan_id, "revert",
           f"계획 v{pv['version']} 되돌림" + (f" → v{prev['version']} 다시 {prev['status_before_replace']}" if prev and prev["status_before_replace"] else ""),
           pv["watchlist_entry_id"], {"before": snapshot, "after": {}})
    _sync_stop_lines(conn)
    pledges.after_revert(conn, dropped)
    return {"ok": True}


CHECK_WEEKEND = True


def _held(conn, entry_id):
    return _position(db.rows(conn.execute("SELECT * FROM trades WHERE watchlist_entry_id = ?", (entry_id,))), conn)["quantity"]


def _move_stage(conn, entry_id, frm, to, why):
    conn.execute("UPDATE watchlist_entries SET stage = ? WHERE id = ?", (to, entry_id))
    db.log(conn, "watchlist_entries", entry_id, "update", f"단계 {frm} → {to} ({why})", entry_id,
           {"before": {"stage": frm}, "after": {"stage": to}})


def _plan_on(conn, entry_id, day):
    r = conn.execute(
        """SELECT id FROM plan_versions WHERE watchlist_entry_id = ? AND substr(created_at, 1, 10) <= ?
           ORDER BY version DESC LIMIT 1""", (entry_id, day)).fetchone()
    return r[0] if r else None


def _sync_stop_lines(conn):
    from journal import stoploss
    stoploss.sync_plan_lines(conn)


RETRO_CHOICES = {"thesis_result": ("맞음", "틀림", "판단 불가"), "plan_kept": ("지킴", "일부", "안 지킴", "매매 없음"),
                 "cause": ("판단", "운", "둘 다", "모름")}
RETRO_NAMES = {"thesis_result": "가설 결과", "plan_kept": "계획을 지켰는지", "cause": "결과를 만든 것"}


def _retro_numbers(conn, entry_id, episode_id=None):
    trades = db.rows(conn.execute(
        """SELECT t.*, p.entry_low, p.entry_high FROM trades t LEFT JOIN plan_versions p ON p.id = t.plan_version_id
           WHERE t.watchlist_entry_id = ? AND (? IS NULL OR t.episode_id = ?) ORDER BY t.traded_on, t.id""", (entry_id, episode_id, episode_id)))
    def in_plan(t):
        if t["side"] == "매도":
            return t["plan_version_id"] is not None
        lo, hi = t["entry_low"], t["entry_high"]
        return lo is not None and hi is not None and lo <= t["price"] <= hi
    buys = [t for t in trades if t["side"] == "매수"]
    sells = [t for t in trades if t["side"] == "매도"]
    cost = sum(t["price"] * t["quantity"] + _cost(t) for t in buys)
    realized = _position(trades, conn)["realized"] if trades else None
    days = None
    if buys and sells:
        days = (date.fromisoformat(sells[-1]["traded_on"]) - date.fromisoformat(buys[0]["traded_on"])).days
    return {"trades_in_plan": sum(1 for t in trades if in_plan(t)), "trades_total": len(trades), "realized": realized,
            "return_pct": round(realized / cost * 100, 2) if cost and realized is not None else None, "holding_days": days,
            "cost_unknown": _cost_unknown(trades)}


RETRO_DRIFT_PCT = 1.0


def _retro_review(conn, entry_id, ep):
    reviews = db.rows(conn.execute("SELECT id, created_at, conclusion FROM reviews WHERE watchlist_entry_id = ?", (entry_id,)))
    if not ep:
        return max((r["id"] for r in reviews), default=None)
    ts = db.rows(conn.execute("SELECT id, side, traded_on, plan_version_id FROM trades WHERE episode_id = ?", (ep["id"],)))
    plans = db.rows(conn.execute("SELECT id, review_id FROM plan_versions WHERE watchlist_entry_id = ?", (entry_id,)))
    return _episode_anchor(ep, ts, reviews, plans)["anchor_review_id"]


@route("POST", r"/entries/(\d+)/retros")
def create_retro(conn, entry_id, query, body):
    e = _entry(conn, entry_id)
    eps = episodes.of_entry(conn, entry_id)
    no = body.get("episode_no")
    if no not in (None, ""):
        try:
            no = int(no)
        except (TypeError, ValueError):
            raise ValueError("회차 번호를 확인하세요")
        ep = episodes.pick(eps, no)
        if not ep:
            raise ValueError(f"{no}회차가 이 관심 기간에 없습니다")
        if not ep["closed_on"]:
            raise ValueError(f"{no}회차는 보유 중입니다. 전량 매도한 회차에 복기를 쓰세요")
    else:
        ep = episodes.pick(eps)
    if not ep and e["status"] != "해제":
        raise ValueError("복기는 청산한 회차나 관심 종료한 기간에만 씁니다")
    ep_id = ep["id"] if ep else None
    vals = {}
    for k, choices in RETRO_CHOICES.items():
        if body.get(k) not in choices:
            raise ValueError(f"{RETRO_NAMES[k]}을(를) 고르세요 ({', '.join(choices)})")
        vals[k] = body[k]
    nums = _retro_numbers(conn, entry_id, ep_id)
    if nums["trades_total"] == 0 and vals["plan_kept"] != "매매 없음":
        raise ValueError("매매 기록이 없습니다. 계획을 지켰는지는 '매매 없음'을 고르세요")
    review = _retro_review(conn, entry_id, ep)
    pr = process.period_numbers(conn, entry_id, ep_id)
    cur = conn.execute(
        """INSERT INTO retrospectives (watchlist_entry_id, review_id, thesis_result, plan_kept, cause, lesson, next_rule,
                                         trades_in_plan, trades_total, realized, return_pct, holding_days,
                                         unknowable, controllable, buys, avg_downs, had_stop, peak_pnl, peak_on, episode_id)
           VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
        (entry_id, review, vals["thesis_result"], vals["plan_kept"], vals["cause"],
         _text(body, "lesson", True), _text(body, "next_rule", limit=1000), nums["trades_in_plan"], nums["trades_total"],
         nums["realized"], nums["return_pct"], nums["holding_days"],
         _text(body, "unknowable", limit=1000), _text(body, "controllable", limit=1000), pr["buys"], pr["avg_downs"],
         None if pr["had_stop"] is None else int(pr["had_stop"]), pr["peak_pnl"], pr["peak_on"], ep_id),
    )
    db.log(conn, "retrospectives", cur.lastrowid, "create",
           f"{str(ep['no']) + '회차 ' if ep else ''}복기: 가설 {vals['thesis_result']} · 계획 {vals['plan_kept']} · {body['lesson'][:50]}", entry_id)
    closed = False
    if (body.get("close_watch") or body.get("end_period")) and e["status"] == "활성":
        _close_entry(conn, e, _text(body, "close_reason", limit=500) or "복기를 마치고 종료")
        closed = True
    return {"id": cur.lastrowid, "closed": closed, "episode_no": ep["no"] if ep else None}


FILING_LOOKBACK_DAYS = 45
FILING_AHEAD_DAYS = 30
ENTRY_FILING_LOOKBACK_DAYS = 180
FILING_KEEP_DAYS = 45
ENTRY_FILING_AHEAD_DAYS = 60
SOON_DAYS = 7
FILING_ARROW = {"up": " ↑", "down": " ↓", "mixed": " ↕"}


def _filing_entries(conn, days, ahead=FILING_AHEAD_DAYS, entry_id=None):
    today = date.today()
    where, args = ("w.id = ?", (entry_id,)) if entry_id is not None else ("w.status = '활성'", ())
    entries = db.rows(conn.execute(
        f"""SELECT w.id, w.opened_at, i.code,
                   (SELECT MAX(created_at) FROM reviews r WHERE r.watchlist_entry_id = w.id) AS last_review
            FROM watchlist_entries w JOIN instruments i ON i.id = w.instrument_id WHERE {where}""", args))
    evs = filings.events_for([e["code"] for e in entries], (today - timedelta(days=days)).isoformat(),
                             (today + timedelta(days=ahead)).isoformat())
    used = {}
    for r in conn.execute(
            """SELECT ev.watchlist_entry_id AS eid, s.url, s.file_ref FROM evidence ev JOIN sources s ON s.id = ev.source_id
               WHERE s.url IS NOT NULL OR s.file_ref IS NOT NULL"""):
        used.setdefault(r["eid"], set()).update(x for x in (r["url"], r["file_ref"]) if x)
    marks = {}
    ids = [e["id"] for e in entries]
    if ids:
        for m in conn.execute(f"SELECT watchlist_entry_id, ref, state FROM evidence_check_marks WHERE ref LIKE 'f:%' AND watchlist_entry_id IN ({','.join('?' * len(ids))})", ids):
            marks.setdefault(m[0], {})[m[1]] = m[2]
    keep_from, t = (today - timedelta(days=FILING_KEEP_DAYS)).isoformat(), today.isoformat()
    out = []
    for e in entries:
        since, opened = (e["last_review"] or e["opened_at"])[:10], e["opened_at"][:10]
        mine = []
        for x in evs:
            if x["code"] != e["code"]:
                continue
            used_ = bool({x["url"], x["file_ref"]} & used.get(e["id"], set()))
            mark = marks.get(e["id"], {}).get(f"f:{x['uid']}")
            kept = x["date"] <= since and x["date"] > opened and x["date"] >= keep_from and not mark and not used_
            mine.append(dict(x, new=(since < x["date"] <= t) or kept, upcoming=x["date"] > t, used=used_, mark=mark))
        if mine or entry_id is not None:
            out.append({"entry_id": e["id"], "code": e["code"], "since": since, "events": mine})
    return out


TODO_KEYS = {
    "stop": "stop:{관심 등록 id}:v{계획 버전}        손절가 아래 (계획 버전이 바뀌면 다시)",
    "band": "band:{관심 등록 id}:v{계획 버전}        진입 구간 근접",
    "edit": "edit:r{판단 id}                          (더 만들지 않음 — '당일 기록 수정' 팝업. 처리함에 남은 key를 읽으려고 둔다)",
    "plan": "plan:{관심 등록 id}:{계획 수}            대기 단계인데 계획 없음",
    "ev":   "ev:{관심 등록 id}:{근거 수}              관심·조사 단계인데 근거가 적음 (근거를 더하면 다시)",
    "due":  "due:r{판단 id}:{재검토일} · due:i{종목별 이슈 id}:{재검토일}   재검토일 지남 (날짜를 바꾸면 다시)",
    "filing": "filing:{관심 등록 id}:{공시 uid}            새 공시 (근거의 자료로 쓰면 저절로 사라짐)",
    "soon": "soon:{관심 등록 id}:{공시 uid}              다가오는 일정 (앞으로 7일 안의 예고·실적 발표·IR. 날짜가 지나면 사라짐)",
    "retro": "retro:{관심 등록 id}                      청산했는데 복기가 없음 (복기를 쓰면 저절로 사라짐). 적립식·기록 시작 전에 끝난 기간은 올리지 않음",
    "base": "base:{관심 등록 id}:{기록 시작일}          기록 시작 전에 열려 이어진 기간: 기준선(지금 생각)을 근거로 적기 (시작일 뒤 근거·판단이 생기면 사라짐)",
    "auto": "auto:{관심 등록 id}:{매수 수}             최근 매수가 같은 수량으로 잦음: 적립식으로 바꿀지 확인 (방식을 바꾸면 사라짐)",
    "sync": "sync:econindex:{마지막 성공 날짜}          공시 수집 멈춤 (마지막 성공 수집이 30시간 넘게 지남. 수집이 다시 성공하면 사라짐)",
    "trade_reason": "trade_reason:{남은 묶음 수}                매매 이유 적기: 이유가 없는 매매 (journal/tradereason.py. 예전 tidy 줄을 대신한다. 첫 매수 장이 보유 종목 정리를 맡는다. 적으면 수가 줄어 다시 나타남)",
    "snip": "snip:{조각 id}:{확인 날짜}                   일정 조각 (앞으로 7일 안이거나 지난 것. journal/snippets.py. 날짜를 바꾸면 다시)",
    "plan-exp": "plan-exp:{만료 수}:{임박 수}              계획 만료 · 임박 한 줄 (journal/planpolicy.py. 수가 바뀌면 다시)",
    "broken-cand": "broken-cand:{수} · broken-cand:{관심 등록 id}:{r판단 id | t매매 id}   근거 훼손 확인 한 줄 · 종목의 후보에 '아니에요' (새 판단 · 새 매수가 생기면 다시)",
    "watch": "watch:{점검 대상 수}                      관심 점검 한 줄 (journal/watchreview.py. 수가 바뀌면 다시)",
}
_TODO_KEY = re.compile(r"^(stop|band|edit|plan|ev|due|filing|soon|retro|base|auto|sync|tidy|snip|weight|giveback|lev|lossold|nostop|user|mpc|plan-exp|broken-cand|watch):[^\s]{1,200}$")


BAND_NEAR = 1.05
TODO_GROUPS = ("위험", "진입", "재검토", "정리")
RESEARCH_GROUPS = ("수집", "리뷰", "일정", "정기 확인")
OWNER_GROUPS = {"journal": TODO_GROUPS, "research": RESEARCH_GROUPS, "schedule": ()}


def todo_link(svc, view, **ids):
    return {"svc": svc, "view": view, **{k: v for k, v in ids.items() if v is not None}}


def _money(v, currency):
    return f"${v:,.2f}" if currency == "USD" else f"{round(v):,}원"


def _md(day):
    return f"{int(day[5:7])}/{int(day[8:10])}"


def _overdue(due, today):
    n = (date.fromisoformat(today) - date.fromisoformat(due)).days
    return "오늘" if n == 0 else f"{n}일 지남"


def _todo_items(conn):
    return shared("todo_items", conn, lambda: _todo_items_now(conn))


def _todo_items_now(conn):
    today = date.today().isoformat()
    entries = db.rows(conn.execute(
        """SELECT w.id, w.instrument_id, w.stage, w.low_priority, w.mode, w.opened_at, w.closed_at, w.reason, i.name, i.currency,
                  (SELECT close FROM price_bars p WHERE p.instrument_id = i.id ORDER BY date DESC LIMIT 1) AS price
           FROM watchlist_entries w JOIN instruments i ON i.id = w.instrument_id
           WHERE w.status = '활성' ORDER BY w.low_priority, w.id"""))
    research = _research_todos(conn, today)
    if not entries:
        return sorted(research + marketlog.todo_items(conn), key=lambda t: t["score"])
    start = get_setting(conn, "journal_start")
    by_instrument = {e["instrument_id"]: e for e in entries}
    sp_all = _splits(conn)
    active = "SELECT id FROM watchlist_entries WHERE status = '활성'"
    plans, trades = {}, {}
    for pv in conn.execute(f"SELECT * FROM plan_versions WHERE watchlist_entry_id IN ({active}) ORDER BY version"):
        plans.setdefault(pv["watchlist_entry_id"], []).append(dict(pv))
    for t in conn.execute(f"SELECT * FROM trades WHERE watchlist_entry_id IN ({active})"):
        trades.setdefault(t["watchlist_entry_id"], []).append(dict(t))
    reviews = {r["watchlist_entry_id"]: dict(r) for r in conn.execute(
        f"""SELECT * FROM reviews r WHERE r.watchlist_entry_id IN ({active})
            AND r.id = (SELECT MAX(id) FROM reviews x WHERE x.watchlist_entry_id = r.watchlist_entry_id)""")}
    ev_count = dict(conn.execute(
        f"SELECT watchlist_entry_id, COUNT(*) FROM evidence WHERE watchlist_entry_id IN ({active}) GROUP BY watchlist_entry_id").fetchall())
    eps = _group(db.rows(conn.execute(f"SELECT * FROM episodes WHERE watchlist_entry_id IN ({active}) ORDER BY no")), "watchlist_entry_id")
    retros = _group(db.rows(conn.execute(
        f"SELECT id, watchlist_entry_id, episode_id, thesis_result FROM retrospectives WHERE watchlist_entry_id IN ({active})")), "watchlist_entry_id")
    after_start = set()
    if start:
        after_start = {r[0] for r in conn.execute(
            f"""SELECT watchlist_entry_id FROM evidence WHERE watchlist_entry_id IN ({active}) AND as_of >= ?
                UNION SELECT watchlist_entry_id FROM reviews WHERE watchlist_entry_id IN ({active}) AND created_at >= ?""", (start, start))}
    issue_links = db.rows(conn.execute(
        """SELECT ii.id, ii.instrument_id, ii.issue_id, ii.review_on, ii.resolution_condition, iss.title
           FROM instrument_issues ii JOIN issues iss ON iss.id = ii.issue_id
           WHERE ii.review_on IS NOT NULL AND ii.review_on <= ? ORDER BY ii.id""", (today,)))
    new_filings, soon = {}, {}
    soon_until = (date.fromisoformat(today) + timedelta(days=SOON_DAYS)).isoformat()
    for f in _filing_entries(conn, FILING_LOOKBACK_DAYS):
        new_filings[f["entry_id"]] = [x for x in f["events"] if x["new"] and not x["used"] and not x.get("mark") and filings.importance_of(x) == "높음"]
        soon[f["entry_id"]] = sorted((x for x in f["events"] if x["upcoming"] and x["date"] <= soon_until), key=lambda x: x["date"])

    def days_ago(day):
        return (date.fromisoformat(today) - date.fromisoformat(day)).days

    def pct(a, b):
        return (a / b - 1) * 100

    out = []
    for e in entries:
        eid, name, cur, price = e["id"], e["name"], e["currency"], e["price"]
        mine = plans.get(eid, [])
        p = mine[-1] if mine else None
        qty = _position(trades.get(eid, []), conn)["quantity"]
        rv = reviews.get(eid)

        def item(key, group, kind, score, title, desc, **extra):
            link = todo_link("journal", "stock", entry_id=eid, review_id=extra.get("review_id"), episode_no=extra.get("episode_no"),
                             filing_uid=(extra.get("filing") or {}).get("uid"))
            out.append(dict(key=key, group=group, entry_id=eid, kind=kind, score=score, title=title, desc=desc, owner="journal", link=link, **extra))

        if qty and p and price is not None and p["stop_price"] is not None and price < p["stop_price"]:
            item(f"stop:{eid}:v{p['version']}", "위험", "판단", pct(price, p["stop_price"]),
                 f"{name}: 손절가 아래", f"현재 {_money(price, cur)}, 손절 {_money(p['stop_price'], cur)}")
        if not qty and p and p["status"] == "유효" and price is not None and p["entry_high"] is not None \
                and price <= p["entry_high"] * BAND_NEAR and not planpolicy.expired(p, today):
            inside = (p["entry_low"] is None or price >= p["entry_low"]) and price <= p["entry_high"]
            low = _money(p["entry_low"], cur) if p["entry_low"] is not None else "없음"
            item(f"band:{eid}:v{p['version']}", "진입", "매매", -99 if inside else pct(price, p["entry_high"]),
                 f"{name}: 진입 구간 안" if inside else f"{name}: 진입 구간까지 {pct(price, p['entry_high']):.1f}%",
                 f"구간 {low}~{_money(p['entry_high'], cur)}")
        auto = e["mode"] == "적립식"
        sp = sp_all.get(e["instrument_id"])
        span = _period_span(e, trades.get(eid, []), sp)
        liq = _liquidated_on(trades.get(eid, []), sp)
        if e["stage"] == "대기" and not auto and not liq and not (p and p["status"] in ("초안", "유효", "보류")):
            item(f"plan:{eid}:{len(mine)}", "정리", "계획", -2, f"{name}: 계획 없음", "대기 단계예요. 계획을 세우세요.")
        if rv and rv["review_on"] and rv["review_on"] <= today:
            due = rv["review_on"]
            item(f"due:r{rv['id']}:{due}", "재검토", "판단", -days_ago(due), f"{name}: 판단 재검토 ({_overdue(due, today)})",
                 f"다음: {rv['next_action']}" if rv["next_action"] else f"{_md(due)} 재검토일", review_id=rv["id"], held=qty > 0)
        for f in new_filings.get(eid, []):
            down = f.get("direction") == "down"
            item(f"filing:{eid}:{f['uid']}", "재검토", "근거", -days_ago(f["date"]) - 0.5 - (FILING_LOOKBACK_DAYS if down else 0),
                 f"{name}: 새 공시 {f['title']}{FILING_ARROW.get(f.get('direction'), '')}",
                 f"{_md(f['date'])} · {f['info'] or '판단을 다시 확인하세요.'}", filing=f)
        for f in soon.get(eid, []):
            left = -days_ago(f["date"])
            held = qty > 0 and f["kind"] == "주주환원일정"
            when = " ".join(x for x in (_md(f["date"]), f.get("time_text")) if x)
            item(f"soon:{eid}:{f['uid']}", "재검토", "근거", left - SOON_DAYS * (2 if held else 1) - 0.5, f"{name}: 일정 {f['title']}",
                 f"{when} ({left}일 뒤) · {'보유 중 · ' if held else ''}{f['info'] or '확인할 것을 미리 적으세요.'}", filing=f)
        missing = _episode_state(_episode_list(eps.get(eid, []), trades.get(eid, []), retros.get(eid, []), e["mode"], start, conn))[2]
        if missing:
            item(f"retro:{eid}", "정리", "복기", -3, f"{name}: {missing[0]}회차 복기 없음" if len(missing) == 1 else f"{name}: 복기 없는 회차 {len(missing)}개",
                 "청산했어요. 복기를 남기세요." if len(missing) == 1 else f"{' · '.join(map(str, missing[:5]))}{' …' if len(missing) > 5 else ''}회차예요. 오래된 회차부터 복기를 남기세요.",
                 episode_no=missing[0])
        n_ev = ev_count.get(eid, 0)
        if e["stage"] in ("관심", "조사") and not auto and not e["low_priority"] and n_ev <= 1:
            item(f"ev:{eid}:{n_ev}", "정리", "근거", n_ev, f"{name}: 근거 {n_ev}건", "근거를 추가하세요.")
        if start and span["start"] < start and span["end"] is None and eid not in after_start and trades.get(eid):
            item(f"base:{eid}:{start}", "정리", "근거", -2.5, f"{name}: 기준선 적기", f"{_md(start)} 전부터 이어진 기간이에요. 지금 생각을 근거로 적으세요.")
        cand = None if auto else _auto_candidate(trades.get(eid, []), today)
        if cand:
            item(f"auto:{eid}:{cand['n']}", "정리", "방식", -2.2, f"{name}: 적립식으로 바꿀까요?",
                 f"최근 {AUTO_DAYS}일 매수 {cand['n']}건, 대부분 {cand['quantity']:g}주예요.", mode="적립식")
    for l in issue_links:
        e = by_instrument.get(l["instrument_id"])
        if not e:
            continue
        due = l["review_on"]
        out.append(dict(key=f"due:i{l['id']}:{due}", group="재검토", entry_id=e["id"], kind="근거", score=-days_ago(due),
                        title=f"{e['name']}: 이슈 재검토 ({_overdue(due, today)})",
                        desc=f"{l['title']} · {l['resolution_condition']}" if l["resolution_condition"] else l["title"],
                        issue_id=l["issue_id"], instrument_issue_id=l["id"], owner="journal",
                        held=_position(trades.get(e["id"], []), conn)["quantity"] > 0,
                        link=todo_link("journal", "stock", entry_id=e["id"], issue_id=l["issue_id"])))
    out += process.todo_items(conn, entries, plans, trades, reviews, today, _fx(conn)["usdkrw"])
    t = tradereason.todo_item(conn)
    if t:
        out.append(t)
    w = snippets.weak_evidence_todo(conn)
    if w:
        out.append(w)
    wr = watchrules.todo_item(conn)
    if wr:
        out.append(wr)
    lg = ledgerlink.todo_item(conn)
    if lg:
        out.append(lg)
    fj = forecast.todo_item(conn, today)
    if fj:
        out.append(fj)
    pg = pledges.todo_item(conn)
    if pg:
        out.append(pg)
    bn = brokernotes.todo_item(conn)
    if bn:
        out.append(bn)
    out += planpolicy.todo_items(conn, today)
    out += marketlog.todo_items(conn)
    return sorted(out + research, key=lambda t: t["score"])


def _research_todos(conn, today):
    out = []
    stall = filings.stall_todo()
    if stall:
        out.append(stall)
    out += snippets.todo_items(conn, today)
    from journal import research
    out += research.routine_todos(conn, today)
    out += mpc.todo_items(conn, today)
    out += reactions.todo_items(conn, today)
    return out


FX_DEFAULT = 1400.0
PORTFOLIO_DAYS = 250


def _group(rows, key):
    out = {}
    for r in rows:
        out.setdefault(r[key], []).append(r)
    return out


def _fx(conn):
    r = conn.execute("SELECT date, close FROM macro_bars WHERE symbol = 'KRW=X' ORDER BY date DESC LIMIT 1").fetchone()
    if r:
        return {"usdkrw": r["close"], "date": r["date"], "source": "yahoo"}
    return {"usdkrw": FX_DEFAULT, "date": None, "source": "기본값"}


def _fx_table(conn):
    rows = conn.execute("SELECT date, close FROM macro_bars WHERE symbol = 'KRW=X' AND close IS NOT NULL ORDER BY date").fetchall()
    return [r["date"] for r in rows], [r["close"] for r in rows]


FX_GAP_DAYS = 7


def _fx_lookup(table, day):
    import bisect
    dates, closes = table
    i = bisect.bisect_right(dates, day[:10]) - 1
    if i < 0:
        return None
    if dates[i] != day[:10] and (date.fromisoformat(day[:10]) - date.fromisoformat(dates[i])).days > FX_GAP_DAYS:
        return None
    return closes[i]


def _fx_est(table, day):
    r = _fx_lookup(table, day)
    if r is not None:
        return r, False
    import bisect
    dates, closes = table
    if not closes:
        return FX_DEFAULT, True
    return closes[max(bisect.bisect_right(dates, day[:10]) - 1, 0)], True


def fx_on(conn, day):
    r = conn.execute("SELECT close FROM macro_bars WHERE symbol = 'KRW=X' AND close IS NOT NULL AND date <= ? ORDER BY date DESC LIMIT 1",
                     (day[:10],)).fetchone()
    return r["close"] if r else None


BENCHMARKS = (("코스피", "^KS11"), ("S&P 500", "^GSPC"))
XIRR_MIN_DAYS = 30


def _xirr(flows):
    if not flows or not any(a < 0 for _, a in flows) or not any(a > 0 for _, a in flows):
        return None
    d0 = date.fromisoformat(flows[0][0])
    ts = [((date.fromisoformat(d) - d0).days / 365.0, a) for d, a in flows]
    npv = lambda r: sum(a / (1 + r) ** t for t, a in ts)
    lo, hi = -0.9999, 10.0
    f_lo, f_hi = npv(lo), npv(hi)
    if f_lo * f_hi > 0:
        return None
    for _ in range(200):
        mid = (lo + hi) / 2
        f_mid = npv(mid)
        if abs(f_mid) < 1e-6:
            break
        if f_lo * f_mid < 0:
            hi = mid
        else:
            lo, f_lo = mid, f_mid
    return (lo + hi) / 2


SPLIT_RATIOS = (2, 3, 4, 5, 8, 10, 20, 25, 50, 100)
SPLIT_TOLERANCE = 0.15


def _returns(conn, table=None, today=None):
    import bisect
    first = conn.execute("SELECT MIN(occurred_on) FROM cash_events WHERE kind = '입금'").fetchone()[0]
    if not first:
        return None
    accts = [r[0] for r in conn.execute("SELECT DISTINCT account FROM cash_events")]
    q = ",".join("?" * len(accts))
    table = table or _fx_table(conn)
    events = _group(db.rows(conn.execute(
        f"SELECT occurred_on, kind, currency, amount, fx_rate FROM cash_events WHERE account IN ({q}) ORDER BY occurred_on, id", accts)), "occurred_on")
    trades = db.rows(conn.execute(
        f"""SELECT t.traded_on, t.side, t.price, t.quantity, t.fee, t.tax, w.instrument_id, i.currency
            FROM trades t JOIN watchlist_entries w ON w.id = t.watchlist_entry_id JOIN instruments i ON i.id = w.instrument_id
            WHERE t.account IN ({q}) ORDER BY t.traded_on, t.id""", accts))
    splits = _splits(conn)
    if splits:
        trades = [u for t in trades for u in _unit_trades([t], splits.get(t["instrument_id"]))]
    by_day = _group(trades, "traded_on")
    inst = sorted({t["instrument_id"] for t in trades})
    bars = {}
    if inst:
        for r in conn.execute(f"SELECT instrument_id, date, close FROM price_bars WHERE instrument_id IN ({','.join('?' * len(inst))}) ORDER BY date", inst):
            b = bars.setdefault(r["instrument_id"], ([], []))
            b[0].append(r["date"])
            b[1].append(r["close"])
    bench_tab = {name: tuple(map(list, zip(*conn.execute("SELECT date, close FROM macro_bars WHERE symbol = ? AND close IS NOT NULL ORDER BY date", (sym,)).fetchall())))
                 or ([], []) for name, sym in BENCHMARKS}
    cur_of = {t["instrument_id"]: t["currency"] for t in trades}

    def close_at(iid, ds):
        b = bars.get(iid)
        if not b:
            return None
        i = bisect.bisect_right(b[0], ds) - 1
        return b[1][i] if i >= 0 else None

    cash, qty, last_px = {}, {}, {}
    principal = flow = 0.0
    prev_total, index = 0.0, 1.0
    series, flows = [], []
    est_days = 0
    end = date.fromisoformat(today or date.today().isoformat())
    d = date.fromisoformat(min([first] + [t["traded_on"] for t in trades[:1]] + list(events)[:1]))
    while d <= end:
        ds = d.isoformat()
        rate, rate_est = _fx_est(table, ds)
        for ev in events.get(ds, []):
            cash[ev["currency"]] = cash.get(ev["currency"], 0.0) + ev["amount"]
            day_amt = ev["amount"] * (1.0 if ev["currency"] == "KRW" else rate)
            if ev["kind"] in ("입금", "출금"):
                amt = day_amt if ev["currency"] == "KRW" or not ev["fx_rate"] else ev["amount"] * ev["fx_rate"]
                principal += amt
                flow += day_amt
                flows.append((ds, -amt))
            elif ev["kind"] == "환전" and rate_est:
                flow += day_amt
        for t in by_day.get(ds, []):
            gross, cost, cur = t["price"] * t["quantity"], _cost(t), t["currency"]
            cash[cur] = cash.get(cur, 0.0) + (gross - cost if t["side"] == "매도" else -(gross + cost))
            qty[t["instrument_id"]] = qty.get(t["instrument_id"], 0.0) + (t["quantity"] if t["side"] == "매수" else -t["quantity"])
            last_px[t["instrument_id"]] = t["price"]
        if d.weekday() < 5:
            holding = 0.0
            for iid, n in qty.items():
                if n <= 1e-9:
                    continue
                px = close_at(iid, ds) or last_px[iid]
                holding += n * px * (rate if cur_of[iid] == "USD" else 1.0)
            cash_krw = sum(v * (1.0 if c == "KRW" else rate) for c, v in cash.items())
            total = holding + cash_krw
            base = prev_total + flow
            if base > 0 and ds >= first:
                index *= total / base
            if ds >= first:
                est = rate_est and (any(abs(v) > 1e-9 for c, v in cash.items() if c != "KRW") or any(n > 1e-9 and cur_of[i] != "KRW" for i, n in qty.items()))
                est_days += est
                series.append({"date": ds, "total": round(total), "principal": round(principal), "cash": round(cash_krw), "index": round(index, 6),
                               **({"fx_est": True} if est else {})})
            prev_total, flow = total, 0.0
        d += timedelta(days=1)
    if not series:
        return None
    days = (date.fromisoformat(series[-1]["date"]) - date.fromisoformat(first)).days
    xirr = _xirr(flows + [(series[-1]["date"], series[-1]["total"])]) if days >= XIRR_MIN_DAYS else None
    bench = {}
    for name, (ds_, cs_) in bench_tab.items():
        out = []
        for p in series:
            i = bisect.bisect_right(ds_, p["date"]) - 1
            out.append(cs_[i] if i >= 0 else None)
        bench[name] = out
    return {"since": first, "series": series, "xirr": xirr, "days": days,
            "bench": bench, "fx_est_days": est_days, "fx_from": table[0][0] if table[0] else None}


BACKDATE_DAYS = 3
EDIT_ENTITIES = {"evidence": "evidence", "reviews": "reviews", "trades": "trades"}


STATS_MIN_N = 10
STATS_TOP = 10


MACRO = macro_mod.MACRO


ALL_TABLES = (
    "interview_proposals", "interview_turns", "interview_sessions",
    "mpc_review_snippets", "mpc_reviews", "mpc_topic_titles",
    "user_todos", "todo_snooze", "event_reactions", "judgments", "event_snippets", "event_instruments", "events",
    "snippet_issues", "issue_snippets", "snippet_sources", "todo_done", "day_marks", "day_sessions", "routines", "watch_hits", "watch_rules", "stop_waivers", "stop_lines",
    "pledge_events", "pledges",
    "forecasts", "scenarios",
    "evidence_check_marks",
    "retrospectives", "review_evidence", "evidence_notes", "trades", "episodes", "plan_versions", "evidence", "reviews",
    "instrument_issues", "issue_sources", "sources", "issues", "activity_log", "watchlist_entries",
    "quick_memos", "form_drafts",
    "market_logs", "daily_briefs", "daily_wraps",
    "broker_notes",
    "stock_transfers", "accounts",
    "stock_splits",
    "target_weights", "price_bars", "instrument_aliases", "instruments", "broker_imports", "broker_cash", "broker_positions", "cash_events", "settings",
)


@route("GET", r"/presets")
def list_presets(conn, query, body):
    return {"active": db.active_preset(), "presets": db.list_presets()}


@route("POST", r"/presets")
def create_preset(conn, query, body):
    name = db.create_preset(_text(body, "name", True, 40))
    if body.get("select", True):
        db.set_active_preset(name)
    return {"ok": True, "name": name, "active": db.active_preset()}


from journal import broker
from journal import tradereason
from journal import health
from journal import splits
from journal import snippets
from journal import events as events_mod
from journal import reactions

from journal import research
from journal import stoploss
from journal import mpc

from journal import addbuy
from journal import memos
from journal import marketlog
from journal import pledges

from journal import plancheck


from journal import watchreview

from journal import planpolicy

from journal import watchrules

from journal import forecast

from journal import ledgerlink


from journal import aftersell

from journal import sources


from journal import brokernotes

from journal import evcheck


from journal import accounts, transfers
from journal import interview
