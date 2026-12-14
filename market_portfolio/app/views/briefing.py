"""VI. 주간 동향 (F22) — 주간 AI 트렌드·주간 증시 리포트의 연·월 아카이브와 본문.

맥미니 배치(토 08:00 KST)가 만든 리포트를 data/briefing/briefing.db에서 읽기 전용으로 읽는다
(다른 화면의 '게시 JSON만' 원칙의 예외 — 연·월 아카이브·관리 때문, PLAN v0.28). 화면 조회당 LLM 호출 0.
숫자(지수·섹터·종목 등락, 키워드 수)는 코드가 계산한 값이고, 문장은 검증을 통과한 AI 해설 또는 근거 요약(템플릿)이다.
"""

from __future__ import annotations

import streamlit as st

from charts import keyword_bars, keyword_heatmap, weekly_change_bars
from pf.briefing import view
from pf.briefing.db import DB_PATH

KIND_OPTIONS = ["all", "ai", "stock"]
KIND_NAME = {"all": "전체", **view.KIND_LABEL}
ORIGIN_BADGE = {"llm": ":blue-badge[AI 해설]", "template": ":gray-badge[근거 요약]", "code": ":gray-badge[계산값]",
                "import": ":violet-badge[이관 자료]"}


@st.cache_data(ttl=120)
def _archive(kind: str | None):
    return view.archive(kind=kind)


@st.cache_data(ttl=120)
def _report(rid: int):
    return view.report(rid)


@st.cache_data(ttl=600)
def _kw_matrix(kind: str, year: int):
    m = view.keyword_matrix(kind, year)
    return {**m, "basis": sorted(m["basis"])}


@st.cache_data(ttl=300, show_spinner=False)
def _search(q: str):
    from pf.briefing import rag

    return [h.__dict__ for h in rag.search(q, k=8)]


def search_box() -> None:
    """5단계 RAG: 지난 리포트 검색 (입력할 때만 임베딩 1회, 화면 조회 시 0회)."""
    with st.expander("지난 리포트에서 찾기", expanded=bool(st.session_state.get("bf_q"))):
        with st.form("bf_search", border=False):
            c1, c2 = st.columns([5, 1])
            q = c1.text_input("검색어", key="bf_q", placeholder="예: MCP, 3월 에이전트 AI, 최근 반도체 섹터, 연준 금리",
                              label_visibility="collapsed")
            c2.form_submit_button("찾기", width="stretch")
        if not q.strip():
            st.caption("낱말과 뜻이 가까운 문장을 함께 찾습니다(로컬 임베딩 bge-m3). '3월'처럼 달을 쓰면 그 달, "
                       "'최근·지난 몇 주'를 쓰면 마지막 6주 안에서 찾습니다. 오른쪽 패널 질문도 같은 검색 결과를 근거로 씁니다.")
            return
        hits = _search(q.strip())
        if not hits:
            st.info("찾은 문장이 없습니다. 다른 낱말로 찾아보세요.")
            return
        for i, h in enumerate(hits):
            body = h["text"].split("] ", 1)[-1]
            link = f" · [기사 원문]({h['url']})" if h.get("url") else ""
            c1, c2 = st.columns([6, 1])
            c1.markdown(f"**{_short(h['period_end'])} · {view.KIND_LABEL[h['kind']]}** — {_md(body)}{link}")
            if c2.button("리포트 →", key=f"bf_hit_{i}", width="stretch"):
                st.session_state["briefing_jump"] = h["report_id"]
                st.rerun()


def _md(s: str) -> str:
    return (s or "").replace("~", "\\~").replace("$", "\\$")


def _short(d: str) -> str:
    return f"{int(d[5:7])}.{int(d[8:10])}"


def _refs(refs, arts: dict[int, dict]) -> str:
    """인용 번호 → 기사 링크 [1][3]."""
    out = []
    for n in refs or []:
        a = arts.get(n)
        out.append(f"[\\[{n}\\]]({a['url']})" if a and a.get("url") else f"\\[{n}\\]")
    return " ".join(out)


def _head(title: str, origin: str, help_: str | None = None) -> None:
    st.markdown(f"#### {title} {ORIGIN_BADGE.get(origin, '')}", help=help_)


st.title("VI. 주간 동향")
st.caption("매주 토요일 08:00(KST) 맥미니가 공개 RSS와 시세로 만드는 주간 AI 트렌드·주간 증시 리포트 · "
           "숫자는 코드 계산, 문장은 로컬 AI 해설(근거 대조 통과분) · 연·월로 지난 리포트를 찾아봅니다")

search_box()

