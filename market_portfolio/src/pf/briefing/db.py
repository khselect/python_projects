"""주간 동향 저장소 (SQLite, 맥미니 data/briefing/briefing.db).

- 쓰기는 배치(`pf.briefing.generate`·`importer`)와 관리 화면만. 화면 조회는 읽기 전용 연결.
- 삭제는 먼저 deleted_at 표시(복구 가능) → purge_after_days 지나면 완전 삭제(연결된 기사·섹션 함께).
  2단계 RAG 청크·벡터도 report_id/article_id에 묶어 같은 규칙으로 지운다.
- 저널은 기본(DELETE) 모드: market-app·market-jobs 두 컨테이너가 같은 파일을 bind mount로 공유하므로
  공유 메모리가 필요한 WAL은 쓰지 않는다. 쓰기가 주 1~2회라 busy_timeout으로 충분하다.
"""

from __future__ import annotations

import json
import sqlite3
from contextlib import contextmanager
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

from pf.settings import DATA_DIR

DB_PATH = DATA_DIR / "briefing" / "briefing.db"
SCHEMA_VERSION = 3   # 2: requests (관리 화면 → 배치 컨테이너 대기열), 3: chunks·chunk_vecs (RAG)

SCHEMA = """
CREATE TABLE IF NOT EXISTS meta (key TEXT PRIMARY KEY, value TEXT);
CREATE TABLE IF NOT EXISTS reports (
    id INTEGER PRIMARY KEY AUTOINCREMENT,    -- 지운 번호를 다시 쓰지 않는다 (관리 화면·RAG 청크가 번호로 가리킴)
    kind TEXT NOT NULL CHECK (kind IN ('ai', 'stock')),
    iso_year INTEGER NOT NULL,
    iso_week INTEGER NOT NULL,
    period_start TEXT NOT NULL,          -- YYYY-MM-DD (포함)
    period_end TEXT NOT NULL,            -- YYYY-MM-DD (포함)
    title TEXT NOT NULL,
    summary TEXT,
    origin TEXT NOT NULL CHECK (origin IN ('batch', 'import')),
    status TEXT NOT NULL CHECK (status IN ('ok', 'partial', 'template', 'imported')),
    model TEXT,
    prompt_version INTEGER,
    meta_json TEXT NOT NULL DEFAULT '{}',
    source_file TEXT,                    -- 이관한 원본 파일 이름
    created_at TEXT NOT NULL,
    deleted_at TEXT
);
-- 주차·종류당 살아 있는 리포트는 하나 (다시 생성하면 이전 것을 지우고 넣는다)
CREATE UNIQUE INDEX IF NOT EXISTS reports_live ON reports (kind, iso_year, iso_week) WHERE deleted_at IS NULL;
CREATE INDEX IF NOT EXISTS reports_period ON reports (period_end);
CREATE TABLE IF NOT EXISTS sections (
    id INTEGER PRIMARY KEY,
    report_id INTEGER NOT NULL REFERENCES reports(id) ON DELETE CASCADE,
    ord INTEGER NOT NULL,
    type TEXT NOT NULL,                  -- headlines | keywords | trends | sectors | indices | movers | next_week | text
    title TEXT NOT NULL,
    body_json TEXT NOT NULL,
    origin TEXT NOT NULL DEFAULT 'code'  -- code(계산) | llm(해설, 검증 통과) | template | import
);
CREATE TABLE IF NOT EXISTS articles (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    url TEXT NOT NULL UNIQUE,
    title TEXT NOT NULL,
    source TEXT,
    published_at TEXT,
    summary TEXT,
    kind TEXT,
    fetched_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS report_articles (
    report_id INTEGER NOT NULL REFERENCES reports(id) ON DELETE CASCADE,
    article_id INTEGER NOT NULL REFERENCES articles(id) ON DELETE CASCADE,
    ref INTEGER NOT NULL,                -- 리포트 안 인용 번호 [n]
    PRIMARY KEY (report_id, article_id)
);
CREATE TABLE IF NOT EXISTS keyword_counts (
    report_id INTEGER NOT NULL REFERENCES reports(id) ON DELETE CASCADE,
    keyword TEXT NOT NULL,
    n INTEGER NOT NULL,
    tracked INTEGER NOT NULL,            -- 1 = briefing.yaml 추적 키워드, 0 = 자동 추출
    PRIMARY KEY (report_id, keyword)
);
CREATE TABLE IF NOT EXISTS runs (
    id INTEGER PRIMARY KEY,
    kind TEXT NOT NULL,
    started_at TEXT NOT NULL,
    finished_at TEXT,
    ok INTEGER,
    info_json TEXT NOT NULL DEFAULT '{}'
);
-- 관리 화면의 '다시 생성' 요청. 생성은 몇 분 걸리고 Ollama를 쓰므로 화면(market-app)에서 돌리지 않고
-- 배치 컨테이너(market-jobs 스케줄러)가 1분마다 집어 차례로 처리한다.
CREATE TABLE IF NOT EXISTS requests (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    action TEXT NOT NULL CHECK (action IN ('generate')),
    kind TEXT NOT NULL CHECK (kind IN ('ai', 'stock')),
    period_end TEXT NOT NULL,            -- 만들 주의 마지막 날 (YYYY-MM-DD)
    status TEXT NOT NULL DEFAULT 'queued' CHECK (status IN ('queued', 'running', 'done', 'failed', 'cancelled')),
    requested_at TEXT NOT NULL,
    started_at TEXT,
    finished_at TEXT,
    info_json TEXT NOT NULL DEFAULT '{}'
);
"""

