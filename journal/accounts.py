from dataclasses import dataclass
from typing import Callable, Optional

from journal import api, db

ENVS = ("실계좌", "모의")
METHODS = ("API", "파일", "수기")
KIS_BROKER, MIRAE_BROKER, ETC_BROKER = "한국투자증권", "미래에셋증권", "기타 증권사"


@dataclass(frozen=True)
class Broker:
    name: str
    methods: tuple
    help: str
    envs: tuple = ("실계좌",)
    sync: Optional[Callable] = None
    ready: Optional[Callable] = None


BROKERS = {}


def register(b):
    BROKERS[b.name] = b


def _kis_sync(conn, days):
    from journal import kis
    return kis.sync(conn, days=max(1, min(days, kis.MAX_DAYS)))


def _kis_ready(env):
    from journal import kis
    s = kis.config_status("paper" if env == "모의" else "real")
    return {"configured": s["configured"], "missing": s["missing"], "account": s["account"]}


register(Broker(KIS_BROKER, ("API", "파일", "수기"), "잔고 · 예수금 · 체결을 API로 받아요. 조회만 해요.", ENVS, _kis_sync, _kis_ready))
register(Broker(MIRAE_BROKER, ("파일", "수기"), "거래내역 파일(CSV)을 넣어요."))
register(Broker(ETC_BROKER, ("파일", "수기"), "거래내역 파일(CSV · 엑셀)을 넣거나 직접 적어요."))


def _paper_preset(conn):
    from journal import kis
    return kis.preset_of(conn).startswith(kis.PAPER_PRESET)


def guess(conn, key):
    srcs = {r[0] for r in conn.execute("""SELECT source FROM trades WHERE account = ? UNION SELECT source FROM broker_positions WHERE account = ?
                                          UNION SELECT source FROM broker_cash WHERE account = ?""", (key, key, key))}
    if "한투" in srcs:
        return {"broker": KIS_BROKER, "method": "API"}
    if "파일" in srcs:
        mirae = conn.execute("SELECT 1 FROM trades WHERE account = ? AND source = '파일' AND note LIKE '%거래번호%' LIMIT 1", (key,)).fetchone()
        return {"broker": MIRAE_BROKER if mirae else ETC_BROKER, "method": "파일"}
    return {"broker": ETC_BROKER, "method": "수기"}


def listing(conn):
    from journal import broker, transfers
    reg = {r["key"]: r for r in db.rows(conn.execute("SELECT * FROM accounts ORDER BY active DESC, id"))}
    used = [a for a in broker.accounts(conn)]
    held = {}
    for ins in api_holdings(conn):
        for a in ins["accounts"]:
            held.setdefault(a["account"], []).append(ins)
    rec = broker.reconcile(conn, by_account=True)
    cash = {}
    for c in broker.latest_cash(conn):
        cash.setdefault(c["account"], []).append({"currency": c["currency"], "cash": c["cash"], "as_of": c["as_of"]})
    snaps = {r[0]: r[1] for r in conn.execute("SELECT account, MAX(as_of) FROM broker_positions GROUP BY account")}
    last_import = {r[0]: r[1] for r in conn.execute("SELECT account, MAX(imported_at) FROM broker_imports GROUP BY account")}
    last_trade = {r[0] or broker.NO_ACCOUNT: r[1] for r in conn.execute("SELECT account, MAX(traded_on) FROM trades GROUP BY account")}
    paper = _paper_preset(conn)
    out = []
    for key in list(reg) + [a for a in used if a not in reg]:
        r = reg.get(key)
        row = dict(r) if r else {"id": None, "key": key, "name": key, "env": "모의" if paper else "실계좌", "active": 1, "note": None, **guess(conn, key)}
        row["registered"] = bool(r)
        diffs = [x for x in rec.get(key, []) if x["status"] not in ("일치", "결제 대기", "이체 중")]
        checked = key in snaps
        row.update({"holdings": len(held.get(key, [])), "cash": cash.get(key, []), "snapshot_as_of": snaps.get(key), "last_import": last_import.get(key),
                    "last_trade": last_trade.get(key), "diffs": len(diffs) if checked else None, "diff_names": [x["name"] for x in diffs][:5] if checked else []})
        b = BROKERS.get(row["broker"])
        row["can_sync"] = bool(b and b.sync and row["method"] == "API")
        row["ready"] = b.ready(row["env"]) if b and b.ready and row["method"] == "API" else None
        out.append(row)
    return out


