"""공개 RSS·Atom 수집 (새 의존성 없음: urllib + xml.etree).

- 피드 하나가 실패해도 나머지로 진행하고 실패 사유를 남긴다.
- 기간(lookback_days) 밖 기사는 버린다. 발행 시각이 없는 항목은 수집 시각으로 본다.
- URL 정규화(추적 파라미터 제거)로 같은 기사를 한 번만 센다.
- PF_OFFLINE=1이면 합성 기사(결정적)를 돌려준다 — 네트워크 없이 배치·화면·테스트가 돈다.
"""

from __future__ import annotations

import html
import random
import re
import urllib.error
import urllib.request
import xml.etree.ElementTree as ET
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta, timezone
from email.utils import parsedate_to_datetime
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit

from pf.settings import offline

UA = "Mozilla/5.0 (compatible; market-briefing/1.0; personal dashboard)"
_TAG = re.compile(r"<[^>]+>")
_WS = re.compile(r"\s+")
_TRACKING = re.compile(r"^(utm_|fbclid|gclid|mc_|ref$|cmpid|src$|guccounter)")


@dataclass
class Article:
    url: str
    title: str
    source: str
    published_at: str | None      # ISO 8601 UTC
    summary: str = ""

    def as_dict(self) -> dict:
        return {"url": self.url, "title": self.title, "source": self.source,
                "published_at": self.published_at, "summary": self.summary}


@dataclass
class FeedResult:
    articles: list[Article] = field(default_factory=list)
    feeds: dict[str, dict] = field(default_factory=dict)   # 피드 이름 → {ok, n, error}


def clean_text(s: str | None, limit: int | None = None) -> str:
    s = _WS.sub(" ", _TAG.sub(" ", html.unescape(s or ""))).strip()
    if limit and len(s) > limit:
        s = s[: limit - 1].rsplit(" ", 1)[0] + "…"
    return s


def norm_url(url: str) -> str:
    p = urlsplit(url.strip())
    q = [(k, v) for k, v in parse_qsl(p.query, keep_blank_values=True) if not _TRACKING.match(k.lower())]
    return urlunsplit((p.scheme.lower(), p.netloc.lower(), p.path.rstrip("/") or "/", urlencode(q), ""))


def parse_date(s: str | None) -> datetime | None:
    if not s:
        return None
    s = s.strip()
    try:
        d = parsedate_to_datetime(s)
    except (TypeError, ValueError, IndexError):
        try:
            d = datetime.fromisoformat(s.replace("Z", "+00:00"))
        except ValueError:
            return None
    if d.tzinfo is None:
        d = d.replace(tzinfo=timezone.utc)
    return d.astimezone(timezone.utc)


def _local(tag: str) -> str:
    return tag.rsplit("}", 1)[-1].lower()


def _child(el, *names):
    for c in el:
        if _local(c.tag) in names:
            return c
    return None


def parse_feed(xml_bytes: bytes, source: str, summary_chars: int = 280) -> list[Article]:
    """RSS 2.0 / Atom / RDF 항목 → Article. 링크·제목이 없는 항목은 건너뛴다."""
    root = ET.fromstring(xml_bytes)
    items = [el for el in root.iter() if _local(el.tag) in ("item", "entry")]
    out = []
    for it in items:
        t = _child(it, "title")
        title = clean_text(t.text if t is not None else "")
        link = ""
        for c in it:
            if _local(c.tag) == "link":
                href = c.get("href")
                if href and c.get("rel", "alternate") == "alternate":
                    link = href
                    break
                if c.text and c.text.strip():
                    link = c.text.strip()
                    break
        if not link:
            g = _child(it, "guid", "id")
            if g is not None and (g.text or "").startswith("http"):
                link = g.text.strip()
        if not title or not link:
            continue
        d = None
        for name in ("pubdate", "published", "updated", "date", "issued"):
            c = _child(it, name)
            if c is not None and (d := parse_date(c.text)):
                break
        desc = _child(it, "description", "summary", "content", "encoded")
        summ = clean_text(desc.text if desc is not None else "", summary_chars)
        src = source
        s_el = _child(it, "source")  # Google News 검색 RSS: <source>Reuters</source>, 제목 끝 ' - Reuters'
        if s_el is not None and (s_el.text or "").strip():
            src = clean_text(s_el.text)
            if title.endswith(f" - {src}"):
                title = title[: -len(src) - 3].strip()
            if summ.startswith(title):  # 설명이 '제목 + 출처'뿐이면 요약으로 쓰지 않는다
                summ = summ[len(title):].strip()
            if summ in ("", src):
                summ = ""
        out.append(Article(norm_url(link), title, src, d.isoformat(timespec="seconds") if d else None, summ))
    return out


def fetch(url: str, timeout: float = 15) -> bytes:
    req = urllib.request.Request(url, headers={"User-Agent": UA, "Accept": "application/rss+xml, application/xml, text/xml, */*"})
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return r.read()


