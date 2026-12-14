"""VI. 지난 주 보충 생성 — Google News RSS 검색(날짜 조건)으로 그 주 기사를 모아 매주 배치와 같은 길로 만든다.

RSS 피드는 최근 1~2주 기사만 주므로 지난 주를 다시 만들 수 없다. Google News 검색 RSS는
`after:YYYY-MM-DD before:YYYY-MM-DD` 조건으로 지난 기사 목록(제목·링크·출처·날짜)을 준다(키 없음).
리포트는 `meta.backfill`로 표시하고, 문장·검증·시세·색인은 매주 배치와 같다(generate.generate).

- 이미 있는 주(삭제 표시·이관 자료 포함)는 건너뛴다. `replace=True`면 다시 생성(regenerate)과 같이 교체.
- 기사 0건이면 저장하지 않는다(나중에 다시 시도할 수 있게).
- 요청 사이 `delay`초 쉰다(검색 1주 1종류 = 질의 3~5개).
"""

from __future__ import annotations

import copy
import time
import urllib.parse
from datetime import date, datetime, timedelta, timezone

from pf.briefing import collect, db, generate
from pf.settings import offline

GN = "https://news.google.com/rss/search"


def _cfg(cfg: dict) -> dict:
    d = {"hl": "en-US", "gl": "US", "ceid": "US:en", "delay_s": 1.5, "queries": {}}
    return {**d, **(cfg.get("backfill") or {})}


def feeds_for(kind: str, cfg: dict, start: date, end: date) -> list[dict]:
    """그 주 검색 피드 목록. 질의는 문자열 또는 {q, hl, gl, ceid} (한국어 검색 등)."""
    bc = _cfg(cfg)
    after, before = start - timedelta(days=1), end + timedelta(days=1)  # 경계 날짜도 들어오게, 정확한 기간은 collect가 거른다
    out = []
    for q in bc["queries"].get(kind, []):
        q = q if isinstance(q, dict) else {"q": q}
        params = {"q": f"{q['q']} after:{after.isoformat()} before:{before.isoformat()}",
                  "hl": q.get("hl", bc["hl"]), "gl": q.get("gl", bc["gl"]), "ceid": q.get("ceid", bc["ceid"])}
        out.append({"name": f"Google News 검색 · {q['q']}", "url": f"{GN}?{urllib.parse.urlencode(params)}"})
    return out


def throttled(fetcher=None, delay: float = 1.5):
    """요청 사이 delay초 — 검색 서비스에 몰아서 요청하지 않게."""
    fetcher = fetcher or collect.fetch
    last = [0.0]

    def f(url, timeout=15):
        wait = delay - (time.monotonic() - last[0])
        if wait > 0:
            time.sleep(wait)
        try:
            return fetcher(url, timeout)
        finally:
            last[0] = time.monotonic()

    return f


def week_ends(frm: date, to: date) -> list[date]:
    """frm~to 안의 금요일(리포트 기간 끝 = 토 배치의 전날)."""
    d = frm + timedelta(days=(4 - frm.weekday()) % 7)
    out = []
    while d <= to:
        out.append(d)
        d += timedelta(days=7)
    return out


def last_end(today: date | None = None) -> date:
    """가장 최근에 끝난 리포트 주의 금요일 (오늘이 토요일이면 어제)."""
    today = today or datetime.now(timezone.utc).date()
    return today - timedelta(days=(today.weekday() - 4) % 7 or 7)


def run(frm: date, to: date | None = None, kinds=("ai", "stock"), *, replace: bool = False, dry_run: bool = False,
        db_path=None, fetcher=None, delay: float | None = None, log=print, source=None) -> list[dict]:
    if offline() and fetcher is None:
        raise RuntimeError("PF_OFFLINE=1 — 보충 생성은 인터넷에서 기사를 찾으므로 온라인(PF_OFFLINE=0)에서 실행")
    cfg = generate.config()
    bc = _cfg(cfg)
    if not any(bc["queries"].get(k) for k in kinds):
        raise RuntimeError("config/briefing.yaml에 backfill.queries가 없음")
    to = min(to or last_end(), last_end())
    f = throttled(fetcher, bc["delay_s"] if delay is None else delay)
    lb = cfg.get("schedule", {}).get("lookback_days", 7)
    rows = []
    for end in week_ends(frm, to):
        start = end - timedelta(days=lb - 1)
        y, w = db.week_of(end)
        for kind in kinds:
            row = {"kind": kind, "end": end.isoformat(), "week": f"{y}-W{w:02d}"}
            with db.session(db_path) as con:
                old = db.any_report(con, kind, y, w)
            if old is not None and not replace:
                rows.append({**row, "result": "건너뜀", "why": f"이미 있음 #{old['id']}"})
                log(f"  건너뜀 {kind:5} {row['week']} (이미 있음 #{old['id']})")
                continue
            c2 = copy.deepcopy(cfg)
            c2["kinds"][kind]["feeds"] = feeds_for(kind, cfg, start, end)
            t0 = time.perf_counter()
            try:
                if dry_run:
                    s_dt, e_dt = collect.period(end, lb)
                    fr = collect.gather(kind, c2, s_dt, e_dt, fetcher=f)
                    bad = [n for n, x in fr.feeds.items() if not x["ok"]]
                    srcs = len({a.source for a in fr.articles})
                    rows.append({**row, "result": "확인", "n_articles": len(fr.articles), "sources": srcs,
                                 "feeds_failed": bad})
                    log(f"  확인   {kind:5} {row['week']} 기사 {len(fr.articles)}건 · 출처 {srcs}곳"
                        + (f" · 실패 {len(bad)}개 질의" if bad else "")
                        + (f" — 예: {fr.articles[0].title[:70]}" if fr.articles else ""))
                    continue
                meta = {"backfill": "google-news", "backfilled_at": datetime.now(timezone.utc).isoformat(timespec="seconds")}
                if old is not None:
                    res = generate.regenerate(kind, end, cfg=c2, fetcher=f, db_path=db_path, extra_meta=meta, source=source)
                else:
                    res = generate.generate(kind, end, cfg=c2, fetcher=f, db_path=db_path, replace=False,
                                            extra_meta=meta, source=source)
                    if not res.get("n_articles") and res.get("report_id"):  # 빈 리포트는 남기지 않는다 (다음에 다시 시도)
                        with db.session(db_path) as con:
                            db.hard_delete(con, res["report_id"])
                        res = {**res, "report_id": None}
                ok = bool(res.get("report_id")) and bool(res.get("n_articles")) and not res.get("kept_old")
                rows.append({**row, "result": "저장" if ok else "기사 없음", **res})
                log(f"  {'저장' if ok else '기사없음'} {kind:5} {row['week']} 기사 {res.get('n_articles', 0)}건 · "
                    f"{res.get('status', '—')} · {time.perf_counter() - t0:.0f}s"
                    + (f" · 실패 질의 {len(res['feeds_failed'])}개" if res.get("feeds_failed") else ""))
            except Exception as e:  # 한 주가 실패해도 다음 주로
                rows.append({**row, "result": "실패", "why": f"{type(e).__name__}: {e}"[:200]})
                log(f"  실패   {kind:5} {row['week']} {type(e).__name__}: {e}"[:200])
    return rows
