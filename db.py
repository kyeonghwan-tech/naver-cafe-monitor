"""
데이터베이스 레이어 — PostgreSQL (Vercel/Neon) + SQLite (로컬 fallback)
"""

import json
import os
from datetime import datetime

from config import CAFE_ID, DATABASE_URL, DATA_DIR, SEEN_POSTS_DB

# ── 연결 ─────────────────────────────────────────────────────────

def _use_postgres() -> bool:
    return bool(DATABASE_URL)


def _resolve_sqlite_path() -> str:
    """쓰기 가능한 SQLite 경로를 한 번만 결정합니다."""
    try:
        os.makedirs(DATA_DIR, exist_ok=True)
        test = os.path.join(DATA_DIR, ".write_test")
        open(test, "w").close()
        os.remove(test)
        return SEEN_POSTS_DB
    except OSError:
        import tempfile
        return os.path.join(tempfile.gettempdir(), "seen_posts.db")


# 모듈 임포트 시 한 번만 경로를 결정 — 매 호출마다 다른 경로가 반환되는 문제 방지
_SQLITE_PATH: str = _resolve_sqlite_path()


def _sqlite_path() -> str:
    return _SQLITE_PATH


def get_conn():
    if _use_postgres():
        import psycopg2
        import psycopg2.extras
        conn = psycopg2.connect(DATABASE_URL)
        return conn
    else:
        import sqlite3
        path = _sqlite_path()
        os.makedirs(os.path.dirname(path), exist_ok=True)
        conn = sqlite3.connect(path)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA journal_mode=WAL")
        return conn


def _cur(conn):
    """RealDictCursor (pg) or default (sqlite)"""
    if _use_postgres():
        import psycopg2.extras
        return conn.cursor(cursor_factory=psycopg2.extras.RealDictCursor)
    return conn.cursor()


def _ph() -> str:
    """플레이스홀더: PostgreSQL=%s, SQLite=?"""
    return "%s" if _use_postgres() else "?"


# ── 초기화 ────────────────────────────────────────────────────────

def init_db():
    conn = get_conn()
    if _use_postgres():
        cur = conn.cursor()
        cur.execute("""
            CREATE TABLE IF NOT EXISTS seen_posts (
                cafe_id    TEXT NOT NULL,
                article_id TEXT NOT NULL,
                menu_id    TEXT NOT NULL,
                title      TEXT,
                seen_at    TEXT,
                PRIMARY KEY (cafe_id, article_id)
            )
        """)
        cur.execute("""
            CREATE TABLE IF NOT EXISTS posts (
                id           SERIAL PRIMARY KEY,
                cafe_id      TEXT NOT NULL,
                article_id   TEXT NOT NULL,
                menu_id      TEXT NOT NULL,
                board_name   TEXT NOT NULL,
                title        TEXT NOT NULL,
                author       TEXT,
                written_at   TEXT,
                content      TEXT,
                url          TEXT,
                keywords     TEXT,
                status       TEXT DEFAULT 'pending',
                detected_at  TEXT NOT NULL,
                responded_at TEXT,
                UNIQUE(cafe_id, article_id)
            )
        """)
        cur.execute("CREATE INDEX IF NOT EXISTS idx_posts_detected ON posts(detected_at DESC)")
        cur.execute("CREATE INDEX IF NOT EXISTS idx_posts_status   ON posts(status)")
        cur.execute("CREATE INDEX IF NOT EXISTS idx_posts_menu     ON posts(menu_id)")
        cur.execute("""
            CREATE TABLE IF NOT EXISTS system_state (
                key   TEXT PRIMARY KEY,
                value TEXT
            )
        """)
        conn.commit()
        cur.close()
    else:
        conn.executescript("""
            CREATE TABLE IF NOT EXISTS seen_posts (
                cafe_id    TEXT NOT NULL,
                article_id TEXT NOT NULL,
                menu_id    TEXT NOT NULL,
                title      TEXT,
                seen_at    TEXT,
                PRIMARY KEY (cafe_id, article_id)
            );
            CREATE TABLE IF NOT EXISTS posts (
                id          INTEGER PRIMARY KEY AUTOINCREMENT,
                cafe_id     TEXT NOT NULL,
                article_id  TEXT NOT NULL,
                menu_id     TEXT NOT NULL,
                board_name  TEXT NOT NULL,
                title       TEXT NOT NULL,
                author      TEXT,
                written_at  TEXT,
                content     TEXT,
                url         TEXT,
                keywords    TEXT,
                status      TEXT DEFAULT 'pending',
                detected_at TEXT NOT NULL,
                responded_at TEXT,
                UNIQUE(cafe_id, article_id)
            );
            CREATE INDEX IF NOT EXISTS idx_posts_detected ON posts(detected_at DESC);
            CREATE INDEX IF NOT EXISTS idx_posts_status   ON posts(status);
            CREATE INDEX IF NOT EXISTS idx_posts_menu     ON posts(menu_id);
            CREATE TABLE IF NOT EXISTS system_state (
                key   TEXT PRIMARY KEY,
                value TEXT
            );
        """)
        conn.commit()
    conn.close()


