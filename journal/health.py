from journal import api, db, filings, prices

CASH_CONFIRM_DAYS = 30
ESTIMATE_DAYS = 7
MANUAL_STALE_DAYS = 7
SNAPSHOT_STALE_DAYS = 30
GRADES = ("정상", "주의", "경고")
PRICE_STATUS = ("수기 필요", "종가 누락", "수기 오래됨", "정상")
PRICE_GRADE = {"정상": "정상", "종가 누락": "주의", "수기 오래됨": "주의", "수기 필요": "경고"}


def _region(currency):
    return "한국" if currency == "KRW" else "미국"


def latest_trading_days(conn):
    out = {"한국": None, "미국": None}
    for cur, d in conn.execute(
            """SELECT i.currency, MAX((SELECT p.date FROM price_bars p WHERE p.instrument_id = i.id AND p.source <> '수기' ORDER BY p.date DESC LIMIT 1))
               FROM instruments i GROUP BY i.currency"""):
        r = _region(cur)
        if d and (out[r] is None or d > out[r]):
            out[r] = d
    return out


PENDING = "COALESCE(external_id, '') LIKE 'fill:%'"
