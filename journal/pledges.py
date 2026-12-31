"""공개 목업에는 이 기능이 없다. 부르는 곳이 멈추지 않게 빈 답만 준다."""


def plan_hits(conn, entry_id, plan, today=None):
    return []


def scan(*a, **k):
    return []


def todo_item(conn):
    return None


def after_revert(conn, plan_ids):
    return None