# ── 중복 확인 / seen 처리 ─────────────────────────────────────────

def is_seen(article_id: str) -> bool:
    ph = _ph()
    conn = get_conn()
    cur = _cur(conn)
    cur.execute(
        f"SELECT 1 FROM seen_posts WHERE cafe_id={ph} AND article_id={ph}",
        (CAFE_ID, article_id),
    )
    row = cur.fetchone()
    cur.close()
    conn.close()
    return row is not None


def get_seen_sets() -> tuple[set, set]:
    """(article_id 집합, title 집합) — 스캔 시작 때 한 번에 읽어 원격 DB 왕복을 줄임."""
    conn = get_conn()
    cur = _cur(conn)
    cur.execute(f"SELECT article_id, title FROM seen_posts WHERE cafe_id={_ph()}", (CAFE_ID,))
    rows = cur.fetchall()
    cur.close()
    conn.close()
    ids = {r["article_id"] for r in rows}
    titles = {r["title"] for r in rows if r["title"]}
    return ids, titles


def is_title_seen(title: str) -> bool:
    """같은 제목의 게시글이 seen_posts에 있는지 확인 (재게시 차단)."""
    ph = _ph()
    conn = get_conn()
    cur = _cur(conn)
    cur.execute(
        f"SELECT 1 FROM seen_posts WHERE cafe_id={ph} AND title={ph} LIMIT 1",
        (CAFE_ID, title),
    )
    row = cur.fetchone()
    cur.close()
    conn.close()
    return row is not None


def mark_seen(article_id: str, menu_id: str, title: str):
    ph = _ph()
    conn = get_conn()
    cur = _cur(conn)
    if _use_postgres():
        cur.execute(
            f"INSERT INTO seen_posts VALUES ({ph},{ph},{ph},{ph},{ph}) ON CONFLICT DO NOTHING",
            (CAFE_ID, article_id, menu_id, title, datetime.now().isoformat()),
        )
    else:
        cur.execute(
            "INSERT OR IGNORE INTO seen_posts VALUES (?,?,?,?,?)",
            (CAFE_ID, article_id, menu_id, title, datetime.now().isoformat()),
        )
    conn.commit()
    cur.close()
    conn.close()


# ── 게시글 저장 ───────────────────────────────────────────────────

def save_post(article: dict):
    ph = _ph()
    conn = get_conn()
    cur = _cur(conn)

    # seen_posts에 article_id 또는 title이 이미 있으면 저장 안 함
    # (삭제 후 스크래퍼가 재저장하는 경쟁 조건 + 재게시 차단)
    cur.execute(
        f"SELECT 1 FROM seen_posts WHERE cafe_id={ph} AND (article_id={ph} OR title={ph}) LIMIT 1",
        (CAFE_ID, article["id"], article["title"]),
    )
    if cur.fetchone():
        cur.close()
        conn.close()
        return

    sql_pg = """
        INSERT INTO posts
           (cafe_id, article_id, menu_id, board_name, title, author,
            written_at, content, url, keywords, status, detected_at)
           VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s)
           ON CONFLICT (cafe_id, article_id) DO NOTHING
    """
    sql_sq = """
        INSERT OR IGNORE INTO posts
           (cafe_id, article_id, menu_id, board_name, title, author,
            written_at, content, url, keywords, status, detected_at)
           VALUES (?,?,?,?,?,?,?,?,?,?,?,?)
    """
    params = (
        CAFE_ID,
        article["id"],
        article["menu_id"],
        article["board_name"],
        article["title"],
        article.get("author", ""),
        str(article.get("date", "")),
        article.get("content", ""),
        article.get("url", ""),
        json.dumps(article.get("keywords", []), ensure_ascii=False),
        "pending",
        datetime.now().isoformat(),
    )
    cur.execute(sql_pg if _use_postgres() else sql_sq, params)
    conn.commit()
    cur.close()
    conn.close()


