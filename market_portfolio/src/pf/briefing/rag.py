"""F22 5단계 — 주간 리포트 RAG (같은 briefing.db 안, 로컬만).

색인: 리포트 → 청크(한눈에 보기·트렌드/요인·산업·지수·종목·키워드·다음 주·이관 단락·인용 기사) →
      임베딩(Ollama bge-m3, 오프라인·테스트는 HashEmbedder) → chunks / chunk_vecs 표.
      색인은 배치 컨테이너가 한다(스케줄러가 1분마다 `index_pending`) — 생성·다시 생성·이관 모두 같은 길.
검색: 질문 1회 임베딩(질문할 때만, 화면 조회 시 0회) → 코사인(NumPy, 전부 메모리) + 낱말 겹침 점수 →
      정규화해 더한다(벡터 가중치: bge-m3 1.0, 해시 0.3). 임베딩 모델이 없거나 꺼져 있으면 낱말 점수만으로 동작한다.
저장 규모: 주 2건 × 청크 ~30 → 해마다 ~3천 청크(1024차원 float32 ≈ 12MB). 2만 청크까지는 전수 비교가
      수 ms라 벡터 확장(sqlite-vec)을 쓰지 않는다 — 도커 이미지에 네이티브 확장을 더하지 않기 위해 (PLAN v0.31).
숫자: 청크는 리포트에 저장된 값(코드 계산·검증 통과 문장·기사 원문)만 담는다. LLM이 만든 숫자는 없다.
"""

from __future__ import annotations

import hashlib
import json
import math
import os
import re
import urllib.error
import urllib.request
from dataclasses import dataclass
from pathlib import Path

import numpy as np

from pf.briefing import db

KIND_LABEL = {"ai": "AI 트렌드", "stock": "증시"}
MAX_CHUNK = 600
_TOKEN = re.compile(r"[0-9A-Za-z가-힣][0-9A-Za-z가-힣.+\-]*")
_PARTICLES = ("에서는", "에서", "으로는", "으로", "에게", "까지", "부터", "보다", "처럼", "이라는", "라는", "이었", "였", "은", "는",
              "이", "가", "을", "를", "의", "에", "와", "과", "도", "로", "만")


def rag_config() -> dict:
    from pf.config import load_briefing

    d = {"embed_model": "bge-m3", "top_k": 6, "max_chars": 1600, "keep_alive": "5m", "timeout_s": 60, "batch": 32,
         "per_report": 2}
    return {**d, **(load_briefing().get("rag") or {})}


# ── 임베딩 ───────────────────────────────────────────────────────

class EmbedError(RuntimeError):
    pass


class OllamaEmbedder:
    """Ollama /api/embed (bge-m3: 다국어, 1024차원, 한국어·영어 기사 함께)."""

    weight = 1.0

    def __init__(self, model: str, host: str | None = None, timeout: float = 60, keep_alive: str = "5m"):
        self.model = model
        self.name = f"ollama:{model}"
        self.host = (host or os.environ.get("OLLAMA_HOST") or "http://host.docker.internal:11434").rstrip("/")
        self.timeout, self.keep_alive = timeout, keep_alive

    def available(self) -> tuple[bool, str]:
        try:
            with urllib.request.urlopen(self.host + "/api/tags", timeout=5) as r:
                names = {m["name"] for m in json.loads(r.read()).get("models", [])}
        except Exception as e:
            return False, f"Ollama 연결 실패: {getattr(e, 'reason', e)}"
        if self.model not in names and f"{self.model}:latest" not in names:
            return False, f"임베딩 모델 {self.model} 없음 (ollama pull {self.model})"
        return True, "ok"

    def embed(self, texts: list[str]) -> np.ndarray:
        req = urllib.request.Request(self.host + "/api/embed", headers={"Content-Type": "application/json"},
                                     data=json.dumps({"model": self.model, "input": texts,
                                                      "keep_alive": self.keep_alive}).encode())
        try:
            with urllib.request.urlopen(req, timeout=self.timeout) as r:
                vecs = json.loads(r.read())["embeddings"]
        except (urllib.error.URLError, TimeoutError, OSError, KeyError, ValueError) as e:
            raise EmbedError(f"임베딩 실패: {getattr(e, 'reason', e)}") from None
        return _norm(np.asarray(vecs, dtype=np.float32))


