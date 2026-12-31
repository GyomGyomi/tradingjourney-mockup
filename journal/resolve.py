import re


from journal import api, db, episodes, prices

_UA = {"User-Agent": "Mozilla/5.0"}
NAVER_AC = "https://ac.stock.naver.com/ac"
YAHOO_SEARCH = "https://query2.finance.yahoo.com/v1/finance/search"
ONLINE = True

_ETF_BRANDS = ("KODEX", "TIGER", "SOL", "RISE", "ACE", "KBSTAR", "HANARO", "KOSEF", "ARIRANG", "PLUS", "TIMEFOLIO", "KIWOOM",
               "WON", "1Q", "TRUSTON", "UNICORN", "FOCUS", "VITA", "KoAct", "TREX", "ITF", "BNK")
_BRAND_RE = re.compile(r"(?<![A-Za-z0-9])(" + "|".join(re.escape(b) for b in _ETF_BRANDS) + r")(?![A-Za-z])", re.I)
_HANGUL = re.compile(r"[가-힣]")
_ETF_TAIL = re.compile(r"\s*(증권상장지수투자신탁|상장지수투자신탁|증권상장지수|증권상장지|증권상장|증권상|증권투자신탁).*$")
_BRACKETS = re.compile(r"\s*[\[(（][^\[\]()（）]*[\])）]?\s*$")
_STOCK_TAIL = re.compile(r"(보통주|\(보통\))$")
_PREF_TAIL = re.compile(r"(\d?)우선주$")
_US_EXCHANGE = {"NMS": "NASDAQ", "NGM": "NASDAQ", "NCM": "NASDAQ", "NAS": "NASDAQ", "NYQ": "NYSE", "PCX": "AMEX", "ASE": "AMEX", "BTS": "AMEX"}

_cache = {}


def manual_count(conn):
    return conn.execute("SELECT COUNT(*) FROM instruments WHERE is_manual = 1").fetchone()[0]
