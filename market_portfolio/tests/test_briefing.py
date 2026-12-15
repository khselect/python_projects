"""VI. 주간 동향 (F22): 수집·코드 계산·검증·저장·삭제·이관·주간 스케줄."""

from datetime import date, datetime, timedelta, timezone
from zoneinfo import ZoneInfo

import pandas as pd
import pytest

from pf.ai.client import Reply
from pf.briefing import analyze, collect, db, generate, importer
from pf.briefing.collect import Article

RSS = b"""<?xml version="1.0"?><rss version="2.0"><channel><title>t</title>
<item><title>Agentic AI tools reach enterprise</title><link>https://ex.com/a?utm_source=x&amp;id=1</link>
<pubDate>Wed, 09 Dec 2026 10:00:00 GMT</pubDate><description>&lt;p&gt;Companies deploy &lt;b&gt;agents&lt;/b&gt; in 3 pilots.&lt;/p&gt;</description></item>
<item><title>Old story</title><link>https://ex.com/old</link><pubDate>Mon, 01 Jan 2024 10:00:00 GMT</pubDate></item>
<item><title>No link item</title></item>
</channel></rss>"""

ATOM = b"""<?xml version="1.0" encoding="utf-8"?><feed xmlns="http://www.w3.org/2005/Atom">
<entry><title>Open-weight model release</title><link rel="alternate" href="https://blog.ex.org/m"/>
<updated>2026-12-10T08:00:00Z</updated><summary>Quantization cuts inference cost.</summary></entry>
<entry><title>Agentic AI tools reach enterprise</title><link href="https://other.ex.org/dup"/><updated>2026-12-10T09:00:00Z</updated></entry>
</feed>"""

S, E = datetime(2026, 12, 7, tzinfo=timezone.utc), datetime(2026, 12, 13, 23, 59, 59, tzinfo=timezone.utc)


def fetcher(url, timeout=15):
    if "fail" in url:
        raise OSError("down")
    return RSS if "rss" in url else ATOM


# ── 수집 ──────────────────────────────────────────────────────────

def test_parse_feed_rss_and_atom():
    r = collect.parse_feed(RSS, "R")
    assert [a.title for a in r] == ["Agentic AI tools reach enterprise", "Old story"]
    assert r[0].url == "https://ex.com/a?id=1"  # 추적 파라미터 제거
    assert r[0].summary == "Companies deploy agents in 3 pilots."
    a = collect.parse_feed(ATOM, "A")
    assert a[0].url == "https://blog.ex.org/m" and a[0].published_at.startswith("2026-12-10T08")


def test_collect_window_dedupe_and_failures():
    feeds = [{"name": "R", "url": "https://x/rss"}, {"name": "A", "url": "https://x/atom"}, {"name": "F", "url": "https://fail"}]
    fr = collect.collect(feeds, S, E, fetcher=fetcher)
    titles = [a.title for a in fr.articles]
    assert "Old story" not in titles                       # 기간 밖
    assert titles.count("Agentic AI tools reach enterprise") == 1   # 같은 제목은 하나
    assert fr.feeds["F"]["ok"] is False and "down" in fr.feeds["F"]["error"]
    assert fr.feeds["R"]["n"] == 1 and fr.feeds["A"]["n"] == 1


# ── 코드 계산 ─────────────────────────────────────────────────────

def _arts():
    return [Article(f"https://e/{i}", t, src, f"2026-12-{10 - i % 3:02d}T00:00:00+00:00", s)
            for i, (t, src, s) in enumerate([
                ("Nvidia GPU demand", "A", "data center chips"), ("AI agents in banks", "A", "fintech agentic"),
                ("Hospital uses AI", "B", "medical"), ("Gemini3 launch", "B", ""), ("Gemini3 rivals", "C", ""),
                ("Robot factory", "A", "manufacturing")])]


def test_keywords_sectors_and_emerging():
    arts = _arts()
    kw = {k["keyword"]: k for k in analyze.count_keywords(arts, {"반도체": ["nvidia", "gpu"], "에이전트": ["agent"], "없음": ["zzz"]})}
    assert kw["반도체"]["n"] == 1 and kw["에이전트"]["n"] == 1 and kw["없음"]["n"] == 0
    sec = analyze.tag_sectors(arts, {"금융": ["bank", "fintech"], "의료": ["hospital"]})
    assert sec == {"금융": [1], "의료": [2]}
    em = analyze.emerging_terms(arts, {"반도체": ["nvidia"]})
    assert [e["keyword"] for e in em] == ["Gemini3"]  # 두 출처(B·C) 이상


