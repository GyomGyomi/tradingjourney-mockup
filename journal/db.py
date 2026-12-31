import json
import os
import re
import sqlite3
import sys
import tempfile

DATA_DIR = os.environ.get("JOURNAL_DATA_DIR", "journal/data")
DATA_DIR_FROM_ENV = "JOURNAL_DATA_DIR" in os.environ
DB_PATH = os.path.join(DATA_DIR, "journal.db")
ATTACH_DIR = os.path.join(DATA_DIR, "attachments")
SCHEMA_FILE = os.path.join(os.path.dirname(__file__), "schema.sql")

DEFAULT_PRESET = "기본"
PRESET_DIR = os.path.join(DATA_DIR, "presets")
ACTIVE_FILE = os.path.join(DATA_DIR, "active_preset.txt")
_PRESET_NAME = re.compile(r"^[0-9A-Za-z가-힣][0-9A-Za-z가-힣 _.-]{0,39}$")


def preset_dir(name=None):
    name = name or active_preset()
    return DATA_DIR if name == DEFAULT_PRESET else os.path.join(PRESET_DIR, name)


def db_path(name=None):
    return os.path.join(preset_dir(name), "journal.db")


def attach_dir(name=None):
    return os.path.join(preset_dir(name), "attachments")


def list_presets():
    names = [DEFAULT_PRESET]
    if os.path.isdir(PRESET_DIR):
        names += sorted(n for n in os.listdir(PRESET_DIR) if os.path.exists(os.path.join(PRESET_DIR, n, "journal.db")))
    active = active_preset()
    out = []
    for n in names:
        counts = {"trades": 0, "entries": 0}
        if os.path.exists(db_path(n)):
            c = sqlite3.connect(db_path(n))
            try:
                counts = {"trades": c.execute("SELECT COUNT(*) FROM trades").fetchone()[0],
                          "entries": c.execute("SELECT COUNT(*) FROM watchlist_entries WHERE status = '활성'").fetchone()[0]}
            except sqlite3.Error:
                pass
            finally:
                c.close()
        out.append({"name": n, "active": n == active, "protected": n != DEFAULT_PRESET, **counts})
    return out


def active_preset():
    try:
        with open(ACTIVE_FILE, encoding="utf-8") as f:
            name = f.read().strip()
    except OSError:
        return DEFAULT_PRESET
    return name if name == DEFAULT_PRESET or os.path.exists(os.path.join(PRESET_DIR, name, "journal.db")) else DEFAULT_PRESET


def _check_name(name):
    name = (name or "").strip()
    if not _PRESET_NAME.match(name) or name in (".", ".."):
        raise ValueError("프리셋 이름은 한글·영문·숫자·공백·_ . -로 40자까지입니다")
    return name


def create_preset(name):
    _guard()
    name = _check_name(name)
    if name == DEFAULT_PRESET or os.path.exists(os.path.join(PRESET_DIR, name, "journal.db")):
        raise ValueError(f"프리셋 '{name}'이 이미 있습니다")
    os.makedirs(os.path.join(PRESET_DIR, name), exist_ok=True)
    init(db_path(name))
    return name


def set_active_preset(name):
    _guard()
    name = _check_name(name)
    if name != DEFAULT_PRESET and not os.path.exists(os.path.join(PRESET_DIR, name, "journal.db")):
        raise ValueError(f"프리셋 '{name}'이 없습니다")
    before = active_preset()
    os.makedirs(DATA_DIR, exist_ok=True)
    with open(ACTIVE_FILE, "w", encoding="utf-8") as f:
        f.write(name)
    if before != name:
        _log_preset_switch(before, name)
    return name


def _log_preset_switch(before, after):
    summary = f"프리셋 {before} → {after}"
    for n in (before, after):
        if not os.path.exists(db_path(n)):
            continue
        c = connect(db_path(n))
        try:
            with c:
                log(c, "presets", None, "select", summary, detail={"before": before, "after": after})
        except sqlite3.Error:
            pass
        finally:
            c.close()


def _running_tests():
    if "unittest" not in sys.modules and "pytest" not in sys.modules:
        return False
    main = sys.modules.get("__main__")
    spec = getattr(main, "__spec__", None)
    if (getattr(spec, "name", "") or "").split(".")[0] in ("unittest", "pytest"):
        return True
    script = os.path.basename(getattr(main, "__file__", None) or (sys.argv[0] if sys.argv else ""))
    return script.startswith(("test_", "pytest"))