class HashEmbedder:
    """오프라인·테스트용: 글자 2~3-gram 해시 → 정규화 벡터. 낱말이 겹칠수록 가깝다(의미 검색은 아님)."""

    weight = 0.3  # 의미 검색이 아니라서 낱말 점수보다 가볍게, 낱말이 안 겹친 청크는 결과에 넣지 않는다

    def __init__(self, dim: int = 512):
        self.dim = dim
        self.name = f"hash-{dim}"

    def available(self) -> tuple[bool, str]:
        return True, "ok"

    def embed(self, texts: list[str]) -> np.ndarray:
        out = np.zeros((len(texts), self.dim), dtype=np.float32)
        for i, t in enumerate(texts):
            s = re.sub(r"\s+", " ", t.lower())
            for n in (2, 3):
                for j in range(len(s) - n + 1):
                    g = s[j:j + n]
                    if g.strip():
                        out[i, int(hashlib.md5(g.encode()).hexdigest()[:8], 16) % self.dim] += 1
        return _norm(out)


def _norm(m: np.ndarray) -> np.ndarray:
    n = np.linalg.norm(m, axis=1, keepdims=True)
    return m / np.where(n == 0, 1, n)


def get_embedder(cfg: dict | None = None):
    """PF_AI_BACKEND와 같은 규칙: fake(오프라인 기본) → HashEmbedder, off → None, ollama → bge-m3."""
    from pf.ai.client import backend

    cfg = cfg or rag_config()
    b = backend()
    if b == "off":
        return None
    if b == "fake":
        return HashEmbedder()
    return OllamaEmbedder(cfg["embed_model"], timeout=cfg["timeout_s"], keep_alive=cfg["keep_alive"])


# ── 청크 ─────────────────────────────────────────────────────────

def _cut(text: str, limit: int = MAX_CHUNK) -> list[str]:
    text = " ".join((text or "").split())
    if len(text) <= limit:
        return [text] if text else []
    parts, cur = [], ""
    for s in re.split(r"(?<=[.!?다])\s+", text):
        if cur and len(cur) + len(s) + 1 > limit:
            parts.append(cur)
            cur = ""
        cur = f"{cur} {s}".strip()
    if cur:
        parts.append(cur)
    return [p[:limit] for p in parts]


def move_word(chg: float) -> str:
    """주간 등락 숫자 옆에 붙이는 낱말 — '크게 떨어진 주' 같은 한글 질문이 숫자 청크를 찾도록 (코드 규칙, ±3%)."""
    return "급등" if chg >= 3 else "급락" if chg <= -3 else "상승" if chg > 0 else "하락" if chg < 0 else "보합"