def test_select_articles_balances_sources():
    arts = [Article(f"u{i}", f"t{i}", "A", f"2026-12-1{i % 10}") for i in range(10)] + [Article("b", "tb", "B", "2026-12-01")]
    sel = analyze.select_articles(arts, 4)
    assert len(sel) == 4 and "B" in {a.source for a in sel}


def test_select_articles_spreads_days_and_prefers_keywords():
    # 마지막 날 기사가 많아도 앞 요일이 빠지지 않고, 추적 키워드에 걸린 기사가 먼저 (2026-11 보충 점검)
    late = [Article(f"f{i}", f"generic essay {i}", f"S{i}", "2026-11-06T10:00:00") for i in range(30)]
    early = [Article(f"m{i}", f"Nvidia chip news {i}", f"M{i}", f"2026-11-0{2 + i % 3}T10:00:00") for i in range(6)]
    sel = analyze.select_articles(late + early, 8, {"반도체": ["nvidia"]})
    assert len(sel) == 8
    assert sum(a.url.startswith("m") for a in sel) == 6           # 키워드 기사 전부 먼저
    assert {a.published_at[:10] for a in sel} >= {"2026-11-02", "2026-11-03", "2026-11-04", "2026-11-06"}


def test_emerging_skips_query_words():
    arts = [Article(f"u{i}", "Nasdaq Falls as Artificial Intelligence Fears Hit Wall Street", f"S{i}", "2026-11-06")
            for i in range(3)]
    assert analyze.emerging_terms(arts, {}) == []


def test_weekly_change_and_market_numbers():
    idx = pd.bdate_range("2026-11-30", "2026-12-11")
    px = pd.DataFrame({"^GSPC": range(100, 100 + len(idx)), "XLK": 50.0, "AAA": [10.0] * 5 + [12.0] * 5,
                       "BBB": [10.0] * 5 + [9.0] * 5}, index=idx)
    w = analyze.weekly_change(px["AAA"], date(2026, 12, 5), date(2026, 12, 11))
    assert w["chg_pct"] == 20.0 and w["date"] == "2026-12-11"
    m = analyze.market_numbers(px, date(2026, 12, 5), date(2026, 12, 11), [{"id": "SPX", "name": "S&P", "symbol": "^GSPC"}],
                               [{"id": "XLK", "name": "기술", "symbol": "XLK"}], ["AAA", "BBB"], movers=1)
    assert m["gainers"][0]["ticker"] == "AAA" and m["losers"][0]["ticker"] == "BBB"
    assert m["sectors"][0]["chg_pct"] == 0.0
    # 모두 오른 주: '하락 상위'는 비어야 한다 (오른 종목을 하락으로 표시하지 않음)
    up = px.assign(BBB=[10.0] * 5 + [10.5] * 5, CCC=[10.0] * 5 + [10.1] * 5)
    m2 = analyze.market_numbers(up, date(2026, 12, 5), date(2026, 12, 11), [], [], ["AAA", "BBB", "CCC"], movers=2)
    assert [r["ticker"] for r in m2["gainers"]] == ["AAA", "BBB"] and m2["losers"] == []


def test_next_week_earnings():
    cal = {"groups": [{"name": "반도체", "events": [{"ticker": "AVGO", "date": "2026-12-17", "timing": "AMC"},
                                                   {"ticker": "MU", "date": "2026-12-30"}]},
                      {"name": "테마", "events": [{"ticker": "AVGO", "date": "2026-12-17"}]}]}
    assert [e["ticker"] for e in analyze.next_week_earnings(cal, date(2026, 12, 11))] == ["AVGO"]


# ── 검증 ──────────────────────────────────────────────────────────

def _ctx():
    arts = _arts()
    return generate.Context("ai", "주간 AI", date(2026, 12, 7), date(2026, 12, 13), arts,
                            analyze.count_keywords(arts, {"반도체": ["nvidia"]}), [], {"금융": [1]}, {})


