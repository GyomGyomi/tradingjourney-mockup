PRAGMA foreign_keys = ON;

CREATE TABLE IF NOT EXISTS instruments (
    id            INTEGER PRIMARY KEY,
    market        TEXT NOT NULL,
    code          TEXT NOT NULL,
    name          TEXT NOT NULL,
    currency      TEXT NOT NULL,
    yahoo_symbol  TEXT,
    tv_symbol     TEXT,
    is_manual     INTEGER NOT NULL DEFAULT 0,
    benchmark     TEXT,
    created_at    TEXT NOT NULL DEFAULT (datetime('now', 'localtime')),
    UNIQUE (market, code)
);

CREATE TABLE IF NOT EXISTS instrument_aliases (
    alias         TEXT PRIMARY KEY,
    instrument_id INTEGER NOT NULL REFERENCES instruments(id) ON DELETE CASCADE,
    created_at    TEXT NOT NULL DEFAULT (datetime('now', 'localtime'))
);

CREATE TABLE IF NOT EXISTS universe (
    market        TEXT NOT NULL,
    code          TEXT NOT NULL,
    name          TEXT NOT NULL,
    currency      TEXT NOT NULL,
    yahoo_symbol  TEXT,
    tv_symbol     TEXT,
    sector        TEXT,
    updated_at    TEXT NOT NULL,
    PRIMARY KEY (market, code)
);
CREATE INDEX IF NOT EXISTS ix_universe_code ON universe (code);

CREATE TABLE IF NOT EXISTS kis_master (
    market        TEXT NOT NULL,
    code          TEXT NOT NULL,
    name          TEXT NOT NULL,
    name_en       TEXT,
    kind          TEXT,
    name_key      TEXT NOT NULL,
    name_en_key   TEXT,
    updated_at    TEXT NOT NULL,
    PRIMARY KEY (market, code)
);
CREATE INDEX IF NOT EXISTS ix_kis_master_name ON kis_master (name_key);
CREATE INDEX IF NOT EXISTS ix_kis_master_name_en ON kis_master (name_en_key);

CREATE TABLE IF NOT EXISTS price_bars (
    instrument_id INTEGER NOT NULL REFERENCES instruments(id) ON DELETE CASCADE,
    date          TEXT NOT NULL,
    open          REAL,
    high          REAL,
    low           REAL,
    close         REAL NOT NULL,
    volume        INTEGER,
    source        TEXT NOT NULL DEFAULT 'yahoo',
    fetched_at    TEXT NOT NULL DEFAULT (datetime('now', 'localtime')),
    PRIMARY KEY (instrument_id, date)
);

CREATE TABLE IF NOT EXISTS watchlist_entries (
    id            INTEGER PRIMARY KEY,
    instrument_id INTEGER NOT NULL REFERENCES instruments(id),
    reason        TEXT NOT NULL,
    stage         TEXT NOT NULL DEFAULT '관심'
                  CHECK (stage IN ('관심', '조사', '판단', '대기', '보유')),
    status        TEXT NOT NULL DEFAULT '활성' CHECK (status IN ('활성', '해제')),
    opened_at     TEXT NOT NULL DEFAULT (datetime('now', 'localtime')),
    closed_at     TEXT,
    close_reason  TEXT,
    low_priority  INTEGER NOT NULL DEFAULT 0,
    mode          TEXT NOT NULL DEFAULT '일반',
    CHECK ((status = '활성' AND closed_at IS NULL) OR (status = '해제' AND closed_at IS NOT NULL))
);

CREATE UNIQUE INDEX IF NOT EXISTS ux_watchlist_one_active
    ON watchlist_entries (instrument_id) WHERE status = '활성';

CREATE TABLE IF NOT EXISTS issues (
    id            INTEGER PRIMARY KEY,
    category      TEXT NOT NULL CHECK (category IN ('매크로', '섹터', '개별')),
    title         TEXT NOT NULL,
    summary       TEXT,
    occurred_on   TEXT,
    status        TEXT NOT NULL DEFAULT '진행' CHECK (status IN ('진행', '종료')),
    created_at    TEXT NOT NULL DEFAULT (datetime('now', 'localtime')),
    industry_id   TEXT,
    parent_id     INTEGER REFERENCES issues(id)
);

CREATE TABLE IF NOT EXISTS instrument_issues (
    id                   INTEGER PRIMARY KEY,
    instrument_id        INTEGER NOT NULL REFERENCES instruments(id),
    issue_id             INTEGER NOT NULL REFERENCES issues(id),
    importance           TEXT NOT NULL DEFAULT '보통' CHECK (importance IN ('높음', '보통', '낮음')),
    importance_reason    TEXT,
    direction            TEXT NOT NULL DEFAULT '불명확' CHECK (direction IN ('긍정', '부정', '혼재', '불명확')),
    impact               TEXT,
    resolution_condition TEXT,
    review_on            TEXT,
    evaluated_at         TEXT NOT NULL DEFAULT (datetime('now', 'localtime')),
    UNIQUE (instrument_id, issue_id)
);

CREATE TABLE IF NOT EXISTS sources (
    id            INTEGER PRIMARY KEY,
    title         TEXT NOT NULL,
    kind          TEXT NOT NULL DEFAULT '기타'
                  CHECK (kind IN ('보고서', '공시', '기사', '차트', '영상', '기타')),
    publisher     TEXT,
    url           TEXT,
    file_ref      TEXT,
    published_on  TEXT,
    created_at    TEXT NOT NULL DEFAULT (datetime('now', 'localtime'))
);

CREATE TABLE IF NOT EXISTS issue_sources (
    issue_id      INTEGER NOT NULL REFERENCES issues(id) ON DELETE CASCADE,
    source_id     INTEGER NOT NULL REFERENCES sources(id) ON DELETE CASCADE,
    PRIMARY KEY (issue_id, source_id)
);

