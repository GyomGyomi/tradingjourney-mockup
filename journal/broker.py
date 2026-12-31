import json
import os
import re

from journal import api, db, resolve

SOURCES = ("파일", "한투", "수기")
IMPORT_DIR = os.path.join(db.DATA_DIR, "imports")
IMPORT_EXT = (".csv", ".xlsx", ".xlsm", ".txt")
_YEAR = re.compile(r"(20\d\d)")
IMPORT_HISTORY = 30
PREVIEW_ROWS = 2000

COLUMN_ALIASES = {
    "date": ("거래일자", "거래일", "체결일자", "체결일", "주문일자", "일자", "날짜", "매매일", "매매일자", "date", "거래날짜"),
    "code": ("종목코드", "종목번호", "코드", "티커", "ticker", "symbol", "code", "종목번호(코드)"),
    "name": ("종목명", "종목", "종목이름", "name", "상품명"),
    "side": ("매매구분", "거래구분", "거래종류", "구분", "매수매도", "매매", "side", "거래명", "적요", "거래유형"),
    "quantity": ("체결수량", "거래수량", "수량", "주문수량", "qty", "quantity", "체결량"),
    "price": ("체결단가", "거래단가", "단가", "체결가", "체결가격", "가격", "price", "평균단가"),
    "amount": ("거래금액", "체결금액", "약정금액", "금액", "amount"),
    "fee": ("수수료", "매매수수료", "제수수료", "fee", "commission"),
    "tax": ("세금", "제세금", "거래세", "제세금합", "tax"),
    "cash": ("예수금", "거래후예수금", "거래후잔액", "잔액", "정산후예수금", "예수금잔액", "balance"),
    "cash_fx": ("외화예수금", "외화잔액", "달러예수금"),
    "currency": ("통화", "통화코드", "거래통화", "currency"),
    "market": ("시장", "시장구분", "거래소", "market", "exchange"),
    "note": ("비고", "메모", "주문번호", "거래번호", "note"),
    "balance": ("유가잔고", "거래후잔고수량", "잔고수량", "보유수량"),
    "flow_kind": ("현금흐름종류",),
    "flow_amount": ("현금흐름금액",),
    "flow_rate": ("적용환율",),
    "flow_no": ("현금흐름번호",),
    "move_qty": ("대체수량",),
    "move_balance": ("대체잔고",),
}
BUY_WORDS = ("매수", "buy", "bought", "매입")
SELL_WORDS = ("매도", "sell", "sold")
_KR_CODE = re.compile(r"^[0-9]{6}$|^[0-9][0-9A-Z]{5}$")
_US_CODE = re.compile(r"^[A-Z][A-Z0-9.\-]{0,9}$")
_DATE_RE = re.compile(r"(\d{4})\D?(\d{2})\D?(\d{2})")


TWO_LINE_HEAD = ("거래일자", "거래종류")
TWO_LINE_OUT = ["거래일자", "종목코드", "종목명", "매매구분", "수량", "단가", "수수료", "세금", "예수금", "외화예수금", "통화", "비고", "유가잔고", "금액",
                "현금흐름종류", "현금흐름금액", "적용환율", "현금흐름번호", "대체수량", "대체잔고"]

MIRAE_KINDS = {
    "배당금입금": "배당", "배당금외화입금": "배당", "ETF/상장클래스 분배금입금": "분배금",
    "배당세금출금": "세금", "외화예탁금세금출금": "세금", "세금환급": "세금", "해외주식현지과세환급금": "세금",
    "예탁금이용료입금": "이자", "외화예탁금이용료입금": "이자",
    "이체입금": "입금", "계좌대체입금": "입금", "계좌대체출금": "출금",
    "이체출금": "출금",
    "외화매수원화출금": "환전", "외화매수원화출금(미수)": "환전", "외화매수외화입금": "환전",
    "외화매도외화출금": "환전", "외화매도원화입금": "환전", "선환전차액입금": "환전", "선환전차액출금": "환전",
    "종목합병입고(해외)": "기타", "양도소득 종목합병출고(해외)": "기타", "해외주식티커변경": "기타",
}
MIRAE_TRADE_KINDS = {"주식매수입고", "주식매도출고", "주식매수출금", "주식매도입금",
                     "해외주식매수입고", "해외주식매도출고", "해외주식매수출금", "해외주식매도입금"}


_MOVE_RE = re.compile(r"(대체|이체|타사|이관).*(입고|출고)|(입고|출고).*(대체|이체|타사|이관)")
_NOT_MOVE_RE = re.compile(r"매수|매도|합병|분할|병합|감자|배당|무상|유상|공모|청약|티커")


ONE_LINE_HEAD = {"거래일자", "거래번호", "거래종류", "종목명", "입출금액", "예수금", "유가잔고"}


_LOOKUP_CACHE = {}
LOOKUP_LIMIT = 50


POS_TOL_ABS = 2.0
POS_TOL_PCT = 0.01


