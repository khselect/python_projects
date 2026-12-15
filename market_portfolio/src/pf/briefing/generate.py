"""주간 동향 리포트 생성 (F22) — 스킬(weekly-ai-trends / weekly-stock-trends)을 맥미니 배치로 대체.

흐름: RSS 수집(collect) → 코드 계산(analyze: 키워드·산업 분류·지수/섹터/종목 주간 등락·다음 주 실적)
     → 근거 문서(번호 붙은 기사 + 수치) → Ollama JSON 해설 → 항목별 검증 → 실패 항목만 템플릿 → SQLite 저장.

검증 (항목마다):
  - 인용 번호 refs가 근거 기사 번호 안에 있고 비어 있지 않을 것 (요약 제외)
  - 숫자·날짜는 근거에 있는 것만 (pf.ai.guard와 같은 규칙), 금지어 없음, 길이 20~600자
  - 산업·키워드·종목 이름은 주어진 목록 안에서만
JSON 자체가 깨지거나 통과 항목이 절반 미만이면 문제 목록을 붙여 1회 재시도.
"""

from __future__ import annotations

import json
import time
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta, timezone

from pf.ai import guard
from pf.ai.client import LLMError, get_client
from pf.briefing import analyze, collect, db
from pf.briefing.collect import Article
from pf.config import load_briefing, load_coverage, load_overview

PROMPT_VERSION = 2  # v2(12-15): 지수 방향 줄 추가 · 프롬프트·출력 형식을 바꾸면 올린다
MIN_ITEM, MAX_ITEM = 20, 600
NOTICE = "이 리포트는 정보 제공 목적으로 작성되었으며, 투자 권유나 조언이 아닙니다."

SYSTEM = """너는 market.sielain.com '주간 동향'의 편집 도우미다. [근거]에 번호로 적힌 기사와 수치만으로 한국어 주간 리포트를 JSON으로 쓴다.
규칙:
1. 숫자와 날짜는 [근거]에 적힌 값만 그대로 옮긴다. 계산하거나 새 숫자를 만들지 않는다.
2. 모든 항목은 근거 기사 번호를 refs에 넣는다(예: [2, 5]). 근거에 없는 사건·전망·원인을 덧붙이지 않는다. 불확실하면 '~로 보도됨'처럼 쓴다.
3. 투자 행동(매수·매도·비중·목표가)을 권하지 않는다. 명령형 표현과 '반드시', '확실히', '보장'을 쓰지 않는다.
4. 단순 나열이 아니라 여러 기사를 묶어 흐름과 의미를 설명한다. 기술 용어는 영어 원문을 괄호에 병기할 수 있다.
5. 서술형 '~입니다'체. 항목 text는 2~4문장. JSON 외의 글은 쓰지 않는다."""

SCHEMA_AI = """출력 JSON 형식:
{
 "summary": "이번 주 전체를 2~3문장으로",
 "trends": [{"title": "빅 트렌드 제목", "text": "설명", "refs": [번호]}],          // 2~3개
 "keyword_notes": [{"keyword": "[키워드] 목록의 이름 그대로", "why": "왜 지금 중요한가 한 문장", "refs": [번호]}],  // 최대 8개
 "sectors": [{"name": "[산업] 목록의 이름 그대로", "text": "이번 주 변화", "refs": [번호]}],  // 해당 기사가 있는 산업만
 "next_week": [{"text": "예정된 발표·출시·규제 일정 (기사에 나온 것만)", "refs": [번호]}]   // 없으면 빈 목록
}"""

SCHEMA_STOCK = """출력 JSON 형식:
{
 "summary": "이번 주 시장을 2~3문장으로 ([수치]의 지수 등락을 인용)",
 "drivers": [{"title": "시장을 움직인 요인", "text": "설명", "refs": [번호]}],          // 3~5개: 금리·물가·고용·실적·지정학·빅테크 등
 "movers": [{"ticker": "[종목] 목록의 코드 그대로", "text": "기사에 나온 등락 이유", "refs": [번호]}],  // 기사에 이유가 있는 종목만
 "sectors": [{"name": "[섹터] 목록의 이름 그대로", "text": "이번 주 흐름", "refs": [번호]}],
 "next_week": [{"text": "다음 주 주목 일정 (연준·지표·실적, [다음 주 실적]과 기사에 나온 것만)", "refs": [번호]}]
}"""


