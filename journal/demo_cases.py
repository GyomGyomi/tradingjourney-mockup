"""시연 케이스: 투자 점검 대화를 상황별로 보여 주는 예시 기록 (journal/demo.py가 쓴다).

종목 이름 · 가격 · 수량은 모두 꾸민 것이다. 번호는 '추가 질문 시나리오' 문서의 번호와 같다 (S · K는 시연에서만 쓰는 번호).
open_case()는 시연 폴더 표시(MARKER)가 있는 데이터 폴더에서만 돈다: 기록을 모두 지우고 다시 넣기 때문이다.
"""

import os
from datetime import date, timedelta

from journal import api, db, demo_bulk, episodes, pastask, tidy

MARKER = ".demo"        # journal/demo.py가 임시 폴더에 만드는 표시 파일
PRESET = "시연"
AUTO = "종합 가져오기: 거래내역에 있는 종목"   # 거래내역 파일로 들어온 종목의 관심 이유 (비어 있는 것으로 본다)
WHY = "신제품 주문이 늘고 있어서"


def day(n):
    """n일 전. 주말이면 그 전 금요일 (주말에는 체결이 없다)."""
    d = date.today() - timedelta(days=n)
    return (d - timedelta(days=max(0, d.weekday() - 4))).isoformat()


class Seed:
    def __init__(self, conn):
        self.c, self.n = conn, 0

    def stock(self, name, held=True, price=11000, reason=WHY, opened=90):
        self.n += 1
        iid = self.c.execute("INSERT INTO instruments (market, code, name, currency) VALUES ('KOSPI', ?, ?, 'KRW')", (f"9000{self.n:02d}", name)).lastrowid
        eid = self.c.execute("INSERT INTO watchlist_entries (instrument_id, reason, opened_at, stage) VALUES (?, ?, ?, ?)", (iid, reason, day(opened), "보유" if held else "조사")).lastrowid
        for d, p in ((day(4), round(price * 0.985, -1)), (day(1), price)):
            self.c.execute("INSERT OR REPLACE INTO price_bars (instrument_id, date, open, high, low, close, volume) VALUES (?, ?, ?, ?, ?, ?, 1000)", (iid, d, p, p, p, p))
        return eid

    def trade(self, eid, side, n, price=10000, qty=10, why=None):
        col = "sell_reason" if side == "매도" else "buy_reason"
        self.c.execute(f"INSERT INTO trades (watchlist_entry_id, side, traded_on, price, quantity, fee, tax, account, {col}, reason_state) VALUES (?, ?, ?, ?, ?, 0, 0, '예시 계좌', ?, ?)",
                       (eid, side, day(n), price, qty, why, "적음" if why else None))
        episodes.sync_entry(self.c, eid)

    def bought(self, name, opened=90, why="계획대로", **kw):
        """한 번 사서 들고 있는 종목."""
        eid = self.stock(name, opened=opened, **kw)
        self.trade(eid, "매수", opened, why=why)
        return eid

    def plan(self, eid, stop=8500, target=15000, rule="두 분기 이어서 매출이 줄면", until=None):
        pid = api.create_plan(self.c, eid, {}, {"status": "유효", "change_reason": "처음 계획", "stop_price": stop, "target_price": target, "invalidation_rule": rule})["id"]
        self.c.execute("UPDATE plan_versions SET created_at = ?, valid_until = ? WHERE id = ?", (day(80) + " 09:00:00", until, pid))
        return pid

    def reviewed(self, eid, n):
        self.c.execute("INSERT INTO reviews (watchlist_entry_id, thesis, conclusion, created_at) VALUES (?, ?, '보유', ?)", (eid, WHY, day(n) + " 09:00:00"))

    def full(self, name, seen=3, **kw):
        """다른 칸은 모두 채운 보유 종목: 보여 줄 질문 하나만 남는다."""
        eid = self.bought(name, **kw)
        self.plan(eid)
        self.reviewed(eid, seen)
        return eid

    def stage(self, eid, stage):
        self.c.execute("UPDATE watchlist_entries SET stage = ? WHERE id = ?", (stage, eid))

    def no_retro(self, eid):
        self.c.execute("INSERT OR IGNORE INTO todo_done (key, watchlist_entry_id) VALUES (?, ?)", (f"retro:{eid}", eid))

    def sold(self, name, n, why="손절", **kw):
        """모두 판 종목. 복기는 아직 없다."""
        eid = self.bought(name, opened=n + 30, **kw)
        self.trade(eid, "매도", n, price=9200, why=why)
        self.stage(eid, "대기")
        return eid

    def rest(self):
        """점검을 마친 뒤 이어서 물을 지난 기록 (다른 종목)."""
        self.full("예시전자", why=None, reason=AUTO)
        eid = self.bought("예시제약", opened=80, why="실적")
        self.plan(eid, stop=None)
        self.reviewed(eid, 3)


