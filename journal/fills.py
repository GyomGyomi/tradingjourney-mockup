import os
from datetime import date, timedelta

from journal import api, broker, db, episodes

FILL_DIR = os.path.join(broker.IMPORT_DIR, "체결")
FILL_HEAD = ("일자", "거래구분", "종목명", "수량", "단가")
SETTLE_KR, SETTLE_US = 2, 1
KR_MARKETS, US_MARKETS = ("KOSPI", "KOSDAQ"), ("NASDAQ", "NYSE", "AMEX")
HOLIDAYS = {
    "KR": {"2026-12-25", "2026-12-31",
           "2027-01-01", "2027-02-08", "2027-02-09", "2027-03-01", "2027-05-05", "2027-05-13", "2027-08-16",
           "2027-09-14", "2027-09-15", "2027-09-16", "2027-10-04", "2027-10-11", "2027-12-27", "2027-12-31"},
    "US": {"2026-11-26", "2026-12-25",
           "2027-01-01", "2027-01-18", "2027-02-15", "2027-03-26", "2027-05-31", "2027-06-18", "2027-07-05",
           "2027-09-06", "2027-11-25", "2027-12-24"},
}
HOLIDAYS_UNTIL = "2027-12-31"


class Calendar:

    def __init__(self, conn, region="KR"):
        markets = KR_MARKETS if region == "KR" else US_MARKETS
        self.days = {r[0] for r in conn.execute(
            f"SELECT DISTINCT p.date FROM price_bars p JOIN instruments i ON i.id = p.instrument_id WHERE i.market IN ({', '.join('?' * len(markets))})", markets)}
        self.last = max(self.days) if self.days else ""
        self.first = min(self.days) if self.days else ""
        self.holidays = HOLIDAYS[region]

    def is_open(self, d):
        if self.first and self.first <= d <= self.last:
            return d in self.days
        return date.fromisoformat(d).weekday() < 5 and d not in self.holidays

    def knows(self, d):
        if self.first and d < self.first:
            return False
        return (self.first and d <= self.last) or d <= HOLIDAYS_UNTIL

    def shift_known(self, d, n):
        out = self.shift(d, n)
        lo, hi = min(d, out), max(d, out)
        return out if self.knows(lo) and self.knows(hi) else None

    def shift(self, d, n):
        step, cur = (1 if n > 0 else -1), date.fromisoformat(d)
        for _ in range(abs(n)):
            cur += timedelta(days=step)
            while not self.is_open(cur.isoformat()):
                cur += timedelta(days=step)
        return cur.isoformat()


EST_DAYS = 365
EST_DEFAULT = {"fee": 0.00015, "tax": 0.002}


