"""배치 명령.

  python -m pf.jobs.run daily                                매일 배치: 산업 그룹 10개 + 매크로 국면 + 실적 1~5일 전 예측 기록
  python -m pf.jobs.run macro                                매크로 국면만 계산 (FRED_API_KEY 필요, 오프라인은 합성)
  python -m pf.jobs.run overview                             I. 시장 개요만 계산 (지수·원자재·국채·섹터)
  python -m pf.jobs.run macro-eval                           국면 점수 검증: 스트레스 구간 지연·오경보 (6개 vs 10개 지표)
  python -m pf.jobs.run earnings-eval [--start 2018-01-01] [--show]   실적 반응 예측 검증: 몬테카를로 vs 머신러닝 (walk-forward)
  python -m pf.jobs.run publish [--group semis] [--cache]   그룹 실적 반응 계산·게시
  python -m pf.jobs.run record AVGO                          실적 전 예측 기록 보관
  python -m pf.jobs.run show AVGO                            게시 JSON 요약 출력 (digest)
  python -m pf.jobs.run ai [--show semis]                    AI 해설 미리 생성만 (Ollama, 오프라인은 가짜 LLM)
  python -m pf.jobs.run ai-bench --models a,b [--contexts 6] 로컬 모델 비교 (같은 근거·검증, 통과율·시간)
  python -m pf.jobs.run briefing [--kind ai|stock] [--end YYYY-MM-DD]   VI. 주간 동향 생성 (기본: 지난 7일, 두 종류)
  python -m pf.jobs.run briefing-show [--kind ai] [--id N]  저장된 리포트 요약 (Claude에는 이것만 보여준다)
  python -m pf.jobs.run briefing-list [--year 2026] [--month 3] [--deleted]   목록
  python -m pf.jobs.run briefing-feeds [--kind ai]           RSS 피드 점검 (피드별 기사 수·실패 사유)
  python -m pf.jobs.run briefing-import <폴더|파일> [--replace] [--dry-run]   과거 스킬 리포트(HTML·DOCX·MD) 이관
  python -m pf.jobs.run briefing-backfill --from 2026-01-01 [--to ..] [--kind ai] [--dry-run] [--replace]   지난 주 보충 생성
  python -m pf.jobs.run briefing-audit --from 2026-11-01 [--to ..] [--kind ai] [--backfill] [--full]   리포트 품질 점검
  python -m pf.jobs.run briefing-queue [--run]               관리 화면 '다시 생성' 대기열 보기 / 지금 처리
  python -m pf.jobs.run briefing-index [--rebuild]          지난 리포트 검색(RAG) 색인 (임베딩 bge-m3)
  python -m pf.jobs.run briefing-search "질문" [--kind ai]   지난 리포트 검색 결과 확인

컨테이너: docker compose exec market-app python -m pf.jobs.run publish --group semis
"""

from __future__ import annotations

import argparse
import sys
import time

import json
from datetime import date, datetime, timezone
from pathlib import Path
from zoneinfo import ZoneInfo

from pf.publish.ticker import (
    PUBLISH_DIR,
    _write_json,
    due_events,
    load_published,
    publish_all,
    publish_group,
    record_prediction,
)
from pf.settings import offline


def _pct(v):
    return "—" if v is None else f"{v * 100:+.1f}%"


def show(ticker: str) -> int:
    pub = load_published(ticker)
    if pub is None:
        print(f"{ticker}: 게시 JSON 없음")
        return 1
    h1 = pub["sim"]["horizons"]["1"]
    m = pub["model"]["ticker"]
    print(f"{ticker} ({pub['group']['name']}, 기준일 {pub['asof']}, 출처 {pub['source']})")
    print(f"  다음 실적: {pub['next_event']}")
    print(f"  표본: {pub['sample']['n_events']}건 ({pub['sample']['first']} ~ {pub['sample']['last']}), 그룹 {pub['sample']['group_events']}건")
    print(f"  시나리오: " + ", ".join(
        f"{lab} {w:.0%} 평균 {_pct(mu)} 척도 {s * 100:.1f}%"
        for lab, w, mu, s in zip(m["labels"], m["weights"], m["means"], m["scales"])))
    print(f"  다음 날: P(상승) {h1['p_up']:.0%} · P(하락) {h1['p_down']:.0%} · 기대값 {_pct(h1['mean'])}"
          f" · 90% 구간 {_pct(h1['pcts']['5'])} ~ {_pct(h1['pcts']['95'])} · CVaR5 {_pct(h1['cvar5'])}")
    for h in ("5", "21", "63"):
        s = pub["sim"]["horizons"][h]
        print(f"  {h:>2}일 누적: 중앙값 {_pct(s['pcts']['50'])}, 90% 구간 {_pct(s['pcts']['5'])} ~ {_pct(s['pcts']['95'])}")
    print(f"  재현: {pub['repro']}")
    return 0