def chunks_of(r: dict) -> list[dict]:
    """리포트 1건 → 청크 [{src, title, text, article_id?}]. 청크 앞에 기간·종류를 붙여 단독으로 읽혀도 맥락이 남게."""
    head = f"{r['period_start']}~{r['period_end']} {KIND_LABEL[r['kind']]}"
    out: list[dict] = []

    def add(src: str, title: str, text: str, url: str | None = None):
        for t in _cut(text):
            out.append({"src": src, "title": title, "text": f"[{head}] {title}: {t}", "url": url})

    for s in r["sections"]:
        b, t = s["body"], s["type"]
        if t == "summary":
            add("summary", "한눈에 보기", b.get("text", ""))
        elif t in ("trends", "drivers") and isinstance(b, list):
            for x in b:
                add(t, x.get("title") or s["title"], x.get("text", ""))
        elif t == "sectors":
            items = b if isinstance(b, list) else b.get("rows", [])
            rows = [f"{x['name']} {x['chg_pct']:+.2f}%" for x in items if x.get("chg_pct") is not None]
            if rows:
                add("sectors", "섹터 주간 등락", ", ".join(rows))
            for x in items:
                if x.get("text"):
                    add("sectors", x["name"], x["text"])
        elif t == "indices":
            rows = [f"{x['name']} 주간 {x['chg_pct']:+.2f}%" + ("" if x.get("id") == "VIX" else f" {move_word(x['chg_pct'])}")
                    + f" (종가 {x['last']:,.2f})" for x in b.get("rows", []) if x.get("chg_pct") is not None]
            if rows:
                add("indices", "지수 주간 등락", ", ".join(rows))
        elif t == "movers":
            for side, lab in (("gainers", "상승 상위"), ("losers", "하락 상위")):
                rows = [f"{x['ticker']} {x['chg_pct']:+.2f}% {move_word(x['chg_pct'])}" + (f" ({x['text']})" if x.get("text") else "")
                        for x in b.get(side, [])]
                if rows:
                    add("movers", f"커버리지 종목 {lab}", ", ".join(rows))
        elif t == "keywords":
            top = [f"{k['keyword']} {k['n']}건" for k in b.get("tracked", []) if k.get("n")][:10]
            if top:
                add("keywords", "많이 언급된 키워드(기사 수)", ", ".join(top))
            for k in b.get("tracked", []):
                if k.get("why"):
                    add("keywords", k["keyword"], k["why"])
        elif t == "next_week":
            if isinstance(b, dict):
                ev = [f"{e['ticker']} {e['date']}" for e in b.get("earnings", [])]
                if ev:
                    add("next_week", "다음 주 실적 발표", ", ".join(ev))
                for x in b.get("items", []):
                    add("next_week", "다음 주 주목", x.get("text", ""))
            else:
                for x in b:
                    add("next_week", "다음 주 주목", x.get("text", ""))
        elif t == "text":
            add("import", s["title"], " ".join(b.get("paragraphs", [])))
    for a in r.get("articles", []):
        txt = a["title"] + (f" — {a['summary']}" if a.get("summary") else "")
        add("article", f"기사 [{a['ref']}] {a.get('source') or ''}".strip(), txt, a.get("url"))
    return out


# ── 색인 ─────────────────────────────────────────────────────────

def ensure_schema(con) -> None:
    con.executescript(db.RAG_SCHEMA)


def index_report(con, rid: int, embedder=None, batch: int = 32) -> int:
    """리포트 1건 다시 색인 (기존 청크 지우고). 청크 수. 임베딩 실패는 EmbedError — 청크도 넣지 않는다(다음에 다시)."""
    r = db.get_report(con, rid)
    if r is None:
        return 0
    ch = chunks_of(r)
    vecs = None
    if embedder is not None and ch:
        vecs = np.vstack([embedder.embed([c["text"] for c in ch[i:i + batch]]) for i in range(0, len(ch), batch)])
    con.execute("DELETE FROM chunks WHERE report_id=?", (rid,))
    now = db._now()
    for i, c in enumerate(ch):
        cid = con.execute("INSERT INTO chunks (report_id, ord, src, title, text, url, embed_model, created_at) "
                          "VALUES (?,?,?,?,?,?,?,?)",
                          (rid, i, c["src"], c["title"], c["text"], c["url"],
                           embedder.name if vecs is not None else None, now)).lastrowid
        if vecs is not None:
            con.execute("INSERT INTO chunk_vecs VALUES (?,?,?)", (cid, vecs.shape[1], vecs[i].tobytes()))
    return len(ch)


def pending(con, model: str | None) -> list[int]:
    """색인이 없거나 다른 임베딩 모델로 만든(또는 벡터 없이 만든) 살아 있는 리포트."""
    if model is None:
        q = "SELECT r.id FROM reports r WHERE r.deleted_at IS NULL AND NOT EXISTS (SELECT 1 FROM chunks c WHERE c.report_id=r.id)"
        return [x[0] for x in con.execute(q + " ORDER BY r.id")]
    q = ("SELECT r.id FROM reports r WHERE r.deleted_at IS NULL AND NOT EXISTS "
         "(SELECT 1 FROM chunks c WHERE c.report_id=r.id AND c.embed_model=?) ORDER BY r.id")
    return [x[0] for x in con.execute(q, (model,))]