@dataclass
class Context:
    kind: str
    title: str
    start: date
    end: date
    articles: list[Article]
    keywords: list[dict]
    emerging: list[dict]
    sectors: dict[str, list[int]]          # 산업 이름 → 기사 인덱스 (0부터)
    feeds: dict[str, dict]
    market: dict | None = None
    next_earnings: list[dict] = field(default_factory=list)
    n_collected: int = 0

    @property
    def refs(self) -> set[int]:
        return set(range(1, len(self.articles) + 1))


def config() -> dict:
    return load_briefing()


def report_period(run_day: date, lookback_days: int = 7) -> tuple[date, date]:
    """토요일 실행 → 직전 토~금 (미국 금요일 종가까지). 다른 요일에 돌려도 '어제'까지 7일."""
    end = run_day - timedelta(days=1)
    return end - timedelta(days=lookback_days - 1), end


def _market(kind_cfg: dict, start: date, end: date, source=None) -> tuple[dict, list[dict]]:
    from pf.data.sources import SyntheticSource, get_source
    from pf.settings import offline

    # 오프라인: 합성 시세를 리포트 기간 끝까지 만든다 (기본 합성 종료일은 고정이라 이번 주 등락이 비게 됨)
    source = source or (SyntheticSource(end=end.isoformat()) if offline() else get_source())
    ov = load_overview()["panels"]["sectors"]["items"]
    tickers = load_coverage().tickers
    syms = [i["symbol"] for i in kind_cfg["indices"]] + [i["symbol"] for i in ov] + list(tickers)
    px = source.prices(list(dict.fromkeys(syms)), start=(start - timedelta(days=21)).isoformat())
    mk = analyze.market_numbers(px, start, end, kind_cfg["indices"], ov, tickers, kind_cfg.get("movers", 5))
    sector_names = [{"id": s["id"], "name": s["name"].replace("└ ", "")} for s in ov]
    return mk, sector_names


def build_context(kind: str, end: date, cfg: dict | None = None, *, source=None, fetcher=None,
                  lookback_days: int | None = None) -> Context:
    cfg = cfg or config()
    kc = cfg["kinds"][kind]
    lb = lookback_days or cfg.get("schedule", {}).get("lookback_days", 7)
    start = end - timedelta(days=lb - 1)
    s_dt, e_dt = collect.period(end, lb)
    fr = collect.gather(kind, cfg, s_dt, e_dt, fetcher=fetcher)
    arts = analyze.select_articles(fr.articles, cfg.get("limits", {}).get("max_articles", 40), kc.get("keywords", {}))
    ctx = Context(
        kind=kind, title=kc["title"], start=start, end=end, articles=arts,
        keywords=analyze.count_keywords(arts, kc.get("keywords", {})),
        emerging=analyze.emerging_terms(arts, kc.get("keywords", {})),
        sectors={},
        feeds=fr.feeds, n_collected=len(fr.articles),
    )
    if kind == "ai":
        ctx.sectors = analyze.tag_sectors(arts, kc.get("sectors", {}))
    else:
        mk, names = _market(kc, start, end, source)
        ctx.market = {**mk, "sector_names": names}
        ctx.sectors = {n["name"]: [] for n in names}
        ctx.next_earnings = analyze.next_week_earnings(analyze.load_calendar(), end)
    return ctx


def _pct(v) -> str:
    return "—" if v is None else f"{v:+.2f}%"