def _guard():
    if not _running_tests():
        return
    if not DATA_DIR_FROM_ENV:
        raise RuntimeError("테스트에서 실제 DB(journal/data)를 쓰려고 합니다. "
                           "journal을 불러오기 전에 JOURNAL_DATA_DIR을 임시 폴더로 정하세요")
    tmp = os.path.normcase(os.path.realpath(tempfile.gettempdir()))
    if not os.path.normcase(os.path.realpath(DATA_DIR)).startswith(tmp):
        raise RuntimeError(f"테스트에서 임시 폴더 밖의 DB({DATA_DIR})를 쓰려고 합니다. JOURNAL_DATA_DIR을 임시 폴더로 정하세요")


def connect(path=None):
    _guard()
    path = path or db_path()
    os.makedirs(os.path.dirname(path) or ".", exist_ok=True)
    conn = sqlite3.connect(path, timeout=10)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON")
    conn.execute("PRAGMA journal_mode = WAL")
    return conn


def init(path=None):
    path = path or db_path()
    with open(SCHEMA_FILE, encoding="utf-8") as f:
        schema = f.read()
    conn = connect(path)
    conn.executescript(schema)
    _migrate(conn)
    conn.close()
    os.makedirs(os.path.join(os.path.dirname(path), "attachments"), exist_ok=True)


def init_all():
    for p in list_presets():
        init(db_path(p["name"]))


_ADDED_COLUMNS = [
    ("instruments", "benchmark", "TEXT"),
    ("daily_briefs", "first_made_at", "TEXT"),
    ("daily_briefs", "first_data", "TEXT"),
    ("market_logs", "direction_at", "TEXT"),
    ("market_logs", "assets_at", "TEXT"),
    ("evidence", "check_status", "TEXT"),
    ("evidence", "checked_at", "TEXT"),
    ("activity_log", "detail", "TEXT"),
    ("plan_versions", "status_before_replace", "TEXT"),
    ("plan_versions", "ended_at", "TEXT"),
    ("plan_versions", "capital_at", "REAL"),
    ("watchlist_entries", "low_priority", "INTEGER NOT NULL DEFAULT 0"),
    ("watchlist_entries", "mode", "TEXT NOT NULL DEFAULT '일반'"),
    ("instruments", "is_manual", "INTEGER NOT NULL DEFAULT 0"),
    ("reviews", "review_on", "TEXT"),
    ("instrument_issues", "review_on", "TEXT"),
    ("trades", "source", "TEXT NOT NULL DEFAULT '수기'"),
    ("trades", "external_id", "TEXT"),
    ("trades", "account", "TEXT"),
    ("trades", "tax", "REAL CHECK (tax >= 0)"),
    ("retrospectives", "unknowable", "TEXT"),
    ("retrospectives", "controllable", "TEXT"),
    ("retrospectives", "buys", "INTEGER"),
    ("retrospectives", "avg_downs", "INTEGER"),
    ("retrospectives", "had_stop", "INTEGER"),
    ("retrospectives", "peak_pnl", "REAL"),
    ("retrospectives", "peak_on", "TEXT"),
    ("trades", "episode_id", "INTEGER REFERENCES episodes(id)"),
    ("retrospectives", "episode_id", "INTEGER REFERENCES episodes(id)"),
    ("issues", "parent_id", "INTEGER REFERENCES issues(id)"),
    ("issues", "industry_id", "TEXT"),
    ("trades", "settled_on", "TEXT"),
    ("trades", "date_basis", "TEXT"),
    ("trades", "fill_id", "TEXT"),
    ("issue_snippets", "known_on", "TEXT"),
    ("issue_snippets", "precision", "TEXT NOT NULL DEFAULT '일' CHECK (precision IN ('일', '월', '분기', '반기'))"),
    ("issue_snippets", "check_at", "TEXT NOT NULL DEFAULT '당일' CHECK (check_at IN ('전날', '당일', '다음 날'))"),
    ("issue_snippets", "prev_id", "INTEGER REFERENCES issue_snippets(id) ON DELETE SET NULL"),
    ("activity_log", "origin", "TEXT NOT NULL DEFAULT '사용자'"),
    ("reviews", "thesis_still", "TEXT"),
    ("reviews", "would_buy_now", "TEXT"),
    ("trades", "below_stop_reason", "TEXT"),
    ("snippet_sources", "ext_ref", "TEXT"),
    ("issue_snippets", "ext_ref", "TEXT"),
    ("trades", "add_reason", "TEXT"),
    ("trades", "add_evidence", "TEXT"),
    ("plan_versions", "valid_until", "TEXT"),
    ("plan_versions", "extended_n", "INTEGER DEFAULT 0"),
    ("plan_versions", "stop_kind", "TEXT"),
    ("plan_versions", "stop_trail_pct", "REAL"),
    ("plan_versions", "stop_basis", "TEXT"),
    ("plan_versions", "hold_days", "INTEGER"),
    ("plan_versions", "broken_at", "TEXT"),
    ("plan_versions", "broken_note", "TEXT"),
    ("stop_lines", "kind", "TEXT"),
    ("stop_lines", "trail_pct", "REAL"),
    ("stop_lines", "peak_price", "REAL"),
    ("stop_lines", "peak_on", "TEXT"),
    ("stop_lines", "basis", "TEXT"),
    ("trades", "buy_reason", "TEXT"),
    ("trades", "sell_reason", "TEXT"),
    ("trades", "reason_text", "TEXT"),
    ("trades", "reason_state", "TEXT"),
    ("trades", "reason_later_until", "TEXT"),
    ("trades", "reason_at", "TEXT"),
]


