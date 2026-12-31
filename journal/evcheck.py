from datetime import date, timedelta

from journal import api, db

STATUSES = ("유효", "약해짐", "깨짐")
OLD_DAYS = 90
LOOKBACK_DAYS = 365
REF_MAX = 200
PRE_DAYS = 90
EVENT_EV_TYPE = {"실적": "실적", "수주·계약": "실적", "수급": "수급", "증자·CB": "재무", "자사주·배당": "재무", "지분 변동": "재무", "정책·규제": "매크로", "금리·환율": "매크로",
                 "지정학": "매크로", "원자재·업황 가격": "섹터"}


def _ref(body):
    ref = api._text(body, "ref", limit=REF_MAX)
    if not ref or ref[:2] not in ("f:", "s:", "i:", "v:") or len(ref) < 3:
        raise ValueError("바뀐 것의 ref가 올바르지 않습니다")
    return ref


def mark_used(conn, entry_id, ref, evidence_id):
    conn.execute("INSERT OR REPLACE INTO evidence_check_marks (watchlist_entry_id, ref, state, evidence_id) VALUES (?, ?, '근거', ?)",
                 (entry_id, _ref({"ref": ref}), evidence_id))


def _since(conn, e):
    rv = db.row(conn.execute(
        "SELECT id, created_at, conclusion, thesis FROM reviews WHERE watchlist_entry_id = ? ORDER BY created_at DESC, id DESC LIMIT 1", (e["id"],)))
    since = (rv["created_at"] if rv else e["opened_at"])[:10]
    review = {"id": rv["id"], "date": rv["created_at"][:10], "conclusion": rv["conclusion"], "thesis": rv["thesis"]} if rv else None
    return since, review


def _early(conn, e, since, has_review):
    first = not conn.execute("SELECT 1 FROM watchlist_entries WHERE instrument_id = ? AND id < ? LIMIT 1", (e["instrument_id"], e["id"])).fetchone()
    if has_review or not first:
        return since
    return (date.fromisoformat(e["opened_at"][:10]) - timedelta(days=PRE_DAYS)).isoformat()


def _event_type(t):
    from journal import eventnote
    group = next((g for g, ts in eventnote.TYPE_GROUPS if t in ts), "")
    return EVENT_EV_TYPE.get(t) or EVENT_EV_TYPE.get(group) or "기타"


def event_rows(conn, instrument_ids, since_of):
    from journal import events as events_mod
    if not instrument_ids:
        return []
    q = ",".join("?" * len(instrument_ids))
    rows = db.rows(conn.execute(
        f"""SELECT ev.id, ei.id AS ei_id, ei.instrument_id, ev.title, ev.type, ev.catalyst, substr(ev.published_at, 1, 10) AS day
            FROM events ev JOIN event_instruments ei ON ei.event_id = ev.id
            WHERE ei.instrument_id IN ({q}) AND ev.review = '검토함' ORDER BY ev.published_at DESC, ev.id DESC""", list(instrument_ids)))
    rows = [r for r in rows if r["day"] > since_of(r["instrument_id"])]
    cur = events_mod.current_judgments(conn, "event_instrument", [r["ei_id"] for r in rows], ("방향", "중요도"))
    for r in rows:
        j = cur.get(r["ei_id"], {})
        r["방향"], r["중요도"] = (j.get("방향") or {}).get("value") or "불명확", (j.get("중요도") or {}).get("value") or "보통"
    return rows


