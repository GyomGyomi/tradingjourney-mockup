from journal import api, db, plancheck, stoploss

REASONS = stoploss.BELOW_STOP_REASONS
REASONS_WARN = stoploss.BELOW_STOP_WARN
EVIDENCE_STATES = ("강해짐", "그대로", "약해짐", "깨짐", "확인 안 함")
EVIDENCE_WEAK = ("약해짐", "깨짐")
ACCOUNT_RISK_PCT = 6.0
EPS = 1e-9


NAMES = {"price": "가격", "qty": "수량", "fee": "수수료", "pct": "계좌 위험"}


NO_REASON = "이유 없음"
NO_EVIDENCE = "없음"
MIN_SAMPLE = 5
