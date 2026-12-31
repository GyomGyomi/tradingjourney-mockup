import os
import re
import sqlite3
import time

from journal import db

EPS = 1e-9
IMPORT_REASON = re.compile(r"^\S+ 가져오기( \([^)]*\))?: 거래내역에 있는 종목$")


def split(trades, mode="일반"):
    from journal import api
    out, qty = [], 0.0
    for t, _ in api.order_trades(trades):
        cur = out[-1] if out and out[-1]["closed_on"] is None else None
        if t["side"] == "매수":
            if cur is None and (mode != "적립식" or not out):
                cur = {"opened_on": t["traded_on"], "closed_on": None, "trade_ids": []}
                out.append(cur)
            elif cur is None:
                cur = out[-1]
                cur["closed_on"] = None
            qty += t["quantity"]
        else:
            if cur is None:
                if out:
                    cur = out[-1]
                else:
                    cur = {"opened_on": t["traded_on"], "closed_on": None, "trade_ids": []}
                    out.append(cur)
            qty -= min(t["quantity"], qty)
        cur["trade_ids"].append(t["id"])
        if t["side"] == "매도" and qty <= EPS:
            qty = 0.0
            cur["closed_on"] = t["traded_on"]
    return out


def sync_entry(conn, entry_id):
    r = conn.execute("SELECT instrument_id FROM watchlist_entries WHERE id = ?", (entry_id,)).fetchone()
    if r:
        sync_instrument(conn, r[0])


def sync_instrument(conn, instrument_id, anchors=None):
    entries = db.rows(conn.execute(
        "SELECT id, mode FROM watchlist_entries WHERE instrument_id = ? ORDER BY opened_at, id", (instrument_id,)))
    if not entries:
        return
    ids = [e["id"] for e in entries]
    marks = ",".join("?" * len(ids))
    retros = db.rows(conn.execute(
        f"""SELECT r.id, r.watchlist_entry_id, r.created_at, ep.closed_on AS was_closed
            FROM retrospectives r LEFT JOIN episodes ep ON ep.id = r.episode_id
            WHERE r.watchlist_entry_id IN ({marks}) ORDER BY r.id""", ids))
    trades = {}
    for t in db.rows(conn.execute(
            f"SELECT id, watchlist_entry_id, side, traded_on, quantity FROM trades WHERE watchlist_entry_id IN ({marks})", ids)):
        trades.setdefault(t["watchlist_entry_id"], []).append(t)
    conn.execute(f"UPDATE trades SET episode_id = NULL WHERE watchlist_entry_id IN ({marks}) AND episode_id IS NOT NULL", ids)
    conn.execute(f"UPDATE retrospectives SET episode_id = NULL WHERE watchlist_entry_id IN ({marks}) AND episode_id IS NOT NULL", ids)
    conn.execute(f"DELETE FROM episodes WHERE watchlist_entry_id IN ({marks})", ids)
    no, made = 0, {}
    splits = [(r[0], r[1]) for r in conn.execute(
        "SELECT effective_on, ratio FROM stock_splits WHERE instrument_id = ? ORDER BY effective_on", (instrument_id,))]
    for e in entries:
        made[e["id"]] = []
        ts = trades.get(e["id"], [])
        for t in ts if splits else ():
            for day, ratio in splits:
                if t["traded_on"] < day:
                    t["quantity"] *= ratio
        for ep in split(ts, e["mode"]):
            no += 1
            eid = conn.execute("INSERT INTO episodes (watchlist_entry_id, no, opened_on, closed_on) VALUES (?, ?, ?, ?)",
                               (e["id"], no, ep["opened_on"], ep["closed_on"])).lastrowid
            conn.executemany("UPDATE trades SET episode_id = ? WHERE id = ?", [(eid, tid) for tid in ep["trade_ids"]])
            made[e["id"]].append({"id": eid, **ep})
    for r in retros:
        ep = _retro_episode(made[r["watchlist_entry_id"]], r["was_closed"] or (anchors or {}).get(r["id"]), (r["created_at"] or "")[:10])
        if ep:
            conn.execute("UPDATE retrospectives SET episode_id = ? WHERE id = ?", (ep["id"], r["id"]))