STAGES = ("관심", "조사", "판단", "대기", "보유")
STAGE_RENAMES = {
    "미검토": "관심", "조사 중": "조사", "판단 보류": "판단", "조건 대기": "대기",
    "단순관심": "관심", "근거수집": "조사", "판단 검토": "판단", "진입대기": "대기", "보유 중": "보유", "청산완료": "대기",
    "청산": "대기",
}


def _migrate(conn):
    for table, column, kind in _ADDED_COLUMNS:
        cols = {r[1] for r in conn.execute(f"PRAGMA table_info({table})")}
        if column not in cols:
            conn.execute(f"ALTER TABLE {table} ADD COLUMN {column} {kind}")
    conn.execute("CREATE UNIQUE INDEX IF NOT EXISTS ux_trades_external ON trades (external_id) WHERE external_id IS NOT NULL")
    fill = [(_account_of_external(ext), tid) for tid, ext in conn.execute(
        "SELECT id, external_id FROM trades WHERE account IS NULL AND external_id IS NOT NULL")]
    conn.executemany("UPDATE trades SET account = ? WHERE id = ?", fill)
    conn.execute("UPDATE watchlist_entries SET low_priority = 0 WHERE status = '해제' AND low_priority = 1")
    conn.execute("CREATE INDEX IF NOT EXISTS ix_issues_parent ON issues (parent_id)")
    conn.execute("CREATE UNIQUE INDEX IF NOT EXISTS ux_snippet_sources_ext ON snippet_sources (ext_ref) WHERE ext_ref IS NOT NULL")
    conn.execute("CREATE INDEX IF NOT EXISTS ix_issue_snippets_ext ON issue_snippets (ext_ref) WHERE ext_ref IS NOT NULL")
    _migrate_inbox(conn)
    conn.commit()
    _migrate_snippet_issues(conn)
    _drop_columns(conn)
    _migrate_stages(conn)
    _migrate_fees(conn)
    _migrate_origin(conn)
    from journal import episodes
    episodes.migrate(conn, conn.execute("PRAGMA database_list").fetchone()[2])


_DROPPED_COLUMNS = [("issue_snippets", "event_uid")]


def _drop_columns(conn):
    for table, column in _DROPPED_COLUMNS:
        if column in {r[1] for r in conn.execute(f"PRAGMA table_info({table})")}:
            conn.execute(f"ALTER TABLE {table} DROP COLUMN {column}")
    conn.commit()


_ORIGIN_IMPORT_PATTERNS = ("%(파일%", "%(한투%", "%, 파일)%", "%, 한투)%", "한투 동기화%")
_ORIGIN_AUTO_PATTERNS = ("가져오기로 만든 관심 기간%", "보유 종목 정리%", "%가져오기 보정%")


def _migrate_origin(conn):
    if conn.execute("SELECT 1 FROM settings WHERE key = 'migrate.origin'").fetchone():
        return
    for pat in _ORIGIN_IMPORT_PATTERNS:
        conn.execute("UPDATE activity_log SET origin = '가져오기' WHERE origin = '사용자' AND summary LIKE ?", (pat,))
    for pat in _ORIGIN_AUTO_PATTERNS:
        conn.execute("UPDATE activity_log SET origin = '자동' WHERE origin = '사용자' AND summary LIKE ?", (pat,))
    conn.execute("INSERT INTO settings (key, value) VALUES ('migrate.origin', 'done')")
    conn.commit()