# RAG (pf.briefing.rag): 리포트 청크와 임베딩. 리포트를 완전히 지우면 함께 지워진다 (ON DELETE CASCADE).
RAG_SCHEMA = """
CREATE TABLE IF NOT EXISTS chunks (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    report_id INTEGER NOT NULL REFERENCES reports(id) ON DELETE CASCADE,
    ord INTEGER NOT NULL,
    src TEXT NOT NULL,                   -- summary | trends | drivers | sectors | indices | movers | keywords | next_week | import | article
    title TEXT NOT NULL,
    text TEXT NOT NULL,
    url TEXT,
    embed_model TEXT,                    -- 벡터를 만든 모델 (없으면 낱말 검색만)
    created_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS chunks_report ON chunks (report_id);
CREATE TABLE IF NOT EXISTS chunk_vecs (
    chunk_id INTEGER PRIMARY KEY REFERENCES chunks(id) ON DELETE CASCADE,
    dim INTEGER NOT NULL,
    vec BLOB NOT NULL                    -- float32, L2 정규화
);
"""
SCHEMA += RAG_SCHEMA


def _now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def connect(path: Path | None = None, readonly: bool = False) -> sqlite3.Connection:
    path = Path(path or DB_PATH)
    if readonly:
        if not path.exists():
            raise FileNotFoundError(path)
        con = sqlite3.connect(f"file:{path}?mode=ro", uri=True, timeout=10)
    else:
        path.parent.mkdir(parents=True, exist_ok=True)
        con = sqlite3.connect(path, timeout=10)
    con.row_factory = sqlite3.Row
    # PRAGMA는 트랜잭션 밖에서만 효과가 있다 → 스키마·INSERT(암묵 트랜잭션 시작)보다 먼저
    con.execute("PRAGMA foreign_keys = ON")
    con.execute("PRAGMA busy_timeout = 10000")
    if not readonly:
        con.executescript(SCHEMA)
        con.execute("INSERT OR REPLACE INTO meta VALUES ('schema_version', ?)", (str(SCHEMA_VERSION),))
        con.commit()
    return con


@contextmanager
def session(path: Path | None = None, readonly: bool = False):
    con = connect(path, readonly)
    try:
        yield con
        if not readonly:
            con.commit()
    except Exception:
        con.rollback()
        raise
    finally:
        con.close()


def week_of(d: date) -> tuple[int, int]:
    y, w, _ = d.isocalendar()
    return y, w