# ---------- 케이스별 예시 기록 ----------

def _blank(s):
    pass


def _watch_only(s):
    s.stock("예시식품", held=False, opened=12, reason="해외 매출이 늘고 있어서")
    s.stock("예시화학", held=False, opened=8, reason="원료 가격이 내려서")


def _bare(s):
    for i, name in enumerate(("예시전자", "예시조선", "예시은행")):
        s.bought(name, opened=60 + i * 7, why=None, reason=AUTO)


def _missing_stage(s):
    s.stage(s.stock("예시건설", held=False, reason="수주가 늘고 있어서", opened=60), "보유")


def _missing_balance(s):
    s.c.execute("INSERT INTO accounts (key, broker, name, method) VALUES ('예시 계좌', '기타 증권사', '예시 계좌', '수기')")
    s.c.execute("INSERT INTO broker_positions (account, as_of, market, code, name, quantity, avg_price, currency, source) VALUES ('예시 계좌', ?, 'KOSPI', '900091', '예시해운', 7, 21000, 'KRW', '파일')", (day(1),))


def _short_none(s):
    s.trade(s.stock("예시통신", held=False, opened=100), "매도", 60, price=12000, qty=5, why="목표가 도달")


def _short_more(s):
    eid = s.bought("예시반도체", why="실적")
    s.trade(eid, "매도", 60, price=12000, qty=30, why="목표가 도달")


def _all_empty(s):
    s.bought("예시소재", why=None, reason=AUTO)


def _first_buy(s):
    s.full("예시전자", why=None, reason=AUTO)


def _buy_again(s):
    eid = s.bought("예시자동차", opened=200)
    s.trade(eid, "매도", 150, price=12500, why="목표가 도달")
    s.trade(eid, "매수", 70, price=10500)
    s.no_retro(eid)
    s.plan(eid)
    s.reviewed(eid, 3)


def _add_buy(s):
    s.trade(s.full("예시바이오"), "매수", 50, price=9300, qty=5)


def _add_run(s):
    eid = s.full("예시로봇")
    for n in (54, 51, 48):
        s.trade(eid, "매수", n, price=9600, qty=3)


def _part_sell(s):
    s.trade(s.full("예시게임"), "매도", 50, price=12800, qty=4)


def _full_sell(s):
    s.no_retro(s.sold("예시철강", 45, why=None))


def _forgot(s):
    eid = s.bought("예시유통", why=None, reason=tidy.UNKNOWN_REASON)
    s.plan(eid)
    s.c.execute("UPDATE trades SET reason_state = '기억 안 남'")


def _watch_never(s):
    s.stock("예시화장품", held=False, reason=AUTO, opened=60)


def _watch_sold(s):
    s.no_retro(s.sold("예시항공", 60, reason=AUTO))


def _stop(s):
    eid = s.bought("예시제약", why="실적")
    s.plan(eid, stop=None)
    s.reviewed(eid, 3)


def _cond(s):
    eid = s.bought("예시에너지", why="실적")
    s.plan(eid, rule=None)
    s.reviewed(eid, 3)


def _target(s):
    eid = s.bought("예시보험", why="실적")
    s.plan(eid, target=None)
    s.reviewed(eid, 3)


def _old_retro(s):
    s.sold("예시미디어", 60)


def _review_due(s):
    s.full("예시전선", seen=20)