def evidence(ctx: Context) -> str:
    """LLM에 주는 근거. 숫자는 전부 여기서만 나온다."""
    L = [f"[기간] {ctx.start.isoformat()} ~ {ctx.end.isoformat()} ({ctx.title})", "", "[기사]"]
    for i, a in enumerate(ctx.articles, 1):
        L.append(f"[{i}] ({a.source}, {(a.published_at or '')[:10]}) {a.title}" + (f" — {a.summary}" if a.summary else ""))
    L += ["", "[키워드] (언급 기사 수, 코드 집계)"]
    for k in ctx.keywords:
        if k["n"]:
            L.append(f"- {k['keyword']}: {k['n']}건 (기사 {', '.join(str(i + 1) for i in k['idx'][:8])})")
    if ctx.emerging:
        L.append("- 자동 추출: " + ", ".join(f"{e['keyword']} {e['n']}건" for e in ctx.emerging))
    if ctx.kind == "ai":
        L += ["", "[산업] (해당 기사 번호)"]
        for name, idx in ctx.sectors.items():
            if idx:
                L.append(f"- {name}: 기사 {', '.join(str(i + 1) for i in idx[:10])}")
    else:
        m = ctx.market or {}
        L += ["", f"[수치] 주간 등락 (종가 기준, 기준일 {m.get('asof') or '—'})"]
        for r in m.get("indices", []):
            L.append(f"- {r['name']}: {_pct(r['chg_pct'])}" + (f" (종가 {r['last']:,.2f})" if r.get("last") is not None else ""))
        d = _index_direction(ctx)
        L.append(f"- 지수 방향(VIX 제외): 모두 {d} — '혼조'라고 쓰지 않는다" if d else "- 지수 방향(VIX 제외): 엇갈림")
        L.append("[섹터] (SPDR ETF 주간 등락)")
        for r in m.get("sectors", []):
            L.append(f"- {r['name'].replace('└ ', '')}: {_pct(r['chg_pct'])}")
        L.append("[종목] 커버리지 상승 상위: " + ", ".join(f"{r['ticker']} {_pct(r['chg_pct'])}" for r in m.get("gainers", [])))
        L.append("[종목] 커버리지 하락 상위: " + ", ".join(f"{r['ticker']} {_pct(r['chg_pct'])}" for r in m.get("losers", [])))
        L.append("[다음 주 실적] " + (", ".join(f"{e['ticker']} {e['date']}" for e in ctx.next_earnings) or "커버리지 종목 없음"))
    return "\n".join(L)


# ── 검증 ──────────────────────────────────────────────────────────

def item_issues(text: str, refs, ev: str, valid_refs: set[int], need_refs: bool = True) -> list[str]:
    issues = []
    t = (text or "").strip()
    if len(t) < MIN_ITEM:
        issues.append("너무 짧음")
    if len(t) > MAX_ITEM:
        issues.append("너무 김")
    issues += [i for i in guard.check(t, ev) if not i.startswith("너무")]
    if need_refs:
        try:
            rs = {int(r) for r in (refs or [])}
        except (TypeError, ValueError):
            rs = set()
        if not rs:
            issues.append("근거 번호 없음")
        elif rs - valid_refs:
            issues.append("없는 근거 번호: " + ", ".join(map(str, sorted(rs - valid_refs))))
    return issues


def _refs(v) -> list[int]:
    try:
        return sorted({int(r) for r in (v or [])})
    except (TypeError, ValueError):
        return []


def _index_direction(ctx: Context) -> str | None:
    """VIX를 뺀 지수가 모두 오르면 '상승', 모두 내리면 '하락', 아니면 None (코드 계산)."""
    if ctx.kind != "stock" or not ctx.market:
        return None
    chg = [r["chg_pct"] for r in ctx.market.get("indices", []) if r.get("id") != "VIX" and r.get("chg_pct") is not None]
    if chg and all(c > 0 for c in chg):
        return "상승"
    if chg and all(c < 0 for c in chg):
        return "하락"
    return None


def _fix_direction(text, ctx: Context):
    """지수가 모두 같은 방향인 주의 '혼조세'·'혼조 마감'을 실제 방향으로 바꾼다.

    1년치 보충 점검(12-15): gemma가 재시도에서도 '혼조세'를 되풀이해 요약 10건이 템플릿으로 바뀜.
    방향은 코드가 계산한 값이라 숫자 원칙과 맞다. 다른 꼴의 '혼조'는 그대로 두어 _direction_issues가 막는다.
    """
    d = _index_direction(ctx)
    if not d or not isinstance(text, str):
        return text
    return text.replace("혼조세", f"{d}세").replace("혼조 마감", f"{d} 마감").replace("혼조로 마감", f"{d}으로 마감")