CREATE TABLE IF NOT EXISTS evidence (
    id                  INTEGER PRIMARY KEY,
    watchlist_entry_id  INTEGER NOT NULL REFERENCES watchlist_entries(id),
    instrument_issue_id INTEGER REFERENCES instrument_issues(id),
    type                TEXT NOT NULL DEFAULT '기타'
                        CHECK (type IN ('실적', '재무', '섹터', '매크로', '기술적', '수급', '기타')),
    observation         TEXT NOT NULL,
    interpretation      TEXT,
    source_id           INTEGER REFERENCES sources(id),
    source_locator      TEXT,
    image_ref           TEXT,
    as_of               TEXT NOT NULL,
    price_at            REAL,
    volume_at           INTEGER,
    created_at          TEXT NOT NULL DEFAULT (datetime('now', 'localtime')),
    check_status        TEXT,
    checked_at          TEXT
);

CREATE TABLE IF NOT EXISTS reviews (
    id                 INTEGER PRIMARY KEY,
    watchlist_entry_id INTEGER NOT NULL REFERENCES watchlist_entries(id),
    thesis             TEXT NOT NULL,
    counterargument    TEXT,
    discriminator      TEXT,
    conclusion         TEXT NOT NULL
                       CHECK (conclusion IN ('조사 중', '판단 보류', '조건 대기', '진입', '보유', '축소', '청산', '관심 해제')),
    next_action        TEXT,
    review_on          TEXT,
    price_at           REAL,
    thesis_still       TEXT,
    would_buy_now      TEXT,
    created_at         TEXT NOT NULL DEFAULT (datetime('now', 'localtime'))
);

CREATE TABLE IF NOT EXISTS review_evidence (
    review_id    INTEGER NOT NULL REFERENCES reviews(id),
    evidence_id  INTEGER NOT NULL REFERENCES evidence(id),
    stance       TEXT NOT NULL CHECK (stance IN ('지지', '반박', '불명확')),
    PRIMARY KEY (review_id, evidence_id)
);

CREATE TABLE IF NOT EXISTS plan_versions (
    id                 INTEGER PRIMARY KEY,
    watchlist_entry_id INTEGER NOT NULL REFERENCES watchlist_entries(id),
    review_id          INTEGER REFERENCES reviews(id),
    version            INTEGER NOT NULL,
    status             TEXT NOT NULL DEFAULT '초안'
                       CHECK (status IN ('초안', '유효', '보류', '종료', '대체됨')),
    entry_low          REAL,
    entry_high         REAL,
    entry_rule         TEXT,
    stop_price         REAL,
    invalidation_rule  TEXT,
    target_price       REAL,
    exit_rule          TEXT,
    planned_amount     REAL,
    change_reason      TEXT NOT NULL,
    status_before_replace TEXT,
    ended_at           TEXT,
    price_at           REAL,
    valid_until        TEXT,
    extended_n         INTEGER DEFAULT 0,
    stop_kind          TEXT,
    stop_trail_pct     REAL,
    stop_basis         TEXT,
    hold_days          INTEGER,
    broken_at          TEXT,
    broken_note        TEXT,
    capital_at         REAL,
    created_at         TEXT NOT NULL DEFAULT (datetime('now', 'localtime')),
    UNIQUE (watchlist_entry_id, version),
    CHECK (entry_low IS NULL OR entry_high IS NULL OR entry_low <= entry_high)
);

CREATE TABLE IF NOT EXISTS episodes (
    id                 INTEGER PRIMARY KEY,
    watchlist_entry_id INTEGER NOT NULL REFERENCES watchlist_entries(id),
    no                 INTEGER NOT NULL,
    opened_on          TEXT NOT NULL,
    closed_on          TEXT,
    UNIQUE (watchlist_entry_id, no)
);

CREATE TABLE IF NOT EXISTS trades (
    id                 INTEGER PRIMARY KEY,
    watchlist_entry_id INTEGER NOT NULL REFERENCES watchlist_entries(id),
    plan_version_id    INTEGER REFERENCES plan_versions(id),
    side               TEXT NOT NULL CHECK (side IN ('매수', '매도')),
    traded_on          TEXT NOT NULL,
    price              REAL NOT NULL CHECK (price > 0),
    quantity           REAL NOT NULL CHECK (quantity > 0),
    fee                REAL CHECK (fee >= 0),
    tax                REAL CHECK (tax >= 0),
    note               TEXT,
    source             TEXT NOT NULL DEFAULT '수기',
    external_id        TEXT,
    account            TEXT,
    episode_id         INTEGER REFERENCES episodes(id),
    settled_on         TEXT,
    date_basis         TEXT,
    fill_id            TEXT,
    below_stop_reason  TEXT,
    created_at         TEXT NOT NULL DEFAULT (datetime('now', 'localtime'))
);

CREATE TABLE IF NOT EXISTS activity_log (
    id                 INTEGER PRIMARY KEY,
    at                 TEXT NOT NULL DEFAULT (datetime('now', 'localtime')),
    watchlist_entry_id INTEGER REFERENCES watchlist_entries(id),
    entity             TEXT NOT NULL,
    entity_id          INTEGER,
    action             TEXT NOT NULL,
    summary            TEXT NOT NULL,
    detail             TEXT,
    origin             TEXT NOT NULL DEFAULT '사용자'
);

CREATE TABLE IF NOT EXISTS evidence_notes (
    id           INTEGER PRIMARY KEY,
    evidence_id  INTEGER NOT NULL REFERENCES evidence(id) ON DELETE CASCADE,
    note         TEXT NOT NULL,
    created_at   TEXT NOT NULL DEFAULT (datetime('now', 'localtime'))
);