STATUS = PUBLISH_DIR.parent / "status.json"


def code_hash() -> str:
    """배치 결과에 영향을 주는 코드(src/pf)와 설정(config/*.yaml)의 해시.

    status.json에 남겨 두고, 스케줄러가 시작할 때 다르면 그날 이미 돌았어도 다시 실행한다
    (새 기능 배포 직후 다음 날 07:15까지 화면이 비던 문제, 2026-11-26).
    """
    import hashlib

    from pf.settings import CONFIG_DIR

    root = Path(__file__).resolve().parents[1]
    h = hashlib.sha256()
    files = sorted(root.rglob("*.py")) + sorted(Path(CONFIG_DIR).glob("*.yaml"))
    for f in files:
        h.update(f.name.encode())
        h.update(f.read_bytes())
    return h.hexdigest()[:12]


def daily() -> int:
    """매일 배치. 결과는 data/publish/status.json (화면 사이드바·점검용)."""
    started = datetime.now(timezone.utc).isoformat(timespec="seconds")
    try:
        res = publish_all()
    except Exception as e:  # 시세 수집 자체가 실패한 경우
        res = {"groups": {}, "error": f"{type(e).__name__}: {e}"}
    try:
        from pf.macro.publish import publish_macro

        publish_macro()
        macro = {"ok": True}
    except Exception as e:  # FRED 키 누락·수집 실패가 종목 계산 결과를 막지 않게
        macro = {"ok": False, "error": f"{type(e).__name__}: {e}"}
    try:  # I. 시장 개요 (지수·원자재·국채·섹터) — 실패해도 나머지 결과는 유지
        from pf.publish.overview import publish_overview

        publish_overview()
        overview = {"ok": True}
    except Exception as e:
        overview = {"ok": False, "error": f"{type(e).__name__}: {e}"}
    try:  # 밸류에이션 (재무제표 대기열 + 선행 P/E 누적) — 실패해도 나머지 결과는 유지
        from pf.publish.valuation import publish_valuation

        val = {"ok": True, **publish_valuation()}
    except Exception as e:
        val = {"ok": False, "error": f"{type(e).__name__}: {e}"}
    recorded, rec_err = [], {}
    for t in due_events() if "error" not in res else []:
        try:
            recorded.append(record_prediction(t).name)
        except Exception as e:
            rec_err[t] = f"{type(e).__name__}: {e}"
    try:  # AI 해설 미리 생성 (F20) — 다른 결과가 모두 게시된 뒤. Ollama가 없으면 템플릿으로 채움
        from pf.ai.pregen import pregenerate

        ai = {"ok": True, **pregenerate()}
    except Exception as e:
        ai = {"ok": False, "error": f"{type(e).__name__}: {e}"}
    warnings = [f"{gid}/{w}" for gid, g in res.get("groups", {}).items() for w in g.get("skipped", [])]
    ok = (
        "error" not in res
        and all(g["ok"] for g in res["groups"].values())
        and res.get("group_pages", {"ok": True})["ok"]
        and macro["ok"]
    )
    status = {
        **res,
        "macro": macro,
        "valuation": val,
        "overview": overview,
        "ai": ai,
        "warnings": warnings,
        "code_hash": code_hash(),
        "ok": ok,
        "started_at": started,
        "finished_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "recorded": recorded,
        "record_errors": rec_err,
    }
    PUBLISH_DIR.parent.mkdir(parents=True, exist_ok=True)
    _write_json(STATUS, status, indent=1)
    n = sum(len(g.get("tickers", [])) for g in res["groups"].values())
    print(f"[daily] {'OK' if ok else '실패 있음'} · 기준일 {res.get('asof', '—')} · {n}종목 · {res.get('seconds', '—')}s · 기록 {recorded or '없음'}")
    for gid, g in res["groups"].items():
        if not g["ok"]:
            print(f"  ❌ {gid}: {g['error']}")
    for w in warnings:
        print(f"  ⚠️ 건너뜀 {w} (직전 결과 유지)")
    if "error" in res:
        print(f"  ❌ 수집 실패: {res['error']}")
    if not res.get("group_pages", {"ok": True})["ok"]:
        print(f"  ❌ 그룹·캘린더: {res['group_pages']['error']}")
    if val.get("ok"):
        q = val.get("queue") or {}
        print(f"  밸류에이션: 재무 {val.get('have', 0)}/{val.get('total', 0)}종목"
              + (f" · 오늘 받음 {', '.join(q.get('fetched', []))}" if q.get("fetched") else "")
              + (f" · ⚠️ {q['stopped']}" if q.get("stopped") else ""))
    else:
        print(f"  ⚠️ 밸류에이션: {val['error']} (다른 결과에는 영향 없음)")
    if not overview["ok"]:
        print(f"  ⚠️ 시장 개요: {overview['error']} (다른 결과에는 영향 없음)")
    print("  " + ai_line(ai))
    if not macro["ok"]:
        print(f"  ❌ 매크로: {macro['error']}")
    return 0 if ok else 1