# ── 다른 화면(I. 시장 개요 카드)에서 특정 리포트로 들어온 경우: 위젯을 그리기 전에 선택값을 맞춘다 ──
jump = st.session_state.pop("briefing_jump", None)
if jump:
    jr = _report(jump)
    if jr:
        st.session_state["bf_kind"] = jr["kind"]
        st.session_state["bf_year"] = int(jr["period_end"][:4])
        st.session_state["bf_month"] = int(jr["period_end"][5:7])
        st.session_state["bf_report"] = jr["id"]

c1, c2 = st.columns([2, 1])
with c1:
    if st.session_state.get("bf_kind") not in KIND_OPTIONS:
        st.session_state["bf_kind"] = "all"
    st.pills("종류", KIND_OPTIONS, format_func=KIND_NAME.get, key="bf_kind", required=True)
kind = st.session_state["bf_kind"]
arch = _archive(None if kind == "all" else kind)
if not arch["years"]:
    st.info("아직 저장된 주간 리포트가 없습니다. 첫 리포트는 다음 토요일 08:00 배치 뒤에 보입니다. "
            "지금 만들거나 과거 스킬 리포트(HTML·DOCX·MD)를 올리려면 위 **관리** 탭에서 하세요.")
    st.page_link("views/admin.py", label="관리 화면으로 →")
    st.caption(f"DB: {DB_PATH}")
    st.stop()

with c2:
    if st.session_state.get("bf_year") not in arch["years"]:
        st.session_state["bf_year"] = arch["years"][0]
    st.selectbox("연도", arch["years"], key="bf_year", format_func=lambda y: f"{y}년")
year = st.session_state["bf_year"]
months = arch["by_year"][year]

# ── 월 격자: 12달 중 리포트가 있는 달만 고를 수 있다 ──
st.markdown(f"**{year}년 월별 리포트**", help="기간 마지막 날 기준. 숫자는 그 달의 리포트 수 (AI·증시 합)")
avail = sorted(months)
if st.session_state.get("bf_month") not in avail:
    st.session_state["bf_month"] = avail[-1]
st.pills("월", avail, key="bf_month", required=True, label_visibility="collapsed",
         format_func=lambda m: f"{m}월 · {len(months[m])}")
st.caption("리포트 없는 달: " + (", ".join(f"{m}월" for m in range(1, 13) if m not in months) or "없음"))
month = st.session_state["bf_month"]
rows = months[month]

ids = [r["id"] for r in rows]
if st.session_state.get("bf_report") not in ids:
    st.session_state["bf_report"] = ids[0]
lab = {r["id"]: f"{view.KIND_LABEL[r['kind']]} · W{r['iso_week']:02d} {_short(r['period_start'])}~{_short(r['period_end'])}"
                + ("" if r["status"] in ("ok",) else f" ({view.STATUS_LABEL[r['status']]})") for r in rows}
st.pills("리포트", ids, key="bf_report", required=True, format_func=lab.get)

r = _report(st.session_state["bf_report"])
if r is None:
    st.warning("이 리포트를 읽지 못했습니다 (삭제되었을 수 있습니다).")
    st.stop()
st.session_state["briefing_view_id"] = r["id"]  # 오른쪽 패널 자유 질문의 근거
arts = {a["ref"]: a for a in r["articles"]}
secs = {s["type"]: s for s in r["sections"]}
st.divider()

# ── 머리: 제목 · 상태 · 요약 ──
st.subheader(r["title"])
meta = [view.STATUS_LABEL[r["status"]], f"기사 {len(r['articles'])}건"]
if r.get("model"):
    meta.append(r["model"])
if r["origin"] == "import":
    meta.append(f"원본 {r['source_file']}")
if (r.get("meta") or {}).get("backfill"):
    meta.append("보충 생성(Google News 검색으로 그 주 기사를 다시 모음)")
st.caption(" · ".join(meta))
if "summary" in secs:
    with st.container(border=True):
        _head("한눈에 보기", secs["summary"]["origin"])
        st.markdown(_md(secs["summary"]["body"]["text"]))


def cards(items: list[dict], ncol: int = 3, name_key: str = "title") -> None:
    for i in range(0, len(items), ncol):
        cols = st.columns(ncol)
        for c, it in zip(cols, items[i:i + ncol]):
            with c.container(border=True):
                st.markdown(f"**{_md(it.get(name_key, ''))}**")
                st.markdown(_md(it.get("text", "")) + " " + _refs(it.get("refs"), arts))