CREATE TABLE IF NOT EXISTS retrospectives (
    id                 INTEGER PRIMARY KEY,
    watchlist_entry_id INTEGER NOT NULL REFERENCES watchlist_entries(id),
    review_id          INTEGER REFERENCES reviews(id),
    thesis_result      TEXT NOT NULL CHECK (thesis_result IN ('맞음', '틀림', '판단 불가')),
    plan_kept          TEXT NOT NULL CHECK (plan_kept IN ('지킴', '일부', '안 지킴', '매매 없음')),
    cause              TEXT NOT NULL CHECK (cause IN ('판단', '운', '둘 다', '모름')),
    lesson             TEXT NOT NULL,
    next_rule          TEXT,
    trades_in_plan     INTEGER,
    trades_total       INTEGER,
    realized           REAL,
    return_pct         REAL,
    holding_days       INTEGER,
    unknowable         TEXT,
    controllable       TEXT,
    buys               INTEGER,
    avg_downs          INTEGER,
    had_stop           INTEGER,
    peak_pnl           REAL,
    peak_on            TEXT,
    episode_id         INTEGER REFERENCES episodes(id),
    created_at         TEXT NOT NULL DEFAULT (datetime('now', 'localtime'))
);

CREATE TABLE IF NOT EXISTS todo_done (
    key                TEXT PRIMARY KEY,
    watchlist_entry_id INTEGER REFERENCES watchlist_entries(id),
    done_at            TEXT NOT NULL DEFAULT (datetime('now', 'localtime'))
);

CREATE TABLE IF NOT EXISTS todo_snooze (
    key                TEXT PRIMARY KEY,
    until              TEXT NOT NULL,
    snoozed_at         TEXT NOT NULL DEFAULT (datetime('now', 'localtime'))
);

CREATE TABLE IF NOT EXISTS user_todos (
    id                 INTEGER PRIMARY KEY,
    title              TEXT NOT NULL,
    due_on             TEXT NOT NULL,
    memo               TEXT,
    instrument_id      INTEGER REFERENCES instruments(id) ON DELETE SET NULL,
    issue_id           INTEGER REFERENCES issues(id) ON DELETE SET NULL,
    created_at         TEXT NOT NULL DEFAULT (datetime('now', 'localtime'))
);

CREATE TABLE IF NOT EXISTS snippet_sources (
    id         INTEGER PRIMARY KEY,
    kind       TEXT NOT NULL DEFAULT '기사' CHECK (kind IN ('기사', '캡처', '데이터', '메모')),
    title      TEXT NOT NULL,
    url        TEXT,
    media      TEXT,
    on_date    TEXT NOT NULL DEFAULT (date('now', 'localtime')),
    status     TEXT NOT NULL DEFAULT '대기' CHECK (status IN ('대기', '완료')),
    file       TEXT,
    ext_ref    TEXT,
    created_at TEXT NOT NULL DEFAULT (datetime('now', 'localtime'))
);

CREATE TABLE IF NOT EXISTS issue_snippets (
    id            INTEGER PRIMARY KEY,
    source_id     INTEGER REFERENCES snippet_sources(id) ON DELETE SET NULL,
    kind          TEXT NOT NULL CHECK (kind IN ('사실', '수치', '일정', '가설')),
    text          TEXT NOT NULL CHECK (length(text) BETWEEN 1 AND 140),
    on_date       TEXT NOT NULL,
    instrument_id INTEGER REFERENCES instruments(id),
    created_at    TEXT NOT NULL DEFAULT (datetime('now', 'localtime')),
    known_on      TEXT,
    precision     TEXT NOT NULL DEFAULT '일' CHECK (precision IN ('일', '월', '분기', '반기')),
    check_at      TEXT NOT NULL DEFAULT '당일' CHECK (check_at IN ('전날', '당일', '다음 날')),
    prev_id       INTEGER REFERENCES issue_snippets(id) ON DELETE SET NULL,
    ext_ref       TEXT
);

CREATE TABLE IF NOT EXISTS snippet_issues (
    snippet_id    INTEGER NOT NULL REFERENCES issue_snippets(id) ON DELETE CASCADE,
    issue_id      INTEGER NOT NULL REFERENCES issues(id) ON DELETE CASCADE,
    PRIMARY KEY (snippet_id, issue_id)
);

CREATE TABLE IF NOT EXISTS events (
    id             INTEGER PRIMARY KEY,
    uid            TEXT NOT NULL UNIQUE,
    issue_id       INTEGER NOT NULL REFERENCES issues(id),
    title          TEXT NOT NULL,
    published_at   TEXT NOT NULL,
    market_timing  TEXT NOT NULL DEFAULT '모름',
    type           TEXT NOT NULL,
    confirm_level  TEXT NOT NULL DEFAULT '보도',
    scheduled      TEXT NOT NULL DEFAULT '모름',
    catalyst       TEXT NOT NULL,
    size_amount    REAL,
    size_currency  TEXT,
    size_vs_sales  REAL,
    sources        TEXT NOT NULL DEFAULT '[]',
    interpretation TEXT,
    counter        TEXT,
    author         TEXT NOT NULL DEFAULT '직접' CHECK (author IN ('LLM', '직접')),
    model          TEXT,
    prompt_version TEXT,
    review         TEXT NOT NULL DEFAULT '검토함' CHECK (review IN ('초안', '검토함')),
    reviewed_at    TEXT,
    note_path      TEXT,
    created_at     TEXT NOT NULL DEFAULT (datetime('now', 'localtime'))
);

CREATE TABLE IF NOT EXISTS event_snippets (
    event_id      INTEGER NOT NULL REFERENCES events(id) ON DELETE CASCADE,
    snippet_id    INTEGER NOT NULL REFERENCES issue_snippets(id) ON DELETE CASCADE,
    PRIMARY KEY (event_id, snippet_id)
);

CREATE TABLE IF NOT EXISTS event_instruments (
    id            INTEGER PRIMARY KEY,
    event_id      INTEGER NOT NULL REFERENCES events(id) ON DELETE CASCADE,
    instrument_id INTEGER NOT NULL REFERENCES instruments(id),
    relation      TEXT NOT NULL DEFAULT '불명확',
    UNIQUE (event_id, instrument_id)
);