def ai_line(ai: dict) -> str:
    if not ai.get("ok"):
        return f"⚠️ AI 해설: {ai['error']} (다른 결과에는 영향 없음)"
    head = f"AI 해설: {ai['backend']}·{ai['model']} · {ai['n']}건 (생성 {ai['ai']}, 재사용 {ai['reused']}, 템플릿 {ai['template']}) · {ai['seconds']}s"
    if not ai["ready"]:
        return f"⚠️ {head} · {ai['why']}"
    if ai.get("digest_errors"):
        head += " · ⚠️ 근거 생성 실패 " + ", ".join(f"{k}({v})" for k, v in ai["digest_errors"].items())
    if ai["reasons"]:
        head += " · 템플릿 사유 " + ", ".join(f"{k} {v}" for k, v in ai["reasons"].items())
    return head


def show_ai(key: str) -> int:
    from pf.ai.pregen import AI_DIR

    hits = sorted(AI_DIR.glob(f"*_{key}.json")) or sorted(AI_DIR.glob(f"*_{key.upper()}.json"))
    if not hits:
        print(f"{key}: AI 해설 없음 ({AI_DIR})")
        return 1
    d = json.loads(hits[0].read_text(encoding="utf-8"))
    print(f"{d['title']} · {d['mode']} · {d.get('model') or '—'} · {d['generated_at']}")
    print(d["text"])
    for a in d.get("attempts", []):
        print("  시도:", a)
    if d.get("reason"):
        print("  템플릿 사유:", d["reason"])
    return 0


def briefing_line(res: dict) -> str:
    parts = []
    for k, r in res.get("reports", {}).items():
        if not r.get("ok"):
            parts.append(f"❌ {k}: {r['error']}")
            continue
        p = f"{k} #{r['report_id']} {r['status']} · 기사 {r['n_articles']} · {r['seconds']}s"
        if r.get("feeds_failed"):
            p += f" · ⚠️ 피드 실패 {', '.join(r['feeds_failed'])}"
        if r.get("template_reason"):
            p += f" · 템플릿 사유 {r['template_reason']}"
        parts.append(p)
    tail = f" · 정리 {res['purged']}건" if res.get("purged") else ""
    return f"[briefing] {res.get('period', '')} — " + " | ".join(parts) + tail