def headlines(sec: dict) -> None:
    _head(sec["title"], sec["origin"])
    lines = []
    for h in sec["body"]:
        a = arts.get(h["ref"])
        url = a["url"] if a else None
        lines.append(f"{h['ref']}. " + (f"[{_md(h['title'])}]({url})" if url else _md(h["title"]))
                     + f" — :gray[{h['source']} · {h['date']}]")
    st.markdown("\n".join(lines))


def keywords(sec: dict, show_why: bool = True) -> None:
    b = sec["body"]
    _head(sec["title"], sec["origin"], "추적 키워드(설정 파일에 고정)가 제목·요약에 나온 기사 수. 이름이 고정이라 월·연 추이를 비교할 수 있습니다.")
    tracked = [k for k in b.get("tracked", []) if k["n"]]
    if tracked:
        st.plotly_chart(keyword_bars(tracked), width="stretch", config={"displayModeBar": False})
    else:
        st.caption("이번 주 추적 키워드 언급 없음")
    if b.get("emerging"):
        st.caption("새로 떠오른 이름 (두 곳 이상 출처의 제목): " + ", ".join(f"{e['keyword']}({e['n']})" for e in b["emerging"]))
    why = [k for k in tracked if k.get("why")]
    if show_why and why:
        with st.expander("키워드가 왜 지금 중요한가"):
            for k in why:
                st.markdown(f"- **{k['keyword']}** — {_md(k['why'])}")


def next_week_ai(sec: dict) -> None:
    _head(sec["title"], sec["origin"])
    if not sec["body"]:
        st.caption("이번 주 기사에서 확인된 다음 주 일정이 없습니다.")
    for it in sec["body"]:
        st.markdown(f"- {_md(it['text'])} {_refs(it.get('refs'), arts)}")


# ── 본문: 종류별 ──
if r["origin"] == "import":
    st.caption("이관 자료: 스킬이 만든 리포트의 본문을 제목 단위로 옮긴 것입니다 (수치는 원문 그대로, 코드 재계산 아님).")
    for i, s in enumerate(x for x in r["sections"] if x["type"] == "text"):
        with st.expander(s["title"], expanded=i < 4):
            for p in s["body"]["paragraphs"]:
                st.markdown(_md(p))
    if r["articles"]:
        st.markdown("#### 원문 링크")
        for a in r["articles"]:
            st.markdown(f"{a['ref']}. [{_md(a['title'])}]({a['url']}) — :gray[{a['source']}]")
    orig = view.original_file(r)
    if orig:
        st.download_button("원본 파일 내려받기", orig.read_bytes(), file_name=r["source_file"])

elif r["kind"] == "ai":
    left, right = st.columns([1, 1], gap="large")
    with left:
        if "keywords" in secs:
            keywords(secs["keywords"])
    with right:
        if "headlines" in secs:
            headlines(secs["headlines"])
    if "trends" in secs:
        _head(secs["trends"]["title"], secs["trends"]["origin"])
        if secs["trends"]["body"]:
            cards(secs["trends"]["body"], 3)
        else:  # 추적 키워드 언급이 없는 주 — 제목만 남지 않게 (2026 리허설)
            st.caption("이번 주 기사에서 추적 키워드가 묶인 흐름이 없습니다. 위 '이번 주 빅 뉴스'를 보세요.")
    if "sectors" in secs:
        _head(secs["sectors"]["title"], secs["sectors"]["origin"], "산업 별칭이 나온 기사만 그 산업의 근거로 씁니다.")
        if secs["sectors"]["body"]:
            cards(secs["sectors"]["body"], 2, name_key="name")
        else:
            st.caption("이번 주 산업별 근거 기사가 없습니다.")
    if "next_week" in secs:
        next_week_ai(secs["next_week"])

