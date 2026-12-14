"""VI. 주간 동향 화면용 읽기 함수 (Streamlit 없이 테스트 가능). DB는 읽기 전용으로만 연다.

화면 원칙의 예외: 다른 화면은 게시 JSON을 읽지만, 이 화면은 연·월 아카이브와 관리(삭제)가 있어
SQLite를 직접 읽는다. 쓰기는 배치와 관리 화면(3단계)만.
"""

from __future__ import annotations

from collections import defaultdict
from pathlib import Path
from zoneinfo import ZoneInfo

from pf.briefing import db

KST = ZoneInfo("Asia/Seoul")
KIND_LABEL = {"ai": "AI 트렌드", "stock": "증시"}
STATUS_LABEL = {"ok": "AI 해설", "partial": "AI 해설 일부", "template": "근거 요약", "imported": "이관 자료"}


def _con(db_path: Path | None = None):
    try:
        return db.connect(db_path, readonly=True)
    except FileNotFoundError:
        return None


def archive(db_path: Path | None = None, kind: str | None = None) -> dict:
    """{years: [...최근순], by_year: {year: {month: [report rows 최근순]}}}  (삭제 표시된 것 제외)."""
    con = _con(db_path)
    if con is None:
        return {"years": [], "by_year": {}}
    try:
        rows = db.list_reports(con, kind=kind)
    finally:
        con.close()
    by_year: dict[int, dict[int, list]] = defaultdict(lambda: defaultdict(list))
    for r in rows:
        y, m = int(r["period_end"][:4]), int(r["period_end"][5:7])
        by_year[y][m].append(r)
    return {"years": sorted(by_year, reverse=True),
            "by_year": {y: dict(ms) for y, ms in by_year.items()}}


def report(rid: int, db_path: Path | None = None) -> dict | None:
    con = _con(db_path)
    if con is None:
        return None
    try:
        r = db.get_report(con, rid)
    finally:
        con.close()
    return r if r and not r.get("deleted_at") else None


def latest(db_path: Path | None = None) -> dict[str, dict]:
    """종류별 가장 최근 리포트 목록 행 (I. 시장 개요 카드용)."""
    con = _con(db_path)
    if con is None:
        return {}
    try:
        out = {}
        for k in KIND_LABEL:
            rows = db.list_reports(con, kind=k)
            if rows:
                out[k] = rows[0]
        return out
    finally:
        con.close()


def keyword_matrix(kind: str, year: int, db_path: Path | None = None) -> dict:
    """월 × 추적 키워드 언급 수. {months: ['2026-01',...], keywords: [...합계 큰 순], z: [[...]]}.

    배치 리포트는 '언급 기사 수', 이관 자료는 '언급 단락 수'라 같은 칸에 섞이면 basis에 표시한다.
    """
    con = _con(db_path)
    if con is None:
        return {"months": [], "keywords": [], "z": [], "basis": set()}
    try:
        rows = db.keyword_trend(con, kind, year)
        origins = {r["origin"] for r in db.list_reports(con, kind=kind, year=year)}
    finally:
        con.close()
    months = sorted({r["ym"] for r in rows})
    tot: dict[str, int] = defaultdict(int)
    cell = {}
    for r in rows:
        tot[r["keyword"]] += r["n"]
        cell[(r["keyword"], r["ym"])] = r["n"]
    kws = [k for k, n in sorted(tot.items(), key=lambda kv: (-kv[1], kv[0])) if n > 0]
    basis = {"기사 수" if o == "batch" else "단락 수(이관)" for o in origins}
    return {"months": months, "keywords": kws, "z": [[cell.get((k, m), 0) for m in months] for k in kws], "basis": basis}


def original_file(r: dict) -> Path | None:
    """이관 자료의 원본 파일 (data/briefing/imports/{id}_{이름})."""
    from pf.briefing.importer import IMPORT_DIR

    if r.get("origin") != "import" or not r.get("source_file"):
        return None
    p = IMPORT_DIR / f"{r['id']}_{r['source_file']}"
    return p if p.exists() else None


def digest(r: dict):
    """오른쪽 패널 자유 질문의 근거 — 지금 보는 리포트 (pf.ai.digest.Digest와 같은 형식).

    숫자는 리포트에 저장된 값(코드 계산·검증 통과 문장)만. 인용 번호는 근거에서 뺀다(숫자 대조 혼동 방지).
    """
    from pf.ai.digest import Digest

    facts = [f"기간 {r['period_start']} ~ {r['period_end']} · {KIND_LABEL[r['kind']]} 주간 리포트"]
    if r.get("summary"):
        facts.append(r["summary"])
    for s in r["sections"]:
        b, t = s["body"], s["type"]
        if t in ("trends", "drivers") and isinstance(b, list):
            facts += [f"{x.get('title', '')}: {x['text']}" for x in b]
        elif t == "sectors":
            items = b if isinstance(b, list) else b.get("rows", [])
            for x in items:
                if x.get("chg_pct") is not None:
                    facts.append(f"섹터 {x['name']} 주간 {x['chg_pct']:+.2f}%" + (f" — {x['text']}" if x.get("text") else ""))
                elif x.get("text"):
                    facts.append(f"{x['name']}: {x['text']}")
        elif t == "indices":
            facts += [f"{x['name']} 주간 {x['chg_pct']:+.2f}% (종가 {x['last']:,.2f})"
                      for x in b.get("rows", []) if x.get("chg_pct") is not None]
        elif t == "movers":
            for side, lab in (("gainers", "상승"), ("losers", "하락")):
                facts += [f"{lab} 상위 {x['ticker']} 주간 {x['chg_pct']:+.2f}%" + (f" — {x['text']}" if x.get("text") else "")
                          for x in b.get(side, [])]
        elif t == "keywords":
            top = [k for k in b.get("tracked", []) if k["n"]][:8]
            if top:
                facts.append("많이 언급된 키워드(기사 수): " + ", ".join(f"{k['keyword']} {k['n']}건" for k in top))
        elif t == "next_week":
            if isinstance(b, dict):
                facts += [f"다음 주 실적 {e['ticker']} {e['date']}" for e in b.get("earnings", [])]
                facts += [x["text"] for x in b.get("items", [])]
            else:
                facts += [x["text"] for x in b]
        elif t == "text":
            facts += [f"{s['title']}: {p}" for p in b.get("paragraphs", [])[:3]]
    return Digest(kind="briefing", key=f"{r['kind']}-{r['id']}", title=r["title"], asof=r["period_end"],
                  facts=facts[:40], sources=[a["title"] for a in r.get("articles", [])[:10]])