def test_validate_keeps_good_drops_bad():
    ctx = _ctx()
    ev = generate.evidence(ctx)
    raw = {
        "summary": "이번 주는 데이터센터 칩 수요와 금융권 에이전트 도입 보도가 이어졌습니다.",
        "trends": [
            {"title": "칩 수요", "text": "Nvidia GPU 수요가 데이터센터 중심으로 이어졌다고 보도되었습니다.", "refs": [1]},
            {"title": "가짜 숫자", "text": "시장 규모가 1,390억 달러로 커질 것으로 보도되었습니다.", "refs": [1]},   # 근거에 없는 숫자
            {"title": "없는 근거", "text": "새로운 규제가 발표되었다고 알려졌으며 영향이 큽니다.", "refs": [99]},
            {"title": "권유", "text": "반도체 종목을 반드시 지금 매수하라는 의견이 많습니다.", "refs": [1]},
        ],
        "keyword_notes": [{"keyword": "반도체", "why": "데이터센터 칩 수요 보도가 이어졌기 때문입니다.", "refs": [1]},
                          {"keyword": "목록밖", "why": "목록에 없는 키워드 설명입니다 길게 씁니다.", "refs": [1]}],
        "sectors": [{"name": "금융", "text": "은행이 에이전트 도구를 도입했다고 보도되었습니다.", "refs": [2]},
                    {"name": "교육", "text": "학교에서 도입했다는 보도가 있었습니다 길게 씁니다.", "refs": [2]}],
    }
    ok, dropped = generate.validate(raw, ctx, ev)
    assert ok["summary"].startswith("이번 주")
    assert [t["title"] for t in ok["trends"]] == ["칩 수요"]
    assert [k["keyword"] for k in ok["keyword_notes"]] == ["반도체"]
    assert [s["name"] for s in ok["sectors"]] == ["금융"]
    joined = " ".join(dropped)
    assert "근거에 없는 숫자" in joined and "없는 근거 번호" in joined and "금지어" in joined and "목록에 없는 이름" in joined


# ── 생성·저장 (오프라인 합성 + 가짜 LLM) ─────────────────────────

@pytest.fixture
def dbp(tmp_path):
    return tmp_path / "b.db"


def test_generate_offline_end_to_end(dbp):
    res = generate.generate_week(date(2026, 12, 12), db_path=dbp)
    assert res["ok"] and res["period"] == "2026-12-05 ~ 2026-12-11"
    with db.session(dbp, readonly=True) as con:
        rows = db.list_reports(con)
        assert {r["kind"] for r in rows} == {"ai", "stock"}
        st = db.get_report(con, next(r["id"] for r in rows if r["kind"] == "stock"))
    types = [s["type"] for s in st["sections"]]
    assert types[:3] == ["summary", "indices", "drivers"]
    idx = next(s for s in st["sections"] if s["type"] == "indices")["body"]["rows"]
    assert all(r["chg_pct"] is not None for r in idx)           # 숫자는 시세에서 계산
    assert st["meta"]["notice"].startswith("이 리포트는 정보 제공")
    assert st["articles"] and st["articles"][0]["ref"] == 1


def test_regenerate_replaces_and_ids_not_reused(dbp):
    a = generate.generate("ai", date(2026, 12, 11), db_path=dbp)
    b = generate.generate("ai", date(2026, 12, 11), db_path=dbp)
    assert b["report_id"] > a["report_id"]
    with db.session(dbp, readonly=True) as con:
        assert len(db.list_reports(con)) == 1
        assert con.execute("SELECT COUNT(*) FROM sections WHERE report_id=?", (a["report_id"],)).fetchone()[0] == 0
    c = generate.generate("ai", date(2026, 12, 11), db_path=dbp, replace=False)
    assert c["report_id"] is None


class BadLLM:
    name, model = "ollama", "bad"

    def available(self):
        return True, "ok"

    def chat(self, *a, **k):
        return Reply("이건 JSON이 아닙니다", "bad", 0.1)

    def unload(self):
        pass


