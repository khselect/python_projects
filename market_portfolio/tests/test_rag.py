"""F22 5단계 RAG: 청크·색인·하이브리드 검색·삭제 연동·자유 질문 근거."""

from datetime import date

import numpy as np
import pytest

from pf.ai import qa
from pf.ai.client import FakeLLM
from pf.briefing import db, generate, rag, view


@pytest.fixture
def dbp(tmp_path):
    p = tmp_path / "b.db"
    for end in (date(2026, 3, 27), date(2026, 11, 27), date(2026, 12, 4), date(2026, 12, 11)):
        generate.generate("ai", end, db_path=p)
        generate.generate("stock", end, db_path=p)
    return p


def test_chunks_cover_sections_and_articles(dbp):
    with db.session(dbp, readonly=True) as con:
        st = db.get_report(con, db.list_reports(con, kind="stock")[0]["id"])
    ch = rag.chunks_of(st)
    srcs = {c["src"] for c in ch}
    assert {"summary", "indices", "drivers", "sectors", "movers", "article"} <= srcs
    assert all(c["text"].startswith("[2026-12-05~2026-12-11 증시]") for c in ch)   # 단독으로 읽혀도 기간이 남게
    assert all(len(c["text"]) <= rag.MAX_CHUNK + 60 for c in ch)
    assert any(c["url"] for c in ch if c["src"] == "article")


def test_index_pending_idempotent_and_model_change(dbp):
    e = rag.HashEmbedder(64)
    r1 = rag.index_pending(dbp, embedder=e)
    assert r1["indexed"] == 8 and r1["chunks"] > 100
    assert rag.index_pending(dbp, embedder=e)["indexed"] == 0                         # 할 일 없으면 0
    assert rag.index_pending(dbp, embedder=rag.HashEmbedder(32))["indexed"] == 8      # 모델이 바뀌면 다시
    with db.session(dbp, readonly=True) as con:
        dims = {d for (d,) in con.execute("SELECT DISTINCT dim FROM chunk_vecs")}
    assert dims == {32}


def test_index_without_embedder_then_upgrade(dbp):
    assert rag.index_pending(dbp, embedder=None)["embedder"] is None
    assert rag.search("연준 금리", db_path=dbp, embedder=None)                        # 낱말 검색만으로도 동작
    assert rag.index_pending(dbp, embedder=rag.HashEmbedder(64))["indexed"] == 8


class Down(rag.HashEmbedder):
    def available(self):
        return False, "모델 없음"


def test_unavailable_embedder_falls_back_to_lexical(dbp):
    res = rag.index_pending(dbp, embedder=Down(64))
    assert res["embedder"] is None and res["indexed"] == 8 and "모델 없음" in res["note"]


def test_search_filters_month_recent_kind_and_delete(dbp):
    e = rag.HashEmbedder(256)
    rag.index_pending(dbp, embedder=e)
    hits = rag.search("3월 에이전트 AI", db_path=dbp, embedder=e)
    assert hits and all(h.period_end.startswith("2026-03") for h in hits)              # 달 조건
    hits = rag.search("최근 반도체 섹터 흐름", db_path=dbp, embedder=e, k=3)
    assert hits[0].period_end == "2026-12-11"                                          # 최근 우선
    assert all(h.kind == "stock" for h in rag.search("연준", db_path=dbp, embedder=e, kind="stock"))
    per = {}
    for h in rag.search("AI", db_path=dbp, embedder=e, k=20, per_report=2):
        per[h.report_id] = per.get(h.report_id, 0) + 1
    assert max(per.values()) <= 2
    latest = rag.search("최근 반도체", db_path=dbp, embedder=e)[0].report_id
    with db.session(dbp) as con:
        db.soft_delete(con, latest)
    assert latest not in {h.report_id for h in rag.search("최근 반도체", db_path=dbp, embedder=e, k=20)}
    with db.session(dbp) as con:
        db.hard_delete(con, latest)
        assert con.execute("SELECT COUNT(*) FROM chunks WHERE report_id=?", (latest,)).fetchone()[0] == 0  # 함께 삭제
        assert con.execute("SELECT COUNT(*) FROM chunk_vecs v LEFT JOIN chunks c ON c.id=v.chunk_id "
                           "WHERE c.id IS NULL").fetchone()[0] == 0


def test_hash_embedder_normalized():
    m = rag.HashEmbedder(64).embed(["연준 금리 동결", "", "MCP"])
    assert np.allclose(np.linalg.norm(m[[0, 2]], axis=1), 1) and not m[1].any()


def test_wants_search():
    assert rag.wants_search("반도체 수익률이 평균보다 높아?", "briefing")
    assert rag.wants_search("최근 MCP 관련 뉴스 있었어?", "macro")
    assert rag.wants_search("Model Context Protocol 얘기 나왔나", "group")        # 추적 키워드 별칭
    assert not rag.wants_search("국면 점수가 왜 -1이야?", "macro")


def test_qa_uses_search_evidence(dbp, monkeypatch):
    monkeypatch.setattr(db, "DB_PATH", dbp)
    rag.index_pending(dbp, embedder=rag.HashEmbedder())
    with db.session(dbp, readonly=True) as con:
        cur = db.list_reports(con, kind="ai")[0]["id"]
    d = view.digest(view.report(cur, dbp))
    res = qa.answer("지난 몇 주 에이전트 AI 흐름은?", d, FakeLLM(), log=False)
    assert res["mode"] == "ai" and any(x.startswith("search:") for x in res["routed"])
    assert "지난 주간 리포트 검색 결과" in res["evidence"]
    ids = {int(x) for x in res["routed"][-1].split(":")[1].split(",")}
    assert cur not in ids                                                              # 지금 리포트는 검색에서 뺌
    assert res["evidence"].index("[화면] " + d.title) < res["evidence"].index("지난 주간 리포트")   # 화면 근거 먼저
    plain = qa.answer("국면 점수가 왜 낮아?", d.__class__("macro", "macro", "II", "2026-12-11", ["국면 점수 -1/10"]),
                      FakeLLM(), log=False)
    assert not plain.get("routed")                                                     # 뉴스 질문이 아니면 검색 안 함


def test_query_terms_expand_names_and_direction():
    base, extra, ent = rag.query_terms("엔비디아 주간 급등 반도체")
    assert "nvda" in ent and "주간" not in base and "급등" in base and "상승" not in base  # 급등이면 상승은 뺀다
    assert "nvidia" in extra  # 'AI 반도체' 별칭 묶음 (절반 무게)
    assert rag.query_terms("TSLA 실적")[2] == {"tsla"}
    assert rag.kind_hint("11월 증시 급락") == "stock" and rag.kind_hint("에이전트 모델") == "ai"
    assert rag.kind_hint("요약") is None