def index_pending(db_path: Path | None = None, embedder="auto", limit: int = 50, cfg: dict | None = None) -> dict:
    """스케줄러(1분마다)·CLI용. 할 일이 없으면 Ollama를 부르지 않는다.
    임베딩 모델이 없거나 꺼져 있으면 낱말 검색용 청크만 만들고, 모델이 생기면 벡터와 함께 다시 만든다."""
    cfg = cfg or rag_config()
    if not Path(db_path or db.DB_PATH).exists():
        return {"indexed": 0, "chunks": 0, "left": 0, "embedder": None, "note": "DB 없음"}
    if embedder == "auto":
        embedder = get_embedder(cfg)
    with db.session(db_path) as con:
        ids = pending(con, embedder.name if embedder else None)
        if ids and embedder is not None:
            ok, why = embedder.available()
            if not ok:  # 벡터 없이: 아직 청크가 아예 없는 리포트만
                embedder = None
                ids = pending(con, None)
        else:
            why = None
    ids = ids[:limit]
    n = nc = 0
    err = None
    for rid in ids:
        try:
            with db.session(db_path) as con:
                nc += index_report(con, rid, embedder, cfg["batch"])
            n += 1
        except EmbedError as e:
            err = str(e)
            break
    return {"indexed": n, "chunks": nc, "left": len(ids) - n, "embedder": embedder.name if embedder else None,
            "note": err or (None if embedder else why)}


# ── 검색 ─────────────────────────────────────────────────────────

@dataclass
class Hit:
    chunk_id: int
    report_id: int
    kind: str
    period_end: str
    src: str
    title: str
    text: str
    url: str | None
    score: float


def _tokens(text: str) -> set[str]:
    out = set()
    for t in _TOKEN.findall(text.lower()):
        for suf in _PARTICLES:
            if t.endswith(suf) and len(t) - len(suf) >= 2:
                t = t[: -len(suf)]
                break
        if len(t) >= 2:
            out.add(t)
    return out


# 질문에만 흔하고 변별력 없는 낱말 — '주간'은 모든 지수 청크('주간 등락')에 나와 엉뚱한 리포트를 끌어올렸다 (2026 리허설)
_STOPQ = {"주간", "이번", "지난", "지난주", "최근", "관련", "어떤", "무엇", "뭐", "뭐야", "알려줘", "정리", "정리해줘", "내용",
          "리포트", "있었", "어땠", "어땠어", "어떻게", "대해", "대한", "얘기", "소식", "반응", "흐름", "요즘", "주는", "주가",
          "언제", "언제였어", "언제야", "크게", "많이", "가장", "제일", "했어", "있어", "있나"}
_KIND_CUES = {"stock": ("증시", "주가", "주식", "지수", "나스닥", "다우", "s&p", "금리", "실적", "종목", "국채", "유가", "연준"),
              "ai": ("인공지능", "모델", "에이전트", "llm", "챗봇", "오픈소스", "mcp", "생성형")}
_SYN: list | None = None
_DIRECTION = ((("급등", "오른", "올랐", "강세", "랠리"), "상승"), (("급락", "내린", "떨어", "약세", "폭락"), "하락"),
              (("크게 오", "크게 상승", "폭등"), "급등"), (("크게 떨어", "크게 내", "크게 하락", "폭락"), "급락"))


