import os

from journal import api, db, eventnote as en

EVENT_DIR = os.path.join("투자일지", "이벤트")
LIST_PAGE, LIST_MAX = 50, 200
SOURCES_MAX = 20
SCALARS = ("title", "published_at", "market_timing", "type", "confirm_level", "scheduled", "catalyst", "size_amount", "size_currency", "size_vs_sales")
CHOICE_OF = {"market_timing": "공개시점", "type": "유형", "confirm_level": "확인수준", "scheduled": "예정"}
TARGET_TABLE = {"event": "events", "issue": "issues", "event_instrument": "event_instruments"}


def current_judgments(conn, target, ids, fields=None):
    out = {i: {} for i in ids}
    if not ids:
        return out
    human, llm = {}, {}
    for k in range(0, len(ids), 900):
        part = ids[k:k + 900]
        q = f"SELECT target_id, field, value, by, reason, at, prompt_version FROM judgments WHERE target = ? AND target_id IN ({', '.join('?' * len(part))}) ORDER BY id"
        for tid, field, value, by, reason, at, pv in conn.execute(q, [target, *part]):
            if fields and field not in fields:
                continue
            (human if by == "사람" else llm)[(tid, field)] = {"value": value, "reason": reason, "at": at, "prompt_version": pv}
    for key in set(human) | set(llm):
        tid, field = key
        cur = human.get(key) or llm[key]
        out[tid][field] = {"value": cur["value"], "by": "사람" if key in human else "LLM", "reason": cur["reason"], "at": cur["at"], "llm": llm.get(key)}
    return out


