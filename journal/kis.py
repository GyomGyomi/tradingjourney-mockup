"""공개 목업은 증권사에 연결하지 않는다. 계좌 화면이 '연결 안 됨'으로 보이게만 한다."""

PAPER_PRESET = "모의투자"


def config(profile=None):
    return {"cano": "", "paper": False}


def config_status(profile=None):
    return {"configured": False, "missing": [], "paper": False, "account": None}


def preset_of(conn):
    from journal import db
    return db.active_preset()


MAX_DAYS = 1


def profile_for(conn):
    return "real"


def sync(conn, days=1):
    raise ValueError("목업에서는 증권사에 연결하지 않아요")