def _direction_issues(text: str, ctx: Context) -> list[str]:
    """지수가 모두 같은 방향인데 '혼조'라고 쓰면 탈락 (2026-11 보충 점검: 모두 하락·모두 상승 주에 '혼조세')."""
    if ctx.kind != "stock" or not ctx.market or "혼조" not in (text or ""):
        return []
    chg = [r["chg_pct"] for r in ctx.market.get("indices", []) if r.get("id") != "VIX" and r.get("chg_pct") is not None]
    if chg and (all(c > 0 for c in chg) or all(c < 0 for c in chg)):
        return ["지수가 모두 " + ("상승" if chg[0] > 0 else "하락") + "인데 '혼조'"]
    return []


def _match_name(nm, allowed: set[str]):
    """낱말 순서만 다른 이름은 목록 이름으로 ('AI 에이전트' → '에이전트 AI')."""
    if not isinstance(nm, str) or nm in allowed:
        return nm
    key = sorted(nm.lower().replace("·", " ").split())
    return next((a for a in allowed if sorted(a.lower().replace("·", " ").split()) == key), nm)


def validate(raw: dict, ctx: Context, ev: str) -> tuple[dict, list[str]]:
    """통과한 항목만 남긴 결과와 탈락 사유 목록."""
    ok: dict = {}
    dropped: list[str] = []
    valid = ctx.refs
    s = _fix_direction(raw.get("summary"), ctx)
    if isinstance(s, str) and not (iss := item_issues(s, None, ev, valid, need_refs=False) + _direction_issues(s, ctx)):
        ok["summary"] = s.strip()
    else:
        dropped.append(f"summary: {iss if isinstance(s, str) else '없음'}")

    def keep(key, items, name_field=None, allowed=None, text_field="text", title_field=None):
        good = []
        for j, it in enumerate(items if isinstance(items, list) else []):
            if not isinstance(it, dict):
                continue
            nm = _match_name(it.get(name_field), allowed) if name_field and allowed is not None else (
                it.get(name_field) if name_field else None)
            if name_field and allowed is not None and nm not in allowed:
                dropped.append(f"{key}[{j}]: 목록에 없는 이름 {nm!r}")
                continue
            if isinstance(it.get(text_field), str):
                it[text_field] = _fix_direction(it[text_field], ctx)
            iss = item_issues(it.get(text_field, ""), it.get("refs"), ev, valid) + _direction_issues(
                it.get(text_field, ""), ctx)
            if title_field:
                iss += [f"제목 {x}" for x in guard.check(it.get(title_field, "") or "", ev) if not x.startswith("너무")]
                if not (it.get(title_field) or "").strip():
                    iss.append("제목 없음")
            if iss:
                dropped.append(f"{key}[{j}]: {', '.join(iss)}")
                continue
            row = {text_field: it[text_field].strip(), "refs": _refs(it.get("refs"))}
            if name_field:
                row[name_field] = nm
            if title_field:
                row[title_field] = it[title_field].strip()
            good.append(row)
        if good:
            ok[key] = good

    kw_names = {k["keyword"] for k in ctx.keywords if k["n"]} | {e["keyword"] for e in ctx.emerging}
    if ctx.kind == "ai":
        keep("trends", raw.get("trends"), title_field="title")
        keep("keyword_notes", raw.get("keyword_notes"), name_field="keyword", allowed=kw_names, text_field="why")
        keep("sectors", raw.get("sectors"), name_field="name", allowed={n for n, i in ctx.sectors.items() if i})
    else:
        keep("drivers", raw.get("drivers"), title_field="title")
        tick = {r["ticker"] for r in (ctx.market or {}).get("gainers", []) + (ctx.market or {}).get("losers", [])}
        keep("movers", raw.get("movers"), name_field="ticker", allowed=tick)
        keep("sectors", raw.get("sectors"), name_field="name", allowed=set(ctx.sectors))
    keep("next_week", raw.get("next_week"))
    return ok, dropped


# ── 템플릿 (LLM 없음·탈락 시) ─────────────────────────────────────