def test_llm_failure_falls_back_to_template(dbp, monkeypatch):
    monkeypatch.setattr(generate, "get_client", lambda *a, **k: BadLLM())
    r = generate.generate("ai", date(2026, 12, 11), db_path=dbp)
    assert r["status"] == "template" and r["template_reason"] == "검증 통과 항목 없음"
    with db.session(dbp, readonly=True) as con:
        rep = db.get_report(con, r["report_id"])
    assert len(rep["meta"]["attempts"]) == 2                     # 1회 재시도
    trends = next(s for s in rep["sections"] if s["type"] == "trends")
    assert trends["origin"] == "template" and trends["body"]


class RepeatLLM(BadLLM):
    def __init__(self):
        self.calls = []

    def chat(self, *a, **k):
        from pf.ai.client import LLMError
        self.calls.append(k)
        raise LLMError('Ollama HTTP 500: {"error":"prediction aborted, token repeat limit reached"}')


def test_repeat_abort_retries_with_stronger_penalty(dbp, monkeypatch):
    llm = RepeatLLM()
    monkeypatch.setattr(generate, "get_client", lambda *a, **k: llm)
    r = generate.generate("ai", date(2026, 12, 11), db_path=dbp)
    assert r["status"] == "template" and len(llm.calls) == 2
    assert llm.calls[0]["repeat_penalty"] == 1.1
    assert llm.calls[1]["repeat_penalty"] >= 1.2 and llm.calls[1]["temperature"] >= 0.5


def test_soft_delete_restore_purge(dbp):
    rid = generate.generate("ai", date(2026, 12, 11), db_path=dbp)["report_id"]
    with db.session(dbp) as con:
        assert db.soft_delete(con, rid)
        assert db.list_reports(con) == [] and len(db.list_reports(con, include_deleted=True)) == 1
        assert db.restore(con, rid) and len(db.list_reports(con)) == 1
        db.soft_delete(con, rid)
        assert db.purge(con, 30) == 0                             # 아직 30일 안 됨
        assert db.purge(con, 30, now=datetime.now(timezone.utc) + timedelta(days=31)) == 1
        assert con.execute("SELECT COUNT(*) FROM articles").fetchone()[0] == 0   # 연결 끊긴 기사도 정리
        assert con.execute("SELECT COUNT(*) FROM keyword_counts").fetchone()[0] == 0


def test_month_counts_and_keyword_trend(dbp):
    for end in (date(2026, 11, 27), date(2026, 12, 4), date(2026, 12, 11)):
        generate.generate("ai", end, db_path=dbp)
    with db.session(dbp, readonly=True) as con:
        mc = db.month_counts(con, 2026)
        assert {(m["month"], m["n"]) for m in mc} == {("11", 1), ("12", 2)}
        kt = db.keyword_trend(con, "ai", 2026)
        assert {k["ym"] for k in kt} == {"2026-11", "2026-12"}
        assert len(db.list_reports(con, year=2026, month=12)) == 2


# ── 이관 ──────────────────────────────────────────────────────────

SLIDES = """<!DOCTYPE html><html><head><title>주간 증시 리포트</title><style>.x{}</style></head><body>
<div class="slide"><h1>주간 증시 리포트 · NASDAQ &amp; Dow Jones</h1><p>2026-11-21</p></div>
<div class="slide"><h2>이번 주 지수 요약</h2><p>나스닥은 기술주 강세로 한 주를 마쳤고 다우는 금융주 부진으로 약보합이었습니다. S&amp;P 500은 소폭 상승했습니다.</p></div>
<div class="slide"><h2>시장을 움직인 핵심 요인</h2><p>연준 의사록에서 금리 인하 속도 조절이 언급되었습니다. 엔비디아 실적이 시장 기대를 웃돌았습니다.</p></div>
<div class="slide"><h2>출처 &amp; 참고 링크</h2><ul><li><a href="https://www.cnbc.com/x?utm_source=a">CNBC 주간 정리</a></li>
<li><a href="https://fonts.googleapis.com/css">font</a></li></ul></div><script>var a=1;</script></body></html>"""


