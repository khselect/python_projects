"""VI 리포트 품질 점검 — 저장된 리포트만 읽고 숫자·표시를 만든다 (LLM 호출 없음).

보는 것: 기사(건수·출처 다양성·한 출처 쏠림·기간 밖·비슷한 제목·요약 없음·한국어 비율), 키워드(추적·신규),
섹션별 출처(AI 해설/근거 요약/계산값), AI 시도 기록(통과·탈락 사유·오류·시간), 금지 표현, 본문 미리보기.
`python -m pf.jobs.run briefing-audit --from 2026-11-01 --to 2026-11-14` → 이 출력만 붙여 넣으면 된다.
"""

from __future__ import annotations

import re
from collections import Counter
from datetime import date

from pf.briefing import db

KIND = {"ai": "AI", "stock": "증시"}
ORIGIN = {"llm": "AI", "template": "템플릿", "code": "계산", "import": "이관"}
_HANGUL = re.compile(r"[가-힣]")


def _strings(x) -> list[str]:
    if isinstance(x, str):
        return [x]
    if isinstance(x, dict):
        return [s for k, v in x.items() if k not in ("refs", "url") for s in _strings(v)]
    if isinstance(x, list):
        return [s for v in x for s in _strings(v)]
    return []


def _n_items(body) -> int:
    if isinstance(body, list):
        return len(body)
    if isinstance(body, dict):
        for k in ("items", "rows", "tracked", "gainers"):
            if isinstance(body.get(k), list):
                return len(body[k])
    return 1 if body else 0


def _norm_title(t: str) -> str:
    return re.sub(r"\W+", " ", t.lower()).strip()[:50]


def check_report(r: dict) -> dict:
    """리포트 1건 → 점검 결과(숫자·경고)."""
    from pf.ai.guard import BANNED, EXTRA_BANNED

    arts = r["articles"]
    srcs = Counter(a["source"] for a in arts)
    n = len(arts)
    start, end = r["period_start"], r["period_end"]
    out_period = [a for a in arts if a.get("published_at") and not (start <= a["published_at"][:10] <= end)]
    dup = Counter(_norm_title(a["title"]) for a in arts)
    dups = sum(c - 1 for c in dup.values() if c > 1)
    ko = sum(bool(_HANGUL.search(a["title"])) for a in arts)
    no_sum = sum(not (a.get("summary") or "").strip() for a in arts)
    gn = sum("news.google.com" in (a.get("url") or "") for a in arts)
    kw = [k for k in r["keywords"] if k["tracked"] and k["n"]]
    emerging = [k["keyword"] for k in r["keywords"] if not k["tracked"]]
    secs = [{"type": s["type"], "origin": s["origin"], "n": _n_items(s["body"])} for s in r["sections"]]
    llm_text = " ".join(_strings([s["body"] for s in r["sections"] if s["origin"] == "llm"]) + [r.get("summary") or ""])
    banned = sorted({w for w in BANNED + EXTRA_BANNED if w in llm_text})
    m = r.get("meta") or {}
    attempts = m.get("attempts") or []
    dropped = [d for a in attempts for d in a.get("dropped", [])]
    errors = [a["error"] for a in attempts if a.get("error")]

    warn = []
    if n < 10:
        warn.append(f"기사 적음({n})")
    if n >= 5 and srcs.most_common(1)[0][1] / n > 0.4:
        warn.append(f"한 출처 쏠림({srcs.most_common(1)[0][0]} {srcs.most_common(1)[0][1]}/{n})")
    if out_period:
        warn.append(f"기간 밖 기사 {len(out_period)}")
    if dups:
        warn.append(f"비슷한 제목 {dups}")
    if banned:
        warn.append(f"금지 표현 {banned}")
    if r["status"] == "template":
        warn.append(f"AI 문장 없음({m.get('template_reason') or '검증 통과 없음'})")
    if errors:
        warn.append(f"AI 오류 {len(errors)}회")
    if r["kind"] == "ai" and not kw:
        warn.append("추적 키워드 0")
    return {"id": r["id"], "kind": r["kind"], "week": f"{r['iso_year']}-W{r['iso_week']:02d}", "period": f"{start}~{end}",
            "status": r["status"], "model": r.get("model"), "backfill": m.get("backfill"),
            "n": n, "n_collected": m.get("n_collected"), "sources": len(srcs), "top_sources": srcs.most_common(5),
            "ko": ko, "no_summary": no_sum, "google_links": gn, "out_period": len(out_period), "dups": dups,
            "keywords": [(k["keyword"], k["n"]) for k in kw[:8]], "emerging": emerging[:8], "sections": secs,
            "attempts": [{k: a.get(k) for k in ("try", "seconds", "kept", "error")} for a in attempts],
            "dropped": dropped, "template_parts": m.get("template_parts") or [], "banned": banned,
            "summary": r.get("summary") or "", "warn": warn, "r": r}