else:  # 증시
    if "indices" in secs:
        b = secs["indices"]["body"]
        _head(secs["indices"]["title"], "code", "기간 마지막 거래일 종가 ÷ 기간 시작 직전 거래일 종가 − 1. 기사에서 옮긴 숫자가 아닙니다.")
        cols = st.columns(len(b["rows"]))
        for c, x in zip(cols, b["rows"]):
            if x.get("chg_pct") is None:
                c.metric(x["name"], "—", border=True)
            else:
                c.metric(x["name"], f"{x['last']:,.2f}", f"{x['chg_pct']:+.2f}%", border=True,
                         delta_color="inverse" if x["id"] == "VIX" else "normal")
        st.caption(f"기준일 {b.get('asof') or '—'} · 주간 등락 · VIX는 오르면 불안이 커진다는 뜻이라 색을 반대로 표시")
    if "drivers" in secs:
        _head(secs["drivers"]["title"], secs["drivers"]["origin"])
        if secs["drivers"]["body"]:
            cards(secs["drivers"]["body"], 2)
        else:
            st.caption("이번 주 기사에서 추적 키워드가 묶인 요인이 없습니다. 아래 지수·종목 등락은 시세로 계산한 값입니다.")
    left, right = st.columns([1, 1], gap="large")
    with left:
        if "sectors" in secs:
            s = secs["sectors"]
            _head(s["title"], s["origin"], "SPDR 섹터 ETF 주간 등락 (I. 시장 개요와 같은 섹터 구성)")
            st.plotly_chart(weekly_change_bars(s["body"]["rows"]), width="stretch", config={"displayModeBar": False})
            for x in s["body"]["rows"]:
                if x.get("text"):
                    st.markdown(f"- **{x['name']}** — {_md(x['text'])} {_refs(x.get('refs'), arts)}")
    with right:
        if "movers" in secs:
            s = secs["movers"]
            _head(s["title"], s["origin"], "커버리지 50종목 중 주간 등락 상위·하위. 이유 문장은 기사에 근거가 있을 때만 붙습니다.")
            for side, lab_ in (("gainers", "상승 상위"), ("losers", "하락 상위")):
                lines = [f"- **{x['ticker']}** :{'blue' if x['chg_pct'] >= 0 else 'red'}[{x['chg_pct']:+.2f}%]"
                         + (f" — {_md(x['text'])} {_refs(x.get('refs'), arts)}" if x.get("text") else "")
                         for x in s["body"].get(side, [])]
                st.markdown(f"**{lab_}**\n\n" + ("\n".join(lines) or "—"))
    if "next_week" in secs:
        s = secs["next_week"]
        _head(s["title"], s["origin"])
        ev = s["body"].get("earnings", [])
        if ev:
            st.dataframe([{"날짜": e["date"], "종목": e["ticker"], "시점": e.get("timing") or "—", "그룹": e["group"]} for e in ev],
                         hide_index=True, width="stretch")
        else:
            st.caption("다음 7일 안 커버리지 종목 실적 발표 없음")
        for it in s["body"].get("items", []):
            st.markdown(f"- {_md(it['text'])} {_refs(it.get('refs'), arts)}")
    left, right = st.columns([1, 1], gap="large")
    with left:
        if "headlines" in secs:
            headlines(secs["headlines"])
    with right:
        if "keywords" in secs:
            keywords(secs["keywords"], show_why=False)

# ── 출처·생성 기록 ──
if r["origin"] != "import":
    with st.expander(f"출처 기사 {len(r['articles'])}건"):
        for a in r["articles"]:
            st.markdown(f"{a['ref']}. [{_md(a['title'])}]({a['url']}) — :gray[{a['source']} · {(a['published_at'] or '')[:10]}]")
    m = r["meta"]
    with st.expander("생성 기록"):
        feeds = m.get("feeds", {})
        st.caption("피드: " + " · ".join(f"{'✅' if f['ok'] else '❌'} {n} {f['n']}" for n, f in feeds.items()))
        st.caption(f"수집 {m.get('n_collected', '—')}건 → 근거 {m.get('n_used', '—')}건 · 모델 {r.get('model') or '—'}"
                   + (f" · 템플릿 사유: {m['template_reason']}" if m.get("template_reason") else "")
                   + (f" · 근거 요약으로 채운 부분: {', '.join(m['template_parts'])}" if m.get("template_parts") else ""))
        for at in m.get("attempts", []):
            st.caption(f"시도 {at['try']}: " + (at.get("error") or f"통과 {', '.join(at.get('kept', []))}"
                       + (f" · 탈락 {len(at.get('dropped', []))}건" if at.get("dropped") else "")))
    if m.get("notice"):
        st.caption(m["notice"])

# ── 연간 키워드 추이 ──
st.divider()
st.subheader(f"{year}년 키워드 추이")
for k in (["ai", "stock"] if kind == "all" else [kind]):
    mx = _kw_matrix(k, year)
    st.markdown(f"**{view.KIND_LABEL[k]}**", help="월별 합계. 같은 달의 주간 리포트 값을 더한 것입니다.")
    if not mx["keywords"]:
        st.caption("이 해의 키워드 기록이 없습니다.")
        continue
    st.plotly_chart(keyword_heatmap(mx), width="stretch", config={"displayModeBar": False})
    st.caption("단위: " + " + ".join(mx["basis"]) + (" — 단위가 섞인 달은 크기를 직접 비교하지 마세요" if len(mx["basis"]) > 1 else ""))