def _migrate_inbox(conn):
    if not conn.execute("SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = 'obsidian_inbox'").fetchone():
        return
    conn.execute("""INSERT OR IGNORE INTO snippet_sources (id, kind, title, url, media, on_date, status, file, created_at)
                    SELECT id, '기사', title, url, media, added, status, file, created_at FROM obsidian_inbox""")
    conn.execute("DROP TABLE obsidian_inbox")


def _migrate_snippet_issues(conn):
    cols = {r[1] for r in conn.execute("PRAGMA table_info(issue_snippets)")}
    if not cols & {"issue_id", "copy_of"}:
        return
    copy = "copy_of" if "copy_of" in cols else "NULL"
    with open(SCHEMA_FILE, encoding="utf-8") as f:
        schema = f.read()
    body = re.search(r"CREATE TABLE IF NOT EXISTS issue_snippets \((.*?)\n\);", schema, re.S).group(1)
    keep = [c for c in ("id", "source_id", "kind", "text", "on_date", "instrument_id", "created_at") if c in cols]
    conn.commit()
    conn.execute("PRAGMA foreign_keys = OFF")
    old_level, conn.isolation_level = conn.isolation_level, None
    try:
        conn.execute("BEGIN")
        if "issue_id" in cols:
            conn.execute(f"""INSERT OR IGNORE INTO snippet_issues (snippet_id, issue_id)
                             SELECT COALESCE({copy}, id), issue_id FROM issue_snippets WHERE issue_id IS NOT NULL
                               AND issue_id IN (SELECT id FROM issues)""")
        if copy != "NULL":
            conn.execute("DELETE FROM snippet_issues WHERE snippet_id IN (SELECT id FROM issue_snippets WHERE copy_of IS NOT NULL)")
            conn.execute("DELETE FROM issue_snippets WHERE copy_of IS NOT NULL")
        conn.execute(f"CREATE TABLE issue_snippets_new ({body}\n)")
        conn.execute(f"INSERT INTO issue_snippets_new ({', '.join(keep)}) SELECT {', '.join(keep)} FROM issue_snippets")
        conn.execute("DROP TABLE issue_snippets")
        conn.execute("ALTER TABLE issue_snippets_new RENAME TO issue_snippets")
        conn.execute("COMMIT")
    except Exception:
        conn.execute("ROLLBACK")
        raise
    finally:
        conn.isolation_level = old_level
        conn.execute("PRAGMA foreign_keys = ON")
    conn.executescript(schema)
    conn.commit()


def _account_of_external(ext):
    parts = (ext or "").split(":")
    return (parts[1] if len(parts) > 2 else "") or "기본"


def _migrate_stages(conn):
    sql = conn.execute("SELECT sql FROM sqlite_master WHERE type = 'table' AND name = 'watchlist_entries'").fetchone()[0]
    check = ", ".join(f"'{s}'" for s in STAGES)
    if f"CHECK (stage IN ({check}))" in sql:
        return
    case = " ".join(f"WHEN stage = '{a}' THEN '{b}'" for a, b in STAGE_RENAMES.items())
    conn.execute("PRAGMA foreign_keys = OFF")
    conn.execute("PRAGMA legacy_alter_table = ON")
    try:
        conn.executescript(f"""
            BEGIN;
            CREATE TABLE watchlist_entries_new (
                id            INTEGER PRIMARY KEY,
                instrument_id INTEGER NOT NULL REFERENCES instruments(id),
                reason        TEXT NOT NULL,
                stage         TEXT NOT NULL DEFAULT '관심'
                              CHECK (stage IN ({check})),
                status        TEXT NOT NULL DEFAULT '활성' CHECK (status IN ('활성', '해제')),
                opened_at     TEXT NOT NULL DEFAULT (datetime('now', 'localtime')),
                closed_at     TEXT,
                close_reason  TEXT,
                low_priority  INTEGER NOT NULL DEFAULT 0,
                mode          TEXT NOT NULL DEFAULT '일반',
                CHECK ((status = '활성' AND closed_at IS NULL) OR (status = '해제' AND closed_at IS NOT NULL))
            );
            INSERT INTO watchlist_entries_new (id, instrument_id, reason, stage, status, opened_at, closed_at, close_reason, low_priority, mode)
                SELECT id, instrument_id, reason, CASE WHEN stage IN ({check}) THEN stage {case} ELSE '관심' END,
                       status, opened_at, closed_at, close_reason, low_priority, mode
                FROM watchlist_entries;
            DROP TABLE watchlist_entries;
            ALTER TABLE watchlist_entries_new RENAME TO watchlist_entries;
            CREATE UNIQUE INDEX IF NOT EXISTS ux_watchlist_one_active ON watchlist_entries (instrument_id) WHERE status = '활성';
            COMMIT;
        """)
        conn.executescript("""
            UPDATE watchlist_entries SET stage = CASE
                WHEN (SELECT COALESCE(SUM(CASE side WHEN '매수' THEN quantity ELSE -quantity END), 0) FROM trades t WHERE t.watchlist_entry_id = watchlist_entries.id) > 0 THEN '보유'
                WHEN stage = '보유' THEN '대기'
                ELSE stage END;
        """)
    finally:
        conn.execute("PRAGMA legacy_alter_table = OFF")
        conn.execute("PRAGMA foreign_keys = ON")
    bad = conn.execute("PRAGMA foreign_key_check").fetchall()
    if bad:
        raise RuntimeError(f"단계 이름 변경 후 참조 오류: {bad[:3]}")