def _synonyms() -> list[tuple[list[str], set[str], bool]]:
    """[(질문에서 찾을 말들, 더할 낱말들, 같은 뜻인가)] — 추적 키워드 별칭 묶음(한·영, 비슷한 말) +
    한글 회사 이름 → 종목 코드(같은 뜻: 원래 낱말과 같은 무게)."""
    global _SYN
    if _SYN is None:
        from pf.ai.qa import TICKER_ALIAS
        from pf.config import load_briefing

        out = []
        for kc in (load_briefing().get("kinds") or {}).values():
            for name, aliases in (kc.get("keywords") or {}).items():
                terms = [x.strip().lower() for x in [name, *aliases] if len(x.strip()) >= 2]
                out.append((terms, set().union(*(_tokens(t) for t in terms)), False))
        for kr, tic in TICKER_ALIAS.items():
            out.append(([kr], {tic.lower()}, True))
        _SYN = out
    return _SYN


def query_terms(query: str) -> tuple[set[str], set[str], set[str]]:
    """(질문 낱말, 넓힌 낱말, 종목 낱말). 종목 이름(엔비디아 → nvda)은 두 배 무게로 — 회사를 물으면 그 회사가
    나온 청크가 먼저. 같은 키워드 묶음의 다른 말(반도체 → nvidia·gpu …)은 절반 무게."""
    base = {t for t in _tokens(query) if t not in _STOPQ}
    ql = query.lower()
    extra: set[str] = set()
    ent: set[str] = set()
    for terms, toks, same in _synonyms():
        if any(t in ql for t in terms):
            if same:
                ent |= toks
            else:
                extra |= toks
    for words, to in _DIRECTION:  # '급등' → 리포트의 '상승 상위'와 맞도록
        if any(w in ql for w in words):
            base.add(to)
    for strong, weak in (("급락", "하락"), ("급등", "상승")):  # '크게 떨어진' → 급락만 (하락까지 넣으면 작은 하락 주가 앞섬)
        if strong in base:
            base.discard(weak)
    ent |= {t for t in base if t.upper() in _tickers()}
    return base - ent, extra - base - ent - _STOPQ, ent


_TICK: set | None = None


def _tickers() -> set[str]:
    global _TICK
    if _TICK is None:
        from pf.config import load_coverage

        _TICK = {t for g in load_coverage().groups for t in g.members}
    return _TICK


def kind_hint(query: str) -> str | None:
    ql = query.lower()
    n = {k: sum(c in ql for c in cs) for k, cs in _KIND_CUES.items()}
    if n["stock"] != n["ai"]:
        return max(n, key=n.get)
    return None


RECENT_WEEKS = 6
_RECENT = ("최근", "지난주", "지난 주", "지난 몇", "몇 주", "요즘", "이번 주", "이번주", "근래", "요새")
_MONTH = re.compile(r"(?:(20\d{2})\s*년\s*)?(1[0-2]|[1-9])\s*월")


def period_filter(query: str) -> tuple[str | None, bool]:
    """질문 속 '2026년 3월'·'3월' → 'YYYY-MM' 또는 '-MM' 접두 조건, 최근 낱말 여부."""
    m = _MONTH.search(query)
    pre = None
    if m:
        pre = f"{m.group(1)}-{int(m.group(2)):02d}" if m.group(1) else f"-{int(m.group(2)):02d}-"
    return pre, any(c in query for c in _RECENT)


_CACHE: dict = {}


def _load(con, path: Path, model: str | None):
    """(청크 메타 목록, 벡터 행렬) — DB 파일 수정 시각이 같으면 메모리에 둔 것을 쓴다."""
    key = (str(path), model)
    mtime = path.stat().st_mtime_ns
    hit = _CACHE.get(key)
    if hit and hit[0] == mtime:
        return hit[1], hit[2]
    rows = [dict(r) for r in con.execute(
        "SELECT c.id, c.report_id, c.src, c.title, c.text, c.url, c.embed_model, r.kind, r.period_end "
        "FROM chunks c JOIN reports r ON r.id=c.report_id WHERE r.deleted_at IS NULL ORDER BY c.id")]
    for r in rows:
        r["_tok"] = _tokens(r["text"])
    mat = None
    if model:
        vecs = {cid: np.frombuffer(v, dtype=np.float32) for cid, v in con.execute(
            "SELECT v.chunk_id, v.vec FROM chunk_vecs v JOIN chunks c ON c.id=v.chunk_id WHERE c.embed_model=?", (model,))}
        if vecs:
            dim = len(next(iter(vecs.values())))
            mat = np.zeros((len(rows), dim), dtype=np.float32)
            for i, r in enumerate(rows):
                if r["id"] in vecs:
                    mat[i] = vecs[r["id"]]
    _CACHE[key] = (mtime, rows, mat)
    return rows, mat


