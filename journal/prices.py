"""공개 목업은 시세를 받지 않는다. 예시 기록에 넣은 일봉만 쓴다."""


def bar_final(market, bar_date, fetched_at):
    return True


def refresh(conn, instrument_id, force=False):
    return 0


def bar_on(conn, instrument_id, day):
    """그날(휴장이면 직전 거래일) 종가 · 거래량."""
    r = conn.execute("SELECT date, close, volume FROM price_bars WHERE instrument_id = ? AND date <= ? ORDER BY date DESC LIMIT 1", (instrument_id, day)).fetchone()
    return dict(r) if r else None