HEADER_KEY = "broker_header:"


_OWN_HEAD, _OWN_KEYS = {"대체수량", "대체잔고"}, {"move_qty", "move_balance"}


def latest_cash(conn):
    return db.rows(conn.execute(
        """SELECT * FROM broker_cash b WHERE as_of = (SELECT MAX(as_of) FROM broker_cash x WHERE x.account = b.account AND x.currency = b.currency)
           ORDER BY account, currency"""))


def latest_positions(conn):
    rows = db.rows(conn.execute(
        "SELECT * FROM broker_positions b WHERE as_of = (SELECT MAX(as_of) FROM broker_positions x WHERE x.account = b.account)"))
    codes = sorted({r["code"] for r in rows if r["eval_amount"] is None and r["current_price"] is None})
    closes = {}
    if codes:
        for code, close, d in conn.execute(
                f"""SELECT i.code, p.close, p.date FROM instruments i JOIN price_bars p
                      ON p.instrument_id = i.id AND p.date = (SELECT MAX(date) FROM price_bars x WHERE x.instrument_id = i.id)
                    WHERE i.code IN ({','.join('?' * len(codes))}) ORDER BY p.date""", codes):
            closes[code] = (close, d)
    for r in rows:
        r["close_date"] = None
        if r["eval_amount"] is not None:
            r["value"], r["value_by"] = r["eval_amount"], "계좌"
        elif r["current_price"] is not None:
            r["value"], r["value_by"] = r["quantity"] * r["current_price"], "계좌"
        elif r["code"] in closes:
            close, r["close_date"] = closes[r["code"]]
            r["value"], r["value_by"] = r["quantity"] * close, "종가"
        else:
            r["value"], r["value_by"] = None, None
    rows.sort(key=lambda r: (r["account"], r["value"] is None, -(r["value"] or 0)))
    return rows


NO_ACCOUNT = "미지정"


def reconcile(conn, by_account=False):
    entries = db.rows(conn.execute(
        """SELECT w.id, w.instrument_id, i.code, i.name, i.market, i.currency FROM watchlist_entries w JOIN instruments i ON i.id = w.instrument_id
           WHERE w.status = '활성'"""))
    trades = api._group(db.rows(conn.execute(
        "SELECT t.* FROM trades t JOIN watchlist_entries w ON w.id = t.watchlist_entry_id WHERE w.status = '활성'")), "watchlist_entry_id")
    from journal import transfers
    positions = latest_positions(conn)
    accts = {t["account"] or NO_ACCOUNT for ts in trades.values() for t in ts} | {p["account"] for p in positions}
    subs = {a: {eid: [t for t in ts if (t["account"] or NO_ACCOUNT) == a] for eid, ts in trades.items()} for a in accts}
    held = {}
    moved = {m["instrument_id"] for m in transfers.live(conn)}
    if moved:
        for e in entries:
            if e["instrument_id"] in moved and trades.get(e["id"]):
                held[e["id"]] = {p["account"] or NO_ACCOUNT: p for p in transfers.by_account(conn, trades[e["id"]]) or []}
        accts |= {a for by in held.values() for a in by if a != transfers.IN_TRANSIT}
        qty = {}
        for e in entries:
            for a, p in held.get(e["id"], {}).items():
                qty.setdefault(a, {})[e["code"]] = qty.get(a, {}).get(e["code"], 0.0) + p["quantity"]
        positions = transfers.adjusted_positions(conn, positions, qty)
    if by_account:
        return {a: _reconcile_rows(entries, subs.get(a, {}), [p for p in positions if p["account"] == a], conn, {eid: by.get(a) for eid, by in held.items()})
                for a in sorted(accts)}
    return _reconcile_rows(entries, trades, positions, conn, transit=transfers.in_transit(conn) if moved else {})


