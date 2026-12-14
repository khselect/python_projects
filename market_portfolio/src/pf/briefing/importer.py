"""과거 리포트 이관 — 스킬이 만든 HTML 슬라이드·DOCX·MD를 DB로 옮긴다 (한 번, 또는 전환 기간 동안 반복).

  python -m pf.jobs.run briefing-import <폴더 또는 파일> [--replace] [--dry-run]

- 종류: 파일 이름(ai-trends / stock-trends / AI_트렌드 / 증시) → 없으면 본문 단어로 판단
- 기간: 본문의 'YYYY년 M월 … (M.D – M.D)' → 파일 이름의 YYYY-MM-DD(작성일, 그날까지 7일) → 본문 '작성일: YYYY.MM.DD'
- 본문은 제목(h1~h3·슬라이드 머리) 단위 섹션(type=text)으로, 링크는 기사(articles)로 저장
- 키워드 수는 '추적 키워드가 나온 단락 수' (배치 리포트는 기사 수) — meta.keyword_basis로 구분
- 원본 파일은 data/briefing/imports/에 복사해 두고 화면에서 '원본 보기'로 연다
- 같은 주차·종류에 이미 리포트가 있으면 건너뛴다 (--replace면 바꾼다)
새 의존성 없음: html.parser, zipfile+xml.etree.
"""

from __future__ import annotations

import re
import shutil
import xml.etree.ElementTree as ET
import zipfile
from dataclasses import dataclass, field
from datetime import date, timedelta
from html.parser import HTMLParser
from pathlib import Path
from urllib.parse import urlsplit

from pf.briefing import analyze, db
from pf.briefing.collect import Article, clean_text, norm_url
from pf.config import load_briefing
from pf.settings import DATA_DIR

IMPORT_DIR = DATA_DIR / "briefing" / "imports"
SUFFIXES = {".html", ".htm", ".docx", ".md", ".txt"}
_HEAD = {"h1", "h2", "h3"}
_BLOCK = {"p", "div", "li", "section", "article", "tr", "br", "h1", "h2", "h3", "h4", "h5", "h6", "td", "th", "blockquote"}


@dataclass
class Doc:
    blocks: list[tuple[str, str]] = field(default_factory=list)   # (kind: head|text, 내용)
    links: list[tuple[str, str]] = field(default_factory=list)    # (url, 링크 글자)
    title: str = ""


class _HTML(HTMLParser):
    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.doc = Doc()
        self.buf: list[str] = []
        self.skip = 0
        self.head = None
        self.href = None
        self.atext: list[str] = []
        self.in_title = False

    def _flush(self, kind="text"):
        t = clean_text(" ".join(self.buf))
        self.buf = []
        if t:
            self.doc.blocks.append((kind, t))

    def handle_starttag(self, tag, attrs):
        if tag in ("script", "style", "noscript", "svg"):
            self.skip += 1
            return
        if tag == "title":
            self.in_title = True
        if tag in _BLOCK:
            self._flush()
        if tag in _HEAD:
            self.head = tag
        if tag == "a":
            self.href = dict(attrs).get("href")
            self.atext = []

    def handle_endtag(self, tag):
        if tag in ("script", "style", "noscript", "svg"):
            self.skip = max(0, self.skip - 1)
            return
        if tag == "title":
            self.in_title = False
        if tag == "a" and self.href:
            self.doc.links.append((self.href, clean_text(" ".join(self.atext))))
            self.href = None
        if tag in _HEAD and self.head == tag:
            self._flush("head")
            self.head = None
        elif tag in _BLOCK:
            self._flush()

    def handle_data(self, data):
        if self.skip:
            return
        if self.in_title:
            self.doc.title += data
            return
        self.buf.append(data)
        if self.href:
            self.atext.append(data)


def read_html(text: str) -> Doc:
    p = _HTML()
    p.feed(text)
    p._flush()
    p.doc.title = clean_text(p.doc.title)
    return p.doc


_W = "{http://schemas.openxmlformats.org/wordprocessingml/2006/main}"
_R = "{http://schemas.openxmlformats.org/officeDocument/2006/relationships}"


