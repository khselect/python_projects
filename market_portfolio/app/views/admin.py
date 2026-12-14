"""관리 — VI. 주간 동향 리포트 삭제·복구·다시 생성, 과거 자료 이관 (F22 3단계).

이 화면만 briefing.db에 쓴다(삭제 표시·복구·완전 삭제·요청 추가·이관). 생성은 몇 분 걸리고 Ollama를 쓰므로
여기서 돌리지 않고 요청만 넣는다 → 배치 컨테이너(market-jobs 스케줄러)가 1분 안에 집어 처리한다.
사이트는 Cloudflare Access 뒤(본인만)라 별도 로그인은 두지 않는다.
"""

from __future__ import annotations

from datetime import date, datetime, timedelta

import pandas as pd
import streamlit as st

from pf.briefing import db, view
from pf.briefing.generate import report_period
from pf.briefing.importer import SUFFIXES, import_uploads

KIND = view.KIND_LABEL
STATUS = {**view.STATUS_LABEL, "partial": "AI 해설 일부"}
REQ_STATUS = {"queued": "대기", "running": "생성 중", "done": "완료", "failed": "실패", "cancelled": "취소"}
STATE = {"live": "보이는 리포트", "deleted": "삭제 표시", "all": "전체"}


def _kst(ts: str | None) -> str:
    if not ts:
        return ""
    return datetime.fromisoformat(ts).astimezone(view.KST).strftime("%m-%d %H:%M")


def _last_batch_end() -> date:
    """가장 최근 정기 배치 회차의 기간 마지막 날 (토 08:00 배치 → 전날 금요일)."""
    from pf.config import load_briefing
    from pf.jobs.scheduler import DAYS

    wd = DAYS.index(load_briefing().get("schedule", {}).get("weekday", "SAT").upper()[:3])
    d = date.today()
    while d.weekday() != wd:
        d -= timedelta(days=1)
    return report_period(d)[1]


def _done(msg: str) -> None:
    """쓰기 뒤: 다른 화면(VI·I 카드)의 캐시를 비우고 결과를 한 번 보여준다."""
    st.cache_data.clear()
    st.session_state["admin_msg"] = msg
    st.session_state["adm_ver"] = st.session_state.get("adm_ver", 0) + 1  # 표 선택 초기화 (지운 행 번호가 다른 리포트를 가리키지 않게)
    st.rerun()


st.title("관리")
st.caption("VI. 주간 동향 리포트의 삭제·복구·다시 생성과 과거 자료 이관 · 삭제는 먼저 표시만 하고 "
           "30일 뒤 완전히 지웁니다 · 생성은 맥미니 배치 컨테이너가 요청을 받아 처리합니다(로컬 AI, 한 건 몇 분)")
if msg := st.session_state.pop("admin_msg", None):
    st.success(msg)

try:
    con = db.connect()
except Exception as e:  # 읽기 전용 볼륨 등
    st.error(f"주간 동향 DB를 쓰기로 열 수 없습니다: {type(e).__name__}: {e}")
    st.stop()

with con:
    stt = db.stats(con)
    runs = db.last_runs(con, 1)
cols = st.columns(5)
cols[0].metric("보이는 리포트", f"{stt['live']}건", help="VI 화면에 보이는 리포트 (이관 자료 포함)")
cols[1].metric("이관 자료", f"{stt['imported']}건")
cols[2].metric("삭제 표시", f"{stt['deleted']}건", help="화면·키워드 합계에서 빠지고, 30일 뒤 완전히 지워집니다. 그 전에는 복구할 수 있습니다")
cols[3].metric("저장 기사", f"{stt['articles']}건", help="리포트가 인용한 기사. 리포트를 완전히 지우면 다른 리포트가 쓰지 않는 기사도 함께 지웁니다")
cols[4].metric("대기·생성 중 요청", f"{stt['queued']}건")
if runs:
    r0 = runs[0]
    st.caption(f"마지막 생성: {_kst(r0['finished_at'])} KST · {KIND.get(r0['kind'], r0['kind'])} · "
               f"{'정상' if r0['ok'] else '실패·기사 없음'} · DB {db.DB_PATH}")

tab_list, tab_new, tab_queue, tab_import = st.tabs(["리포트 관리", "새로 생성 요청", "요청 대기열", "과거 자료 이관"])