def template_summary(ctx: Context) -> str:
    top = [k for k in ctx.keywords if k["n"]][:3]
    kw = ", ".join(f"{k['keyword']}({k['n']}건)" for k in top) or "추적 키워드 언급 없음"
    srcs = len({a.source for a in ctx.articles})
    if ctx.kind == "stock" and ctx.market:
        idx = ", ".join(f"{r['name']} {_pct(r['chg_pct'])}" for r in ctx.market["indices"] if r["id"] != "VIX")
        if not ctx.articles:  # 기사 0건 주 — 시세 숫자만 (2026 리허설: '0건(출처 0곳)에서 … 언급 없음입니다' 어색)
            return f"이번 주 주간 등락은 {idx}입니다. 이번 주는 수집된 기사가 없어 시세로 계산한 숫자만 정리했습니다."
        return f"이번 주 주간 등락은 {idx}입니다. 수집 기사 {len(ctx.articles)}건(출처 {srcs}곳)에서 많이 언급된 주제는 {kw}입니다."
    if not ctx.articles:
        return "이번 주는 수집된 기사가 없습니다."
    return f"이번 주 수집 기사 {len(ctx.articles)}건(출처 {srcs}곳)에서 가장 많이 언급된 키워드는 {kw}입니다."


def template_trends(ctx: Context, n: int = 3) -> list[dict]:
    out = []
    for k in [k for k in ctx.keywords if k["n"]][:n]:
        titles = "; ".join(ctx.articles[i].title for i in k["idx"][:3])
        out.append({"title": k["keyword"], "text": f"관련 기사 {k['n']}건: {titles}", "refs": [i + 1 for i in k["idx"][:5]]})
    return out


def template_sectors(ctx: Context) -> list[dict]:
    out = []
    for name, idx in ctx.sectors.items():
        if idx:
            out.append({"name": name, "text": "관련 기사: " + "; ".join(ctx.articles[i].title for i in idx[:3]),
                        "refs": [i + 1 for i in idx[:5]]})
    return out


# ── LLM ───────────────────────────────────────────────────────────

def fake_reply(ctx: Context) -> dict:
    """오프라인(FakeLLM)용 결정적 JSON — 근거의 기사 제목만으로 만든다 (검증 통과)."""
    def t(i):
        return ctx.articles[i].title
    top = [k for k in ctx.keywords if k["n"]]
    lead = (f"이번 주는 {', '.join(k['keyword'] for k in top[:3])} 관련 보도가 이어졌습니다." if top
            else "이번 주는 추적 키워드에 해당하는 보도가 적었습니다.")
    out = {"summary": f"{lead} 주요 기사로 '{t(0)}'가 있습니다." if ctx.articles else "이번 주 수집된 기사가 없습니다.",
           "next_week": []}
    trends = [{"title": k["keyword"], "text": f"'{t(k['idx'][0])}' 등의 보도로 {k['keyword']} 흐름이 이어졌습니다.",
               "refs": [i + 1 for i in k["idx"][:3]]} for k in top[:3]]
    secs = [{"name": n, "text": f"'{t(idx[0])}' 보도가 이 분야의 변화로 소개되었습니다.", "refs": [idx[0] + 1]}
            for n, idx in ctx.sectors.items() if idx]
    if ctx.kind == "ai":
        out |= {"trends": trends, "sectors": secs,
                "keyword_notes": [{"keyword": k["keyword"], "why": f"'{t(k['idx'][0])}' 보도에서 다시 언급되었습니다.",
                                   "refs": [k["idx"][0] + 1]} for k in top[:8]]}
    else:
        out |= {"drivers": trends, "movers": [], "sectors": []}
    return out


def _parse_json(text: str) -> dict:
    s = text.strip()
    if s.startswith("```"):
        s = s.strip("`").split("\n", 1)[-1]
    a, b = s.find("{"), s.rfind("}")
    if a < 0 or b < a:
        raise ValueError("JSON 없음")
    d = json.loads(s[a:b + 1])
    if not isinstance(d, dict):
        raise ValueError("JSON 객체 아님")
    return d


