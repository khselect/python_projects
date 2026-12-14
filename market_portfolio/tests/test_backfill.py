from datetime import date, datetime, timedelta, timezone
from email.utils import format_datetime
from urllib.parse import parse_qs, urlparse

import pytest

from pf.briefing import backfill, collect, db, view


def gn_rss(day: date, n: int = 4, tag: str = "x") -> bytes:
    """Google News 검색 RSS 모양: 제목 끝 ' - 출처', <source>, 설명 = 링크 제목 + 출처."""
    items = []
    for i in range(n):
        src = ["Reuters", "The Verge", "CNBC"][i % 3]
        t = f"Nvidia agentic AI model launch {tag} {i}"
        pub = format_datetime(datetime(day.year, day.month, day.day, 12, tzinfo=timezone.utc) + timedelta(hours=i))
        items.append(f"<item><title>{t} - {src}</title><link>https://news.google.com/rss/articles/{tag}{i}?oc=5</link>"
                     f"<pubDate>{pub}</pubDate><description>&lt;a href=\"x\"&gt;{t}&lt;/a&gt;&amp;nbsp;&lt;font&gt;{src}&lt;/font&gt;"
                     f"</description><source url=\"https://{src}.com\">{src}</source></item>")
    return f'<?xml version="1.0"?><rss version="2.0"><channel>{"".join(items)}</channel></rss>'.encode()


def test_parse_google_news_source_and_title():
    a = collect.parse_feed(gn_rss(date(2026, 3, 10), 1), "Google News 검색 · q")[0]
    assert a.source == "Reuters" and a.title == "Nvidia agentic AI model launch x 0" and a.summary == ""


def test_feeds_for_and_weeks():
    cfg = {"backfill": {"queries": {"ai": ["artificial intelligence", {"q": "인공지능", "hl": "ko", "gl": "KR", "ceid": "KR:ko"}]}}}
    f = backfill.feeds_for("ai", cfg, date(2026, 3, 7), date(2026, 3, 13))
    q = parse_qs(urlparse(f[0]["url"]).query)
    assert q["q"] == ["artificial intelligence after:2026-03-06 before:2026-03-14"] and q["hl"] == ["en-US"]
    assert parse_qs(urlparse(f[1]["url"]).query)["ceid"] == ["KR:ko"]
    assert backfill.week_ends(date(2026, 3, 1), date(2026, 3, 20)) == [date(2026, 3, 6), date(2026, 3, 13), date(2026, 3, 20)]
    assert backfill.last_end(date(2026, 12, 14)) == date(2026, 12, 11)   # 월 → 지난 금
    assert backfill.last_end(date(2026, 12, 12)) == date(2026, 12, 11)   # 토 → 어제


@pytest.fixture
def dbp(tmp_path):
    return tmp_path / "b.db"


def test_backfill_saves_skips_and_drops_empty(dbp):
    calls = []

    def fetcher(url, timeout=15):
        calls.append(url)
        q = parse_qs(urlparse(url).query)["q"][0]
        before = date.fromisoformat(q.split("before:")[1])
        end = before - timedelta(days=1)
        if end == date(2026, 3, 20):           # 이 주는 기사 없음 → 저장하지 않는다
            return gn_rss(end, 0)
        return gn_rss(end - timedelta(days=2), 4, tag=str(len(calls)))

    rows = backfill.run(date(2026, 3, 1), date(2026, 3, 20), ["ai"], db_path=dbp, fetcher=fetcher, delay=0, log=lambda s: None)
    assert [r["result"] for r in rows] == ["저장", "저장", "기사 없음"]
    with db.session(dbp) as con:
        reps = db.list_reports(con)
    assert len(reps) == 2 and all(r["backfill"] == "google-news" for r in reps)
    r = view.report(reps[0]["id"], dbp)
    assert {a["source"] for a in r["articles"]} == {"Reuters", "The Verge", "CNBC"}

    # 다시 돌리면 있는 주는 건너뛰고, 빈 주만 다시 시도
    rows = backfill.run(date(2026, 3, 1), date(2026, 3, 20), ["ai"], db_path=dbp, fetcher=fetcher, delay=0, log=lambda s: None)
    assert [r["result"] for r in rows] == ["건너뜀", "건너뜀", "기사 없음"]

    # --replace: 기존은 삭제 표시로 보관하고 새로 만든다
    rows = backfill.run(date(2026, 3, 1), date(2026, 3, 7), ["ai"], replace=True, db_path=dbp, fetcher=fetcher,
                        delay=0, log=lambda s: None)
    assert rows[0]["result"] == "저장" and rows[0]["replaced"]

    # 확인만: 저장하지 않음
    n0 = len(calls)
    rows = backfill.run(date(2026, 3, 21), date(2026, 3, 27), ["ai"], dry_run=True, db_path=dbp, fetcher=fetcher,
                        delay=0, log=lambda s: None)
    assert rows[0]["result"] == "확인" and rows[0]["n_articles"] == 4 * (len(calls) - n0)   # 질의마다 4건
    with db.session(dbp) as con:
        assert len(db.list_reports(con)) == 2


def test_backfill_needs_online_without_fetcher(dbp, monkeypatch):
    monkeypatch.setenv("PF_OFFLINE", "1")
    with pytest.raises(RuntimeError, match="PF_OFFLINE"):
        backfill.run(date(2026, 3, 1), date(2026, 3, 7), ["ai"], db_path=dbp)


def test_audit_reports(dbp):
    from pf.briefing import audit, generate

    generate.generate_week(date(2026, 12, 12), db_path=dbp)
    lines = audit.run(db_path=dbp, full=True)
    text = "\n".join(lines)
    assert "#1 AI 2026-W50" in text and "[요약] 리포트 2건" in text and "기사 제목(앞 12)" in text
    assert audit.run(date(2027, 1, 1), db_path=dbp) == ["조건에 맞는 리포트 없음 (이관 자료는 점검 대상 아님)"]
