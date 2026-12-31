"""시연용 쌓인 기록: 오래 쓴 일지처럼 종목 · 매매 · 판단 · 끝낸 점검을 많이 넣는다 (journal/demo_cases.py의 L-1 · L-2가 쓴다).

종목 이름 · 가격 · 수량 · 글은 모두 지어낸 것이다. 같은 날에는 늘 같은 기록이 나온다 (정한 씨앗으로 고른다).
"""

import json
import random
from datetime import date, timedelta

from journal import api, db, episodes, interview

ACCOUNTS = (("예시 종합", "기타 증권사"), ("예시 연금", "기타 증권사"), ("예시 절세", "기타 증권사"))
SECTORS = ("전자", "조선", "은행", "식품", "화학", "건설", "해운", "통신", "반도체", "소재", "자동차", "바이오", "로봇", "게임", "철강", "유통", "화장품", "항공", "제약", "에너지", "보험", "미디어", "전선", "가구", "운송", "섬유", "디스플레이", "배터리")
WHY = ("신제품 주문이 늘고 있어서", "두 분기 이어서 이익이 늘어서", "원료 가격이 내려서", "해외 매출 비중이 커지고 있어서", "새 공장이 곧 돌아가서", "빚이 줄고 현금이 쌓여서", "배당을 꾸준히 늘려서", "경쟁사가 사업을 접어서")
SEEN = ("분기 매출이 1년 전보다 12% 늘었다", "수주 잔고가 최고치를 넘었다", "영업이익률이 9%에서 11%로 올랐다", "재고가 석 달째 줄었다", "주요 고객이 주문을 미뤘다", "판매 단가가 5% 내렸다")
COUNTER = ("환율이 내리면 이익이 줄 수 있다", "고객 한 곳의 비중이 크다", "증설 비용이 예상보다 클 수 있다")
NEXT = ("다음 분기 실적에서 매출을 본다", "수주 공시를 기다린다", "원료 가격을 한 달 더 본다")
RULE = ("두 분기 이어서 매출이 줄면", "큰 고객이 계약을 끊으면", "영업이익률이 7% 아래로 내려가면")
BUY, ADD, PART, ALL = ("실적", "계획대로"), ("계획대로", "실적"), ("목표가 도달",), ("목표가 도달", "손절")
LESSON = ("산 이유가 끝났을 때 바로 정리한다", "처음부터 절반만 산다", "손절선을 미리 적으면 덜 흔들린다", "소식보다 숫자를 먼저 본다")


def names():
    """예시A전자, 예시B조선 … 겹치지 않는 이름."""
    n = 0
    while True:
        yield f"예시{chr(65 + n // len(SECTORS))}{SECTORS[n % len(SECTORS)]}"
        n += 1


def _day(n):
    d = date.today() - timedelta(days=n)
    return (d - timedelta(days=max(0, d.weekday() - 4))).isoformat()