def search(query: str, *, k: int = 6, kind: str | None = None, year: int | None = None, exclude_report: int | None = None,
           db_path: Path | None = None, embedder="auto", per_report: int = 2) -> list[Hit]:
    """하이브리드 검색: 낱말 점수(IDF·이름 넓히기) + 벡터(있으면) 정규화 합. 같은 리포트는 per_report개까지."""
    path = Path(db_path or db.DB_PATH)
    if not path.exists() or not query.strip():
        return []
    if embedder == "auto":
        embedder = get_embedder()
    try:
        con = db.connect(path, readonly=True)
    except FileNotFoundError:
        return []
    try:
        try:
            rows, mat = _load(con, path, embedder.name if embedder else None)
        except Exception:  # 색인 표가 아직 없음
            return []
    finally:
        con.close()
    idx = [i for i, r in enumerate(rows)
           if (not kind or r["kind"] == kind) and (not year or r["period_end"].startswith(str(year)))
           and r["report_id"] != exclude_report]
    month, recent = period_filter(query)
    if month:  # '3월' → 그 달 리포트만 (없으면 조건 없이)
        sub = [i for i in idx if (rows[i]["period_end"].startswith(month) if not month.startswith("-")
                                  else month in rows[i]["period_end"])]
        if sub:
            if month.startswith("-"):  # 연도 없이 '3월' → 가장 최근 해의 3월
                y = max(rows[i]["period_end"][:4] for i in sub)
                sub = [i for i in sub if rows[i]["period_end"].startswith(y)]
            idx = sub
    if not idx:
        return []
    ranks: dict[int, float] = {}
    if recent and not month:  # '최근·지난 몇 주' → 마지막 6주 안에서만 찾는다 (점수 가산은 관련 없는 최근 청크를 끌어올렸다)
        ends = sorted({rows[i]["period_end"] for i in idx}, reverse=True)[:RECENT_WEEKS]
        win = [i for i in idx if rows[i]["period_end"] in set(ends)]
        idx = win or idx
        recent_pos = {e: n for n, e in enumerate(ends)}
    qt, qx, qe = query_terms(query)

    def hit(t, tt):
        return t in tt or any(t in x for x in tt)

    # 드문 낱말일수록 무겁게(IDF) — '실적'처럼 흔한 말보다 'nvda'가 겹친 청크가 앞에 온다
    match = {t: [i for i in idx if hit(t, rows[i]["_tok"])] for t in qt | qx | qe}
    w = {t: math.log(1 + len(idx) / (1 + len(m))) * (0.5 if t in qx else 2.0 if t in qe else 1.0)
         for t, m in match.items()}
    score: dict[int, float] = {}
    for t, m in match.items():
        for i in m:
            score[i] = score.get(i, 0) + w[t]
    lex = [(-sc, i) for i, sc in score.items() if sc > 0]
    if recent and not lex and embedder is None:  # 낱말이 안 겹치고 벡터도 없으면 최근 순서만으로
        lex = [(-1 / (1 + recent_pos.get(rows[i]["period_end"], RECENT_WEEKS)), i) for i in idx]
    # 점수 합산: 낱말 점수/최고 + 가중치 × 코사인/최고. 순위 기반 RRF는 동점이 많은 낱말 점수의 차이를 거의 지워
    # 해시 벡터 잡음이 순서를 정했다 (2026 리허설) → 정규화한 점수를 그대로 더한다.
    top = max((-sc for sc, _ in lex), default=0) or 1
    for sc, i in sorted(lex)[:50]:
        ranks[i] = -sc / top
    vec_hits: list[int] = []
    if embedder is not None and mat is not None:
        try:
            qv = embedder.embed([query])[0]
            sims = mat[idx] @ qv
            order = np.argsort(-sims)[:50]
            best = float(sims[order[0]]) if len(order) else 0
            for j in order:
                if sims[j] > 0 and best > 0:
                    i = idx[j]
                    vec_hits.append(i)
                    ranks[i] = ranks.get(i, 0) + getattr(embedder, "weight", 1.0) * float(sims[j]) / best
        except EmbedError:
            pass  # 임베딩이 안 되면 낱말 점수만
    if recent and not month:  # 창 안에서는 관련도가 비슷하면 최근 것이 앞에 (최대 +20%)
        for i in ranks:
            p_ = recent_pos.get(rows[i]["period_end"])
            if p_ is not None:
                ranks[i] *= 1 + 0.2 * (1 - p_ / RECENT_WEEKS)
    hint = None if kind else kind_hint(query)
    if hint:  # '증시'·'금리' 같은 말이 있으면 그 종류 리포트를 조금 앞으로 (거르지는 않는다)
        for i in ranks:
            if rows[i]["kind"] == hint:
                ranks[i] *= 1.25
    out, per = [], {}
    semantic = getattr(embedder, "weight", 1.0) >= 1.0
    relevant = {i for _, i in lex} | (set(vec_hits) if semantic or not lex else set())
    for i, sc in sorted(ranks.items(), key=lambda x: -x[1]):
        if i not in relevant:
            continue
        r = rows[i]
        if per.get(r["report_id"], 0) >= per_report:
            continue
        per[r["report_id"]] = per.get(r["report_id"], 0) + 1
        out.append(Hit(r["id"], r["report_id"], r["kind"], r["period_end"], r["src"], r["title"], r["text"], r["url"],
                       round(sc, 5)))
        if len(out) >= k:
            break
    return out


