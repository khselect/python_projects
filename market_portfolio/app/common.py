"""모든 화면이 공유하는 상단 관심 그룹·상태 줄·고지 문구·도움말."""

from __future__ import annotations

import streamlit as st

import json

from pf.config import load_coverage, load_glossary
from pf.publish.ticker import PUBLISH_DIR
from pf.settings import offline

DISCLAIMER = (
    "정보 제공 목적이며 투자 자문이 아닙니다 · "
    "과거 통계는 미래 수익을 보장하지 않습니다"
)


@st.cache_data
def coverage():
    return load_coverage()


@st.cache_data
def glossary() -> dict:
    return load_glossary()


@st.cache_data(ttl=300)
def latest_asof() -> str:
    """게시된 계산 결과 중 가장 최근 기준일."""
    dates = []
    for p in PUBLISH_DIR.glob("*.json"):
        try:
            dates.append(json.loads(p.read_text(encoding="utf-8"))["asof"])
        except (OSError, ValueError, KeyError):
            continue
    return max(dates) if dates else "—"


@st.cache_data(ttl=300)
def batch_status() -> str:
    """마지막 매일 배치 결과 한 줄 (data/publish/status.json)."""
    p = PUBLISH_DIR.parent / "status.json"
    try:
        st_ = json.loads(p.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return "배치: 기록 없음"
    from datetime import datetime
    from zoneinfo import ZoneInfo

    done = datetime.fromisoformat(st_["finished_at"]).astimezone(ZoneInfo("Asia/Seoul"))
    state = "실패 있음" if not st_.get("ok") else ("일부 누락" if st_.get("warnings") else "정상")
    return f"배치: {done:%m-%d %H:%M} {state}"


def tip(key: str) -> str | None:
    """glossary.yaml의 한 줄 툴팁 (help= 인자용)."""
    item = glossary().get(key)
    return item["tip"] if item else None


def _pick_member() -> None:
    """구성 종목 칩을 누르면: 그 종목을 V로 넘기고 칩 선택은 비운다 (칩은 이동 버튼처럼 쓴다)."""
    t = st.session_state.get("member_pick")
    if t:
        st.session_state["goto_ticker"] = t   # V가 selectbox를 그리기 전에 읽는다 (위젯 키는 화면 이동 때 지워지므로 따로)
        st.session_state["_goto_ticker"] = True
        st.session_state["last_ticker"] = t  # 패널은 화면보다 먼저 그리므로 여기서 미리 바꿔 둔다
    st.session_state["member_pick"] = None


def topbar() -> None:
    """화면 위 탭 바로 아래: 관심 그룹(한 줄 칩) + 데이터 상태 한 줄 (12-03: 왼쪽 사이드바 → 상단)."""
    cov = coverage()
    options = [g.id for g in cov.groups]
    if st.session_state.get("group") not in options:
        st.session_state["group"] = cov.defaults.get("groups", options[:1])[0]
    left, right = st.columns([3, 2], gap="large")
    with left:
        st.pills("관심 그룹", options, format_func=lambda gid: cov.group(gid).name, key="group",
                 required=True, width="content", wrap=True)
    with right:  # 고른 그룹의 구성 종목 — 누르면 V. 종목 상세로
        g = cov.group(st.session_state["group"])
        st.pills(f"{g.name} 구성 종목 — 누르면 V. 종목 상세", list(g.members), key="member_pick",
                 on_change=_pick_member, width="stretch", wrap=True)
    if st.session_state.pop("_goto_ticker", False):
        st.switch_page("views/ticker.py")
    st.caption(f"데이터: {'합성(오프라인)' if offline() else '실데이터'} · 기준일 {latest_asof()} · "
               f"{batch_status()} · LLM 호출: 화면 0회 · 질문할 때만")


def footer() -> None:
    st.divider()
    st.caption(DISCLAIMER)