def upsert_article(con, a: dict, kind: str) -> int:
    """URL이 같으면 같은 기사 (요약이 비어 있던 것만 채운다)."""
    con.execute(
        "INSERT INTO articles (url, title, source, published_at, summary, kind, fetched_at) VALUES (?,?,?,?,?,?,?) "
        "ON CONFLICT(url) DO UPDATE SET summary = COALESCE(NULLIF(articles.summary, ''), excluded.summary)",
        (a["url"], a["title"], a.get("source"), a.get("published_at"), a.get("summary"), kind, _now()),
    )
    return con.execute("SELECT id FROM articles WHERE url = ?", (a["url"],)).fetchone()["id"]


def live_report(con, kind: str, iso_year: int, iso_week: int):
    return con.execute(
        "SELECT * FROM reports WHERE kind=? AND iso_year=? AND iso_week=? AND deleted_at IS NULL",
        (kind, iso_year, iso_week)).fetchone()


def save_report(con, report: dict, *, replace: bool = True) -> int | None:
    """리포트 1건 저장. report = {kind, period_start, period_end, title, summary, origin, status, model,
    prompt_version, meta, source_file, sections: [{type,title,body,origin}], articles: [{...,ref}], keywords: [{keyword,n,tracked}]}

    같은 주차·종류에 살아 있는 리포트가 있으면: replace=True → 이전 것을 완전히 지우고 넣는다(다시 생성),
    False → 넣지 않고 None.
    """
    pe = date.fromisoformat(report["period_end"])
    y, w = week_of(pe)
    old = live_report(con, report["kind"], y, w)
    if old is not None:
        if not replace:
            return None
        hard_delete(con, old["id"])
    cur = con.execute(
        "INSERT INTO reports (kind, iso_year, iso_week, period_start, period_end, title, summary, origin, status, "
        "model, prompt_version, meta_json, source_file, created_at) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
        (report["kind"], y, w, report["period_start"], report["period_end"], report["title"], report.get("summary"),
         report["origin"], report["status"], report.get("model"), report.get("prompt_version"),
         json.dumps(report.get("meta") or {}, ensure_ascii=False), report.get("source_file"),
         report.get("created_at") or _now()),
    )
    rid = cur.lastrowid
    for i, s in enumerate(report.get("sections", [])):
        con.execute("INSERT INTO sections (report_id, ord, type, title, body_json, origin) VALUES (?,?,?,?,?,?)",
                    (rid, i, s["type"], s["title"], json.dumps(s["body"], ensure_ascii=False), s.get("origin", "code")))
    for a in report.get("articles", []):
        aid = upsert_article(con, a, report["kind"])
        con.execute("INSERT OR IGNORE INTO report_articles VALUES (?,?,?)", (rid, aid, a["ref"]))
    for k in report.get("keywords", []):
        con.execute("INSERT OR REPLACE INTO keyword_counts VALUES (?,?,?,?)",
                    (rid, k["keyword"], int(k["n"]), 1 if k.get("tracked") else 0))
    return rid


def get_report(con, rid: int) -> dict | None:
    r = con.execute("SELECT * FROM reports WHERE id = ?", (rid,)).fetchone()
    if r is None:
        return None
    out = dict(r)
    out["meta"] = json.loads(out.pop("meta_json") or "{}")
    out["sections"] = [
        {**dict(s), "body": json.loads(s["body_json"])}
        for s in con.execute("SELECT type, title, body_json, origin FROM sections WHERE report_id=? ORDER BY ord", (rid,))
    ]
    for s in out["sections"]:
        s.pop("body_json", None)
    out["articles"] = [dict(a) for a in con.execute(
        "SELECT ra.ref, a.url, a.title, a.source, a.published_at, a.summary FROM report_articles ra "
        "JOIN articles a ON a.id = ra.article_id WHERE ra.report_id=? ORDER BY ra.ref", (rid,))]
    out["keywords"] = [dict(k) for k in con.execute(
        "SELECT keyword, n, tracked FROM keyword_counts WHERE report_id=? ORDER BY n DESC, keyword", (rid,))]
    return out