def test_import_html_slides(tmp_path, monkeypatch):
    monkeypatch.setattr(importer, "IMPORT_DIR", tmp_path / "imports")
    src = tmp_path / "in"
    src.mkdir()
    (src / "stock-trends-2026-11-21.html").write_text(SLIDES, encoding="utf-8")
    (src / "._stock-trends-2026-11-21.html").write_text("junk", encoding="utf-8")   # macOS 메타 파일은 무시
    (src / "notes.txt").write_text("짧음", encoding="utf-8")
    dbp = tmp_path / "b.db"
    rows = importer.run_import(src, db_path=dbp)
    by = {r["file"]: r for r in rows}
    assert by["stock-trends-2026-11-21.html"]["result"] == "저장"
    assert by["notes.txt"]["result"] == "건너뜀"
    assert "._stock-trends-2026-11-21.html" not in by
    with db.session(dbp, readonly=True) as con:
        r = db.get_report(con, by["stock-trends-2026-11-21.html"]["report_id"])
    assert (r["kind"], r["period_start"], r["period_end"], r["status"]) == ("stock", "2026-11-15", "2026-11-21", "imported")
    assert [s["title"] for s in r["sections"]][2:4] == ["이번 주 지수 요약", "시장을 움직인 핵심 요인"]
    assert [(a["url"], a["title"]) for a in r["articles"]] == [("https://www.cnbc.com/x", "CNBC 주간 정리")]
    assert "var a" not in str(r["sections"])
    assert (tmp_path / "imports" / f"{r['id']}_stock-trends-2026-11-21.html").exists()
    again = importer.run_import(src, db_path=dbp)
    assert next(x for x in again if x["file"].startswith("stock"))["result"] == "건너뜀"


def test_detect_period_and_kind():
    assert importer.detect_period("x.docx", "2026년 3월 4주차 (3.22 – 3.28)") == (date(2026, 3, 22), date(2026, 3, 28))
    assert importer.detect_period("x.docx", "2026년 12월 5주차 (12.28 – 1.3)") == (date(2026, 12, 28), date(2027, 1, 3))
    assert importer.detect_period("ai-trends-2026-04-04.html", "") == (date(2026, 3, 29), date(2026, 4, 4))
    assert importer.detect_period("a.md", "작성일: 2026.05.02") == (date(2026, 4, 26), date(2026, 5, 2))
    assert importer.detect_kind("AI_트렌드_리포트.docx", "") == "ai"
    assert importer.detect_kind("report.html", "나스닥 다우 S&P 증시 종목 AI") == "stock"


# ── 주간 스케줄 ───────────────────────────────────────────────────

def test_next_weekly_and_due(tmp_path):
    from pf.jobs import scheduler as sch

    kst = ZoneInfo("Asia/Seoul")
    fri = datetime(2026, 12, 11, 22, 0, tzinfo=kst)
    assert sch.next_weekly(fri, "SAT", "08:00") == datetime(2026, 12, 12, 8, 0, tzinfo=kst)
    sat_after = datetime(2026, 12, 12, 9, 0, tzinfo=kst)
    assert sch.next_weekly(sat_after, "SAT", "08:00") == datetime(2026, 12, 19, 8, 0, tzinfo=kst)
    assert sch.last_weekly_slot(sat_after, "SAT", "08:00") == datetime(2026, 12, 12, 8, 0, tzinfo=kst)
    dbp = tmp_path / "b.db"
    assert sch.weekly_due(sat_after, "SAT", "08:00", db_path=dbp)          # DB 없음
    generate.generate_week(date(2026, 12, 12), db_path=dbp)
    assert not sch.weekly_due(sat_after, "SAT", "08:00", db_path=dbp)
    assert sch.weekly_due(datetime(2026, 12, 19, 9, 0, tzinfo=kst), "SAT", "08:00", db_path=dbp)


# ── VI 화면 읽기 함수 ──────────────────────────────────────────────