# ── 게시글 삭제 ───────────────────────────────────────────────────

def delete_post(article_id: str):
    ph = _ph()
    conn = get_conn()
    cur = _cur(conn)
    # seen_posts 강제 등록을 위해 menu_id/title 먼저 조회
    cur.execute(
        f"SELECT menu_id, title FROM posts WHERE cafe_id={ph} AND article_id={ph}",
        (CAFE_ID, article_id),
    )
    row = cur.fetchone()
    # posts 에서 삭제
    cur.execute(
        f"DELETE FROM posts WHERE cafe_id={ph} AND article_id={ph}",
        (CAFE_ID, article_id),
    )
    # seen_posts 에 강제 등록 — OneDrive 복원 등으로 seen_posts 가 초기화돼도 재탐지 방지
    if row:
        d = dict(row)
        if _use_postgres():
            cur.execute(
                f"INSERT INTO seen_posts VALUES ({ph},{ph},{ph},{ph},{ph}) ON CONFLICT DO NOTHING",
                (CAFE_ID, article_id, d["menu_id"], d["title"], datetime.now().isoformat()),
            )
        else:
            cur.execute(
                "INSERT OR REPLACE INTO seen_posts VALUES (?,?,?,?,?)",
                (CAFE_ID, article_id, d["menu_id"], d["title"], datetime.now().isoformat()),
            )
    conn.commit()
    cur.close()
    conn.close()


# ── 응대 상태 업데이트 ────────────────────────────────────────────

def update_status(article_id: str, status: str):
    ph = _ph()
    conn = get_conn()
    cur = _cur(conn)
    cur.execute(
        f"UPDATE posts SET status={ph}, responded_at={ph} WHERE cafe_id={ph} AND article_id={ph}",
        (status, datetime.now().isoformat(), CAFE_ID, article_id),
    )
    conn.commit()
    cur.close()
    conn.close()


# ── 조회 ─────────────────────────────────────────────────────────

def _row_to_dict(row) -> dict:
    if hasattr(row, "keys"):
        d = dict(row)
    else:
        # sqlite3.Row
        d = dict(row)
    d["keywords"] = json.loads(d.get("keywords") or "[]")
    return d


def get_posts(menu_id=None, status=None, limit=100, offset=0) -> list[dict]:
    ph = _ph()
    conn = get_conn()
    cur = _cur(conn)
    where, params = [f"cafe_id={ph}"], [CAFE_ID]
    if menu_id:
        where.append(f"menu_id={ph}")
        params.append(menu_id)
    if status:
        where.append(f"status={ph}")
        params.append(status)
    params += [limit, offset]
    cur.execute(
        f"SELECT * FROM posts WHERE {' AND '.join(where)} ORDER BY detected_at DESC LIMIT {ph} OFFSET {ph}",
        params,
    )
    rows = cur.fetchall()
    cur.close()
    conn.close()
    return [_row_to_dict(r) for r in rows]


def get_post(article_id: str) -> dict | None:
    ph = _ph()
    conn = get_conn()
    cur = _cur(conn)
    cur.execute(
        f"SELECT * FROM posts WHERE cafe_id={ph} AND article_id={ph}",
        (CAFE_ID, article_id),
    )
    row = cur.fetchone()
    cur.close()
    conn.close()
    return _row_to_dict(row) if row else None


