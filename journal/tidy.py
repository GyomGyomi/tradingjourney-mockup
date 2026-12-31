import re

from journal import api, db

PLACEHOLDER = re.compile(r"^\S+ 가져오기( \([^)]*\))?: 거래내역에 있는 종목$")
UNKNOWN_REASON = "산 이유가 기억나지 않음 (보유 종목 정리에서 사후 기록)"
PLAN_REASON = "보유 종목 정리 (진입 후 작성)"
REASON_MIN = 5


def is_placeholder(reason):
    return bool(PLACEHOLDER.match((reason or "").strip()))


def save_tidy(conn, entry_id, query, body):
    e = api._entry(conn, entry_id)
    api._require_active(e)
    unknown = bool(body.get("unknown"))
    reason = UNKNOWN_REASON if unknown else api._text(body, "reason", True, 500)
    if not unknown and len(reason) < REASON_MIN:
        raise ValueError(f"산 이유를 {REASON_MIN}자 이상 적으세요")
    stop = api._num(body, "stop_price")
    if stop is not None and stop <= 0:
        raise ValueError("손절가는 0보다 커야 합니다")
    rule = api._text(body, "invalidation_rule", limit=500)
    api.update_entry(conn, entry_id, {}, {"reason": reason})
    review_id = None
    if not unknown:
        review_id = api.create_review(conn, entry_id, {}, {"thesis": reason, "discriminator": rule, "conclusion": "보유"})["id"] if e["stage"] == "보유" else None
    plan_id = None
    if stop is not None or rule:
        plan_id = api.create_plan(conn, entry_id, {}, {"stop_price": stop, "invalidation_rule": rule, "status": "유효", "change_reason": PLAN_REASON,
                                                      "review_id": review_id})["id"]
    db.log(conn, "watchlist_entries", entry_id, "update", "보유 종목 정리: " + ("이유 기억 안 남" if unknown else "이유") + (" · 손절가" if stop is not None else "") + (" · 깨지는 조건" if rule else ""), entry_id, origin="자동")
    return {"ok": True, "review_id": review_id, "plan_id": plan_id}
