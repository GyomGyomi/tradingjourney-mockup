from datetime import date

from journal import api, db

KINDS = ("아이디어", "반성", "궁금한 것")
TEXT_MAX = 2000
DRAFT_MAX = 100_000
PAGE_SIZE = 50
PAGE_MAX = 200
DRAFT_KIND_MAX = 40
ENTITY = "quick_memos"


def _date(v, name="날짜"):
    if v in (None, ""):
        return None
    try:
        return date.fromisoformat(str(v)).isoformat()
    except ValueError:
        raise ValueError(f"{name}는 YYYY-MM-DD 형식으로 입력하세요")


def _kind(v):
    if v not in KINDS:
        raise ValueError(f"종류는 {' · '.join(KINDS)} 중 하나로 보내세요")
    return v


def _memo(conn, mid):
    m = db.row(conn.execute("SELECT * FROM quick_memos WHERE id = ?", (mid,)))
    if not m:
        raise api.NotFound("그 메모가 없어요")
    return m


def _short(text):
    t = " ".join(text.split())
    return t if len(t) <= 40 else t[:40] + "…"


@api.route("POST", r"/memos")
def create_memo(conn, query, body):
    kind = _kind(body.get("kind"))
    text = api._text(body, "text", True, TEXT_MAX)
    d = _date(body.get("date")) or date.today().isoformat()
    mid = conn.execute("INSERT INTO quick_memos (kind, text, memo_date) VALUES (?, ?, ?)", (kind, text, d)).lastrowid
    db.log(conn, ENTITY, mid, "create", f"빠른 메모 [{kind}] {_short(text)}")
    return _memo(conn, mid)