def _watch_card(s):
    s.stock("예시가구", held=False, reason="새 공장이 곧 돌아가서", opened=200)


def _plan_due(s):
    eid = s.bought("예시운송", why="실적")
    s.reviewed(eid, 3)
    s.plan(eid, until=day(2))


def _new_retro(s):
    s.sold("예시섬유", 7)


def _risk(s):
    s.full("예시디스플레이", price=8200)


def _after_buy(s):
    s.trade(s.full("예시배터리"), "매수", 2, price=11200, qty=5)
    s.rest()


def _after_news(s):
    eid = s.full("예시반도체", seen=4)
    s.c.execute("INSERT INTO issue_snippets (kind, text, on_date, instrument_id) SELECT '수치', '3분기 영업이익이 1년 전보다 18% 늘었다', ?, instrument_id FROM watchlist_entries WHERE id = ?", (day(1), eid))
    s.rest()


def _after_risk(s):
    _risk(s)
    s.rest()


def _year(s):
    demo_bulk.fill(s.c, held=8, needs={"위험": 1, "이유": 2, "소식": 2, "기한": 1, "점검": 2, "옛 기록": 3}, watch=24, old_watch=4, sold=10, new_sold=1, sessions=80, moves=4)


def _many(s):
    demo_bulk.fill(s.c, held=30, needs={"위험": 6, "이유": 12, "소식": 12, "기한": 8, "점검": 10, "옛 기록": 12}, watch=190, old_watch=30, sold=60, new_sold=6, sessions=520, moves=12)


TODAY, PAST = "today", "past"
_CARD = "카드의 '점검하기'를 누르세요"


def _c(no, label, stock, situation, tasks, seed, view=PAST, expect=None):
    return {"no": no, "label": label, "stock": stock, "situation": situation, "tasks": tasks, "seed": seed, "view": view, "expect": expect}