CREATE TABLE IF NOT EXISTS judgments (
    id             INTEGER PRIMARY KEY,
    target         TEXT NOT NULL CHECK (target IN ('event', 'issue', 'event_instrument')),
    target_id      INTEGER NOT NULL,
    field          TEXT NOT NULL,
    value          TEXT NOT NULL,
    by             TEXT NOT NULL DEFAULT '사람' CHECK (by IN ('사람', 'LLM')),
    prompt_version TEXT,
    reason         TEXT,
    at             TEXT NOT NULL DEFAULT (datetime('now', 'localtime'))
);

CREATE TABLE IF NOT EXISTS event_reactions (
    event_id      INTEGER NOT NULL REFERENCES events(id) ON DELETE CASCADE,
    instrument_id INTEGER NOT NULL REFERENCES instruments(id) ON DELETE CASCADE,
    react_on      TEXT,
    base_close    REAL,
    gap           REAL,
    r0 REAL, r1 REAL, r5 REAL, r20 REAL, r60 REAL, r120 REAL, r250 REAL,
    x0 REAL, x1 REAL, x5 REAL, x20 REAL, x60 REAL, x120 REAL, x250 REAL,
    pre_r         REAL,
    volume_mult   REAL,
    pullback      REAL,
    on20 TEXT, on120 TEXT, on250 TEXT,
    benchmark     TEXT,
    computed_at   TEXT NOT NULL DEFAULT (datetime('now', 'localtime')),
    PRIMARY KEY (event_id, instrument_id)
);

CREATE TABLE IF NOT EXISTS macro_bars (
    symbol        TEXT NOT NULL,
    date          TEXT NOT NULL,
    close         REAL NOT NULL,
    fetched_at    TEXT NOT NULL DEFAULT (datetime('now', 'localtime')),
    PRIMARY KEY (symbol, date)
);

CREATE TABLE IF NOT EXISTS market_scores (
    day           TEXT NOT NULL,
    benchmark     TEXT NOT NULL,
    rule_version  INTEGER NOT NULL,
    items         TEXT NOT NULL,
    score         INTEGER CHECK (score BETWEEN 0 AND 4),
    backfilled    INTEGER NOT NULL DEFAULT 0,
    created_at    TEXT NOT NULL DEFAULT (datetime('now', 'localtime')),
    PRIMARY KEY (day, benchmark, rule_version)
);

CREATE TABLE IF NOT EXISTS broker_imports (
    id            INTEGER PRIMARY KEY,
    source        TEXT NOT NULL,
    account       TEXT,
    file_name     TEXT,
    rows_total    INTEGER NOT NULL DEFAULT 0,
    inserted      INTEGER NOT NULL DEFAULT 0,
    skipped       INTEGER NOT NULL DEFAULT 0,
    detail        TEXT,
    imported_at   TEXT NOT NULL DEFAULT (datetime('now', 'localtime'))
);

CREATE TABLE IF NOT EXISTS broker_cash (
    account       TEXT NOT NULL,
    as_of         TEXT NOT NULL,
    currency      TEXT NOT NULL,
    cash          REAL NOT NULL,
    settled_cash  REAL,
    total_eval    REAL,
    source        TEXT NOT NULL,
    fetched_at    TEXT NOT NULL DEFAULT (datetime('now', 'localtime')),
    PRIMARY KEY (account, as_of, currency)
);

CREATE TABLE IF NOT EXISTS broker_positions (
    account       TEXT NOT NULL,
    as_of         TEXT NOT NULL,
    market        TEXT,
    code          TEXT NOT NULL,
    name          TEXT,
    quantity      REAL NOT NULL,
    avg_price     REAL,
    current_price REAL,
    eval_amount   REAL,
    currency      TEXT NOT NULL,
    source        TEXT NOT NULL,
    fetched_at    TEXT NOT NULL DEFAULT (datetime('now', 'localtime')),
    PRIMARY KEY (account, as_of, code)
);

CREATE TABLE IF NOT EXISTS stock_splits (
    id            INTEGER PRIMARY KEY,
    instrument_id INTEGER NOT NULL REFERENCES instruments(id) ON DELETE CASCADE,
    effective_on  TEXT NOT NULL,
    ratio         REAL NOT NULL CHECK (ratio > 0 AND ratio != 1),
    source        TEXT NOT NULL DEFAULT '수기' CHECK (source IN ('수기', '파일')),
    note          TEXT,
    created_at    TEXT NOT NULL DEFAULT (datetime('now', 'localtime')),
    UNIQUE (instrument_id, effective_on)
);

CREATE TABLE IF NOT EXISTS cash_events (
    id            INTEGER PRIMARY KEY,
    account       TEXT NOT NULL,
    occurred_on   TEXT NOT NULL,
    kind          TEXT NOT NULL CHECK (kind IN ('배당', '분배금', '이자', '세금', '입금', '출금', '환전', '기타')),
    code          TEXT,
    name          TEXT,
    currency      TEXT NOT NULL,
    amount        REAL NOT NULL,
    fx_rate       REAL,
    note          TEXT,
    external_id   TEXT NOT NULL UNIQUE,
    source        TEXT NOT NULL,
    created_at    TEXT NOT NULL DEFAULT (datetime('now', 'localtime'))
);
CREATE INDEX IF NOT EXISTS ix_cash_events_code ON cash_events (code, occurred_on);
CREATE INDEX IF NOT EXISTS ix_cash_events_acct ON cash_events (account, occurred_on);

CREATE TABLE IF NOT EXISTS day_marks (
    day           TEXT PRIMARY KEY,
    kind          TEXT NOT NULL DEFAULT '매매 없음' CHECK (kind IN ('매매 없음', '쉼')),
    created_at    TEXT NOT NULL DEFAULT (datetime('now', 'localtime'))
);

CREATE TABLE IF NOT EXISTS day_sessions (
    day           TEXT PRIMARY KEY,
    steps         TEXT NOT NULL DEFAULT '[]',
    closed_at     TEXT,
    updated_at    TEXT NOT NULL DEFAULT (datetime('now', 'localtime'))
);