def _good_enough(ok: dict, dropped: list[str], ctx: Context) -> bool:
    """재시도 없이 받아들일 결과: 핵심(요약 + 트렌드/요인)이 있고 탈락이 통과 항목의 절반 이하.
    종목·섹터·다음 주는 기사에 근거가 없으면 비는 게 정상이라 기준에 넣지 않는다."""
    core = {"summary", "trends" if ctx.kind == "ai" else "drivers"}
    kept = sum(len(v) if isinstance(v, list) else 1 for v in ok.values())
    return core <= set(ok) and len(dropped) <= max(2, kept // 2)


def ask_llm(ctx: Context, ev: str, cfg: dict) -> tuple[dict, list[dict], str | None, str | None]:
    """(통과 항목, 시도 기록, 모델, 템플릿 사유)."""
    lc = cfg.get("llm", {})
    client = get_client(lc.get("model", "gemma3:12b"), timeout=lc.get("timeout_s", 300))
    if client is None:
        return {}, [], None, "AI 해설 꺼짐 (PF_AI_BACKEND=off)"
    ok_avail, why = client.available()
    if not ok_avail:
        return {}, [], None, why
    schema = SCHEMA_AI if ctx.kind == "ai" else SCHEMA_STOCK
    user = f"[근거]\n{ev}\n\n{schema}\n\n위 근거만 사용해 JSON 하나로 답하라."
    attempts, best = [], ({}, [])
    temp, rp = lc.get("temperature", 0.2), lc.get("repeat_penalty", 1.1)
    for k in range(2):
        t0 = time.perf_counter()
        try:
            if client.name == "fake":
                raw, secs = fake_reply(ctx), 0.0
            else:
                rep = client.chat(SYSTEM, user, num_predict=lc.get("num_predict", 1800),
                                  temperature=temp, num_ctx=lc.get("num_ctx", 12288),
                                  keep_alive=0, fmt="json", repeat_penalty=rp)
                raw, secs = _parse_json(rep.text), rep.seconds
        except (LLMError, ValueError, json.JSONDecodeError) as e:
            attempts.append({"try": k + 1, "error": f"{type(e).__name__}: {e}"[:300],
                             "seconds": round(time.perf_counter() - t0, 1)})
            if "repeat" in str(e).lower():
                # Ollama가 같은 토큰 반복으로 중단 (2026-11 보충 W45): 반복 억제를 높이고 조금 다르게 다시
                temp, rp = max(temp, 0.5), max(rp or 1.0, 1.2)
                user += "\n\n직전 출력이 같은 말을 되풀이하다 끊겼다. 항목마다 짧게, 같은 문장·번호 나열을 반복하지 말고 JSON 하나만 출력하라."
            else:
                user += "\n\n직전 출력이 올바른 JSON이 아니었다. JSON 하나만 출력하라."
            continue
        ok, dropped = validate(raw, ctx, ev)
        attempts.append({"try": k + 1, "seconds": secs, "kept": sorted(ok), "dropped": dropped[:20]})
        if sum(len(v) if isinstance(v, list) else 1 for v in ok.values()) > sum(
                len(v) if isinstance(v, list) else 1 for v in best[0].values()):
            best = (ok, dropped)
        if _good_enough(ok, dropped, ctx):
            break
        user += "\n\n직전 출력의 문제: " + "; ".join(dropped[:8]) + "\n문제를 고쳐 JSON 전체를 다시 출력하라."
    client.unload()
    return best[0], attempts, client.model, None if best[0] else "검증 통과 항목 없음"


# ── 조립 ──────────────────────────────────────────────────────────

def _sec(type_, title, body, origin="code") -> dict:
    return {"type": type_, "title": title, "body": body, "origin": origin}


def assemble(ctx: Context, llm: dict, model: str | None, attempts: list[dict], why: str | None, ev: str) -> dict:
    used_tpl = []

    def pick(key, fallback):
        if llm.get(key):
            return llm[key], "llm"
        used_tpl.append(key)
        return fallback, "template"

    summary, so = pick("summary", template_summary(ctx))
    secs = [_sec("summary", "한눈에 보기", {"text": summary}, so)]
    heads = [{"ref": i, "title": a.title, "source": a.source, "date": (a.published_at or "")[:10]}
             for i, a in enumerate(ctx.articles[:7], 1)]
    kw_rows = [{"keyword": k["keyword"], "n": k["n"], "refs": [i + 1 for i in k["idx"][:8]]} for k in ctx.keywords]
    notes = {n["keyword"]: n for n in llm.get("keyword_notes", [])}
    for r in kw_rows:
        if r["keyword"] in notes:
            r["why"] = notes[r["keyword"]]["why"]
    kw_body = {"tracked": kw_rows, "emerging": [{"keyword": e["keyword"], "n": e["n"], "sources": e["sources"],
                                                 "refs": [i + 1 for i in e["idx"][:8]]} for e in ctx.emerging]}
    if ctx.kind == "ai":
        trends, to = pick("trends", template_trends(ctx))
        sectors, sco = pick("sectors", template_sectors(ctx))
        nw, no = (llm["next_week"], "llm") if llm.get("next_week") else ([], "template")
        secs += [
            _sec("headlines", "이번 주 빅 뉴스", heads),
            _sec("keywords", "핵심 키워드", kw_body, "llm" if notes else "code"),
            _sec("trends", "주간 빅 트렌드", trends, to),
            _sec("sectors", "산업별 AI 영향", sectors, sco),
            _sec("next_week", "다음 주 주목 포인트", nw, no),
        ]
    else:
        m = ctx.market or {}
        drivers, do = pick("drivers", template_trends(ctx, 4))
        notes_m = {x["ticker"]: x for x in llm.get("movers", [])}
        movers = {k: [{**r, **({"text": notes_m[r["ticker"]]["text"], "refs": notes_m[r["ticker"]]["refs"]}
                                if r["ticker"] in notes_m else {})} for r in m.get(k, [])] for k in ("gainers", "losers")}
        s_notes = {x["name"]: x for x in llm.get("sectors", [])}
        sectors = [{**r, "name": r["name"].replace("└ ", ""),
                    **({"text": s_notes[r["name"].replace("└ ", "")]["text"], "refs": s_notes[r["name"].replace("└ ", "")]["refs"]}
                       if r["name"].replace("└ ", "") in s_notes else {})} for r in m.get("sectors", [])]
        secs += [
            _sec("indices", "이번 주 지수", {"rows": m.get("indices", []), "asof": m.get("asof")}),
            _sec("drivers", "시장을 움직인 핵심 요인", drivers, do),
            _sec("movers", "주목 종목 (커버리지 50종목)", {**movers, "n": m.get("n_tickers", 0)}, "llm" if notes_m else "code"),
            _sec("sectors", "섹터별 흐름", {"rows": sectors, "rank": m.get("sector_rank", [])}, "llm" if s_notes else "code"),
            _sec("next_week", "다음 주 캘린더", {"earnings": ctx.next_earnings, "items": llm.get("next_week", [])},
                 "llm" if llm.get("next_week") else "code"),
            _sec("headlines", "이번 주 주요 기사", heads),
            _sec("keywords", "많이 언급된 주제", kw_body),
        ]
    llm_parts = sum(1 for s in secs if s["origin"] == "llm")
    status = "template" if not llm_parts else ("partial" if used_tpl else "ok")
    return {
        "kind": ctx.kind, "period_start": ctx.start.isoformat(), "period_end": ctx.end.isoformat(),
        "title": f"{ctx.title} · {ctx.start.isoformat()} ~ {ctx.end.isoformat()}",
        "summary": summary, "origin": "batch", "status": status, "model": model, "prompt_version": PROMPT_VERSION,
        "sections": secs,
        "articles": [{**a.as_dict(), "ref": i} for i, a in enumerate(ctx.articles, 1)],
        "keywords": [{"keyword": k["keyword"], "n": k["n"], "tracked": True} for k in ctx.keywords]
                    + [{"keyword": e["keyword"], "n": e["n"], "tracked": False} for e in ctx.emerging],
        "meta": {"feeds": ctx.feeds, "n_collected": ctx.n_collected, "n_used": len(ctx.articles),
                 "attempts": attempts, "template_reason": why, "template_parts": used_tpl,
                 "evidence_chars": len(ev), "notice": NOTICE},
    }


def generate(kind: str, end: date, *, cfg: dict | None = None, source=None, fetcher=None, db_path=None,
             replace: bool = True, extra_meta: dict | None = None) -> dict:
    """리포트 1건 생성·저장. 반환: 요약 정보 (status.json·CLI 출력용)."""
    cfg = cfg or config()
    t0 = time.perf_counter()
    started = datetime.now(timezone.utc).isoformat(timespec="seconds")
    ctx = build_context(kind, end, cfg, source=source, fetcher=fetcher)
    ev = evidence(ctx)
    if not ctx.articles:
        llm, attempts, model, why = {}, [], None, "수집 기사 없음"
    else:
        llm, attempts, model, why = ask_llm(ctx, ev, cfg)
    rep = assemble(ctx, llm, model, attempts, why, ev)
    if extra_meta:
        rep["meta"].update(extra_meta)
    with db.session(db_path) as con:
        rid = db.save_report(con, rep, replace=replace)
        info = {"report_id": rid, "status": rep["status"], "n_articles": len(ctx.articles),
                "feeds_failed": [n for n, f in ctx.feeds.items() if not f["ok"]], "model": model,
                "template_reason": why, "seconds": round(time.perf_counter() - t0, 1)}
        db.log_run(con, kind, started, rid is not None and bool(ctx.articles), info)
    return {"kind": kind, "period": f"{rep['period_start']} ~ {rep['period_end']}", **info}


def regenerate(kind: str, end: date, *, db_path=None, **kw) -> dict:
    """관리 화면 '다시 생성' 처리. 같은 주 기존 리포트는 완전히 지우지 않고 삭제 표시로 옮긴 뒤 새로 만든다.

    새 리포트가 기사 0건이면(RSS는 최근 기사만 주므로 오래된 주에서 흔함) 새 것을 지우고 기존 것을 되살린다
    — 다시 생성이 멀쩡한 리포트를 빈 리포트로 바꾸지 않게. 기존 것은 관리 화면에서 복구할 수도 있다.
    """
    y, w = db.week_of(end)
    with db.session(db_path) as con:
        old = db.live_report(con, kind, y, w)
        if old is not None:
            db.soft_delete(con, old["id"])
    old_id = old["id"] if old is not None else None
    try:
        res = generate(kind, end, db_path=db_path, replace=False, **kw)
    except Exception:
        if old_id:
            with db.session(db_path) as con:
                db.restore(con, old_id)
        raise
    if old_id and not res.get("n_articles"):
        with db.session(db_path) as con:
            if res.get("report_id"):
                db.hard_delete(con, res["report_id"])
            db.restore(con, old_id)
        return {**res, "ok": False, "report_id": old_id, "kept_old": True,
                "error": "수집 기사 없음 — 기존 리포트를 그대로 둠 (RSS는 최근 1~2주 기사만 제공)"}
    return {**res, "ok": res.get("report_id") is not None, "replaced": old_id}


def generate_week(run_day: date | None = None, kinds=("ai", "stock"), **kw) -> dict:
    """주간 배치: 두 리포트 + 오래된 삭제 항목 정리. 하나가 실패해도 다른 것은 진행."""
    cfg = kw.pop("cfg", None) or config()
    run_day = run_day or datetime.now(timezone.utc).date()
    start, end = report_period(run_day, cfg.get("schedule", {}).get("lookback_days", 7))
    out = {"run_day": run_day.isoformat(), "period": f"{start} ~ {end}", "reports": {}}
    for k in kinds:
        try:
            out["reports"][k] = {"ok": True, **generate(k, end, cfg=cfg, **kw)}
        except Exception as e:
            out["reports"][k] = {"ok": False, "error": f"{type(e).__name__}: {e}"}
    try:
        with db.session(kw.get("db_path")) as con:
            out["purged"] = db.purge(con, cfg.get("limits", {}).get("purge_after_days", 30))
    except Exception as e:
        out["purge_error"] = f"{type(e).__name__}: {e}"
    out["ok"] = all(r["ok"] for r in out["reports"].values())
    return out
