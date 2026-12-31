"""공개 목업에는 원화 예시 종목만 있다."""

from datetime import date


def us_session_day(now=None):
    return date.today().isoformat()


def todo_items(conn, today=None):
    return []