CREATE TABLE IF NOT EXISTS stop_lines (
    id                 INTEGER PRIMARY KEY,
    watchlist_entry_id INTEGER NOT NULL REFERENCES watchlist_entries(id),
    price              REAL NOT NULL CHECK (price > 0),
    source             TEXT NOT NULL CHECK (source IN ('계획', '기본 규칙', '직접')),
    reason             TEXT,
    set_at             TEXT NOT NULL DEFAULT (datetime('now', 'localtime')),
    ended_at           TEXT,
    kind               TEXT,
    trail_pct          REAL,
    peak_price         REAL,
    peak_on            TEXT,
    basis              TEXT
);
CREATE INDEX IF NOT EXISTS ix_stop_lines_entry ON stop_lines (watchlist_entry_id, ended_at);

CREATE TABLE IF NOT EXISTS stop_waivers (
    id                 INTEGER PRIMARY KEY,
    watchlist_entry_id INTEGER NOT NULL REFERENCES watchlist_entries(id),
    stop_line_id       INTEGER REFERENCES stop_lines(id),
    reason             TEXT NOT NULL,
    trigger            TEXT,
    until              TEXT NOT NULL,
    pnl_pct_at         REAL,
    created_at         TEXT NOT NULL DEFAULT (datetime('now', 'localtime')),
    ended_at           TEXT,
    end_reason         TEXT CHECK (end_reason IN ('만료', '결정', '취소'))
);
CREATE INDEX IF NOT EXISTS ix_stop_waivers_entry ON stop_waivers (watchlist_entry_id, ended_at);

CREATE TABLE IF NOT EXISTS tv_stop_alerts (
    id                 INTEGER PRIMARY KEY,
    watchlist_entry_id INTEGER NOT NULL REFERENCES watchlist_entries(id) ON DELETE CASCADE,
    stop_line_id       INTEGER,
    symbol             TEXT NOT NULL,
    alert_id           INTEGER NOT NULL,
    price              REAL NOT NULL CHECK (price > 0),
    condition          TEXT NOT NULL DEFAULT 'cross_down' CHECK (condition IN ('cross', 'cross_up', 'cross_down', 'greater', 'less')),
    expires_at         TEXT,
    created_at         TEXT NOT NULL DEFAULT (datetime('now', 'localtime')),
    removed_at         TEXT,
    remove_reason      TEXT CHECK (remove_reason IN ('교체', '지움', '만료', '보유 끝'))
);
CREATE INDEX IF NOT EXISTS ix_tv_stop_alerts_entry ON tv_stop_alerts (watchlist_entry_id, removed_at);

CREATE TABLE IF NOT EXISTS tv_mcp_usage (
    id        INTEGER PRIMARY KEY,
    at_utc    TEXT NOT NULL,
    day_key   TEXT NOT NULL,
    tool      TEXT NOT NULL,
    n         INTEGER NOT NULL DEFAULT 1 CHECK (n > 0),
    used_by   TEXT NOT NULL,
    bucket    TEXT NOT NULL CHECK (bucket IN ('아침', '알림', '즉석')),
    failed    INTEGER NOT NULL DEFAULT 0,
    notice    TEXT
);
CREATE INDEX IF NOT EXISTS ix_tv_mcp_usage_day ON tv_mcp_usage (day_key);

CREATE TABLE IF NOT EXISTS routines (
    id            INTEGER PRIMARY KEY,
    name          TEXT NOT NULL CHECK (length(name) BETWEEN 1 AND 60),
    guide_id      TEXT,
    cadence       TEXT NOT NULL CHECK (cadence IN ('매일', '매주', '매월', '발표일')),
    day           TEXT,
    next_on       TEXT NOT NULL,
    last_done     TEXT,
    media         TEXT,
    url           TEXT,
    memo          TEXT,
    created_at    TEXT NOT NULL DEFAULT (datetime('now', 'localtime'))
);
CREATE INDEX IF NOT EXISTS ix_routines_next ON routines (next_on);

CREATE TABLE IF NOT EXISTS watch_rules (
    id                 INTEGER PRIMARY KEY,
    watchlist_entry_id INTEGER NOT NULL REFERENCES watchlist_entries(id),
    kind               TEXT NOT NULL CHECK (kind IN ('진입', '돌파', '이탈', '거래대금', '거래량', '신고가', '골든크로스', '재검토')),
    level              REAL,
    mult               REAL,
    active             INTEGER NOT NULL DEFAULT 1,
    note               TEXT,
    created_at         TEXT NOT NULL DEFAULT (datetime('now', 'localtime'))
);
CREATE INDEX IF NOT EXISTS ix_watch_rules_entry ON watch_rules (watchlist_entry_id, active);

CREATE TABLE IF NOT EXISTS watch_hits (
    id                 INTEGER PRIMARY KEY,
    day                TEXT NOT NULL,
    watchlist_entry_id INTEGER NOT NULL REFERENCES watchlist_entries(id),
    kind               TEXT NOT NULL,
    rule_id            INTEGER NOT NULL DEFAULT 0,
    value              REAL,
    level              REAL,
    due                TEXT,
    price              REAL,
    text               TEXT NOT NULL,
    made_at            TEXT NOT NULL DEFAULT (datetime('now', 'localtime')),
    UNIQUE (day, watchlist_entry_id, kind, rule_id)
);
CREATE INDEX IF NOT EXISTS ix_watch_hits_entry ON watch_hits (watchlist_entry_id, day);

CREATE TABLE IF NOT EXISTS mpc_reviews (
    id            INTEGER PRIMARY KEY,
    meeting_id    TEXT NOT NULL UNIQUE,
    result_line   TEXT CHECK (length(result_line) <= 140),
    tone          TEXT CHECK (tone IN ('매파', '중립', '비둘기')),
    next_expect   TEXT CHECK (next_expect IN ('인상', '동결', '인하')),
    next_reason   TEXT CHECK (length(next_reason) <= 140),
    look          TEXT CHECK (look IN ('예상대로', '일부 맞음', '예상과 다름')),
    look_note     TEXT,
    lesson        TEXT CHECK (length(lesson) <= 140),
    looked_at     TEXT,
    edits         TEXT,
    created_at    TEXT NOT NULL DEFAULT (datetime('now', 'localtime')),
    updated_at    TEXT NOT NULL DEFAULT (datetime('now', 'localtime'))
);