def collect(feeds: list[dict], start: datetime, end: datetime, *, summary_chars: int = 280,
            timeout: float = 15, fetcher=fetch) -> FeedResult:
    """기간 [start, end] 기사. 같은 URL·같은 제목은 하나만."""
    res = FeedResult()
    seen_url, seen_title = set(), set()
    now = datetime.now(timezone.utc)
    for f in feeds:
        name = f["name"]
        try:
            arts = parse_feed(fetcher(f["url"], timeout), name, summary_chars)
        except (urllib.error.URLError, TimeoutError, OSError, ET.ParseError, ValueError) as e:
            res.feeds[name] = {"ok": False, "n": 0, "error": f"{type(e).__name__}: {getattr(e, 'reason', e)}"[:200]}
            continue
        n = 0
        for a in arts:
            d = parse_date(a.published_at) or now
            if not (start <= d <= end):
                continue
            tkey = re.sub(r"\W+", "", a.title.lower())
            if a.url in seen_url or tkey in seen_title:
                continue
            seen_url.add(a.url)
            seen_title.add(tkey)
            a.published_at = d.isoformat(timespec="seconds")
            res.articles.append(a)
            n += 1
        res.feeds[name] = {"ok": True, "n": n, "error": None}
    res.articles.sort(key=lambda a: a.published_at or "", reverse=True)
    return res


# ── 오프라인 합성 기사 ─────────────────────────────────────────────

_SYN = {
    "ai": [
        ("Agentic AI tools move into enterprise workflows", "Companies report pilots of AI agents that plan and use tools; adoption in finance and logistics grows."),
        ("Open-weight model release narrows gap with closed models", "A new open-source model posts strong reasoning results; inference cost falls with quantization."),
        ("Model Context Protocol adoption expands across vendors", "More AI providers support MCP servers for connecting data sources and tools."),
        ("Nvidia unveils data center GPU roadmap", "New chip architecture targets inference; data center power demand rises."),
        ("Hospital network deploys clinical AI assistant", "Medical staff use an AI assistant for documentation; safety review continues."),
        ("Regulators publish draft AI act guidance", "The draft covers transparency duties and copyright questions for model training."),
        ("Humanoid robot startup raises funding for factory trials", "Robots will be tested in manufacturing and logistics sites."),
        ("Schools pilot AI tutoring under new education policy", "Students use AI tutors; teachers report mixed results."),
        ("Bank launches AI fraud detection platform", "The fintech unit applies multimodal models to trading surveillance."),
        ("Railway operator tests AI for infrastructure maintenance", "Public sector infrastructure teams use AI to predict faults."),
        ("Video generation model adds voice and multimodal editing", "The multimodal model creates clips with synchronized voice."),
        ("Security researchers report new jailbreak technique", "AI safety teams patch alignment gaps in deployed agents."),
    ],
    "stock": [
        ("Stocks end week mixed as Fed signals patience on rate cuts", "Treasury yields edged up after FOMC minutes; Powell comments weighed on rate-sensitive shares."),
        ("Nvidia and Microsoft lead tech after AI spending update", "Big tech earnings guidance lifted the Nasdaq; AI spending plans remain high."),
        ("Inflation data comes in line, CPI steady", "The CPI report showed stable core inflation; bond markets rallied briefly."),
        ("Oil slips as OPEC output rises", "Crude prices fell; energy stocks lagged the broader market."),
        ("Jobs report shows payroll growth slowing", "Unemployment ticked up; labor market cooling supports rate cut bets."),
        ("Bank earnings beat estimates on trading revenue", "Quarterly results from large banks topped forecasts."),
        ("Tariff headlines weigh on industrial shares", "New export control and tariff talk hit trade-exposed companies."),
        ("Merger talks lift software shares", "A reported acquisition offer boosted the sector; IPO pipeline also busy."),
        ("High yield credit spreads tighten", "Corporate bond demand stays firm as investors seek yield."),
        ("Geopolitical tension lifts gold, weighs on airlines", "Conflict headlines raised safe-haven demand."),
    ],
}


def synthetic(kind: str, start: datetime, end: datetime, n: int | None = None) -> FeedResult:
    rng = random.Random(f"{kind}-{start.date()}")
    items = _SYN[kind][: n or len(_SYN[kind])]
    span = max((end - start).total_seconds(), 1)
    res = FeedResult()
    for i, (title, summ) in enumerate(items):
        d = start + timedelta(seconds=span * (i + 1) / (len(items) + 1))
        src = f"Synthetic {['Wire', 'Daily', 'Review'][i % 3]}"
        res.articles.append(Article(f"https://example.com/{kind}/{start.date()}/{i}", title, src,
                                    d.isoformat(timespec="seconds"), summ))
    rng.shuffle(res.articles)
    res.articles.sort(key=lambda a: a.published_at, reverse=True)
    res.feeds["synthetic"] = {"ok": True, "n": len(res.articles), "error": None}
    return res


def gather(kind: str, cfg: dict, start: datetime, end: datetime, fetcher=None) -> FeedResult:
    if offline() and fetcher is None:
        return synthetic(kind, start, end)
    lim = cfg.get("limits", {})
    return collect(cfg["kinds"][kind]["feeds"], start, end, summary_chars=lim.get("summary_chars", 280),
                   timeout=lim.get("feed_timeout_s", 15), fetcher=fetcher or fetch)


def period(end_day: date, lookback_days: int = 7) -> tuple[datetime, datetime]:
    """[end_day − (lookback−1)일 00:00, end_day 23:59:59] UTC."""
    s = datetime.combine(end_day - timedelta(days=lookback_days - 1), datetime.min.time(), timezone.utc)
    e = datetime.combine(end_day, datetime.max.time().replace(microsecond=0), timezone.utc)
    return s, e