def read_docx(path: Path) -> Doc:
    doc = Doc()
    with zipfile.ZipFile(path) as z:
        body = ET.fromstring(z.read("word/document.xml"))
        rels = {}
        if "word/_rels/document.xml.rels" in z.namelist():
            for r in ET.fromstring(z.read("word/_rels/document.xml.rels")):
                rels[r.get("Id")] = r.get("Target")
    def para(p) -> None:
        style = p.find(f"{_W}pPr/{_W}pStyle")
        sv = (style.get(f"{_W}val") or "").lower() if style is not None else ""
        text = clean_text("".join(t.text or "" for t in p.iter(f"{_W}t")))
        if text:
            doc.blocks.append(("head" if ("heading" in sv or "title" in sv or sv.startswith("제목")) else "text", text))

    def links(el) -> None:
        for h in el.iter(f"{_W}hyperlink"):
            rid = h.get(f"{_R}id")
            if rid in rels:
                doc.links.append((rels[rid], clean_text("".join(t.text or "" for t in h.iter(f"{_W}t")))))

    root = body.find(f"{_W}body")
    for el in (root if root is not None else body):
        if el.tag == f"{_W}p":
            links(el)
            para(el)
        elif el.tag == f"{_W}tbl":  # 표는 행 하나를 한 단락으로 (칸마다 단락이 되면 키워드 표가 수십 줄로 흩어진다)
            links(el)
            for tr in el.iter(f"{_W}tr"):
                cells = [clean_text(" ".join("".join(t.text or "" for t in p.iter(f"{_W}t")) for p in tc.iter(f"{_W}p")))
                         for tc in tr.iter(f"{_W}tc")]
                cells = [c for c in cells if c]
                if cells:
                    doc.blocks.append(("text", " · ".join(cells)))
    for _, t in doc.blocks:
        for u in re.findall(r"https?://[^\s<>()\[\]]+", t):
            doc.links.append((u.rstrip(".,"), ""))
    return doc


def read_markdown(text: str) -> Doc:
    doc = Doc()
    for line in text.splitlines():
        s = line.strip()
        if not s:
            continue
        if m := re.match(r"^#{1,3}\s+(.*)", s):
            doc.blocks.append(("head", clean_text(m.group(1))))
        else:
            doc.blocks.append(("text", clean_text(re.sub(r"\[([^\]]*)\]\((https?://[^)]+)\)", r"\1", s))))
        for t, u in re.findall(r"\[([^\]]*)\]\((https?://[^)]+)\)", s):
            doc.links.append((u, t))
        for u in re.findall(r"(?<!\()https?://[^\s<>()\[\]]+", s):
            doc.links.append((u.rstrip(".,"), ""))
    return doc


def read_any(path: Path) -> Doc:
    suf = path.suffix.lower()
    if suf == ".docx":
        return read_docx(path)
    text = path.read_text(encoding="utf-8", errors="replace")
    return read_html(text) if suf in (".html", ".htm") else read_markdown(text)


# ── 판단 ──────────────────────────────────────────────────────────

def detect_kind(name: str, text: str) -> str | None:
    n = name.lower()
    if "stock" in n or "증시" in n or "nasdaq" in n:
        return "stock"
    if "ai-trend" in n or "ai_trend" in n or "ai_트렌드" in n or "ai-트렌드" in n:
        return "ai"
    t = text[:4000]
    stock = sum(t.count(w) for w in ("나스닥", "다우", "NASDAQ", "Dow", "S&P", "증시", "종목"))
    ai = sum(t.count(w) for w in ("AI", "인공지능", "LLM", "모델", "에이전트"))
    if max(stock, ai) == 0:
        return None
    return "stock" if stock >= ai * 0.6 else "ai"


_FN_DATE = re.compile(r"(20\d\d)[-_.]?(\d\d)[-_.]?(\d\d)")
_KR_RANGE = re.compile(r"(20\d\d)\s*년[^()\n]{0,20}\(\s*(\d{1,2})\.(\d{1,2})\s*[–\-~]\s*(\d{1,2})\.(\d{1,2})\s*\)")
_WRITTEN = re.compile(r"작성일\s*[:：]?\s*(20\d\d)[.\-/](\d{1,2})[.\-/](\d{1,2})")


def detect_period(name: str, text: str) -> tuple[date, date] | None:
    if m := _KR_RANGE.search(text):
        y, m1, d1, m2, d2 = map(int, m.groups())
        try:
            s, e = date(y, m1, d1), date(y if m2 >= m1 else y + 1, m2, d2)
            if 0 <= (e - s).days <= 10:
                return s, e
        except ValueError:
            pass
    for rx, src in ((_FN_DATE, name), (_WRITTEN, text)):
        if m := rx.search(src):
            try:
                e = date(*map(int, m.groups()))
                return e - timedelta(days=6), e
            except ValueError:
                continue
    return None


def _sections(doc: Doc) -> list[dict]:
    secs, cur_t, cur = [], "본문", []
    for kind, t in doc.blocks:
        if kind == "head":
            if cur:
                secs.append({"type": "text", "title": cur_t, "body": {"paragraphs": cur}, "origin": "import"})
            cur_t, cur = t[:120], []
        elif not cur or cur[-1] != t:
            cur.append(t)
    if cur:
        secs.append({"type": "text", "title": cur_t, "body": {"paragraphs": cur}, "origin": "import"})
    return secs


def _summary(doc: Doc) -> str:
    texts = [t for k, t in doc.blocks if k == "text"]
    for i, (k, t) in enumerate(doc.blocks):
        if re.search(r"summary|요약|한눈에|핵심 메시지", t, re.I) and k == "head":
            for k2, t2 in doc.blocks[i + 1:]:
                if k2 == "text" and len(t2) >= 60:
                    return t2[:500]
    return next((t[:500] for t in texts if len(t) >= 80), texts[0][:500] if texts else "")