CREATE TABLE IF NOT EXISTS mpc_review_snippets (
    review_id     INTEGER NOT NULL REFERENCES mpc_reviews(id) ON DELETE CASCADE,
    snippet_id    INTEGER NOT NULL REFERENCES issue_snippets(id) ON DELETE CASCADE,
    PRIMARY KEY (review_id, snippet_id)
);

CREATE TABLE IF NOT EXISTS mpc_topic_titles (
    meeting_id    TEXT NOT NULL,
    first_unit    TEXT NOT NULL,
    title         TEXT NOT NULL CHECK (length(title) <= 40),
    updated_at    TEXT NOT NULL DEFAULT (datetime('now', 'localtime')),
    PRIMARY KEY (meeting_id, first_unit)
);

CREATE TABLE IF NOT EXISTS settings (
    key           TEXT PRIMARY KEY,
    value         TEXT,
    updated_at    TEXT NOT NULL DEFAULT (datetime('now', 'localtime'))
);

CREATE INDEX IF NOT EXISTS ix_evidence_entry   ON evidence (watchlist_entry_id, as_of);
CREATE INDEX IF NOT EXISTS ix_reviews_entry    ON reviews (watchlist_entry_id, created_at);
CREATE INDEX IF NOT EXISTS ix_retros_entry     ON retrospectives (watchlist_entry_id, created_at);
CREATE INDEX IF NOT EXISTS ix_plans_entry      ON plan_versions (watchlist_entry_id, version);
CREATE INDEX IF NOT EXISTS ix_trades_entry     ON trades (watchlist_entry_id, traded_on);
CREATE INDEX IF NOT EXISTS ix_episodes_entry   ON episodes (watchlist_entry_id, no);
CREATE INDEX IF NOT EXISTS ix_activity_entry   ON activity_log (watchlist_entry_id, at);
CREATE INDEX IF NOT EXISTS ix_instr_issues_iss ON instrument_issues (issue_id);
CREATE INDEX IF NOT EXISTS ix_snippet_issues    ON snippet_issues (issue_id);
CREATE INDEX IF NOT EXISTS ix_snippets_source   ON issue_snippets (source_id);
CREATE INDEX IF NOT EXISTS ix_snippets_kind     ON issue_snippets (kind, on_date);
CREATE INDEX IF NOT EXISTS ix_events_issue      ON events (issue_id, published_at);
CREATE INDEX IF NOT EXISTS ix_event_instr       ON event_instruments (instrument_id);
CREATE INDEX IF NOT EXISTS ix_judgments_target  ON judgments (target, target_id, field, id);

CREATE TRIGGER IF NOT EXISTS trg_review_evidence_same_entry
BEFORE INSERT ON review_evidence
WHEN (SELECT watchlist_entry_id FROM reviews WHERE id = NEW.review_id)
  <> (SELECT watchlist_entry_id FROM evidence WHERE id = NEW.evidence_id)
BEGIN
    SELECT RAISE(ABORT, '다른 관심 등록의 근거는 연결할 수 없습니다');
END;

CREATE TRIGGER IF NOT EXISTS trg_evidence_issue_same_instrument
BEFORE INSERT ON evidence
WHEN NEW.instrument_issue_id IS NOT NULL
 AND (SELECT instrument_id FROM instrument_issues WHERE id = NEW.instrument_issue_id)
  <> (SELECT instrument_id FROM watchlist_entries WHERE id = NEW.watchlist_entry_id)
BEGIN
    SELECT RAISE(ABORT, '다른 종목의 이슈는 연결할 수 없습니다');
END;

CREATE TRIGGER IF NOT EXISTS trg_evidence_active_only BEFORE INSERT ON evidence
WHEN (SELECT status FROM watchlist_entries WHERE id = NEW.watchlist_entry_id) <> '활성'
BEGIN SELECT RAISE(ABORT, '종료한 관심 기간입니다. 다시 등록한 뒤 기록하세요'); END;
CREATE TRIGGER IF NOT EXISTS trg_reviews_active_only BEFORE INSERT ON reviews
WHEN (SELECT status FROM watchlist_entries WHERE id = NEW.watchlist_entry_id) <> '활성'
BEGIN SELECT RAISE(ABORT, '종료한 관심 기간입니다. 다시 등록한 뒤 기록하세요'); END;
CREATE TRIGGER IF NOT EXISTS trg_plans_active_only BEFORE INSERT ON plan_versions
WHEN (SELECT status FROM watchlist_entries WHERE id = NEW.watchlist_entry_id) <> '활성'
BEGIN SELECT RAISE(ABORT, '종료한 관심 기간입니다. 다시 등록한 뒤 기록하세요'); END;
CREATE TRIGGER IF NOT EXISTS trg_trades_active_only BEFORE INSERT ON trades
WHEN (SELECT status FROM watchlist_entries WHERE id = NEW.watchlist_entry_id) <> '활성'
BEGIN SELECT RAISE(ABORT, '종료한 관심 기간입니다. 다시 등록한 뒤 기록하세요'); END;

CREATE TABLE IF NOT EXISTS forecasts (
    id                 INTEGER PRIMARY KEY,
    review_id          INTEGER NOT NULL UNIQUE REFERENCES reviews(id) ON DELETE CASCADE,
    watchlist_entry_id INTEGER NOT NULL REFERENCES watchlist_entries(id),
    shape              TEXT NOT NULL CHECK (shape IN ('점', '밴드', '한쪽 경계', '방향')),
    basis              TEXT NOT NULL CHECK (basis IN ('기말', '기간 평균', '기간 등락')),
    target_on          TEXT NOT NULL,
    value_low          REAL,
    value_high         REAL,
    tolerance_pct      REAL,
    side               TEXT CHECK (side IN ('위', '아래')),
    direction          TEXT CHECK (direction IN ('오름', '내림')),
    prob               INTEGER CHECK (prob BETWEEN 0 AND 100),
    sentence           TEXT NOT NULL,
    result             TEXT CHECK (result IN ('맞음', '틀림', '판정 불가')),
    actual             REAL,
    actual_on          TEXT,
    judged_on          TEXT,
    note               TEXT,
    created_at         TEXT NOT NULL DEFAULT (datetime('now', 'localtime')),
    CHECK (NOT (shape = '방향' AND basis = '기간 등락'))
);
CREATE INDEX IF NOT EXISTS ix_forecasts_wait ON forecasts (result, target_on);
CREATE INDEX IF NOT EXISTS ix_forecasts_entry ON forecasts (watchlist_entry_id);