def api_holdings(conn):
    from journal import transfers
    return transfers.holdings(conn, {}, {})["holdings"]


@api.route("GET", r"/accounts")
def list_accounts(conn, query, body):
    from journal import kis
    return {"accounts": listing(conn), "preset": kis.preset_of(conn), "paper_preset": _paper_preset(conn),
            "brokers": [{"name": b.name, "methods": b.methods, "envs": b.envs, "help": b.help, "api": bool(b.sync),
                         "ready": {e: b.ready(e) for e in b.envs} if b.ready else None} for b in BROKERS.values()]}


def _clean(conn, body, old=None):
    old = old or {}
    v = {"broker": body.get("broker", old.get("broker")), "env": body.get("env", old.get("env") or "실계좌"), "method": body.get("method", old.get("method")),
         "name": api._text(body, "name", limit=50) if "name" in body else old.get("name"), "note": api._text(body, "note", limit=500) if "note" in body else old.get("note")}
    b = BROKERS.get(v["broker"])
    if not b:
        raise ValueError("증권사를 고르세요")
    v["method"] = v["method"] or b.methods[0]
    if v["method"] not in b.methods:
        raise ValueError(f"{b.name}의 연결 방법은 {' · '.join(b.methods)} 중에서 고르세요")
    if v["env"] not in b.envs:
        raise ValueError(f"{b.name}은 {' · '.join(b.envs)}만 고를 수 있어요")
    if (v["env"] == "모의") != _paper_preset(conn):
        raise ValueError("모의 계좌는 '모의'로 시작하는 프리셋에만 등록하세요" if v["env"] == "모의" else "실계좌는 모의투자 프리셋에 등록하지 않아요. 다른 프리셋을 고르세요")
    if not v["name"]:
        raise ValueError("계좌 이름을 입력하세요")
    return v


@api.route("POST", r"/accounts")
def create_account(conn, query, body):
    from journal import transfers
    key = api._text(body, "key", limit=50)
    body = {**body, "name": body.get("name") or key}
    v = _clean(conn, body)
    if v["broker"] == KIS_BROKER and v["method"] == "API":
        from journal import kis
        cano = kis.config("paper" if v["env"] == "모의" else "real")["cano"]
        key = key or cano
        if not key:
            raise ValueError(".env에 한투 계좌번호를 먼저 넣으세요")
    if not key:
        raise ValueError("계좌 이름을 입력하세요")
    if key in (transfers.NO_ACCOUNT, transfers.IN_TRANSIT):
        raise ValueError("이 이름은 쓸 수 없어요")
    if conn.execute("SELECT 1 FROM accounts WHERE key = ?", (key,)).fetchone():
        raise ValueError("이미 등록한 계좌예요")
    aid = conn.execute("INSERT INTO accounts (key, broker, name, env, method, note) VALUES (?, ?, ?, ?, ?, ?)",
                       (key, v["broker"], v["name"], v["env"], v["method"], v["note"])).lastrowid
    db.log(conn, "accounts", aid, "create", f"계좌 등록: {v['name']} ({v['broker']} · {v['env']})")
    return {"id": aid, "key": key}


def _account(conn, aid):
    r = db.row(conn.execute("SELECT * FROM accounts WHERE id = ?", (aid,)))
    if not r:
        raise api.NotFound("계좌가 없어요")
    return r


@api.route("PATCH", r"/accounts/(\d+)")
def update_account(conn, aid, query, body):
    old = _account(conn, aid)
    v = _clean(conn, body, old)
    active = int(bool(body["active"])) if "active" in body else old["active"]
    conn.execute("UPDATE accounts SET broker = ?, name = ?, env = ?, method = ?, note = ?, active = ?, updated_at = datetime('now', 'localtime') WHERE id = ?",
                 (v["broker"], v["name"], v["env"], v["method"], v["note"], active, aid))
    db.log(conn, "accounts", aid, "update", f"계좌 고침: {v['name']}")
    return {"ok": True}
