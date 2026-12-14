"""주간 동향의 '코드가 계산하는 부분' — LLM은 여기서 나온 숫자·목록을 옮기기만 한다.

  - 추적 키워드 언급 기사 수 (briefing.yaml, 이름 고정 → 월·연 추이 비교 가능)
  - 자동 추출 키워드 (새 모델·회사 이름 등: 두 곳 이상 출처의 제목에 나온 고유명사형 토큰)
  - 산업별 기사 분류 (별칭 일치)
  - 근거 기사 선택 (최근순 + 출처 고르게)
  - 증시: 지수·섹터 ETF·커버리지 종목의 주간 등락 (시세 종가로 계산), 다음 주 실적 일정 (calendar.json)
"""

from __future__ import annotations

import json
import re
from collections import Counter, defaultdict
from datetime import date, timedelta

import pandas as pd

from pf.briefing.collect import Article

_STOP = {
    "The", "A", "An", "And", "Or", "Of", "In", "On", "For", "To", "With", "By", "At", "As", "From", "Is", "Are",
    "Its", "It", "How", "Why", "What", "Who", "New", "Says", "Will", "After", "Into", "Over", "This", "That",
    "Week", "Stocks", "Stock", "Market", "Markets", "AI", "US", "U.S.", "CEO", "Inc", "Corp", "Report", "Here",
    "Your", "Our", "We", "You", "They", "Is", "Be", "Can", "More", "Up", "Down", "Top", "Best", "Day", "Today",
    # 요약·뉴스레터형 제목의 상투어 (2026 리허설에서 '신규 키워드'로 잘못 잡힘)
    "News", "Digest", "Weekly", "Daily", "Roundup", "Recap", "Update", "Updates", "Wrap", "Review", "Insights",
    "Highlights", "Latest", "Last", "Month", "Year", "Weeks", "Stories", "Briefing", "Newsletter",
    # 보충 생성 검색어·지수 이름·헤드라인 동사 (2026-11 점검에서 '신규'로 잘못 잡힘)
    "Artificial", "Intelligence", "Nasdaq", "Dow", "Jones", "Wall", "Street", "S&P", "Index", "Indexes", "Futures",
    "Points", "Shares", "Falls", "Fall", "Rises", "Rise", "Jumps", "Slides", "Slips", "Sinks", "Surges", "Gains",
    "Drops", "Rally", "Rallies", "Rebound", "Rebounds", "Tumbles", "Climbs", "Ends", "Closes", "Open", "Opens",
    "Higher", "Lower", "Fears", "Hit", "Hits", "Weighs", "Lifts", "Sees", "Gets", "Set", "Sets", "Launches", "Launch", "Unveils", "Announces", "Resigns", "Next", "Board", "Super",
    "Big", "First", "Future", "Global", "World", "Why", "Could", "Should", "Amid", "Ahead", "Than", "About",
    "Data", "Center", "Centers", "Model", "Models", "Chips", "Chip", "Computing", "Generative", "Agent", "Build",
    "Building", "Focus", "Buy", "Sell", "Rate", "Rates", "Tech", "Yields", "Yield", "Earnings", "Price", "Prices",
    *(m for m in ("January February March April May June July August September October November December "
                  "Jan Feb Mar Apr Jun Jul Aug Sep Sept Oct Nov Dec Monday Tuesday Wednesday Thursday Friday "
                  "Saturday Sunday").split()),
}
_TOKEN = re.compile(r"\b(?:[A-Z][a-zA-Z0-9]+(?:[-.][A-Za-z0-9]+)*|[a-z]+[A-Z][A-Za-z0-9]*|[A-Za-z]+-?\d[\w.]*)\b")


def _text(a: Article) -> str:
    return f" {a.title} {a.summary} ".lower()


def count_keywords(articles: list[Article], keywords: dict[str, list[str]]) -> list[dict]:
    """키워드별 언급 기사 수 (기사당 1회). 0건도 남긴다 — 추이에서 '없음'도 정보."""
    out = []
    for name, aliases in keywords.items():
        al = [x.lower() for x in aliases]
        refs = [i for i, a in enumerate(articles) if any(x in _text(a) for x in al)]
        out.append({"keyword": name, "n": len(refs), "tracked": True, "idx": refs})
    return sorted(out, key=lambda k: (-k["n"], k["keyword"]))


def emerging_terms(articles: list[Article], tracked: dict[str, list[str]], top: int = 8, min_sources: int = 2) -> list[dict]:
    """제목에 나온 고유명사형 토큰 중 서로 다른 출처 min_sources곳 이상에 나온 것."""
    known = {x.strip().lower() for al in tracked.values() for x in al} | {k.lower() for k in tracked}
    by_term: dict[str, set] = defaultdict(set)
    idx: dict[str, list] = defaultdict(list)
    for i, a in enumerate(articles):
        for t in dict.fromkeys(_TOKEN.findall(a.title)):
            if t in _STOP or t.lower() in known or len(t) < 3:
                continue
            by_term[t].add(a.source)
            idx[t].append(i)
    rows = [{"keyword": t, "n": len(idx[t]), "tracked": False, "idx": idx[t], "sources": len(s)}
            for t, s in by_term.items() if len(s) >= min_sources]
    return sorted(rows, key=lambda r: (-r["n"], -r["sources"], r["keyword"]))[:top]