def _retro_episode(eps, was_closed, written_on):
    closed = [x for x in eps if x["closed_on"]]
    same = [x for x in closed if was_closed and x["closed_on"] == was_closed]
    before = [x for x in closed if written_on and x["closed_on"] <= written_on]
    for pool in (same, before, closed, eps):
        if pool:
            return pool[-1]
    return None


def of_entry(conn, entry_id):
    return db.rows(conn.execute("SELECT * FROM episodes WHERE watchlist_entry_id = ? ORDER BY no", (entry_id,)))


def pick(eps, no=None):
    if no is not None:
        return next((x for x in eps if x["no"] == no), None)
    closed = [x for x in eps if x["closed_on"]]
    return closed[-1] if closed else None


def migrate(conn, path):
    if conn.execute("SELECT 1 FROM episodes LIMIT 1").fetchone() or not conn.execute("SELECT 1 FROM trades LIMIT 1").fetchone():
        return {"merged": 0, "backup": None}
    runs = merge_runs(conn)
    backup = None
    if runs and path:
        bdir = os.path.join(os.path.dirname(path), "backups")
        os.makedirs(bdir, exist_ok=True)
        backup = os.path.join(bdir, time.strftime("before-episodes-%Y%m%d-%H%M%S.db"))
        dest = sqlite3.connect(backup)
        conn.commit()
        conn.backup(dest)
        dest.close()
    anchors = dict(conn.execute(
        """SELECT r.id, MAX(t.traded_on) FROM retrospectives r JOIN trades t ON t.watchlist_entry_id = r.watchlist_entry_id AND t.side = '매도'
           GROUP BY r.id""").fetchall())
    with conn:
        for run in runs:
            _merge(conn, run)
        for (iid,) in conn.execute("SELECT DISTINCT instrument_id FROM watchlist_entries").fetchall():
            sync_instrument(conn, iid, anchors)
    return {"merged": sum(len(r) - 1 for r in runs), "backup": backup}


def merge_runs(conn):
    rows = db.rows(conn.execute(
        """SELECT w.id, w.instrument_id, w.reason, w.status, w.mode,
                  (SELECT COUNT(*) FROM evidence x WHERE x.watchlist_entry_id = w.id)
                + (SELECT COUNT(*) FROM reviews x WHERE x.watchlist_entry_id = w.id)
                + (SELECT COUNT(*) FROM plan_versions x WHERE x.watchlist_entry_id = w.id) AS written
           FROM watchlist_entries w ORDER BY w.instrument_id, w.opened_at, w.id"""))
    runs, cur = [], []

    def flush():
        if len(cur) >= 2 and len({x["mode"] for x in cur}) == 1 and all(x["status"] == "해제" for x in cur[:-1]):
            runs.append([x["id"] for x in cur])

    for r in rows:
        imported = bool(IMPORT_REASON.match((r["reason"] or "").strip())) and not r["written"]
        if cur and (r["instrument_id"] != cur[-1]["instrument_id"] or not imported):
            flush()
            cur = []
        if imported:
            cur.append(r)
    flush()
    return runs


def _merge(conn, ids):
    keep, drop = ids[-1], ids[:-1]
    marks = ",".join("?" * len(drop))
    for table in ("trades", "retrospectives", "activity_log", "todo_done"):
        conn.execute(f"UPDATE {table} SET watchlist_entry_id = ? WHERE watchlist_entry_id IN ({marks})", (keep, *drop))
    first = conn.execute(f"SELECT MIN(opened_at) FROM watchlist_entries WHERE id IN ({marks}, ?)", (*drop, keep)).fetchone()[0]
    conn.execute("UPDATE watchlist_entries SET opened_at = ? WHERE id = ?", (first, keep))
    conn.execute(f"DELETE FROM watchlist_entries WHERE id IN ({marks})", drop)
    db.log(conn, "watchlist_entries", keep, "update", f"가져오기로 만든 관심 기간 {len(ids)}개를 하나로 합침 (매매 회차로 나눔)", keep,
           {"merged": drop}, origin="자동")