CREATE TABLE IF NOT EXISTS scenarios (
    id           INTEGER PRIMARY KEY,
    review_id    INTEGER NOT NULL REFERENCES reviews(id) ON DELETE CASCADE,
    kind         TEXT NOT NULL CHECK (kind IN ('낙관', '비관', '리스크')),
    trigger      TEXT,
    target_price REAL,
    prob         INTEGER CHECK (prob BETWEEN 0 AND 100),
    created_at   TEXT NOT NULL DEFAULT (datetime('now', 'localtime')),
    UNIQUE (review_id, kind),
    CHECK (trigger IS NOT NULL OR target_price IS NOT NULL OR prob IS NOT NULL)
);

CREATE TABLE IF NOT EXISTS pledges (
    id           INTEGER PRIMARY KEY,
    text         TEXT NOT NULL,
    kind         TEXT NOT NULL CHECK (kind IN ('선 아래', '계획 없음', '손절가 없음', '손절 확대', '복기 늦음', '하루 N건', '재매수', '자유')),
    param        INTEGER,
    version      INTEGER NOT NULL DEFAULT 1,
    prev_id      INTEGER REFERENCES pledges(id),
    changes      TEXT,
    source_kind  TEXT CHECK (source_kind IN ('복기', '습관', '직접')),
    source_id    TEXT,
    started_on   TEXT NOT NULL,
    ended_at     TEXT,
    end_reason   TEXT CHECK (end_reason IN ('지켜짐', '안 맞음', '바꿈')),
    created_at   TEXT NOT NULL DEFAULT (datetime('now', 'localtime'))
);
CREATE INDEX IF NOT EXISTS ix_pledges_active ON pledges (ended_at);

CREATE TABLE IF NOT EXISTS pledge_events (
    id                 INTEGER PRIMARY KEY,
    pledge_id          INTEGER NOT NULL REFERENCES pledges(id) ON DELETE CASCADE,
    state              TEXT NOT NULL CHECK (state IN ('후보', '위반', '아님', '미확정')),
    origin             TEXT NOT NULL CHECK (origin IN ('경고', '후보', '직접')),
    ref                TEXT NOT NULL,
    watchlist_entry_id INTEGER REFERENCES watchlist_entries(id),
    on_date            TEXT NOT NULL,
    fact               TEXT NOT NULL,
    reason             TEXT,
    found_at           TEXT NOT NULL DEFAULT (datetime('now', 'localtime')),
    decided_at         TEXT,
    UNIQUE (pledge_id, ref)
);
CREATE INDEX IF NOT EXISTS ix_pledge_events_state ON pledge_events (state, pledge_id);

CREATE TABLE IF NOT EXISTS quick_memos (
    id          INTEGER PRIMARY KEY,
    kind        TEXT NOT NULL CHECK (kind IN ('아이디어', '반성', '궁금한 것')),
    text        TEXT NOT NULL,
    memo_date   TEXT NOT NULL,
    created_at  TEXT NOT NULL DEFAULT (datetime('now', 'localtime')),
    updated_at  TEXT,
    deleted_at  TEXT
);
CREATE INDEX IF NOT EXISTS ix_quick_memos_date ON quick_memos (deleted_at, memo_date, id);

CREATE TABLE IF NOT EXISTS form_drafts (
    entry_id    INTEGER NOT NULL DEFAULT 0,
    kind        TEXT NOT NULL,
    data        TEXT NOT NULL,
    saved_at    TEXT NOT NULL DEFAULT (datetime('now', 'localtime')),
    PRIMARY KEY (entry_id, kind)
);

CREATE TABLE IF NOT EXISTS market_logs (
    id          INTEGER PRIMARY KEY,
    day         TEXT NOT NULL,
    session     TEXT NOT NULL CHECK (session IN ('장전', '장마감')),
    direction   TEXT CHECK (direction IN ('상승', '보합', '하락')),
    base_symbol TEXT NOT NULL DEFAULT '^KS11',
    keywords    TEXT,
    scenario    TEXT,
    assets      TEXT,
    note        TEXT,
    facts       TEXT,
    created_at  TEXT NOT NULL DEFAULT (datetime('now', 'localtime')),
    updated_at  TEXT,
    deleted_at  TEXT,
    direction_at TEXT,
    assets_at   TEXT,
    UNIQUE (day, session)
);

CREATE TABLE IF NOT EXISTS daily_briefs (
    day         TEXT PRIMARY KEY,
    made_at     TEXT NOT NULL,
    data        TEXT NOT NULL,
    first_made_at TEXT,
    first_data  TEXT
);

CREATE TABLE IF NOT EXISTS daily_wraps (
    day         TEXT PRIMARY KEY,
    made_at     TEXT NOT NULL,
    data        TEXT NOT NULL,
    first_made_at TEXT,
    first_data  TEXT,
    closed_at   TEXT,
    marked      INTEGER NOT NULL DEFAULT 0
);

CREATE TABLE IF NOT EXISTS target_weights (
    account     TEXT NOT NULL,
    kind        TEXT NOT NULL CHECK (kind IN ('종목', '구성')),
    ref         TEXT NOT NULL,
    pct         REAL NOT NULL CHECK (pct > 0 AND pct <= 100),
    updated_at  TEXT NOT NULL DEFAULT (datetime('now', 'localtime')),
    PRIMARY KEY (account, kind, ref)
);