# ── 자유 질문 연결 (pf.ai.qa) ─────────────────────────────────────

_CUES = ("뉴스", "기사", "보도", "지난주", "지난 주", "최근", "몇 주", "주간", "동향", "트렌드", "화제", "이슈", "언제", "발표",
         "출시", "흐름", "요즘", "이번 주", "그동안", "올해", "언급", "리포트")


def wants_search(question: str, page_kind: str) -> bool:
    """VI 화면에서는 항상, 다른 화면에서는 뉴스·시점 낱말이나 추적 키워드가 있을 때만 지난 리포트를 찾는다."""
    if page_kind == "briefing":
        return True
    q = question.replace(" ", "")
    if any(c.replace(" ", "") in q for c in _CUES):
        return True
    try:
        from pf.config import load_briefing

        cfg = load_briefing()
        names = [a for k in cfg["kinds"].values() for kw, al in (k.get("keywords") or {}).items()
                 for a in [kw, *(al or [])] if len(a) >= 3]
        ql = question.lower()
        return any(n.lower() in ql for n in names)
    except Exception:
        return False


def search_digest(question: str, page_kind: str = "", exclude_report: int | None = None, cfg: dict | None = None,
                  embedder="auto", db_path: Path | None = None):
    """질문 → 지난 주간 리포트 검색 결과를 근거(Digest)로. 없으면 None."""
    from pf.ai.digest import Digest

    cfg = cfg or rag_config()
    hits = search(question, k=cfg["top_k"], exclude_report=exclude_report, embedder=embedder, db_path=db_path,
                  per_report=cfg["per_report"])
    if not hits:
        return None
    facts, used = [], 0
    for h in hits:
        if used + len(h.text) > cfg["max_chars"]:
            break
        facts.append(h.text)
        used += len(h.text)
    return Digest(kind="search", key=",".join(dict.fromkeys(str(h.report_id) for h in hits[:len(facts)])),
                  title="지난 주간 리포트 검색 결과", asof=max(h.period_end for h in hits),
                  facts=facts, sources=[h.url for h in hits if h.url])
