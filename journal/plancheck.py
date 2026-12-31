from datetime import date

from journal import api, db, stoploss

SETTING_KEY = "plan_check"
DEFAULT_RULE = {"rr_min": 1.5, "loss_pct": 2.0}
TIMINGS = ("사기 전", "기록과 함께", "진입 후", "계획 없었음", "모름")
AFTER_BUY = "진입 후 작성"
WITH_MINUTES = 5
OPEN_PLAN = ("초안", "유효", "보류")
EPS = 1e-9


def _rate(conn, cur, day=None):
    if cur == "KRW":
        return 1.0
    if cur != "USD":
        return None
    fx = api._fx(conn)
    return (api.fx_on(conn, day) if day else None) or (None if fx["source"] == "기본값" else fx["usdkrw"])


def capital(conn):
    return api.memoized(conn, "plancheck.capital", lambda: _capital(conn))


def _capital(conn):
    info = api._fx(conn)
    fx, guessed = info["usdkrw"], info.get("source") == "기본값"
    total, usd = 0.0, False
    for h in stoploss._held(conn):
        px = h["price"] if h["price"] is not None else h["avg"]
        rate = 1.0 if h["currency"] == "KRW" else fx if h["currency"] == "USD" else None
        if rate is not None and px is not None:
            total += h["qty"] * px * rate
            usd = usd or h["currency"] == "USD"
    for c in conn.execute("SELECT currency, cash FROM broker_cash b WHERE as_of = (SELECT MAX(as_of) FROM broker_cash x WHERE x.account = b.account AND x.currency = b.currency)"):
        rate = 1.0 if c["currency"] == "KRW" else fx if c["currency"] == "USD" else None
        if rate is not None:
            total += (c["cash"] or 0) * rate
            usd = usd or (c["currency"] == "USD" and bool(c["cash"]))
    if usd and guessed:
        return None
    return total if total > 0 else None


PRICE_BAND = 0.5
PRICE_FIELDS = ("entry_low", "entry_high", "stop_price", "target_price")


def validate_plan(plan, last_close=None, currency="KRW"):
    errors, warnings = [], []
    name = api.FIELD_NAMES
    low, high, stop, target = (plan.get(k) for k in PRICE_FIELDS)
    for k in (*PRICE_FIELDS, "planned_amount"):
        v = plan.get(k)
        if v is not None and v <= 0:
            errors.append({"field": k, "text": f"{name.get(k, k)}은(는) 0보다 커야 해요."})
    if low is not None and high is not None and low > high:
        errors.append({"field": "entry_low", "text": "진입 하한이 진입 상한보다 커요."})
    bottom = low if low is not None else high
    top = high if high is not None else low
    if stop is not None and bottom is not None and stop >= bottom:
        errors.append({"field": "stop_price", "text": f"손절가는 진입 하단({_fmt(bottom)})보다 낮아야 해요."})
    if target is not None and top is not None and target <= top:
        errors.append({"field": "target_price", "text": f"목표가는 진입 상단({_fmt(top)})보다 높아야 해요."})
    kind, pct, until = plan.get("stop_kind"), plan.get("stop_trail_pct"), plan.get("valid_until")
    if kind is not None and kind not in stoploss.LINE_KINDS:
        errors.append({"field": "stop_kind", "text": f"손절 방식은 {' · '.join(stoploss.LINE_KINDS)} 중 하나로 고르세요."})
    if kind == "추적":
        if pct is None:
            errors.append({"field": "stop_trail_pct", "text": "추적은 내림 폭(%)을 입력하세요."})
        elif not 0 < pct < 90:
            errors.append({"field": "stop_trail_pct", "text": "내림 폭은 0보다 크고 90보다 작은 %로 입력하세요."})
        if stop is None:
            warnings.append({"field": "stop_price", "text": "추적은 손절가가 시작 선이에요. 손절가를 입력하세요."})
    if kind == "지지선" and not plan.get("stop_basis"):
        warnings.append({"field": "stop_basis", "text": "지지선의 기준을 적으세요. 예: 60일선"})
    if until and until < date.today().isoformat():
        errors.append({"field": "valid_until", "text": "유효기간은 오늘이나 그 뒤의 날짜로 입력하세요."})
    if last_close:
        for k in PRICE_FIELDS:
            v = plan.get(k)
            if v is not None and v > 0 and abs(v / last_close - 1) > PRICE_BAND:
                warnings.append({"field": k, "text": f"{name.get(k, k)} {_fmt(v)}은(는) 현재가 {_fmt(last_close)}에서 {PRICE_BAND * 100:.0f}% 넘게 떨어져 있어요. 자릿수와 통화({currency})를 확인하세요."})
    return {"ok": not errors, "errors": errors, "warnings": warnings, "count": len(errors) + len(warnings)}


def _fmt(v):
    return f"{v:,.2f}".rstrip("0").rstrip(".") if abs(v) < 1000 else f"{v:,.0f}"


def _last_close(conn, e):
    r = conn.execute("SELECT close FROM price_bars WHERE instrument_id = ? AND close IS NOT NULL ORDER BY date DESC LIMIT 1", (e["instrument_id"],)).fetchone()
    return r["close"] if r else None


R_MIN_EPISODES = 3
LESSON_MAX = 2