def briefing_cmd(a) -> int:
    from datetime import date as _date

    from pf.briefing import db as bdb

    if a.cmd == "briefing":
        from pf.briefing.generate import generate, generate_week

        if a.end or a.kind:
            end = _date.fromisoformat(a.end) if a.end else None
            if end is None:
                from pf.briefing.generate import report_period

                end = report_period(datetime.now(timezone.utc).date())[1]
            res = {"period": "", "reports": {}}
            for k in ([a.kind] if a.kind else ["ai", "stock"]):
                try:
                    r = generate(k, end, replace=not a.no_replace)
                    res["reports"][k] = {"ok": True, **r}
                    res["period"] = r["period"]
                except Exception as e:
                    res["reports"][k] = {"ok": False, "error": f"{type(e).__name__}: {e}"}
        else:
            res = generate_week()
        print(briefing_line(res))
        return 0 if all(r["ok"] for r in res["reports"].values()) else 1
    if a.cmd == "briefing-import":
        from pf.briefing.importer import run_import

        rows = run_import(Path(a.path), replace=a.replace, dry_run=a.dry_run)
        for r in rows:
            print(f"  {r['result']:4} {r['file']}"
                  + (f" → {r['kind']} {r['period']} (섹션 {r['sections']}, 링크 {r['links']})" if "kind" in r else "")
                  + (f" — {r['why']}" if r.get("why") else ""))
        saved = sum(r["result"] == "저장" for r in rows)
        print(f"[briefing-import] 파일 {len(rows)}개 · 저장 {saved} · 건너뜀 {sum(r['result'] == '건너뜀' for r in rows)}"
              f" · 실패 {sum(r['result'] == '실패' for r in rows)}")
        return 0
    if a.cmd == "briefing-backfill":
        from pf.briefing import backfill

        frm = date.fromisoformat(a.frm)
        to = date.fromisoformat(a.to) if a.to else None
        kinds = [a.kind] if a.kind else ["ai", "stock"]
        print(f"[briefing-backfill] {frm} ~ {to or backfill.last_end()} · {', '.join(kinds)}"
              + (" · 확인만(저장 안 함)" if a.dry_run else "") + (" · 있는 주도 교체" if a.replace else ""), flush=True)
        rows = backfill.run(frm, to, kinds, replace=a.replace, dry_run=a.dry_run, delay=a.delay,
                            log=lambda s: print(s, flush=True))
        n = {k: sum(r["result"] == k for r in rows) for k in ("저장", "확인", "건너뜀", "기사 없음", "실패")}
        print("[briefing-backfill] " + " · ".join(f"{k} {v}" for k, v in n.items() if v)
              + ("" if a.dry_run else " — 색인은 배치 컨테이너가 1분 안에 (바로: briefing-index)"))
        return 1 if n["실패"] else 0
    if a.cmd == "briefing-audit":
        from pf.briefing import audit

        for line in audit.run(date.fromisoformat(a.frm) if a.frm else None, date.fromisoformat(a.to) if a.to else None,
                              a.kind, a.id, backfill_only=a.backfill, full=a.full):
            print(line)
        return 0
    if a.cmd == "briefing-queue":
        if a.run:
            from pf.jobs.scheduler import process_queue

            print(f"[briefing-queue] 처리 {process_queue()}건")
        try:
            con = bdb.connect(readonly=True)
        except FileNotFoundError:
            print("주간 동향 DB 없음")
            return 1
        with con:
            for q in bdb.list_requests(con, 15):
                why = q["info"].get("error") or q["info"].get("status") or ""
                print(f"  #{q['id']:<4} {q['status']:9} {q['kind']:5} ~{q['period_end']}  요청 {datetime.fromisoformat(q['requested_at']).astimezone(ZoneInfo('Asia/Seoul')):%m-%d %H:%M} KST  {why}")
        return 0
    if a.cmd == "briefing-index":
        from pf.briefing import rag

        if a.rebuild:
            with bdb.session() as con:
                con.execute("DELETE FROM chunks")
        total = {"indexed": 0, "chunks": 0}
        while True:
            res = rag.index_pending(limit=50)
            total["indexed"] += res["indexed"]
            total["chunks"] += res["chunks"]
            if not res["indexed"] or not res.get("left") and res["indexed"] < 50:
                break
        print(f"[briefing-index] 색인 {total['indexed']}건 · 청크 {total['chunks']} · 임베딩 {res['embedder'] or '없음(낱말 검색만)'}"
              + (f" · {res['note']}" if res.get("note") else ""))
        return 0
    if a.cmd == "briefing-search":
        from pf.briefing import rag

        hits = rag.search(a.query, k=a.k, kind=a.kind)
        for h in hits:
            print(f"  #{h.report_id:<4} {h.period_end} {h.kind:5} {h.src:9} {h.score:.4f}  {h.text[:110]}")
        print(f"[briefing-search] {len(hits)}건")
        return 0
    if a.cmd == "briefing-feeds":
        from datetime import timedelta

        from pf.briefing import collect
        from pf.config import load_briefing

        cfg = load_briefing()
        end = datetime.now(timezone.utc)
        for k in ([a.kind] if a.kind else ["ai", "stock"]):
            fr = collect.collect(cfg["kinds"][k]["feeds"], end - timedelta(days=7), end,
                                 timeout=cfg.get("limits", {}).get("feed_timeout_s", 15))
            print(f"{k}: 7일 기사 {len(fr.articles)}건")
            for n, f in fr.feeds.items():
                print(f"  {'✅' if f['ok'] else '❌'} {n}: {f['n']}건" + (f" — {f['error']}" if f["error"] else ""))
        return 0
    try:
        con = bdb.connect(readonly=True)
    except FileNotFoundError:
        print(f"주간 동향 DB 없음 ({bdb.DB_PATH}) — python -m pf.jobs.run briefing 먼저")
        return 1
    with con:
        if a.cmd == "briefing-list":
            rows = bdb.list_reports(con, year=a.year, month=a.month, include_deleted=a.deleted)
            for r in rows:
                print(f"  #{r['id']:<4} {r['kind']:5} {r['period_start']}~{r['period_end']} W{r['iso_week']:02d} "
                      f"{r['status']:8} {r['origin']:6}" + (" (삭제됨)" if r["deleted_at"] else ""))
            print(f"[briefing-list] {len(rows)}건")
            return 0
        rid = a.id
        if rid is None:
            rows = bdb.list_reports(con, kind=a.kind)
            if not rows:
                print("리포트 없음")
                return 1
            rid = rows[0]["id"]
        r = bdb.get_report(con, rid)
    if r is None:
        print(f"#{rid} 없음")
        return 1
    print(f"#{r['id']} {r['title']} · {r['status']} · {r['origin']} · {r['model'] or '—'}")
    print(f"  요약: {r['summary']}")
    for s in r["sections"]:
        b = s["body"]
        if isinstance(b, list):
            n = len(b)
        elif s["type"] == "movers":
            n = len(b.get("gainers", [])) + len(b.get("losers", []))
        elif s["type"] == "next_week" and isinstance(b, dict):
            n = len(b.get("earnings", [])) + len(b.get("items", []))
        else:
            n = len(b.get("rows", b.get("paragraphs", b.get("tracked", []))))
        print(f"  [{s['origin']:8}] {s['type']:10} {s['title']} ({n})")
    print(f"  기사 {len(r['articles'])}건 · 키워드 상위 " + ", ".join(f"{k['keyword']} {k['n']}" for k in r["keywords"][:5]))
    m = r["meta"]
    if m.get("template_reason") or m.get("template_parts"):
        print(f"  템플릿: {m.get('template_reason') or ''} {m.get('template_parts') or ''}")
    for at in m.get("attempts", []):
        print("  시도:", {k: v for k, v in at.items() if k != "dropped"}, ("탈락 " + "; ".join(at.get("dropped", [])[:5])) if at.get("dropped") else "")
    return 0