def _changes(conn, e, since, today, early=None):
    early = early or since
    out = []
    days = min(max((date.fromisoformat(today) - date.fromisoformat(since)).days + 1, api.FILING_KEEP_DAYS + 1), LOOKBACK_DAYS)
    res = api._filing_entries(conn, days, 0, e["id"])
    for x in (res[0]["events"] if res else []):
        if not x.get("new"):
            continue
        out.append({"ref": f"f:{x['uid']}", "kind": "공시", "date": x["date"], "title": x["title"], "info": x.get("info") or "",
                    "ev_type": x.get("ev_type") or "기타", "used": bool(x.get("used")),
                    "source": {"title": x["title"], "kind": "공시", "url": x.get("url"), "file_ref": x.get("file_ref"), "published_on": x["date"]}})
    for s in conn.execute(
            """SELECT DISTINCT s.id, s.kind, s.text, substr(s.created_at, 1, 10) AS day, src.title AS source
               FROM issue_snippets s LEFT JOIN snippet_sources src ON src.id = s.source_id
               WHERE (s.instrument_id = :ins OR s.id IN (SELECT si.snippet_id FROM snippet_issues si
                        JOIN instrument_issues ii ON ii.issue_id = si.issue_id WHERE ii.instrument_id = :ins))
                 AND substr(s.created_at, 1, 10) > :since""", {"ins": e["instrument_id"], "since": early}):
        out.append({"ref": f"s:{s['id']}", "kind": "단서", "date": s["day"], "title": s["text"],
                    "info": f"{s['kind']}{' · 출처: ' + s['source'] if s['source'] else ' · 내 생각'}", "ev_type": "기타", "used": False, "source": None})
    for r in conn.execute(
            """SELECT ii.id, ii.review_on, ii.resolution_condition, i.title FROM instrument_issues ii JOIN issues i ON i.id = ii.issue_id
               WHERE ii.instrument_id = ? AND i.status = '진행' AND ii.review_on IS NOT NULL AND ii.review_on <= ?""", (e["instrument_id"], today)):
        out.append({"ref": f"i:{r['id']}:{r['review_on']}", "kind": "이슈", "date": r["review_on"], "title": f"{r['title']} · 재검토일 지남",
                    "info": f"확인할 것: {r['resolution_condition']}" if r["resolution_condition"] else "", "ev_type": "기타", "used": False,
                    "source": None, "instrument_issue_id": r["id"]})
    for v in event_rows(conn, [e["instrument_id"]], lambda _: early):
        out.append({"ref": f"v:{v['id']}", "kind": "이벤트", "date": v["day"], "title": v["title"], "info": f"{v['type']} · 방향 {v['방향']} · 중요도 {v['중요도']}",
                    "ev_type": _event_type(v["type"]), "used": False, "source": None,
                    "obs": f"{v['title']}: {v['catalyst']}", "interp": f"방향 {v['방향']} · 중요도 {v['중요도']}"})
    marks = {m["ref"]: m["state"] for m in conn.execute(
        "SELECT ref, state FROM evidence_check_marks WHERE watchlist_entry_id = ?", (e["id"],))}
    for c in out:
        c["state"] = "근거" if c.pop("used") or marks.get(c["ref"]) == "근거" else marks.get(c["ref"])
    out.sort(key=lambda c: (c["date"], c["ref"]), reverse=True)
    return out


def _evidence(conn, entry_id, since, today):
    out = db.rows(conn.execute(
        """SELECT ev.id, ev.type, ev.observation, ev.as_of, ev.check_status AS status, ev.checked_at, substr(ev.created_at, 1, 10) AS created_on,
                  (SELECT ii.issue_id FROM instrument_issues ii WHERE ii.id = ev.instrument_issue_id) AS issue_id,
                  (SELECT i.title FROM instrument_issues ii JOIN issues i ON i.id = ii.issue_id WHERE ii.id = ev.instrument_issue_id) AS issue_title,
                  (SELECT re.stance FROM review_evidence re JOIN reviews r ON r.id = re.review_id
                   WHERE re.evidence_id = ev.id ORDER BY r.created_at DESC, r.id DESC LIMIT 1) AS stance
           FROM evidence ev WHERE ev.watchlist_entry_id = ? ORDER BY ev.as_of DESC, ev.id DESC""", (entry_id,)))
    t = date.fromisoformat(today)
    for x in out:
        x["age_days"] = (t - date.fromisoformat(x["as_of"])).days
        x["old"] = x["age_days"] > OLD_DAYS
        x["fresh"] = bool(x["status"] and x["checked_at"] and x["checked_at"][:10] >= since) or x["created_on"] >= since
    return out


def open_counts(conn, today=None, filings=True):
    today = today or date.today().isoformat()
    entries = db.rows(conn.execute(
        """SELECT w.id, w.instrument_id, w.opened_at, (SELECT MAX(created_at) FROM reviews r WHERE r.watchlist_entry_id = w.id) AS last_review,
                  NOT EXISTS (SELECT 1 FROM watchlist_entries x WHERE x.instrument_id = w.instrument_id AND x.id < w.id) AS first
           FROM watchlist_entries w WHERE w.status = '활성'"""))
    if not entries:
        return {}
    since = {e["id"]: (e["last_review"] or e["opened_at"])[:10] for e in entries}
    early = {e["id"]: since[e["id"]] if e["last_review"] or not e["first"] else
             (date.fromisoformat(e["opened_at"][:10]) - timedelta(days=PRE_DAYS)).isoformat() for e in entries}
    by_ins = {}
    for e in entries:
        by_ins.setdefault(e["instrument_id"], []).append(e["id"])
    marks = {}
    for m in conn.execute("SELECT m.watchlist_entry_id, m.ref, m.state FROM evidence_check_marks m JOIN watchlist_entries w ON w.id = m.watchlist_entry_id WHERE w.status = '활성'"):
        marks.setdefault(m[0], {})[m[1]] = m[2]
    out = {}

    def add(eid, kind, ref, day):
        if marks.get(eid, {}).get(ref):
            return
        c = out.setdefault(eid, {"공시": 0, "단서": 0, "이슈": 0, "이벤트": 0, "open": 0, "latest": ""})
        c[kind] += 1
        c["open"] += 1
        c["latest"] = max(c["latest"], day)

    for f in (api._filing_entries(conn, LOOKBACK_DAYS, 0) if filings else ()):
        for x in f["events"]:
            if x.get("new") and not x.get("used"):
                add(f["entry_id"], "공시", f"f:{x['uid']}", x["date"])
    snips = {}
    for ins, sid, day in conn.execute("SELECT instrument_id, id, substr(created_at, 1, 10) FROM issue_snippets WHERE instrument_id IS NOT NULL"):
        snips.setdefault(ins, {})[sid] = day
    for ins, sid, day in conn.execute(
            """SELECT ii.instrument_id, s.id, substr(s.created_at, 1, 10) FROM instrument_issues ii JOIN snippet_issues si ON si.issue_id = ii.issue_id
               JOIN issue_snippets s ON s.id = si.snippet_id"""):
        snips.setdefault(ins, {})[sid] = day
    for ins, eids in by_ins.items():
        for sid, day in snips.get(ins, {}).items():
            for eid in eids:
                if day > early[eid]:
                    add(eid, "단서", f"s:{sid}", day)
    for v in event_rows(conn, list(by_ins), lambda ins: min(early[x] for x in by_ins[ins])):
        for eid in by_ins.get(v["instrument_id"], []):
            if v["day"] > early[eid]:
                add(eid, "이벤트", f"v:{v['id']}", v["day"])
    for iid, ins, on in conn.execute(
            """SELECT ii.id, ii.instrument_id, ii.review_on FROM instrument_issues ii JOIN issues i ON i.id = ii.issue_id
               WHERE i.status = '진행' AND ii.review_on IS NOT NULL AND ii.review_on <= ?""", (today,)):
        for eid in by_ins.get(ins, []):
            add(eid, "이슈", f"i:{iid}:{on}", on)
    return out


