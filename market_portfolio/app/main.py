"""market.sielain.com 진입점. 화면 순서는 탑다운: I. 시장 개요 → II. 매크로 → III. 캘린더 → IV. 그룹 → V. 종목 → VI. 주간 동향.

위: 메뉴 탭(I~VI) + 관심 그룹 칩. 아래: 가운데 화면 | 오른쪽 종합 인사이트 패널(7:3, 항상 표시, 스크롤 고정).
패널은 화면보다 먼저 그린다(화면의 st.stop()에 영향받지 않게). 위젯 선택값은 다시 실행되기 전에
session_state에 들어가므로, 화면에서 고른 종목·그룹이 패널에 그대로 반영된다.
"""

from __future__ import annotations

import streamlit as st

from common import footer, topbar
from panel import render as render_panel

st.set_page_config(page_title="Portfolio · 실적 반응", page_icon="📈", layout="wide")

pages = [
    st.Page("views/overview.py", title="I. 시장 개요", url_path="overview", default=True),
    st.Page("views/macro.py", title="II. 매크로 국면", url_path="macro"),
    st.Page("views/calendar.py", title="III. 실적 캘린더", url_path="calendar"),
    st.Page("views/group.py", title="IV. 그룹 상세", url_path="group"),
    st.Page("views/ticker.py", title="V. 종목 상세", url_path="ticker"),
    st.Page("views/briefing.py", title="VI. 주간 동향", url_path="briefing"),
    st.Page("views/admin.py", title="관리", url_path="admin"),  # VI 리포트 삭제·복구·다시 생성·이관 (F22 3단계)
]

# 화면 구성 (12-03): 메뉴는 위 탭, 관심 그룹은 탭 바로 아래 칩 — 왼쪽 사이드바를 없애고
# 그 폭을 가운데 화면과 오른쪽 종합 인사이트 패널에 7:3으로 나눈다 (12-15: 4:1에서 패널 1.5배).
LAYOUT_CSS = """
<style>
/* 위 메뉴 탭: 글자 약 2배(14 → 28px), 머리 높이도 맞춰 키운다 (12-03) */
header[data-testid="stHeader"] { height: 5rem; }
a[data-testid="stTopNavLink"] { height: auto; padding: 0.35rem 0.9rem; }
a[data-testid="stTopNavLink"] span, a[data-testid="stTopNavLink"] p { font-size: 28px; line-height: 1.3; }
@media (min-width: 900px) {
  div[data-testid="stMainBlockContainer"] { padding-left: 3rem; padding-right: 3rem; padding-top: 6.5rem; }
}
</style>
"""

nav = st.navigation(pages, position="top")
st.html(LAYOUT_CSS)
topbar()
center, right = st.columns([2.2, 1], gap="large")  # 간격을 빼고 보이는 폭이 7:3 (12-15: 패널 1.5배)
with right:  # 패널을 먼저 그린다 — 화면이 자료 없음으로 st.stop()해도 패널은 남도록
    render_panel(nav.url_path)
with center:
    nav.run()
    footer()