# ── 리포트 관리 ────────────────────────────────────────────────────
with tab_list:
    f1, f2, f3 = st.columns([1.2, 1, 1.4])
    kind = f1.pills("종류", ["all", "ai", "stock"], format_func=lambda k: {"all": "전체", **KIND}[k],
                    default="all", key="adm_kind", required=True)
    with con:
        allrows = db.list_reports(con, kind=None if kind == "all" else kind, include_deleted=True)
    years = sorted({int(r["period_end"][:4]) for r in allrows}, reverse=True)
    year = f2.selectbox("연도", ["all", *years], format_func=lambda y: "전체" if y == "all" else f"{y}년", key="adm_year")
    state = f3.pills("상태", list(STATE), format_func=STATE.get, default="live", key="adm_state", required=True)
    rows = [r for r in allrows
            if (year == "all" or r["period_end"].startswith(str(year)))
            and (state == "all" or (state == "deleted") == bool(r["deleted_at"]))]
    if not rows:
        st.info("조건에 맞는 리포트가 없습니다.")
    else:
        df = pd.DataFrame([{
            "번호": r["id"], "종류": KIND[r["kind"]], "주차": f"{r['iso_year']}-W{r['iso_week']:02d}",
            "기간": f"{r['period_start']} ~ {r['period_end']}",
            "출처": "이관" if r["origin"] == "import" else "보충" if r.get("backfill") else "배치", "상태": STATUS.get(r["status"], r["status"]),
            "기사": r["n_articles"], "모델": r["model"] or "", "만든 때(KST)": _kst(r["created_at"]),
            "삭제 표시": _kst(r["deleted_at"]), "완전 삭제 예정": db.purge_due(r["deleted_at"]) or "",
        } for r in rows])
        ev = st.dataframe(df, hide_index=True, width="stretch", on_select="rerun",
                          selection_mode="multi-row",
                          key=f"adm_table_{kind}_{year}_{state}_{st.session_state.get('adm_ver', 0)}",
                          column_config={"기사": st.column_config.NumberColumn(help="인용 기사 수 (이관 자료는 링크 수)")})
        sel = [rows[i] for i in ev.selection.rows]
        live = [r for r in sel if not r["deleted_at"]]
        dead = [r for r in sel if r["deleted_at"]]
        st.caption(f"표에서 왼쪽 칸을 눌러 고르세요 · 고른 리포트 {len(sel)}건 (보이는 {len(live)} · 삭제 표시 {len(dead)})")

        a1, a2, a3, a4 = st.columns(4)
        if a1.button(f"삭제 표시 ({len(live)})", disabled=not live, width="stretch",
                     help="VI 화면·키워드 합계에서 뺍니다. 30일 안에는 복구할 수 있습니다. 스케줄러도 이 주를 다시 만들지 않습니다"):
            with con:
                n = sum(db.soft_delete(con, r["id"]) for r in live)
            _done(f"{n}건을 삭제 표시했습니다. 30일 뒤 완전히 지워집니다.")
        if a2.button(f"복구 ({len(dead)})", disabled=not dead, width="stretch",
                     help="같은 주에 보이는 리포트가 이미 있으면 복구하지 않습니다 (그 리포트를 먼저 삭제 표시)"):
            with con:
                ok = [r["id"] for r in dead if db.restore(con, r["id"])]
            skip = len(dead) - len(ok)
            _done(f"{len(ok)}건 복구" + (f" · {skip}건은 같은 주에 보이는 리포트가 있어 건너뜀" if skip else ""))
        if a3.button(f"다시 생성 요청 ({len(sel)})", disabled=not sel, width="stretch",
                     help="같은 종류·주를 새로 만듭니다. 기존 리포트는 삭제 표시로 옮겨 두므로 결과가 나쁘면 복구할 수 있습니다"):
            with con:
                ids = [db.enqueue(con, r["kind"], r["period_end"]) for r in {(r["kind"], r["period_end"]): r for r in sel}.values()]
            n = sum(i is not None for i in ids)
            _done(f"다시 생성 요청 {n}건을 넣었습니다" + (f" (이미 대기 중 {len(ids) - n}건)" if len(ids) > n else "")
                  + ". '요청 대기열'에서 진행을 확인하세요.")
        with a4:
            sure = st.checkbox("되돌릴 수 없음을 확인", key="adm_sure", disabled=not dead)
            if st.button(f"완전 삭제 ({len(dead)})", disabled=not (dead and sure), type="primary", width="stretch",
                         help="삭제 표시된 리포트만. 섹션·키워드·다른 리포트가 쓰지 않는 기사·이관 원본까지 지웁니다"):
                with con:
                    for r in dead:
                        db.hard_delete(con, r["id"])
                for r in dead:
                    if p := view.original_file(r):
                        p.unlink(missing_ok=True)
                st.session_state.pop("adm_sure", None)
                _done(f"{len(dead)}건을 완전히 지웠습니다.")

        old = [r for r in sel if (date.today() - date.fromisoformat(r["period_end"])).days > 14]
        if any(r["origin"] == "import" for r in sel) or old:
            st.warning("고른 리포트 중 이관 자료나 2주보다 오래된 주가 있습니다. RSS는 최근 1~2주 기사만 주므로 다시 생성하면 "
                       "기사가 적거나 없을 수 있습니다. 기사가 0건이면 기존 리포트를 그대로 둡니다.")