def _preview(r: dict) -> list[str]:
    secs = {s["type"]: s for s in r["sections"]}
    lines = []
    for t in ("trends", "drivers", "sectors"):
        s = secs.get(t)
        if not s or not isinstance(s["body"], (list, dict)):
            continue
        items = s["body"] if isinstance(s["body"], list) else s["body"].get("rows", [])
        for it in items[:3]:
            if isinstance(it, dict) and it.get("text"):
                name = it.get("title") or it.get("name") or ""
                lines.append(f"    [{t}·{ORIGIN.get(s['origin'], s['origin'])}] {name}: {it['text'][:140]}")
    return lines


def report_lines(c: dict, full: bool = False) -> list[str]:
    L = [f"#{c['id']} {KIND[c['kind']]} {c['week']} ({c['period']}) · {c['status']} · {c['model'] or '—'}"
         + (" · 보충" if c["backfill"] else ""),
         f"  기사 {c['n']}건(수집 {c['n_collected']}) · 출처 {c['sources']}곳 · 한국어 {c['ko']} · 요약없음 {c['no_summary']}"
         f" · 구글링크 {c['google_links']} · 기간밖 {c['out_period']} · 비슷한제목 {c['dups']}",
         "  상위 출처: " + ", ".join(f"{s} {k}" for s, k in c["top_sources"]),
         "  키워드: " + (", ".join(f"{k} {v}" for k, v in c["keywords"]) or "없음")
         + (" | 신규: " + ", ".join(c["emerging"]) if c["emerging"] else ""),
         "  섹션: " + ", ".join(f"{s['type']}({ORIGIN.get(s['origin'], s['origin'])},{s['n']})" for s in c["sections"])]
    for a in c["attempts"]:
        L.append(f"  AI 시도 {a['try']}: {a.get('seconds')}s · "
                 + (f"오류 {a['error'][:120]}" if a.get("error") else f"통과 {a.get('kept')}"))
    if c["dropped"]:
        L.append(f"  탈락 {len(c['dropped'])}: " + " | ".join(d[:90] for d in c["dropped"][: (12 if full else 5)]))
    if c["template_parts"]:
        L.append(f"  템플릿 대체: {c['template_parts']}")
    L.append(f"  요약: {c['summary'][:400]}")
    L += _preview(c["r"])
    if full:
        L.append("  기사 제목(앞 12):")
        L += [f"    [{a['ref']}] {a['published_at'][:10] if a.get('published_at') else '—'} {a['source']}: {a['title'][:100]}"
              for a in c["r"]["articles"][:12]]
    L.append("  ⚠ " + " · ".join(c["warn"]) if c["warn"] else "  ✓ 경고 없음")
    return L


def run(frm: date | None = None, to: date | None = None, kind: str | None = None, rid: int | None = None,
        backfill_only: bool = False, full: bool = False, db_path=None) -> list[str]:
    try:
        con = db.connect(db_path, readonly=True)
    except FileNotFoundError:
        return ["주간 동향 DB 없음"]
    try:
        if rid:
            ids = [rid]
        else:
            rows = db.list_reports(con, kind=kind)
            ids = [r["id"] for r in sorted(rows, key=lambda r: (r["period_end"], r["kind"]))
                   if (not frm or r["period_end"] >= frm.isoformat()) and (not to or r["period_end"] <= to.isoformat())
                   and (not backfill_only or r.get("backfill")) and r["origin"] == "batch"]
        checks = [check_report(r) for r in (db.get_report(con, i) for i in ids) if r]
    finally:
        con.close()
    if not checks:
        return ["조건에 맞는 리포트 없음 (이관 자료는 점검 대상 아님)"]
    out = []
    for c in checks:
        out += report_lines(c, full) + [""]
    st = Counter(c["status"] for c in checks)
    tpl = Counter(p for c in checks for p in c["template_parts"])
    why = Counter(re.sub(r"\[\d+\]", "", d.split(":", 1)[-1]).strip()[:50] for c in checks for d in c["dropped"])
    n = len(checks)
    out += [f"[요약] 리포트 {n}건 · 상태 {dict(st)} · 평균 기사 {sum(c['n'] for c in checks) / n:.1f} · "
            f"평균 출처 {sum(c['sources'] for c in checks) / n:.1f}곳 · 경고 있는 리포트 {sum(bool(c['warn']) for c in checks)}",
            "  템플릿으로 바뀐 섹션: " + (", ".join(f"{k} {v}" for k, v in tpl.most_common()) or "없음"),
            "  탈락 사유 상위: " + (" | ".join(f"{k} ×{v}" for k, v in why.most_common(6)) or "없음")]
    return out
