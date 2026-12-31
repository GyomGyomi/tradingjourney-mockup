"""공개 목업에는 공시 자료가 없다. 부르는 곳이 멈추지 않게 빈 답만 준다."""


def importance_of(ev):
    return ev.get("importance") or "보통"


def stall_todo(status=None):
    return None


def events_for(codes, date_from, date_to):
    return []


def _index_conn():
    return None, "목업에는 공시 자료가 없어요."


def index_where(*a, **k):
    return "0", []


def index_row(r):
    return dict(r)