def list_reports(con, *, kind: str | None = None, year: int | None = None, month: int | None = None,
                 include_deleted: bool = False) -> list[dict]:
    """목록 (본문 제외). 연·월은 기간 끝(period_end) 기준."""
    q, args = "SELECT id, kind, iso_year, iso_week, period_start, period_end, title, summary, origin, status, model, " \
              "created_at, deleted_at, source_file, json_extract(meta_json, '$.backfill') AS backfill, " \
              "(SELECT COUNT(*) FROM report_articles ra WHERE ra.report_id = reports.id) AS n_articles " \
              "FROM reports WHERE 1=1", []
    if not include_deleted:
        q += " AND deleted_at IS NULL"
    if kind:
        q += " AND kind = ?"
        args.append(kind)
    if year:
        q += " AND substr(period_end, 1, 4) = ?"
        args.append(f"{year:04d}")
    if month:
        q += " AND substr(period_end, 6, 2) = ?"
        args.append(f"{month:02d}")
    q += " ORDER BY period_end DESC, kind"
    return [dict(r) for r in con.execute(q, args)]


def month_counts(con, year: int | None = None) -> list[dict]:
    """연·월·종류별 리포트 수 (아카이브 격자용)."""
    q = ("SELECT substr(period_end,1,4) AS year, substr(period_end,6,2) AS month, kind, COUNT(*) AS n "
         "FROM reports WHERE deleted_at IS NULL")
    args = []
    if year:
        q += " AND substr(period_end,1,4) = ?"
        args.append(f"{year:04d}")
    q += " GROUP BY 1,2,3 ORDER BY 1,2,3"
    return [dict(r) for r in con.execute(q, args)]


def keyword_trend(con, kind: str, year: int | None = None) -> list[dict]:
    """월별 키워드 언급 기사 수 합계 (추적 키워드만 — 이름이 고정이라 월·연 비교가 된다)."""
    q = ("SELECT substr(r.period_end,1,7) AS ym, k.keyword, SUM(k.n) AS n FROM keyword_counts k "
         "JOIN reports r ON r.id = k.report_id WHERE r.deleted_at IS NULL AND r.kind = ? AND k.tracked = 1")
    args: list = [kind]
    if year:
        q += " AND substr(r.period_end,1,4) = ?"
        args.append(f"{year:04d}")
    q += " GROUP BY 1,2 ORDER BY 1,2"
    return [dict(r) for r in con.execute(q, args)]


def any_report(con, kind: str, iso_year: int, iso_week: int):
    """삭제 표시 포함 — 사용자가 일부러 지운 주를 스케줄러가 다시 만들지 않게."""
    return con.execute("SELECT id FROM reports WHERE kind=? AND iso_year=? AND iso_week=? LIMIT 1",
                       (kind, iso_year, iso_week)).fetchone()


def purge_due(deleted_at: str | None, days: int = 30) -> str | None:
    """삭제 표시 → 완전 삭제 예정일 (YYYY-MM-DD)."""
    if not deleted_at:
        return None
    return (datetime.fromisoformat(deleted_at) + timedelta(days=days)).date().isoformat()


def soft_delete(con, rid: int) -> bool:
    return con.execute("UPDATE reports SET deleted_at=? WHERE id=? AND deleted_at IS NULL", (_now(), rid)).rowcount > 0


def restore(con, rid: int) -> bool:
    """복구. 같은 주차에 새 리포트가 이미 살아 있으면 복구하지 않는다 (False)."""
    r = con.execute("SELECT kind, iso_year, iso_week FROM reports WHERE id=? AND deleted_at IS NOT NULL", (rid,)).fetchone()
    if r is None or live_report(con, r["kind"], r["iso_year"], r["iso_week"]) is not None:
        return False
    return con.execute("UPDATE reports SET deleted_at=NULL WHERE id=?", (rid,)).rowcount > 0


def _drop_orphans(con) -> int:
    return con.execute(
        "DELETE FROM articles WHERE id NOT IN (SELECT article_id FROM report_articles)").rowcount


def hard_delete(con, rid: int) -> None:
    con.execute("DELETE FROM reports WHERE id=?", (rid,))
    _drop_orphans(con)


def purge(con, older_than_days: int = 30, now: datetime | None = None) -> int:
    """삭제 표시 뒤 N일 지난 리포트를 완전히 지운다. 지운 리포트 수."""
    cutoff = ((now or datetime.now(timezone.utc)) - timedelta(days=older_than_days)).isoformat(timespec="seconds")
    ids = [r["id"] for r in con.execute(
        "SELECT id FROM reports WHERE deleted_at IS NOT NULL AND deleted_at <= ?", (cutoff,))]
    for rid in ids:
        con.execute("DELETE FROM reports WHERE id=?", (rid,))
    if ids:
        _drop_orphans(con)
    return len(ids)