def get_stats(date_from: str = None, date_to: str = None) -> dict:
    ph = _ph()
    conn = get_conn()
    cur = _cur(conn)
    today = datetime.now().strftime("%Y-%m-%d")
    month = datetime.now().strftime("%Y-%m")

    # 날짜 범위 조건: 지정 시 BETWEEN, 미지정 시 오늘 하루
    if date_from or date_to:
        f = date_from or "2000-01-01"
        t = (date_to or today) + "T23:59:59.999999"
        range_cond = f"cafe_id={ph} AND detected_at >= {ph} AND detected_at <= {ph}"
        range_args = (CAFE_ID, f, t)
    else:
        range_cond = f"cafe_id={ph} AND detected_at LIKE {ph}"
        range_args = (CAFE_ID, f"{today}%")

    cur.execute(f"SELECT COUNT(*) as cnt FROM posts WHERE {range_cond}", range_args)
    total = cur.fetchone()["cnt"]

    cur.execute(f"SELECT COUNT(*) as cnt FROM posts WHERE {range_cond} AND status='pending'", range_args)
    pending = cur.fetchone()["cnt"]

    cur.execute(
        f"SELECT COUNT(*) as cnt FROM posts WHERE cafe_id={ph} AND detected_at LIKE {ph}",
        (CAFE_ID, f"{month}%"),
    )
    total_month = cur.fetchone()["cnt"]

    cur.execute(
        f"SELECT board_name, COUNT(*) as cnt FROM posts WHERE {range_cond} GROUP BY board_name",
        range_args,
    )
    by_board = cur.fetchall()

    cur.execute(
        f"SELECT status, COUNT(*) as cnt FROM posts WHERE {range_cond} GROUP BY status",
        range_args,
    )
    by_status = cur.fetchall()

    cur.close()
    conn.close()

    status_map = {r["status"]: r["cnt"] for r in by_status}
    responded = total - pending
    rate = round(responded / total * 100) if total else 0

    return {
        "total_today":   total,
        "pending_today": pending,
        "total_month":   total_month,
        "response_rate": rate,
        "by_board":      {r["board_name"]: r["cnt"] for r in by_board},
        "by_status":     status_map,
    }


# ── 스캔 시간 (system_state 테이블) ──────────────────────────────

def set_scan_times(last: datetime, next_: datetime):
    ph = _ph()
    conn = get_conn()
    cur = _cur(conn)
    if _use_postgres():
        cur.execute(
            "INSERT INTO system_state (key,value) VALUES (%s,%s) ON CONFLICT (key) DO UPDATE SET value=EXCLUDED.value",
            ("last_scan", last.isoformat()),
        )
        cur.execute(
            "INSERT INTO system_state (key,value) VALUES (%s,%s) ON CONFLICT (key) DO UPDATE SET value=EXCLUDED.value",
            ("next_scan", next_.isoformat()),
        )
    else:
        cur.execute("INSERT OR REPLACE INTO system_state VALUES (?,?)", ("last_scan", last.isoformat()))
        cur.execute("INSERT OR REPLACE INTO system_state VALUES (?,?)", ("next_scan", next_.isoformat()))
    conn.commit()
    cur.close()
    conn.close()


def get_scan_times() -> dict:
    ph = _ph()
    conn = get_conn()
    cur = _cur(conn)
    cur.execute(f"SELECT key, value FROM system_state WHERE key IN ({ph},{ph})", ("last_scan", "next_scan"))
    rows = cur.fetchall()
    cur.close()
    conn.close()
    return {r["key"]: r["value"] for r in rows}


def set_system_state(key: str, value: str):
    ph = _ph()
    conn = get_conn()
    cur = _cur(conn)
    if _use_postgres():
        cur.execute(
            f"INSERT INTO system_state (key,value) VALUES ({ph},{ph}) ON CONFLICT (key) DO UPDATE SET value=EXCLUDED.value",
            (key, value),
        )
    else:
        cur.execute("INSERT OR REPLACE INTO system_state VALUES (?,?)", (key, value))
    conn.commit()
    cur.close()
    conn.close()


def get_system_state(key: str) -> str | None:
    ph = _ph()
    conn = get_conn()
    cur = _cur(conn)
    cur.execute(f"SELECT value FROM system_state WHERE key={ph}", (key,))
    row = cur.fetchone()
    cur.close()
    conn.close()
    return row["value"] if row else None