# expect: 처음 보여야 하는 것 (테스트가 확인한다). 지난 기록 질문은 (type, 매매 종류), 카드는 kind, 안내는 start 값
GROUPS = [
    ("오래 쓴 일지", [
        _c("L-1", "1년 쓴 일지", "보유 19 · 관심 28 · 판 종목 11", "여러 종목을 1년 동안 사고팔며 적은 기록이에요.",
           ["오늘의 카드를 하나씩 답하세요", "'전체 점검'에서 끝낸 점검을 보세요", "'투자 기억'에서 종목 하나의 흐름을 보세요", "'계좌 · 이체'에서 확인할 이체를 보세요"], _year, TODAY, "many"),
        _c("L-2", "기록이 아주 많은 일지", "보유 90 · 관심 220 · 판 종목 66", "목록이 길어도 쓰기 편한지 보는 케이스예요.",
           ["'전체 점검'에서 카드를 끝까지 내려 보세요", "'투자 기억'에서 종목을 찾아 보세요", "글자나 숫자가 칸을 넘는 곳이 있는지 보세요"], _many, TODAY, "many"),
    ]),
    ("점검 뒤 이어서 묻기", [
        _c("S-1", "더 산 이유를 답한 뒤 이어서 묻기", "예시배터리", "이틀 전에 더 샀는데 이유가 비어 있어요.",
           [_CARD, "점검을 마치고 저장하세요", "이어지는 물음에 답하거나 '오늘은 괜찮아요'를 누르세요", "답하다가 '여기까지 할게요'를 눌러 보세요"], _after_buy, TODAY, "reason"),
        _c("S-2", "실적 소식을 확인한 뒤 이어서 묻기", "예시반도체", "마지막 판단 뒤에 실적 소식이 들어왔어요.",
           [_CARD, "소식이 내 생각을 어떻게 바꾸는지 답하세요", "저장한 뒤 이어지는 질문을 보세요"], _after_news, TODAY, "event"),
        _c("S-3", "위험을 확인한 뒤에는 묻지 않기", "예시디스플레이", "손절 기준 아래로 내려갔어요. 지난 기록도 비어 있어요.",
           ["오른쪽 '먼저 볼 위험'에서 종목을 누르세요", "점검을 마치고 저장하세요", "지난 기록을 묻지 않는 것을 확인하세요"], _after_risk, TODAY, "risk"),
    ]),
    ("기록 상태에 맞는 첫 안내", [
        _c("G-0", "아무 기록이 없음", "없음", "관심 종목도 매매도 없어요. 이때는 묻지 않아요.", ["질문이 없는 것을 확인하세요"], _blank, TODAY),
        _c("G-1", "관심 종목만 있음", "예시식품 · 예시화학", "관심 종목은 있는데 매매가 없어요.", ["위쪽 안내에 답하세요"], _watch_only, TODAY, "watch"),
        _c("G-2", "매매는 있는데 이유가 하나도 없음", "예시전자 외 2종목", "거래내역을 막 가져왔어요.", ["'보유 종목부터'나 '최근 매매부터'를 누르세요", "이어지는 질문에 답하세요"], _bare, TODAY, "bare"),
    ]),
    ("기록이 맞지 않을 때", [
        _c("N-3-1", "보유인데 매매 기록이 없음", "예시건설", "단계는 '보유'인데 산 기록이 없어요.", ["어떻게 가지게 됐는지 고르세요", "투자 기억에서 메모로 남은 것을 보세요"], _missing_stage, PAST, ("missing", None)),
        _c("N-3-2", "잔고에만 있음", "예시해운", "증권사 잔고에는 7주가 있는데 일지에는 없어요.", ["어떻게 가지게 됐는지 고르세요"], _missing_balance, PAST, ("missing", None)),
        _c("N-4-1", "산 기록 없이 판 기록만 있음", "예시통신", "5주를 판 기록만 있어요.", ["언제 샀는지 적으세요", "매매가 새로 생기지 않는 것을 확인하세요"], _short_none, PAST, ("short", None)),
        _c("N-4-2", "산 수량보다 많이 팔았음", "예시반도체", "10주를 샀는데 30주를 팔았어요.", ["언제 샀는지 적거나 보기에서 고르세요"], _short_more, PAST, ("short", None)),
        _c("N-5", "매매만 있고 나머지가 모두 비었음", "예시소재", "산 이유 · 바꿀 조건 · 손절선 · 목표가가 모두 없어요.", ["질문이 차례로 이어지는 것을 보세요", "중간에 '여기까지 할게요'를 눌러 보세요"], _all_empty, PAST, ("trade", "첫 매수")),
    ]),
    ("매매 이유", [
        _c("A-1-1", "처음 산 이유가 없음", "예시전자", "90일 전에 처음 샀어요.", ["이유를 고르거나 적으세요", "'기억나지 않아요'도 눌러 보세요"], _first_buy, PAST, ("trade", "첫 매수")),
        _c("A-1-2", "다시 산 이유가 없음", "예시자동차", "모두 판 뒤에 다시 샀어요.", ["다시 산 이유를 고르세요"], _buy_again, PAST, ("trade", "첫 매수")),
        _c("A-2-1", "더 산 이유가 없음", "예시바이오", "가지고 있을 때 5주를 더 샀어요.", ["더 산 이유를 고르세요"], _add_buy, PAST, ("trade", "추가 매수")),
        _c("A-2-2", "이어서 여러 번 더 삼", "예시로봇", "며칠 사이에 세 번 나눠 샀어요.", ["'이어서 산 2건에도 같은 답 적기'를 켜세요", "한 번에 세 건이 채워지는 것을 보세요"], _add_run, PAST, ("trade", "추가 매수")),
        _c("A-3", "일부 판 이유가 없음", "예시게임", "10주 가운데 4주를 팔았어요.", ["판 이유를 고르세요"], _part_sell, PAST, ("trade", "부분 매도")),
        _c("A-4", "모두 판 이유가 없음", "예시철강", "45일 전에 모두 팔았어요.", ["판 이유를 고르세요"], _full_sell, PAST, ("trade", "전량 매도")),
    ]),
    ("들고 있는 이유 · 관심 이유", [
        _c("B-1", "산 이유가 기억나지 않는 보유 종목", "예시유통", "산 이유를 '기억 안 남'으로 답한 적이 있어요.", ["지금 들고 있는 이유를 적으세요"], _forgot, PAST, ("why", None)),
        _c("B-2-1", "예전에 사고판 관심 종목", "예시항공", "모두 팔았고 관심 목록에 남아 있어요.", ["계속 볼지 고르세요", "무엇을 기다리는지 고르세요"], _watch_sold, PAST, ("watch", None)),
        _c("B-2-2", "산 적이 없는 관심 종목", "예시화장품", "60일 전에 관심 목록에 넣었는데 이유가 없어요.", ["눈에 띈 것을 고르세요", "무엇을 기다리는지 고르세요"], _watch_never, PAST, ("watch", None)),
    ]),
    ("손절선 · 목표가 · 바꿀 조건", [
        _c("C-1", "손절선이 없음", "예시제약", "보유 중인데 손절선이 없어요.", ["가격을 적으세요 (예: 9,000)", "지금 가격보다 높은 값도 적어 보세요"], _stop, PAST, ("stop", None)),
        _c("T-1", "목표가가 없음", "예시보험", "계획은 있는데 목표가가 없어요.", ["가격을 적으세요 (예: 15,000)"], _target, PAST, ("target", None)),
        _c("D-1", "생각을 바꿀 조건이 없음", "예시에너지", "어떤 일이 생기면 생각을 바꿀지 적지 않았어요.", ["조건을 한 줄로 적으세요", "'아직 정하지 않았어요'도 눌러 보세요"], _cond, PAST, ("cond", None)),
    ]),
    ("복기", [
        _c("E-1", "오래전에 판 종목의 복기가 없음", "예시미디어", "60일 전에 모두 팔았어요.", ["짧은 질문 네 개에 답하세요"], _old_retro, PAST, ("retro", None)),
    ]),
    ("점검 카드", [
        _c("K-1", "보유 점검", "예시전선", "20일 동안 점검하지 않았어요.", [_CARD, "달라진 것이 있는지 답하세요"], _review_due, TODAY, "review"),
        _c("K-2", "관심 점검", "예시가구", "오랫동안 기록이 없는 관심 종목이에요.", [_CARD, "계속 볼지 답하세요"], _watch_card, TODAY, "watch"),
        _c("K-3", "계획 기한이 지남", "예시운송", "계획의 기한이 지났어요.", [_CARD, "기한을 늘리거나 가격을 바꾸세요"], _plan_due, TODAY, "plan"),
        _c("K-4", "최근에 판 종목의 복기", "예시섬유", "7일 전에 모두 팔았어요.", [_CARD, "복기 질문에 답하세요"], _new_retro, TODAY, "retro"),
        _c("K-5", "손절 기준을 넘음", "예시디스플레이", "종가가 손절선 아래예요.", ["오른쪽 '먼저 볼 위험'에서 종목을 누르세요", "팔지 둘지 답하세요"], _risk, TODAY, "risk"),
    ]),
]
CASES = {c["no"]: c for _, cs in GROUPS for c in cs}


def listing():
    return {"groups": [{"name": name, "cases": [{k: c[k] for k in ("no", "label", "stock", "situation", "tasks", "view")} for c in cs]} for name, cs in GROUPS]}


def open_case(no):
    """기록을 모두 지우고 그 케이스의 예시 기록만 넣는다. 돌려주는 값: 케이스 정보."""
    c = CASES.get(no)
    if not c:
        raise ValueError("없는 케이스예요")
    if not os.path.isfile(os.path.join(db.DATA_DIR, MARKER)):
        raise RuntimeError("시연 폴더가 아니라서 멈췄어요. 기록은 그대로예요.")
    if not any(p["name"] == PRESET for p in db.list_presets()):
        db.create_preset(PRESET)
    if db.active_preset() != PRESET:
        db.set_active_preset(PRESET)
    conn = db.connect()
    try:
        with conn:
            for t in api.ALL_TABLES:
                conn.execute(f"DELETE FROM {t}")
            c["seed"](Seed(conn))
    finally:
        conn.close()
    pastask.CHANCE = 1.0   # 시연에서는 점검 뒤 질문이 늘 나온다 (실제는 45%)
    return {k: c[k] for k in ("no", "label", "stock", "situation", "tasks", "view")}