def _reconcile_rows(entries, trades, positions, conn=None, held=None, transit=None):
    code_of = {e["id"]: e["code"] for e in entries}
    pending = {}
    for eid, ts in trades.items():
        for t in ts:
            if (t.get("external_id") or "").startswith("fill:"):
                pending[code_of.get(eid)] = pending.get(code_of.get(eid), 0.0) + (t["quantity"] if t["side"] == "매수" else -t["quantity"])
    journal = {}
    for e in entries:
        pos = (held[e["id"]] or {"quantity": 0.0}) if held and e["id"] in held else api._position(trades.get(e["id"], []), conn)
        if pos["quantity"] > 0:
            j = journal.setdefault(e["code"], {"entry_id": e["id"], "name": e["name"], "market": e["market"], "currency": e["currency"], "quantity": 0.0, "cost": 0.0})
            j["quantity"] += pos["quantity"]
            j["cost"] += pos["quantity"] * (pos["avg_cost"] or 0)
    broker = {}
    for p in positions:
        b = broker.setdefault(p["code"], {**p, "quantity": 0.0, "accounts": []})
        b["quantity"] += p["quantity"]
        b["accounts"].append(p["account"])
        b["moved"] = b.get("moved", 0.0) + p.get("transfer_adj", 0.0)
    rows = []
    for code in sorted(set(journal) | set(broker)):
        j, b = journal.get(code), broker.get(code)
        jq, bq = (j or {}).get("quantity", 0.0), (b or {}).get("quantity", 0.0)
        pend, way = pending.get(code, 0.0), (transit or {}).get(code, 0.0)
        status = ("일치" if j and b and abs(jq - bq) < 1e-6 else "결제 대기" if abs(pend) > 1e-9 and abs(jq - bq - pend) < 1e-6
                  else "이체 중" if way > 1e-9 and abs(jq - bq - pend - way) < 1e-6
                  else "수량 다름" if j and b else "일지에만" if j else "계좌에만")
        rows.append({"code": code, "name": (b or j)["name"], "market": (j or b).get("market"), "currency": (j or b).get("currency") or "KRW",
                     "status": status, "journal_qty": jq, "broker_qty": bq, "diff": jq - bq,
                     "journal_avg": (j["cost"] / jq) if j and jq else None, "broker_avg": (b or {}).get("avg_price"),
                     "current_price": (b or {}).get("current_price"), "entry_id": (j or {}).get("entry_id"),
                     "accounts": (b or {}).get("accounts", []), "as_of": (b or {}).get("as_of"), "pending_qty": pend,
                     "transfer_adj": (b or {}).get("moved", 0.0), "transit_qty": way})
    order = {"수량 다름": 0, "계좌에만": 1, "일지에만": 2, "이체 중": 3, "결제 대기": 4, "일치": 5}
    rows.sort(key=lambda r: (order[r["status"]], r["name"]))
    return rows


def status(conn):
    from journal import tradereason
    from journal import kis
    imports = db.rows(conn.execute("SELECT * FROM broker_imports ORDER BY id DESC LIMIT ?", (IMPORT_HISTORY,)))
    for im in imports:
        try:
            im["detail"] = json.loads(im["detail"]) if im["detail"] else {}
        except ValueError:
            im["detail"] = {}
        im["detail"]["skipped"] = (im["detail"].get("skipped") or [])[:20]
    from journal import sources
    ledger = [r for r in sources.read_ledger() if not r.get("undone")]
    for im in imports:
        if im.get("source") == "파일" and im.get("file_name"):
            hit = [r for r in ledger if r.get("saved") == f"imports/{im['file_name']}" and (r.get("at") or "") <= (im.get("imported_at") or "")]
            if hit:
                r = hit[-1]
                im["upload"] = {"original": r.get("original"), "at": r.get("at"), "from": r.get("from"), "to": r.get("to")}
    snap = conn.execute("SELECT MAX(as_of) FROM broker_positions").fetchone()[0]
    return {"cash": latest_cash(conn), "positions": latest_positions(conn), "positions_as_of": snap, "reconcile": reconcile(conn),
            "reconcile_by_account": reconcile(conn, by_account=True), "accounts": accounts(conn), "cash_summary": cash_summary(conn),
            "imports": imports, "kis": kis.config_status(kis.profile_for(conn)), "sources": {s: n for s, n in conn.execute("SELECT source, COUNT(*) FROM trades GROUP BY source")},
            "manual": resolve.manual_count(conn), "trade_reason": tradereason.count(conn)}


def accounts(conn):
    names = {r[0] for r in conn.execute(
        """SELECT account FROM trades WHERE account IS NOT NULL UNION SELECT account FROM broker_cash
           UNION SELECT account FROM broker_positions UNION SELECT account FROM cash_events
           UNION SELECT from_account FROM stock_transfers WHERE status IN ('진행', '완료') UNION SELECT to_account FROM stock_transfers WHERE status IN ('진행', '완료')""")}
    names.discard(NO_ACCOUNT)
    out = sorted(names)
    if conn.execute("SELECT 1 FROM trades WHERE account IS NULL LIMIT 1").fetchone():
        out.append(NO_ACCOUNT)
    return out


def cash_summary(conn):
    return db.rows(conn.execute(
        """SELECT account, kind, currency, SUM(amount) AS amount, COUNT(*) AS n,
                  SUM(CASE WHEN kind = '환전' AND currency <> 'KRW' AND amount > 0 AND fx_rate IS NOT NULL THEN amount END) AS fx_bought,
                  SUM(CASE WHEN kind = '환전' AND currency <> 'KRW' AND amount > 0 AND fx_rate IS NOT NULL THEN amount * fx_rate END) AS fx_bought_krw
           FROM cash_events GROUP BY account, kind, currency ORDER BY account, kind, currency"""))


CASH_PAGE = 50


REAL_PRESET = "거래내역"


IMPORT_REASON = "%: 거래내역에 있는 종목"
IMPORT_CLOSE = "%: 청산 뒤 다시 매수하여 새 기간을 연다"


REIMPORT_KEEP = ("instruments", "price_bars", "stock_splits", "accounts", "stock_transfers")