def last_status() -> dict | None:
    return json.loads(STATUS.read_text(encoding="utf-8")) if STATUS.exists() else None


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(prog="pf.jobs.run")
    sub = ap.add_subparsers(dest="cmd", required=True)
    sub.add_parser("daily")
    sub.add_parser("macro")
    sub.add_parser("overview")
    me = sub.add_parser("macro-eval")
    me.add_argument("--start", default="2007-01-01")
    ee = sub.add_parser("earnings-eval")
    ee.add_argument("--start", default="2018-01-01")
    ee.add_argument("--show", action="store_true", help="저장된 결과만 요약")
    ee.add_argument("--fresh", action="store_true", help="시세·실적일을 새로 받기 (기본: publish가 저장한 캐시)")
    p = sub.add_parser("publish")
    p.add_argument("--group", default="semis")
    p.add_argument("--cache", action="store_true", help="저장된 원천 데이터 재사용 (네트워크 호출 없음)")
    r = sub.add_parser("record")
    r.add_argument("ticker")
    s = sub.add_parser("show")
    s.add_argument("ticker")
    ab = sub.add_parser("ai-bench")
    ab.add_argument("--models", default="gemma3:4b,qwen2.5:7b-instruct,qwen3:8b")
    ab.add_argument("--contexts", type=int, default=6, help="비교할 해설 근거 수 (많을수록 오래 걸림)")
    ai = sub.add_parser("ai")
    ai.add_argument("--show", help="해설 1건 출력 (macro, 그룹 id, 종목 코드)")
    b = sub.add_parser("briefing")
    b.add_argument("--kind", choices=["ai", "stock"])
    b.add_argument("--end", help="기간 마지막 날 YYYY-MM-DD (기본: 어제)")
    b.add_argument("--no-replace", action="store_true", help="같은 주차 리포트가 있으면 건너뜀")
    bs = sub.add_parser("briefing-show")
    bs.add_argument("--kind", choices=["ai", "stock"])
    bs.add_argument("--id", type=int)
    bl = sub.add_parser("briefing-list")
    bl.add_argument("--year", type=int)
    bl.add_argument("--month", type=int)
    bl.add_argument("--deleted", action="store_true")
    bf = sub.add_parser("briefing-feeds")
    bf.add_argument("--kind", choices=["ai", "stock"])
    bi = sub.add_parser("briefing-import")
    bi.add_argument("path")
    bi.add_argument("--replace", action="store_true")
    bi.add_argument("--dry-run", action="store_true")
    bx = sub.add_parser("briefing-index")
    bx.add_argument("--rebuild", action="store_true")
    bsr = sub.add_parser("briefing-search")
    bsr.add_argument("query")
    bsr.add_argument("--kind", choices=["ai", "stock"])
    bsr.add_argument("-k", type=int, default=8)
    bb = sub.add_parser("briefing-backfill")
    bb.add_argument("--from", dest="frm", required=True, help="시작 날짜 YYYY-MM-DD (그 뒤 첫 금요일 주부터)")
    bb.add_argument("--to", help="끝 날짜 (기본: 가장 최근에 끝난 주)")
    bb.add_argument("--kind", choices=["ai", "stock"])
    bb.add_argument("--replace", action="store_true", help="이미 있는 주도 다시 생성 (기존은 삭제 표시로 보관)")
    bb.add_argument("--dry-run", action="store_true", help="기사 수만 확인 (LLM·저장 없음)")
    bb.add_argument("--delay", type=float, help="검색 요청 사이 초 (기본 설정값 1.5)")
    ba = sub.add_parser("briefing-audit")
    ba.add_argument("--from", dest="frm", help="기간 끝 날짜 YYYY-MM-DD 이상")
    ba.add_argument("--to", help="기간 끝 날짜 이하")
    ba.add_argument("--kind", choices=["ai", "stock"])
    ba.add_argument("--id", type=int)
    ba.add_argument("--backfill", action="store_true", help="보충 생성 리포트만")
    ba.add_argument("--full", action="store_true", help="기사 제목·탈락 사유 더 보기")
    bq = sub.add_parser("briefing-queue")
    bq.add_argument("--run", action="store_true")
    a = ap.parse_args(argv)

    if a.cmd.startswith("briefing"):
        return briefing_cmd(a)

    if a.cmd == "ai-bench":
        from pf.ai.bench import report, run

        print(report(run([m.strip() for m in a.models.split(",") if m.strip()], a.contexts)))
        return 0
    if a.cmd == "ai":
        if a.show:
            return show_ai(a.show)
        from pf.ai.pregen import pregenerate

        print(ai_line({"ok": True, **pregenerate()}))
        return 0

    if a.cmd == "daily":
        return daily()
    if a.cmd == "macro":
        from pf.macro.publish import publish_macro

        print(publish_macro())
        return 0
    if a.cmd == "overview":
        from pf.publish.overview import publish_overview

        print(publish_overview())
        return 0
    if a.cmd == "macro-eval":
        from pf.macro.evaluate import publish_eval, report

        print(report(publish_eval(start=a.start)))
        return 0
    if a.cmd == "earnings-eval":
        from pf.sim import backtest

        s = backtest.load() if a.show else backtest.run(start=a.start, use_cache=not a.fresh)
        print(backtest.report(s) if s else "결과 없음 — earnings-eval 먼저")
        return 0
    if a.cmd == "publish":
        t0 = time.perf_counter()
        paths = publish_group(a.group, use_cache=a.cache)
        mode = "합성(PF_OFFLINE=1)" if offline() else "실데이터"
        print(f"[{mode}] {a.group}: {len(paths)}종목 게시 ({time.perf_counter() - t0:.1f}s)")
        for p in paths:
            print(f"  {p} ({p.stat().st_size / 1024:.1f}KB)")
        return 0
    if a.cmd == "record":
        print(record_prediction(a.ticker.upper()))
        return 0
    return show(a.ticker.upper())


if __name__ == "__main__":
    sys.exit(main())