_TAX_NOTE = re.compile(r" · 세금 ([0-9.eE+-]+) 포함")


def _migrate_fees(conn):
    info = {r[1]: r for r in conn.execute("PRAGMA table_info(trades)")}
    if not info["fee"][3]:
        return
    with open(SCHEMA_FILE, encoding="utf-8") as f:
        m = re.search(r"CREATE TABLE IF NOT EXISTS trades \((.*?)\n\);", f.read(), re.S)
    new_cols = [r[1] for r in sqlite3.connect(":memory:").execute(f"CREATE TABLE t ({m.group(1)})").execute("PRAGMA table_info(t)")]
    cols = ", ".join(c for c in new_cols if c in info)
    conn.commit()
    conn.execute("PRAGMA foreign_keys = OFF")
    old_level, conn.isolation_level = conn.isolation_level, None
    try:
        conn.execute("BEGIN")
        conn.execute(f"CREATE TABLE trades_new ({m.group(1)})")
        conn.execute(f"INSERT INTO trades_new ({cols}) SELECT {cols} FROM trades")
        conn.execute("DROP TABLE trades")
        conn.execute("ALTER TABLE trades_new RENAME TO trades")
        for tid, fee, note in conn.execute(
                "SELECT id, fee, note FROM trades WHERE source = '파일' AND note LIKE '% · 세금 % 포함%'").fetchall():
            t = _TAX_NOTE.search(note or "")
            tax = float(t.group(1)) if t else 0.0
            conn.execute("UPDATE trades SET fee = ?, tax = ?, note = ? WHERE id = ?",
                         (max(round(fee - tax, 4), 0.0), tax, _TAX_NOTE.sub("", note, count=1), tid))
        conn.execute("UPDATE trades SET tax = 0 WHERE source <> '수기' AND tax IS NULL")
        conn.execute("UPDATE trades SET fee = NULL, tax = NULL WHERE source = '수기' AND fee = 0")
        conn.execute("UPDATE trades SET tax = NULL WHERE source = '수기'")
        conn.execute("COMMIT")
    except Exception:
        conn.execute("ROLLBACK")
        raise
    finally:
        conn.isolation_level = old_level
        conn.execute("PRAGMA foreign_keys = ON")
    with open(SCHEMA_FILE, encoding="utf-8") as f:
        conn.executescript(f.read())
    conn.execute("CREATE UNIQUE INDEX IF NOT EXISTS ux_trades_external ON trades (external_id) WHERE external_id IS NOT NULL")
    conn.commit()


BACKUP_DIR = os.path.join(DATA_DIR, "backups")
_DAILY_BACKUP = re.compile(r"^journal-\d{8}\.db$")


def rows(cur):
    return [dict(r) for r in cur.fetchall()]


def row(cur):
    r = cur.fetchone()
    return dict(r) if r else None


ORIGINS = ("사용자", "가져오기", "자동")


def log(conn, entity, entity_id, action, summary, entry_id=None, detail=None, origin="사용자"):
    if origin not in ORIGINS:
        raise ValueError(f"origin: {origin}")
    conn.execute(
        "INSERT INTO activity_log (watchlist_entry_id, entity, entity_id, action, summary, detail, origin) VALUES (?, ?, ?, ?, ?, ?, ?)",
        (entry_id, entity, entity_id, action, summary, json.dumps(detail, ensure_ascii=False) if detail else None, origin),
    )