def log_run(con, kind: str, started_at: str, ok: bool, info: dict) -> None:
    con.execute("INSERT INTO runs (kind, started_at, finished_at, ok, info_json) VALUES (?,?,?,?,?)",
                (kind, started_at, _now(), 1 if ok else 0, json.dumps(info, ensure_ascii=False, default=str)))


def last_runs(con, n: int = 10) -> list[dict]:
    return [{**dict(r), "info": json.loads(r["info_json"])} for r in con.execute(
        "SELECT * FROM runs ORDER BY id DESC LIMIT ?", (n,))]


# ── 다시 생성 대기열 ────────────────────────────────────────────────

def enqueue(con, kind: str, period_end: str) -> int | None:
    """요청 추가. 같은 종류·주가 이미 대기·진행 중이면 None (두 번 눌러도 한 번만)."""
    date.fromisoformat(period_end)
    if con.execute("SELECT 1 FROM requests WHERE kind=? AND period_end=? AND status IN ('queued','running')",
                   (kind, period_end)).fetchone():
        return None
    return con.execute("INSERT INTO requests (action, kind, period_end, requested_at) VALUES ('generate',?,?,?)",
                       (kind, period_end, _now())).lastrowid


def claim_request(con) -> dict | None:
    """가장 오래된 대기 요청을 진행 중으로 바꾸고 돌려준다."""
    r = con.execute("SELECT * FROM requests WHERE status='queued' ORDER BY id LIMIT 1").fetchone()
    if r is None:
        return None
    con.execute("UPDATE requests SET status='running', started_at=? WHERE id=? AND status='queued'", (_now(), r["id"]))
    return dict(r)


def finish_request(con, req_id: int, ok: bool, info: dict) -> None:
    con.execute("UPDATE requests SET status=?, finished_at=?, info_json=? WHERE id=?",
                ("done" if ok else "failed", _now(), json.dumps(info, ensure_ascii=False, default=str), req_id))


def cancel_request(con, req_id: int) -> bool:
    return con.execute("UPDATE requests SET status='cancelled', finished_at=? WHERE id=? AND status='queued'",
                       (_now(), req_id)).rowcount > 0


def fail_stale_requests(con) -> int:
    """스케줄러 시작 시: 진행 중으로 남은 요청(컨테이너 재시작으로 끊김)을 실패로 정리."""
    return con.execute("UPDATE requests SET status='failed', finished_at=?, info_json=? WHERE status='running'",
                       (_now(), json.dumps({"error": "처리 중 배치 컨테이너가 다시 시작됨 — 다시 요청하세요"},
                                           ensure_ascii=False))).rowcount


def has_queued(path: Path | None = None) -> bool:
    """스케줄러가 1분마다 부르는 가벼운 확인 (DB가 없으면 False)."""
    try:
        con = connect(path, readonly=True)
    except FileNotFoundError:
        return False
    try:
        return con.execute("SELECT 1 FROM requests WHERE status='queued' LIMIT 1").fetchone() is not None
    except sqlite3.OperationalError:  # 이전 스키마 (requests 없음)
        return False
    finally:
        con.close()


def list_requests(con, n: int = 30) -> list[dict]:
    return [{**dict(r), "info": json.loads(r["info_json"] or "{}")} for r in con.execute(
        "SELECT * FROM requests ORDER BY id DESC LIMIT ?", (n,))]


def stats(con) -> dict:
    one = lambda q: con.execute(q).fetchone()[0]  # noqa: E731
    return {"live": one("SELECT COUNT(*) FROM reports WHERE deleted_at IS NULL"),
            "deleted": one("SELECT COUNT(*) FROM reports WHERE deleted_at IS NOT NULL"),
            "imported": one("SELECT COUNT(*) FROM reports WHERE deleted_at IS NULL AND origin='import'"),
            "articles": one("SELECT COUNT(*) FROM articles"),
            "queued": one("SELECT COUNT(*) FROM requests WHERE status IN ('queued','running')")}