# ── 새로 생성 요청 ──────────────────────────────────────────────────
with tab_new:
    st.markdown("빠진 주나 이번 주를 지금 만들 때 씁니다. 기간은 **고른 날까지 7일**입니다(토요일 배치는 토~금).")
    n1, n2 = st.columns(2)
    kinds = n1.pills("종류", ["ai", "stock"], format_func=KIND.get, default=["ai", "stock"],
                     selection_mode="multi", key="adm_new_kind")
    end = n2.date_input("기간 마지막 날", value=_last_batch_end(), max_value=date.today(), key="adm_new_end",
                        help="기본값은 가장 최근 정기 배치(토요일)의 기간 마지막 날(금요일)")
    s, e = report_period(end + timedelta(days=1))
    y, w = db.week_of(end)
    st.caption(f"만들 기간: {s} ~ {e} · {y}-W{w:02d}")
    with con:
        exist = [k for k in kinds or [] if db.live_report(con, k, y, w)]
    if exist:
        st.info(f"이 주에는 이미 {', '.join(KIND[k] for k in exist)} 리포트가 있습니다. 요청하면 기존 것은 삭제 표시로 옮기고 새로 만듭니다.")
    if (date.today() - end).days > 14:
        st.warning("2주보다 오래된 주입니다. RSS에 남은 기사가 적어 리포트가 비거나 짧을 수 있습니다.")
    if st.button("생성 요청", disabled=not kinds, type="primary"):
        with con:
            ids = [db.enqueue(con, k, e.isoformat()) for k in kinds]
        _done(f"생성 요청 {sum(i is not None for i in ids)}건을 넣었습니다. 배치 컨테이너가 1분 안에 처리를 시작합니다.")

# ── 요청 대기열 ────────────────────────────────────────────────────
with tab_queue:
    with con:
        reqs = db.list_requests(con, 30)
    if not reqs:
        st.info("요청이 없습니다.")
    else:
        if any(q["status"] in ("queued", "running") for q in reqs):
            st.caption("배치 컨테이너가 1분마다 확인해 한 건씩 처리합니다(한 건 몇 분). 새로 보려면 아래 버튼을 누르세요.")
        st.button("새로 고침", key="adm_reload")
        st.dataframe(pd.DataFrame([{
            "번호": q["id"], "상태": REQ_STATUS[q["status"]], "종류": KIND[q["kind"]], "기간 마지막 날": q["period_end"],
            "요청(KST)": _kst(q["requested_at"]), "시작": _kst(q["started_at"]), "끝": _kst(q["finished_at"]),
            "결과": q["info"].get("error") or (f"{STATUS.get(q['info'].get('status'), '')} · 기사 {q['info'].get('n_articles', '')}건 · "
                                             f"리포트 #{q['info'].get('report_id')}" if q["status"] == "done" else ""),
        } for q in reqs]), hide_index=True, width="stretch")
        waiting = [q for q in reqs if q["status"] == "queued"]
        if waiting:
            c = st.selectbox("대기 중 요청 취소", [q["id"] for q in waiting],
                             format_func=lambda i: next(f"#{q['id']} {KIND[q['kind']]} ~{q['period_end']}" for q in waiting if q["id"] == i))
            if st.button("취소"):
                with con:
                    ok = db.cancel_request(con, c)
                _done("요청을 취소했습니다." if ok else "이미 처리가 시작되어 취소하지 못했습니다.")
    st.caption("운영 명령으로 보기·바로 처리: `docker compose exec market-app python -m pf.jobs.run briefing-queue [--run]`")

# ── 과거 자료 이관 ──────────────────────────────────────────────────
with tab_import:
    st.markdown("예전 스킬이 만든 리포트(HTML·DOCX·MD)를 올리면 종류·기간을 알아내 VI에 넣습니다. "
                "파일 이름(`ai-trends-2026-11-21.html`)이나 본문의 기간·작성일로 주를 정합니다.")
    ups = st.file_uploader("파일 고르기 (여러 개)", type=[x.lstrip(".") for x in sorted(SUFFIXES)],
                           accept_multiple_files=True, key=f"adm_up_{st.session_state.get('adm_up_n', 0)}")
    replace = st.checkbox("같은 주에 리포트가 있으면 교체", value=False,
                          help="끄면 건너뜁니다. 켜면 기존 리포트를 완전히 지우고 넣습니다")
    i1, i2 = st.columns(2)
    files = [(u.name, u.getvalue()) for u in ups or []]
    if i1.button("확인만 (저장 안 함)", disabled=not files, width="stretch"):
        st.session_state["adm_preview"] = import_uploads(files, replace=replace, dry_run=True)
    if i2.button("이관", disabled=not files, type="primary", width="stretch"):
        res = import_uploads(files, replace=replace)
        st.session_state["adm_preview"] = res
        st.session_state["adm_up_n"] = st.session_state.get("adm_up_n", 0) + 1  # 올린 파일 목록 비우기
        _done(f"이관: 저장 {sum(r['result'] == '저장' for r in res)} · 건너뜀 {sum(r['result'] == '건너뜀' for r in res)}"
              f" · 실패 {sum(r['result'] == '실패' for r in res)}")
    if pv := st.session_state.get("adm_preview"):
        st.dataframe(pd.DataFrame([{
            "파일": r["file"], "결과": r["result"], "종류": KIND.get(r.get("kind"), ""), "기간": r.get("period", ""),
            "섹션": r.get("sections", ""), "링크": r.get("links", ""), "사유": r.get("why", ""),
        } for r in pv]), hide_index=True, width="stretch")
    st.caption("올린 원본은 data/briefing/inbox/에 남고, 저장된 것은 data/briefing/imports/에 리포트 번호와 함께 보관됩니다.")