def test_view_archive_latest_matrix_digest(dbp):
    from pf.briefing import view

    assert view.archive(dbp) == {"years": [], "by_year": {}}          # DB 없음 → 빈 화면
    assert view.latest(dbp) == {}
    for end in (date(2026, 11, 27), date(2026, 12, 4), date(2026, 12, 11)):
        generate.generate("ai", end, db_path=dbp)
    generate.generate("stock", date(2026, 12, 11), db_path=dbp)
    arc = view.archive(dbp)
    assert arc["years"] == [2026] and set(arc["by_year"][2026]) == {11, 12}
    assert len(view.archive(dbp, kind="ai")["by_year"][2026][12]) == 2
    lat = view.latest(dbp)
    assert lat["ai"]["period_end"] == lat["stock"]["period_end"] == "2026-12-11"
    m = view.keyword_matrix("ai", 2026, dbp)
    assert m["months"] == ["2026-11", "2026-12"] and m["basis"] == {"기사 수"}
    assert len(m["z"]) == len(m["keywords"]) and all(len(row) == 2 for row in m["z"])
    tot = [sum(row) for row in m["z"]]
    assert tot == sorted(tot, reverse=True)                          # 합계 큰 순
    st = view.report(lat["stock"]["id"], dbp)
    d = view.digest(st)
    assert d.kind == "briefing" and d.key == f"stock-{st['id']}" and len(d.facts) <= 40
    assert any("주간" in f and "%" in f for f in d.facts)              # 지수·섹터 숫자는 저장값에서
    with db.session(dbp) as con:
        db.soft_delete(con, st["id"])
    assert view.report(st["id"], dbp) is None                         # 삭제 표시 → 화면에서 숨김
    assert "stock" not in view.latest(dbp)


# ── 관리 (3단계) ──────────────────────────────────────────────────

def test_weekly_due_skips_deleted_and_existing_kinds(tmp_path):
    from pf.jobs import scheduler as sch

    kst = ZoneInfo("Asia/Seoul")
    sat_after = datetime(2026, 12, 12, 9, 0, tzinfo=kst)
    dbp = tmp_path / "b.db"
    assert sch.weekly_due(sat_after, "SAT", "08:00", db_path=dbp) == ["ai", "stock"]
    a = generate.generate("ai", date(2026, 12, 11), db_path=dbp)
    assert sch.weekly_due(sat_after, "SAT", "08:00", db_path=dbp) == ["stock"]     # 있는 종류는 다시 안 만듦
    with db.session(dbp) as con:
        db.soft_delete(con, a["report_id"])
    assert sch.weekly_due(sat_after, "SAT", "08:00", db_path=dbp) == ["stock"]     # 일부러 지운 주도 다시 안 만듦


def test_queue_enqueue_claim_cancel_stale(dbp):
    with db.session(dbp) as con:
        a = db.enqueue(con, "ai", "2026-12-11")
        assert a and db.enqueue(con, "ai", "2026-12-11") is None                  # 중복 요청은 한 번만
        b = db.enqueue(con, "stock", "2026-12-11")
        assert db.cancel_request(con, b)
        req = db.claim_request(con)
        assert req["id"] == a and db.claim_request(con) is None                   # 취소된 것은 안 집음
        assert not db.cancel_request(con, a)                                      # 진행 중은 취소 불가
        assert db.fail_stale_requests(con) == 1
        st = {q["id"]: q["status"] for q in db.list_requests(con)}
    assert st == {a: "failed", b: "cancelled"}
    assert not db.has_queued(dbp)


def test_process_queue_regenerates_and_keeps_old_as_deleted(dbp):
    from pf.jobs import scheduler as sch

    a = generate.generate("ai", date(2026, 12, 11), db_path=dbp)
    with db.session(dbp) as con:
        db.enqueue(con, "ai", "2026-12-11")
    assert db.has_queued(dbp)
    assert sch.process_queue(dbp) == 1
    with db.session(dbp, readonly=True) as con:
        rows = db.list_reports(con, include_deleted=True)
        q = db.list_requests(con)[0]
    live = [r for r in rows if not r["deleted_at"]]
    assert len(live) == 1 and live[0]["id"] > a["report_id"]
    assert any(r["id"] == a["report_id"] and r["deleted_at"] for r in rows)        # 이전 것은 복구 가능
    assert q["status"] == "done" and q["info"]["replaced"] == a["report_id"]


def test_regenerate_without_articles_keeps_old(dbp, monkeypatch):
    a = generate.generate("ai", date(2026, 12, 11), db_path=dbp)
    monkeypatch.setattr(generate.collect, "gather",
                        lambda *a, **k: collect.FeedResult(articles=[], feeds={"x": {"ok": False, "n": 0, "error": "t"}}))
    res = generate.regenerate("ai", date(2026, 12, 11), db_path=dbp)
    assert not res["ok"] and res["kept_old"]
    with db.session(dbp, readonly=True) as con:
        rows = db.list_reports(con, include_deleted=True)
    assert [(r["id"], r["deleted_at"]) for r in rows] == [(a["report_id"], None)]