CREATE TABLE IF NOT EXISTS broker_notes (
    id             INTEGER PRIMARY KEY,
    instrument_id  INTEGER NOT NULL REFERENCES instruments(id),
    issued_on      TEXT NOT NULL,
    broker         TEXT NOT NULL,
    opinion_raw    TEXT,
    target_price   REAL,
    eps_year       INTEGER,
    eps            REAL,
    title          TEXT,
    url            TEXT,
    file_ref       TEXT,
    memo           TEXT,
    created_at     TEXT NOT NULL DEFAULT (datetime('now', 'localtime')),
    updated_at     TEXT,
    deleted_at     TEXT
);
CREATE INDEX IF NOT EXISTS ix_broker_notes_ins ON broker_notes (instrument_id, deleted_at, issued_on);
CREATE INDEX IF NOT EXISTS ix_broker_notes_date ON broker_notes (deleted_at, issued_on);

CREATE TABLE IF NOT EXISTS evidence_check_marks (
    watchlist_entry_id INTEGER NOT NULL REFERENCES watchlist_entries(id) ON DELETE CASCADE,
    ref                TEXT NOT NULL,
    state              TEXT NOT NULL CHECK (state IN ('관계없음', '근거')),
    evidence_id        INTEGER REFERENCES evidence(id) ON DELETE CASCADE,
    created_at         TEXT NOT NULL DEFAULT (datetime('now', 'localtime')),
    PRIMARY KEY (watchlist_entry_id, ref)
);

CREATE TABLE IF NOT EXISTS accounts (
    id          INTEGER PRIMARY KEY,
    key         TEXT NOT NULL UNIQUE,
    broker      TEXT NOT NULL,
    name        TEXT NOT NULL,
    env         TEXT NOT NULL DEFAULT '실계좌' CHECK (env IN ('실계좌', '모의')),
    method      TEXT NOT NULL CHECK (method IN ('API', '파일', '수기')),
    active      INTEGER NOT NULL DEFAULT 1,
    note        TEXT,
    created_at  TEXT NOT NULL DEFAULT (datetime('now', 'localtime')),
    updated_at  TEXT
);

CREATE TABLE IF NOT EXISTS stock_transfers (
    id            INTEGER PRIMARY KEY,
    instrument_id INTEGER NOT NULL REFERENCES instruments(id),
    from_account  TEXT,
    to_account    TEXT,
    out_on        TEXT,
    in_on         TEXT,
    quantity      REAL NOT NULL CHECK (quantity > 0),
    broker_avg    REAL,
    fee           REAL CHECK (fee >= 0),
    status        TEXT NOT NULL CHECK (status IN ('확인 필요', '진행', '완료', '취소', '아니에요')),
    source        TEXT NOT NULL CHECK (source IN ('수기', '파일', '잔고 비교')),
    external_out  TEXT,
    external_in   TEXT,
    note          TEXT,
    created_at    TEXT NOT NULL DEFAULT (datetime('now', 'localtime')),
    updated_at    TEXT,
    CHECK (from_account IS NOT NULL OR to_account IS NOT NULL),
    CHECK (from_account IS NULL OR to_account IS NULL OR from_account <> to_account)
);
CREATE INDEX IF NOT EXISTS ix_stock_transfers_ins ON stock_transfers (instrument_id, status);
CREATE UNIQUE INDEX IF NOT EXISTS ux_stock_transfers_out ON stock_transfers (external_out) WHERE external_out IS NOT NULL;
CREATE UNIQUE INDEX IF NOT EXISTS ux_stock_transfers_in ON stock_transfers (external_in) WHERE external_in IS NOT NULL;

CREATE TABLE IF NOT EXISTS interview_sessions (
    id                 INTEGER PRIMARY KEY,
    trigger_key        TEXT NOT NULL,
    kind               TEXT NOT NULL,
    watchlist_entry_id INTEGER REFERENCES watchlist_entries(id),
    title              TEXT NOT NULL,
    status             TEXT NOT NULL CHECK (status IN ('진행', '확인', '완료', '취소')),
    resolution         TEXT,
    context            TEXT NOT NULL,
    context_hash       TEXT NOT NULL,
    started_at         TEXT NOT NULL DEFAULT (datetime('now', 'localtime')),
    finished_at        TEXT
);
CREATE UNIQUE INDEX IF NOT EXISTS ux_interview_active ON interview_sessions (trigger_key) WHERE status IN ('진행', '확인');
CREATE INDEX IF NOT EXISTS ix_interview_entry ON interview_sessions (watchlist_entry_id, id);
CREATE INDEX IF NOT EXISTS ix_interview_done ON interview_sessions (status, finished_at);

CREATE TABLE IF NOT EXISTS interview_turns (
    id          INTEGER PRIMARY KEY,
    session_id  INTEGER NOT NULL REFERENCES interview_sessions(id) ON DELETE CASCADE,
    code        TEXT NOT NULL,
    question    TEXT NOT NULL,
    value       TEXT NOT NULL,
    label       TEXT NOT NULL,
    text        TEXT,
    withdrawn   INTEGER NOT NULL DEFAULT 0,
    created_at  TEXT NOT NULL DEFAULT (datetime('now', 'localtime'))
);
CREATE INDEX IF NOT EXISTS ix_interview_turns ON interview_turns (session_id, id);

CREATE TABLE IF NOT EXISTS interview_proposals (
    id          INTEGER PRIMARY KEY,
    session_id  INTEGER NOT NULL REFERENCES interview_sessions(id) ON DELETE CASCADE,
    key         TEXT NOT NULL,
    title       TEXT NOT NULL,
    body        TEXT NOT NULL,
    target      TEXT NOT NULL,
    status      TEXT NOT NULL CHECK (status IN ('저장', '뺌', '실패')),
    ref_id      TEXT,
    error       TEXT,
    created_at  TEXT NOT NULL DEFAULT (datetime('now', 'localtime'))
);
CREATE INDEX IF NOT EXISTS ix_interview_props ON interview_proposals (session_id);