def changed(conn, today=None):
    today = today or date.today().isoformat()
    cnt = open_counts(conn, today)
    if not cnt:
        return {"today": today, "items": [], "total": 0}
    ids = list(cnt)
    q = ",".join("?" * len(ids))
    rows = db.rows(conn.execute(
        f"""SELECT w.id AS entry_id, w.opened_at, i.name, i.code, i.market, i.currency AS cur,
                   (SELECT MAX(created_at) FROM reviews r WHERE r.watchlist_entry_id = w.id) AS last_review,
                   (SELECT COALESCE(SUM(CASE side WHEN '매수' THEN quantity ELSE -quantity END), 0) FROM trades t WHERE t.watchlist_entry_id = w.id) AS qty,
                   (SELECT COUNT(*) FROM evidence ev WHERE ev.watchlist_entry_id = w.id AND ev.check_status = '깨짐') AS broken
            FROM watchlist_entries w JOIN instruments i ON i.id = w.instrument_id WHERE w.id IN ({q})""", ids))
    for r in rows:
        r["held"] = (r.pop("qty") or 0) > 1e-9
        r["since"] = (r.pop("last_review") or r["opened_at"])[:10]
        r["review"] = r["since"] != r.pop("opened_at")[:10]
        r.update({k: cnt[r["entry_id"]][k] for k in ("공시", "단서", "이슈", "이벤트", "open", "latest")})
    rows.sort(key=lambda r: (r["latest"], r["entry_id"]), reverse=True)
    rows.sort(key=lambda r: not r["held"])
    return {"today": today, "items": rows, "total": len(rows)}


@api.route("GET", r"/entries/(\d+)/evidence-check")
def evidence_check(conn, entry_id, query, body):
    e = api._entry(conn, entry_id)
    today = date.today().isoformat()
    since, review = _since(conn, e)
    early = _early(conn, e, since, review is not None)
    changes, evs = _changes(conn, e, since, today, early), _evidence(conn, entry_id, since, today)
    counts = {"changes": len(changes), "changes_open": sum(1 for c in changes if not c["state"]),
              "evidence": len(evs), "evidence_open": sum(1 for x in evs if not x["fresh"]),
              "broken": sum(1 for x in evs if x["status"] == "깨짐"), "weak": sum(1 for x in evs if x["status"] == "약해짐")}
    return {"entry_id": entry_id, "today": today, "since": since, "early": early if early != since else None, "review": review, "changes": changes, "evidence": evs,
            "counts": counts, "old_days": OLD_DAYS}


@api.route("POST", r"/entries/(\d+)/evidence-check/marks")
def add_mark(conn, entry_id, query, body):
    api._require_active(api._entry(conn, entry_id))
    ref = _ref(body)
    if conn.execute("SELECT 1 FROM evidence_check_marks WHERE watchlist_entry_id = ? AND ref = ? AND state = '근거'", (entry_id, ref)).fetchone():
        raise ValueError("이 줄에서 쓴 근거가 있습니다")
    conn.execute("INSERT OR REPLACE INTO evidence_check_marks (watchlist_entry_id, ref, state) VALUES (?, ?, '관계없음')", (entry_id, ref))
    return {"ok": True, "ref": ref, "state": "관계없음"}