def test_import_uploads(tmp_path, monkeypatch):
    monkeypatch.setattr(importer, "IMPORT_DIR", tmp_path / "imports")
    files = [("../../evil/stock-trends-2026-11-21.html", SLIDES.encode()), ("notes.exe", b"x")]
    dbp = tmp_path / "b.db"
    pv = importer.import_uploads(files, dry_run=True, db_path=dbp, inbox=tmp_path / "inbox")
    assert [r["result"] for r in pv] == ["확인만"] and not dbp.exists()
    res = importer.import_uploads(files, db_path=dbp, inbox=tmp_path / "inbox")
    assert [r["result"] for r in res] == ["저장"]
    assert not (tmp_path / "evil").exists()                                      # 경로는 떼고 저장
    assert list((tmp_path / "inbox").rglob("*.exe")) == []


def test_emerging_skips_months_and_roundup_words():
    """2026 리허설: 'September'·'News'·'Digest' 같은 제목 상투어가 신규 키워드로 잡혔다."""
    arts = [Article(f"https://x/{i}", t, s, "2026-09-10T00:00:00+00:00", "")
            for i, (t, s) in enumerate([("AI News Digest September: Gemini Robotics update", "a"),
                                        ("Weekly Roundup September — Gemini Robotics ships", "b")])]
    em = {e["keyword"] for e in analyze.emerging_terms(arts, {})}
    assert "Gemini" in em and "Robotics" in em
    assert not em & {"September", "News", "Digest", "Weekly", "Roundup"}


def test_fake_summary_without_tracked_keyword():
    a = Article("https://x/1", "Quarterly roundup", "S", "2026-09-10T00:00:00+00:00", "")
    ctx = generate.Context(kind="ai", title="t", start=date(2026, 9, 4), end=date(2026, 9, 10), articles=[a],
                           keywords=[{"keyword": "MCP", "n": 0, "tracked": True, "idx": []}], emerging=[],
                           sectors={}, feeds={})
    s = generate.fake_reply(ctx)["summary"]
    assert "  " not in s and "Quarterly roundup" in s


def test_mixed_word_rejected_when_indices_same_direction():
    # 2026-11 보충 점검: 지수가 모두 하락한 주의 요약에 '혼조세'
    ctx = generate.Context(kind="stock", title="t", start=date(2026, 11, 2), end=date(2026, 11, 6), articles=[],
                           keywords=[], emerging=[], sectors={}, feeds={},
                           market={"indices": [{"id": "SPX", "chg_pct": -2.7}, {"id": "IXIC", "chg_pct": -3.4},
                                               {"id": "VIX", "chg_pct": 32.0}]})
    assert generate._direction_issues("이번 주 증시는 혼조세를 보였습니다.", ctx)
    assert not generate._direction_issues("이번 주 증시는 하락했습니다.", ctx)
    ctx.market["indices"][0]["chg_pct"] = 0.5
    assert not generate._direction_issues("혼조세", ctx)


def test_match_name_ignores_word_order():
    assert generate._match_name("AI 에이전트", {"에이전트 AI", "MCP"}) == "에이전트 AI"
    assert generate._match_name("BIDU", {"NVDA"}) == "BIDU"


def test_fix_direction_rewrites_mixed_word():
    ctx = generate.Context(kind="stock", title="t", start=date(2026, 11, 21), end=date(2026, 11, 27), articles=[],
                           keywords=[], emerging=[], sectors={}, feeds={},
                           market={"indices": [{"id": "SPX", "name": "S&P", "chg_pct": 5.6},
                                               {"id": "IXIC", "name": "나스닥", "chg_pct": 6.7},
                                               {"id": "VIX", "name": "VIX", "chg_pct": -20.0}]})
    t = generate._fix_direction("미국 증시는 이번 주 혼조세를 보였습니다.", ctx)
    assert t == "미국 증시는 이번 주 상승세를 보였습니다." and not generate._direction_issues(t, ctx)
    assert "모두 상승" in generate.evidence(ctx)
    ctx.market["indices"][0]["chg_pct"] = -0.1                    # 엇갈린 주는 그대로
    assert generate._fix_direction("혼조세", ctx) == "혼조세" and "엇갈림" in generate.evidence(ctx)