class Bulk:
    def __init__(self, conn, seed=7):
        self.c, self.r, self.names, self.n = conn, random.Random(seed), names(), 0
        for key, broker in ACCOUNTS:
            conn.execute("INSERT INTO accounts (key, broker, name, method) VALUES (?, ?, ?, '수기')", (key, broker, key))

    def stock(self, stage, opened, reason=True, drift=0.0):
        """관심 등록 하나와 그 기간의 일봉. 돌려주는 값: (관심 등록 id, 종목 id, {날짜: 종가})."""
        r, name = self.r, next(self.names)
        self.n += 1
        big = r.random() < 0.15
        iid = self.c.execute("INSERT INTO instruments (market, code, name, currency) VALUES (?, ?, ?, 'KRW')", (r.choice(("KOSPI", "KOSDAQ")), f"9{self.n:05d}", name)).lastrowid
        eid = self.c.execute("INSERT INTO watchlist_entries (instrument_id, reason, opened_at, stage) VALUES (?, ?, ?, ?)",
                             (iid, r.choice(WHY) if reason else "종합 가져오기: 거래내역에 있는 종목", _day(opened) + " 09:00:00", stage)).lastrowid
        price, bars = r.choice((420000, 780000, 1150000) if big else (7200, 15300, 28400, 56000, 93000)), {}
        for k in range(opened + 5, 0, -1):
            d = date.today() - timedelta(days=k)
            if d.weekday() < 5:
                price *= 1 + r.gauss(drift, 0.014)
                bars[d.isoformat()] = round(price, -2 if price >= 50000 else -1)
        self.c.executemany("INSERT INTO price_bars (instrument_id, date, open, high, low, close, volume) VALUES (?, ?, ?, ?, ?, ?, ?)",
                           [(iid, d, p, round(p * 1.01), round(p * 0.99), p, r.randint(20, 900) * 1000) for d, p in bars.items()])
        return eid, iid, bars

    def trade(self, eid, bars, side, n, qty, account, why):
        d = _day(n)
        col = "sell_reason" if side == "매도" else "buy_reason"
        p = bars[d]
        self.c.execute(f"INSERT INTO trades (watchlist_entry_id, side, traded_on, price, quantity, fee, tax, account, {col}, reason_text, reason_state, created_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                       (eid, side, d, p, qty, round(p * qty * 0.00015), round(p * qty * 0.0015) if side == "매도" else 0, account, why, self.r.choice(SEEN) if why and self.r.random() < 0.6 else None, "적음" if why else None, d + " 16:00:00"))

    def review(self, eid, n, conclusion, until=None):
        r, at = self.r, _day(n) + " 20:10:00"
        self.c.execute("INSERT INTO reviews (watchlist_entry_id, thesis, counterargument, conclusion, next_action, review_on, created_at) VALUES (?, ?, ?, ?, ?, ?, ?)",
                       (eid, r.choice(WHY), r.choice(COUNTER), conclusion, r.choice(NEXT), until, at))

    def evidence(self, eid, n):
        d = _day(n)
        self.c.execute("INSERT INTO evidence (watchlist_entry_id, type, observation, interpretation, as_of, created_at) VALUES (?, ?, ?, ?, ?, ?)",
                       (eid, self.r.choice(("실적", "재무", "섹터", "수급")), self.r.choice(SEEN), "산 이유와 맞는지 다음 분기에 다시 본다", d, d + " 20:00:00"))

    def plan(self, eid, price, n, stop=0.85, target=1.4, until=None):
        pid = api.create_plan(self.c, eid, {}, {"status": "유효", "change_reason": "처음 계획", "stop_price": round(price * stop, -1), "target_price": round(price * target, -1), "invalidation_rule": self.r.choice(RULE)})["id"]
        self.c.execute("UPDATE plan_versions SET created_at = ?, valid_until = ? WHERE id = ?", (_day(n) + " 09:00:00", until, pid))

    def held(self, opened, last_review=2, need=None):
        """들고 있는 종목. need: 카드로 나올 것 하나 (이유 · 소식 · 기한 · 위험 · 점검), 점검 뒤에 물을 것 (옛 기록) 또는 None."""
        r = self.r
        eid, iid, bars = self.stock("보유", opened, reason=need != "옛 기록", drift=0.0012)
        acct, unit = r.choice(ACCOUNTS)[0], r.choice((4, 6, 10, 20))
        last = bars[max(bars)]
        if last > 300000:
            unit = max(2, unit // 4)
        self.trade(eid, bars, "매수", opened, unit, acct, None if need == "옛 기록" else r.choice(BUY))
        steps = sorted(r.sample(range(40, max(60, opened - 5)), r.randint(1, 4)), reverse=True)
        for k in steps:
            self.trade(eid, bars, "매수", k, max(1, unit // 2), r.choice(ACCOUNTS)[0] if r.random() < 0.2 else acct, r.choice(ADD))
        if r.random() < 0.4:
            self.trade(eid, bars, "매도", 33, 1, acct, PART[0])
        if need == "이유":
            self.trade(eid, bars, "매수", r.randint(2, 20), max(1, unit // 2), acct, None)
        episodes.sync_entry(self.c, eid)
        for k in range(opened - 3, 20, -45):
            self.review(eid, k, "진입" if k == opened - 3 else "보유")
            self.evidence(eid, k + 1)
        self.review(eid, 25 if need == "점검" else 5 if need == "소식" else last_review, "보유")
        self.plan(eid, last, opened - 2, stop=1.04 if need == "위험" else 0.85, until=_day(r.randint(1, 9)) if need == "기한" else (date.today() + timedelta(days=60)).isoformat())
        if need == "소식":
            self.c.execute("INSERT INTO issue_snippets (kind, text, on_date, instrument_id) VALUES ('수치', ?, ?, ?)", (r.choice(SEEN), _day(1), iid))
        return eid, iid, acct

    def watch(self, opened, old=False):
        eid, _, _ = self.stock(self.r.choice(("관심", "조사", "판단", "대기")), opened)
        if not old:
            self.evidence(eid, min(opened, 6))
            self.review(eid, min(opened, 4), self.r.choice(("조사 중", "조건 대기", "판단 보류")))
        return eid

    def sold(self, opened, closed, retro=True):
        r = self.r
        eid, _, bars = self.stock("대기", opened)
        acct, unit = r.choice(ACCOUNTS)[0], r.choice((4, 8, 12))
        self.trade(eid, bars, "매수", opened, unit, acct, r.choice(BUY))
        self.trade(eid, bars, "매수", (opened + closed) // 2, unit // 2, acct, r.choice(ADD))
        a, b = bars[_day(opened)], bars[_day(closed)]
        self.trade(eid, bars, "매도", closed, unit + unit // 2, acct, ALL[b < a])
        episodes.sync_entry(self.c, eid)
        self.review(eid, opened - 1, "진입")
        self.review(eid, 3, "조건 대기")
        self.evidence(eid, opened)
        if retro:
            no = db.row(self.c.execute("SELECT id FROM episodes WHERE watchlist_entry_id = ? ORDER BY id DESC LIMIT 1", (eid,)))
            self.c.execute("INSERT INTO retrospectives (watchlist_entry_id, thesis_result, plan_kept, cause, lesson, episode_id, created_at) VALUES (?, ?, ?, ?, ?, ?, ?)",
                           (eid, r.choice(("맞음", "틀림", "판단 불가")), r.choice(("지킴", "일부", "안 지킴")), r.choice(("판단", "운", "둘 다")), r.choice(LESSON), no and no["id"], _day(max(1, closed - 2)) + " 21:00:00"))
        return eid

    def finished(self, eids, count, days):
        """끝낸 점검 (전체 점검 › 끝냄, 투자 기억). 오늘 한 것은 넣지 않는다: 카드가 나와야 한다."""
        r, facts = self.r, interview.facts(self.c, eids)
        ago = sorted((r.randint(9, days) for _ in range(count)), reverse=True)
        for n in ago:
            f = facts[r.choice(eids)]
            kind = "review" if f["qty"] else "watch"
            at = f"{_day(n)} 21:{r.randint(0, 59):02d}:00"
            res = r.choice(("변화 없음", "저장", "저장"))
            ctx = {"key": f"demo:{n}", "kind": kind, "entry_id": f["entry_id"], "trigger": "점검하기로 한 날이에요", "detail": "", "source": "정기 점검", "fact": f}
            sid = self.c.execute("INSERT INTO interview_sessions (trigger_key, kind, watchlist_entry_id, title, status, resolution, context, context_hash, started_at, finished_at) VALUES (?, ?, ?, ?, '완료', ?, ?, '', ?, ?)",
                                 (ctx["key"], kind, f["entry_id"], f["name"], res, json.dumps(ctx, ensure_ascii=False), at, at)).lastrowid
            same = res == "변화 없음"
            turns = [("CHANGE", "지난번 판단 뒤로 달라진 것이 있나요?", "없음" if same else "강해짐", "달라진 것이 없어요" if same else "가설이 강해졌어요", None)] if kind == "review" else [("STILL", "관심을 가진 이유가 아직 맞나요?", "아직 맞다", "아직 맞다", None), ("DECISION", "계속 볼까요?", "계속 본다", "계속 볼게요", None)]
            if not same and kind == "review":
                t = r.choice(WHY)
                turns.append(("THESIS", "지금의 가설을 한 줄로 적으세요.", "text", t, t))
                self.c.execute("INSERT INTO interview_proposals (session_id, key, title, body, target, status, created_at) VALUES (?, 'review', '판단 기록', ?, 'reviews', '저장', ?)", (sid, t, at))
            self.c.executemany("INSERT INTO interview_turns (session_id, code, question, value, label, text, created_at) VALUES (?, ?, ?, ?, ?, ?, ?)", [(sid, *t, at) for t in turns])

    def transfers(self, held):
        """이체: 끝난 것 · 가는 중 · 확인 필요. 전체 보유와 평균단가는 그대로다."""
        keys = [a for a, _ in ACCOUNTS]
        for k, (_, iid, acct) in enumerate(held):
            to = next(a for a in keys if a != acct)
            st = ("완료", "완료", "진행", "확인 필요")[k % 4]
            self.c.execute("INSERT INTO stock_transfers (instrument_id, from_account, to_account, out_on, in_on, quantity, fee, status, source) VALUES (?, ?, ?, ?, ?, 1, 0, ?, ?)",
                           (iid, acct, None if st == "확인 필요" else to, _day(12 + k), _day(10 + k) if st == "완료" else None, st, "파일" if st == "확인 필요" else "수기"))


def fill(conn, held, needs, watch, old_watch, sold, new_sold, sessions, moves, days=360):
    """held: 카드 없이 조용한 보유 종목 수. needs: {카드로 나올 것: 종목 수}. old_watch: 오래 안 본 관심 종목 수. new_sold: 복기가 남은 종목 수."""
    b = Bulk(conn)
    span = lambda: b.r.randrange(110, days)
    keep = [b.held(span()) for _ in range(held)]
    for need, n in needs.items():
        for _ in range(n):
            b.held(span(), need=need)
    eyes = [b.watch(b.r.randrange(10, 150)) for _ in range(watch)]
    for _ in range(old_watch):
        b.watch(b.r.randrange(190, 260), old=True)
    for k in range(sold):
        b.sold(span(), b.r.randrange(35, 100))
    for k in range(new_sold):
        b.sold(span(), b.r.randrange(4, 25), retro=False)
    b.transfers(keep[:moves])
    b.finished([k[0] for k in keep] + eyes, sessions, days)