def _articles(doc: Doc) -> list[dict]:
    """같은 URL이 여러 번 나오면 URL 문자열이 아닌 링크 글자(예: 참고 출처 목록의 'CNBC – …')를 제목으로."""
    by_url: dict[str, dict] = {}
    for url, text in doc.links:
        if not url.startswith("http") or "fonts.googleapis" in url or "drive.google.com" in url:
            continue
        u = norm_url(url)
        good = text if text and not text.startswith("http") else ""
        if u in by_url:
            if good and by_url[u]["title"] == by_url[u]["_fallback"]:
                by_url[u]["title"] = good
            continue
        host = urlsplit(u).netloc.removeprefix("www.")
        by_url[u] = {"url": u, "title": good or host, "_fallback": host, "source": host,
                     "published_at": None, "summary": "", "ref": len(by_url) + 1}
    return [{k: v for k, v in a.items() if k != "_fallback"} for a in by_url.values()]


def build_report(path: Path, cfg: dict | None = None) -> tuple[dict | None, str]:
    """(리포트, 사유). 리포트가 None이면 사유에 왜 건너뛰었는지."""
    cfg = cfg or load_briefing()
    doc = read_any(path)
    full = "\n".join(t for _, t in doc.blocks)
    if len(full) < 200:
        return None, "본문이 너무 짧음"
    kind = detect_kind(path.name, full)
    if kind is None:
        return None, "종류 판단 불가 (파일 이름에 ai-trends 또는 stock-trends를 넣어 주세요)"
    per = detect_period(path.name, full)
    if per is None:
        return None, "기간 판단 불가 (파일 이름에 YYYY-MM-DD를 넣어 주세요)"
    secs = _sections(doc)
    paras = [Article("", t, "", None) for k, t in doc.blocks if k == "text"]
    kws = analyze.count_keywords(paras, cfg["kinds"][kind].get("keywords", {}))
    title = f"{cfg['kinds'][kind]['title']} · {per[0].isoformat()} ~ {per[1].isoformat()}"
    return {
        "kind": kind, "period_start": per[0].isoformat(), "period_end": per[1].isoformat(),
        "title": title, "summary": _summary(doc), "origin": "import", "status": "imported",
        "model": None, "prompt_version": None, "source_file": path.name,
        "sections": [{"type": "summary", "title": "한눈에 보기", "body": {"text": _summary(doc)}, "origin": "import"}] + secs,
        "articles": _articles(doc),
        "keywords": [{"keyword": k["keyword"], "n": k["n"], "tracked": True} for k in kws],
        "meta": {"keyword_basis": "단락 수 (이관 자료)", "original_title": doc.title, "n_paragraphs": len(paras)},
    }, "ok"


def run_import(target: Path, *, replace: bool = False, dry_run: bool = False, db_path=None) -> list[dict]:
    target = Path(target)
    files = sorted(p for p in (target.rglob("*") if target.is_dir() else [target])
                   if p.is_file() and p.suffix.lower() in SUFFIXES and not p.name.startswith(("._", "~$")))
    cfg = load_briefing()
    out = []
    for p in files:
        try:
            rep, why = build_report(p, cfg)
        except Exception as e:
            out.append({"file": p.name, "result": "실패", "why": f"{type(e).__name__}: {e}"[:200]})
            continue
        if rep is None:
            out.append({"file": p.name, "result": "건너뜀", "why": why})
            continue
        row = {"file": p.name, "kind": rep["kind"], "period": f"{rep['period_start']} ~ {rep['period_end']}",
               "sections": len(rep["sections"]), "links": len(rep["articles"])}
        if dry_run:
            out.append({**row, "result": "확인만"})
            continue
        with db.session(db_path) as con:
            rid = db.save_report(con, rep, replace=replace)
        if rid is None:
            out.append({**row, "result": "건너뜀", "why": "같은 주차 리포트 있음 (--replace로 교체)"})
            continue
        IMPORT_DIR.mkdir(parents=True, exist_ok=True)
        shutil.copy2(p, IMPORT_DIR / f"{rid}_{p.name}")
        out.append({**row, "result": "저장", "report_id": rid})
    return out


INBOX_DIR = DATA_DIR / "briefing" / "inbox"


def import_uploads(files: list[tuple[str, bytes]], *, replace: bool = False, dry_run: bool = False,
                   db_path=None, inbox: Path | None = None) -> list[dict]:
    """관리 화면 업로드 → data/briefing/inbox/<시각>/ 에 저장 → run_import. 파일 이름은 경로를 떼고 쓴다."""
    from datetime import datetime

    d = Path(inbox or INBOX_DIR) / datetime.now().strftime("%Y%m%d-%H%M%S-%f")
    d.mkdir(parents=True, exist_ok=True)
    for name, data in files:
        safe = Path(name).name.replace("/", "_").replace("\\", "_") or "upload"
        if Path(safe).suffix.lower() in SUFFIXES:
            (d / safe).write_bytes(data)
    out = run_import(d, replace=replace, dry_run=dry_run, db_path=db_path)
    if dry_run:
        shutil.rmtree(d, ignore_errors=True)
    return out