def tag_sectors(articles: list[Article], sectors: dict[str, list[str]]) -> dict[str, list[int]]:
    return {name: [i for i, a in enumerate(articles) if any(x.lower() in _text(a) for x in al)]
            for name, al in sectors.items()}


def select_articles(articles: list[Article], max_n: int = 40,
                    keywords: dict[str, list[str]] | None = None) -> list[Article]:
    """근거 기사 고르기: 날짜를 번갈아(한 요일 쏠림 방지) · 추적 키워드에 걸린 기사 먼저 · 한 출처 몰림 제한.

    최근순만 쓰면 기사가 많은 주(보충 생성의 검색 결과)는 마지막 날 기사로만 채워진다 (2026-11 점검).
    """
    al = [[x.lower() for x in v] for v in (keywords or {}).values()]

    def score(a: Article) -> int:
        t = _text(a)
        return sum(any(x in t for x in g) for g in al)

    scored = [(score(a), a) for a in articles]
    tiers = [[a for s, a in scored if s > 0], [a for s, a in scored if s == 0]] if al else [articles]
    n_src = len({a.source for a in articles}) or 1
    cap = max(2, -(-max_n // n_src))
    out: list[Article] = []
    used: dict[str, int] = defaultdict(int)
    sc = {id(a): s for s, a in scored}
    for tier in tiers:
        by_day: dict[str, list[Article]] = defaultdict(list)
        for a in sorted(tier, key=lambda a: (sc.get(id(a), 0), a.published_at or ""), reverse=True):
            by_day[(a.published_at or "")[:10]].append(a)
        days = [by_day[d] for d in sorted(by_day, reverse=True)]
        while len(out) < max_n and any(days):
            added = False
            for q in days:
                if len(out) >= max_n:
                    break
                j = next((k for k, a in enumerate(q) if used[a.source] < cap), None)
                if j is None:
                    continue
                a = q.pop(j)
                out.append(a)
                used[a.source] += 1
                added = True
            if not added:
                cap += 1  # 남은 기사가 모두 상한에 걸린 출처뿐이면 조금 푼다
    return sorted(out, key=lambda a: a.published_at or "", reverse=True)


# ── 증시 수치 ─────────────────────────────────────────────────────

def weekly_change(s: pd.Series, start: date, end: date) -> dict | None:
    """기간 마지막 거래일 종가 vs 기간 시작 직전 거래일 종가."""
    s = s.dropna()
    if s.empty:
        return None
    idx = s.index.tz_localize(None) if getattr(s.index, "tz", None) is not None else s.index
    s = pd.Series(s.values, index=pd.DatetimeIndex(idx).normalize())
    cur = s[s.index <= pd.Timestamp(end)]
    prev = s[s.index < pd.Timestamp(start)]
    if cur.empty or prev.empty or cur.index[-1] < pd.Timestamp(start):
        return None
    last, base = float(cur.iloc[-1]), float(prev.iloc[-1])
    return {"last": round(last, 2), "chg_pct": round((last / base - 1) * 100, 2), "chg": round(last - base, 2),
            "date": cur.index[-1].date().isoformat()}


def market_numbers(prices: pd.DataFrame, start: date, end: date, indices: list[dict], sectors: list[dict],
                   tickers: list[str], movers: int = 5) -> dict:
    def rows(items):
        out = []
        for it in items:
            w = weekly_change(prices[it["symbol"]], start, end) if it["symbol"] in prices else None
            out.append({"id": it["id"], "name": it["name"], "symbol": it["symbol"], **(w or {"chg_pct": None})})
        return out

    tick = []
    for t in tickers:
        if t in prices and (w := weekly_change(prices[t], start, end)):
            tick.append({"ticker": t, **w})
    tick.sort(key=lambda r: r["chg_pct"], reverse=True)
    sec = rows(sectors)
    ranked = sorted([r for r in sec if r["chg_pct"] is not None], key=lambda r: r["chg_pct"], reverse=True)
    return {
        "indices": rows(indices),
        "sectors": sec,
        "sector_rank": [r["id"] for r in ranked],
        # 오른 종목만 '상승 상위', 내린 종목만 '하락 상위' — 모두 오른 주에 +0.04%가 '하락 상위'로 나오던 문제 (2026 리허설)
        "gainers": [r for r in tick if r["chg_pct"] > 0][:movers],
        "losers": [r for r in reversed(tick) if r["chg_pct"] < 0][:movers],
        "n_tickers": len(tick),
        "asof": max((r["date"] for r in tick + sec if r.get("date")), default=None),
    }


def next_week_earnings(calendar: dict | None, end: date, days: int = 7) -> list[dict]:
    if not calendar:
        return []
    lo, hi = end, end + timedelta(days=days)
    seen, out = set(), []
    for g in calendar.get("groups", []):
        for e in g.get("events", []):
            d = date.fromisoformat(e["date"])
            if lo < d <= hi and e["ticker"] not in seen:
                seen.add(e["ticker"])
                out.append({"ticker": e["ticker"], "date": e["date"], "timing": e.get("timing"), "group": g["name"]})
    return sorted(out, key=lambda e: (e["date"], e["ticker"]))


def load_calendar() -> dict | None:
    from pf.publish.group import CALENDAR_PATH

    return json.loads(CALENDAR_PATH.read_text(encoding="utf-8")) if CALENDAR_PATH.exists() else None


def source_counts(articles: list[Article]) -> list[dict]:
    return [{"source": s, "n": n} for s, n in Counter(a.source for a in articles).most_common()]
