"""II. 매크로 국면 — 큰 자금은 어디로 움직이나 (F16). data/publish/macro.json만 읽는다."""

from __future__ import annotations

import json

import pandas as pd
import streamlit as st

from charts import calibration_chart, market_compare, ratio_chart, regime_history, regime_long, score_breakdown
from common import tip
from pf.macro.evaluate import load_eval
from pf.macro.publish import MACRO_PATH, history_path
from pf.synth.rules import fmt_score

SIG = {1.0: "▲ 우호", 0.0: "● 중립", -1.0: "▼ 비우호", None: "— 신호 없음"}
SIG_COLOR = {"▲ 우호": "#1757ac", "● 중립": "#666666", "▼ 비우호": "#c22b2c", "— 신호 없음": "#999999"}


@st.cache_data(ttl=300)
def _history_long():
    p = history_path()
    return json.loads(p.read_text(encoding="utf-8")) if p.exists() else None


@st.cache_data(ttl=300)
def macro():
    return json.loads(MACRO_PATH.read_text(encoding="utf-8")) if MACRO_PATH.exists() else None


def pct(v, signed=True):
    return "—" if v is None else (f"{v * 100:+.1f}%" if signed else f"{v * 100:.1f}%")


def basis(ind: dict) -> str:
    v = ind["values"]
    k = ind["key"]
    if k == "liquidity":
        return (f"GDP 전년비 {v['gdp']:.1f}% − 기준금리 {v['rate']:.2f}% = {v['gap']:+.1f}%p · "
                f"6개월 금리 {v['drate6m']:+.2f}%p") if v.get("gap") is not None else "데이터 부족"
    if k == "commodity":
        return f"DBC 200일선 대비 {pct(v['vs_ma'])} · 52주 고점 대비 {pct(v['vs_high'])}"
    if k == "breadth":
        s = f"RSP/SPY 200일선 대비 {pct(v['vs_ma'])} · 52주 고점 대비 {pct(v['vs_high'])}"
        return s + (" · ⚠️ 지수 고점 근처인데 폭 약화(괴리)" if v.get("divergence") else "")
    if k == "credit":
        return f"하이일드 스프레드 3개월 {v['direction']} (값은 데이터 라이선스상 비공개)" if v.get("direction") else "최근 3년 데이터만 제공"
    if k == "curve":
        d = v.get("days_since_inv")
        since = "역전 이력 없음" if d is None or d >= 10_000 else ("현재 역전" if d == 0 else f"역전 해소 후 {int(d)}일")
        return f"10Y−2Y {v['level']:+.2f}%p · {since}"
    if k == "dollar":
        return f"광의 달러지수 200일선 대비 {pct(v['vs_ma'])} · 6개월 {pct(v['6m'])}"
    if k == "vix":
        return f"VIX {v['level']:.1f} · 최근 1개월 최고 {v['max_1m']:.1f}" if v.get("level") is not None else "데이터 없음"
    if k == "trend":
        if v.get("spx_vs_ma") is None:
            return "데이터 부족"
        return (f"S&P500 200일선 대비 {pct(v['spx_vs_ma'])}·고점 대비 {pct(v['spx_dd'])} · "
                f"나스닥100 200일선 대비 {pct(v['ndx_vs_ma'])}·고점 대비 {pct(v['ndx_dd'])}")
    if k == "sectors":
        return (f"200일선 위 섹터 {v['share'] * 100:.0f}% ({round(v['share'] * v['n'])}/{int(v['n'])}개)"
                if v.get("share") is not None else "데이터 부족")
    if k == "rates":
        return (f"2년물 {v['y2']:.2f}% · 1개월 {v['d1m']:+.2f}%p" if v.get("d1m") is not None else "데이터 부족")
    return ""


st.title("II. 매크로 국면")
st.caption("큰 자금은 어디로 움직이나 — 느린 매크로 층 6개 + 빠른 시장 층 4개, 10개 지표의 방향으로 국면을 판정합니다")

d = macro()
if d is None:
    st.warning("매크로 계산 결과가 아직 없습니다.")
    st.code("docker compose exec market-jobs python -m pf.jobs.run macro", language="bash")
    st.stop()

rng = d.get("score_range", 6)
th = d["thresholds"]
layers = d.get("layers") or {}

# ── 국면 배너 ────────────────────────────────────────────
c1, c2, c3 = st.columns([1, 1.7, 1.8])
c1.metric("국면 점수", f"{fmt_score(d['score'])} / {rng}", help=tip("regime_score"))
c2.metric("국면", d["regime"], help=f"+{th['expansion']} 이상 확장 · {th['riskoff']} 이하 위험회피 · 그 사이 중립·전환 · 급변 규칙 우선")
lay = " · ".join(f"{v['name']} {fmt_score(v['score'])}/{v['n']} ({v['confirm_days']}일 확정)" for v in layers.values())
c3.markdown(
    f"**{d['regime_since']}**부터 이 국면  \n"
    f"기준일 {d['asof']} · 신호 {d['n_signals']}/{rng}개  \n{lay}"
)
stress = d.get("stress") or {}
if stress.get("on"):
    since = f" ({stress['since']}부터)" if stress.get("since") else ""
    if stress.get("entry_today", True):
        why = " · ".join(w for w, on in (("VIX 30 이상", stress.get("vix")), ("나스닥100 고점 대비 −20% 이하", stress.get("ndx_dd"))) if on)
        st.error(f"**급변 규칙 발동{since}** — {why}. 점수와 관계없이 위험회피(급변)로 표시합니다.", icon="⚠️")
    else:
        st.error(f"**급변 규칙 유지{since}** — 진입 조건은 풀렸지만 해제 조건을 기다리는 중입니다 "
                 f"(진정 {stress.get('calm_run', 0)}/{stress.get('exit_days', 5)}거래일). {stress.get('exit_rule', '')}.",
                 icon="⚠️")
    rc = stress.get("recovery")
    if rc:
        st.caption(f"회복 해제까지: VIX 진입 뒤 최고 {rc['vix_peak']:.1f} 대비 {pct(rc['vix_from_peak'])} (기준 {pct(rc['vix_need'], True)}) · "
                   f"나스닥100 진입 뒤 최저 대비 {pct(rc['ndx_from_low'])} (기준 {pct(rc['ndx_need'])})",
                   help=tip("stress"))

# ── 점수 분해 ────────────────────────────────────────────
st.markdown(f"**왜 {fmt_score(d['score'])}점인가 — 지표별 기여**", help="막대 하나가 지표 하나의 확정 신호(+1·0·−1)입니다. 마우스를 올리면 지금 값을 보여줍니다.")
for ind in d["indicators"]:
    ind["basis"] = basis(ind)
labels = {k: v["name"] for k, v in layers.items()} or {"macro": "매크로 층"}
for ind in d["indicators"]:
    ind.setdefault("layer", "macro")
st.plotly_chart(score_breakdown(d["indicators"], labels), width="stretch", config={"displayModeBar": False})

# ── 확률로 보기 (v0.26) ──────────────────────────────────
pr = d.get("prob")
if pr and pr.get("targets"):
    T = pr["targets"]
    st.markdown(f"**확률로 보기 — 향후 {pr['horizon']}거래일**", help=tip("prob_regime"))
    BADGE_S = {"예측력 있음": "blue", "예측력 약함": "orange", "참고 어려움": "gray"}
    cols = st.columns(len(T))
    for col, (k, t) in zip(cols, T.items()):
        with col.container(border=True):
            st.markdown(f"**{t['name']}** · {t['desc']}")
            st.badge(f"{t['strength']} (검증 Brier 개선 {t['eval']['skill']:+.2f} · AUC {t['eval']['auc']:.2f})",
                     color=BADGE_S.get(t["strength"], "gray"))
            m1, m2 = st.columns(2)
            m1.metric("모형 확률", f"{t['p']:.0%}", help=f"90% 구간 {t['lo']:.0%}~{t['hi']:.0%} (계수 불확실성만 — 모형 오차는 아래 '과거 같은 예측 구간'으로 보세요)")
            m2.metric("기본 비율", f"{t['base']:.0%}", help=f"학습 기간({t['train'][0]}~{t['train'][1]}) 전체에서 일어난 비율")
            sb = t.get("same_bin")
            if sb:
                st.caption(f"과거 표본 밖에서 예측이 {sb['bin'][0]:.0%}~{sb['bin'][1]:.0%}였던 {sb['n']:,}일 중 실제 **{sb['obs']:.0%}** "
                           f"(평균 예측 {sb['pred']:.0%})  \n90% 구간 {t['lo']:.0%}~{t['hi']:.0%} · 학습 {t['n_train']:,}일 · 기준일 {pr['asof']}")
    with st.expander("확률 모형 검증 — 보정 그래프와 방법"):
        tabs = st.tabs([t["name"] for t in T.values()])
        for tab, t in zip(tabs, T.values()):
            e = t["eval"]
            with tab:
                st.plotly_chart(calibration_chart(e["calibration"]), width="stretch", config={"displayModeBar": False})
                st.caption(f"표본 밖 {e['period'][0]}~{e['period'][1]} · {e['n_days']:,}일(겹치지 않는 {pr['horizon']}일 묶음 약 {e['n_independent']}개) · "
                           f"실제 비율 {e['rate']:.0%} · Brier {e['brier']:.3f} (기본 비율 {e['brier_base']:.3f}) · log loss {e['logloss']:.3f}. "
                           "점이 대각선 아래면 그 구간에서 모형이 실제보다 높게 말했다는 뜻입니다.")
        st.caption(f"로지스틱 회귀(L2, λ={pr['lambda']:.0f}) · 입력: {', '.join(pr['features'].values())}. "
                   f"검증은 2012년부터 해마다 그 이전 자료로만 다시 학습해 그 해를 예측(라벨 겹침 {pr['horizon']}거래일 제외). "
                   "63거래일 안 −10% 하락 확률은 같은 검증에서 기본 비율보다 거의 나아지지 않아 싣지 않았습니다 — "
                   "변동성은 예측되지만 큰 하락의 시점은 잘 예측되지 않습니다. 국면 점수를 대신하지 않는 참고 정보입니다.")

# ── 비교 기준 (상대 기준) ─────────────────────────────────
if "compare_base" not in st.session_state:
    st.session_state["compare_base"] = "6개월 전"
base_label = st.segmented_control("비교 기준", ["3개월 전", "6개월 전", "1년 전"], key="compare_base")
months = {"3개월 전": "3", "6개월 전": "6", "1년 전": "12"}[base_label or "6개월 전"]
cmp = d["compare"][months]
st.caption(f"{base_label} ({cmp['date']}): 국면 점수 {fmt_score(cmp['score'])} · {cmp['regime']}  →  현재 {fmt_score(d['score'])} · {d['regime']}")

# ── 지표 체크리스트 ───────────────────────────────────────
rows = []
for ind in d["indicators"]:
    before = SIG.get(cmp["signals"][ind["key"]], SIG[None])
    now = SIG.get(ind["signal"], SIG[None])
    rows.append({
        "지표": ind["name"],
        "층": labels.get(ind["layer"], ""),
        base_label: before,
        "현재": now,
        "변화": "전환" if before != now else "",
        "마지막 전환": ind["last_switch"] or "—",
        "근거": basis(ind),
    })
table = pd.DataFrame(rows)
styled = table.style.map(lambda v: f"color: {SIG_COLOR[v]}; font-weight: 600" if v in SIG_COLOR else "",
                         subset=[base_label, "현재"])
st.dataframe(styled, hide_index=True, width="stretch")
with st.expander("ⓘ 지표별 판정 기준"):
    for ind in d["indicators"]:
        st.markdown(f"**{ind['name']}** — {tip(ind['key'])}")

# ── 2년 추이 ─────────────────────────────────────────────
st.markdown("**국면 점수 추이** (주간 · 막대 = 층별 점수, 선 = 합계, 진한 빨강 배경 = 급변 규칙 발동 주)",
            help="위쪽 버튼으로 기간(2년·5년·10년·전체)을 고르고, 아래 막대를 끌어 기간을 옮기거나 양끝을 끌어 넓히고 좁힐 수 있습니다. "
                 "오른쪽 축 = S&P 500(로그 눈금) — 국면이 바뀔 때 지수가 어떻게 움직였는지 함께 봅니다.")
lg = d.get("long")
if lg:
    rr, ra = lg["riskoff_share_recent"], lg["riskoff_share"]
    st.caption(
        f"장기 기준 ({lg['since'][:4]}년 이후 일간): 위험회피였던 날 최근 {lg['years']}년 **{rr:.0%}** · 전체 **{ra:.0%}** — "
        f"확장 최근 {lg['expansion_share_recent']:.0%} · 전체 {lg['expansion_share']:.0%} · "
        f"지금 점수({fmt_score(d['score'])})보다 낮았던 날 {lg['score_lower_share']:.0%}. "
        "국면 점수는 위험자산에 유리한 조건이 몇 개인지(우호도)이지 변동성(안정도)이 아닙니다 — 변동성은 VIX를 보세요. "
        "주가는 천천히 오르고 빨리 떨어지는 경향이 있어 점수는 장기적으로도 양수 쪽에 더 오래 머뭅니다.",
        help="최근 2년 추이만 보면 음수가 드물어 '늘 안정적'으로 보일 수 있어, 같은 계산으로 2007년 이후 전체와 나란히 보여줍니다")
h = d["history"]
hl = _history_long()
if hl and len(hl.get("dates") or []) > len(h["dates"]):
    spx_on = st.toggle("S&P 500 겹쳐 보기", value=True, key="regime_spx")
    st.plotly_chart(regime_long(hl, th["expansion"], th["riskoff"], rng=rng, show_spx=spx_on),
                    width="stretch", config={"displayModeBar": False})
    st.caption(f"{hl['since'][:4]}년 이후 주간 {len(hl['dates'])}개 · 처음에는 최근 2년 — 버튼이나 아래 스크롤 막대로 기간 이동")
else:  # 장기 이력이 아직 없으면(배포 직후 배치 전) 2년만
    st.plotly_chart(
        regime_history(h["dates"], h["score"], th["expansion"], th["riskoff"], macro=h.get("macro"), market=h.get("market"),
                       stress=h.get("stress"), rng=rng),
        width="stretch", config={"displayModeBar": False},
    )
# ── 자산군 가이드 (F17) ──────────────────────────────────
ag = d.get("assets")
if ag and ag.get("stats", {}).get(ag["current"]):
    cur, hz, S = ag["current"], ag["horizon"], ag["stats"]
    names = {a["ticker"]: a for a in ag["assets"]}
    BADGE = {"과거 강세 우위": "blue", "과거 약세 우위": "red"}
    st.markdown(f"**자산군 가이드 — 과거 '{cur}' 국면이었던 날 이후 {hz}거래일 수익률**", help=tip("asset_guide"))
    cs = [c for _ in range(0, len(ag["cards"]), 2) for c in st.columns(2)]  # 2×2 — 숫자 두 개가 잘리지 않게
    for col, t in zip(cs, ag["cards"]):
        s, base, a = S[cur][t], S["전체 기간"][t], names[t]
        with col.container(border=True):
            st.markdown(f"**{a['class']}** · {a['name']}")
            st.badge(s["badge"] + (" · 참고용" if s["reference"] else ""),
                     color="gray" if s["reference"] else BADGE.get(s["badge"], "gray"))
            if s["median"] is None:
                st.caption("이 국면의 과거 표본 없음")
                continue
            m1, m2 = st.columns(2)
            m1.metric("중앙값", pct(s["median"]), help="같은 국면 날짜들의 이후 수익률 중앙값")
            m2.metric("하위 10%", pct(s["q10"]), help="10번 중 1번은 이보다 나빴던 값 (손실 쪽)")
            ci = f" · 90% 신뢰구간 {pct(s['ci'][0])}~{pct(s['ci'][1])}" if s["ci"] else ""
            st.caption(f"상승 확률 {s['p_up']:.0%} · 상위 10% {pct(s['q90'])}{ci}  \n"
                       f"전체 기간 대비 **{s['vs_all'] or '—'}** (중앙값 {pct(base['median'])} · 상승 {base['p_up']:.0%}) · "
                       f"표본 {s['n_days']:,}일 · {s['n_episodes']}구간")
    with st.expander("국면별 비교 표 (6개 자산 · 4개 국면 · 전체 기간)"):
        sel = st.segmented_control("국면", ag["regimes"], default=cur, key="asset_regime") or cur
        rows = []
        for a in ag["assets"]:
            s = S[sel][a["ticker"]]
            rows.append({
                "자산군": a["class"], "ETF": a["name"],
                "중앙값": pct(s["median"]), "상승 확률": "—" if s["p_up"] is None else f"{s['p_up']:.0%}",
                "하위 10%": pct(s["q10"]), "상위 10%": pct(s["q90"]),
                "중앙값 90% 신뢰구간": f"{pct(s['ci'][0])} ~ {pct(s['ci'][1])}" if s["ci"] else "—",
                "표본": f"{s['n_days']:,}일 · {s['n_episodes']}구간",
                "읽기": s["badge"] + (" · 참고용" if s["reference"] else ""),
                "전체 기간 대비": s["vs_all"] or "—",
            })
        st.dataframe(pd.DataFrame(rows), hide_index=True, width="stretch")
    st.caption(
        f"기간 {ag['since']}~{ag['until']} (이후 {hz}거래일 수익률이 있는 마지막 날까지) · 일간 · 배당 포함 수정 종가. "
        f"국면 라벨은 화면과 같은 계산(그날까지의 정보만). 같은 국면 날짜들의 수익률은 기간이 겹치므로, "
        f"연속된 같은 국면을 1구간으로 세고 신뢰구간도 구간 단위 부트스트랩({ag['n_boot']:,}회)으로 냅니다 — "
        f"구간 {ag['min_episodes']}개 미만은 참고용. 배지: 중앙값 > 0 이고 상승 확률 ≥ 55% → 과거 강세 우위, "
        "중앙값 < 0 이고 ≤ 45% → 과거 약세 우위. '전체 기간 대비'는 신뢰구간이 전체 기간 중앙값을 벗어날 때만 높음·낮음. "
        "국면 경계는 같은 기간의 검증을 보고 정한 것이라 표본 안 결과입니다. 과거 통계 기반 참고 정보입니다.")
else:
    st.caption("자산군 가이드(F17)는 다음 매크로 배치 뒤 표시됩니다.")

# 지수 비교 배경용: 급변 주는 위험회피로
eff = [th["riskoff"] if st_ else sc for sc, st_ in zip(h["score"], h.get("stress") or [False] * len(h["score"]))]

# ── 검증: 과거 스트레스 구간을 얼마나 빨리 잡았나 ───────────
ev = load_eval()
if ev:
    vs = ev["variants"]
    v6, v10 = vs["v6"], vs["v10"]
    vi = vs.get("v10h")  # 직전 안 v0.22(수준 해제) — 없으면(배포 직후 옛 JSON) v0.21
    vi_name = "v0.22" if vi else "v0.21"
    vi = vi or vs.get("v10i")
    with st.expander(f"검증 — 과거 하락 구간 탐지 ({ev['period'][0][:4]}~{ev['period'][1][:4]}, 설계안 {len(vs)}개 비교)"):
        def cmp(key, fmt):
            parts = [f"{vi_name} {fmt(vi[key])}"] if vi and vi.get(key) is not None else []
            return " · ".join(parts + [f"기존안 {fmt(v6[key])}"])

        k = st.columns(4)
        k[0].metric("탐지 (현재안)", f"{v10['detected']}/{v10['detected'] + v10['missed']}",
                    cmp("detected", lambda x: str(x)), delta_color="off", delta_arrow="off")
        md = lambda x: "—" if x is None else f"{x:+.0f}일"  # noqa: E731
        k[1].metric("−10% 도달일 대비 (중앙)", md(v10["median_vs_confirm10"]), cmp("median_vs_confirm10", md),
                    delta_color="off", delta_arrow="off",
                    help="음수면 S&P 500이 52주 고점 대비 −10%에 닿기 전에 위험회피로 바뀌었다는 뜻 (거래일)")
        k[2].metric("오경보 (연)", f"{v10['false_alarms_per_year']:.2f}", cmp("false_alarms_per_year", lambda x: f"{x:.2f}"),
                    delta_color="off", delta_arrow="off",
                    help="위험회피로 들어갔는데 이후 63거래일 최대 낙폭이 −7%보다 얕았던 횟수")
        k[3].metric("위험회피 비중", f"{v10['riskoff_share']:.0%}", cmp("riskoff_share", lambda x: f"{x:.0%}"),
                    delta_color="off", delta_arrow="off", help="전체 기간 중 위험회피(점수 ≤ 하단 또는 급변)였던 날의 비율")
        if "false_riskoff_share" in v10:
            k2 = st.columns(4)
            k2[0].metric("헛 위험회피 일수", f"{v10['false_riskoff_share']:.0%}", cmp("false_riskoff_share", lambda x: f"{x:.0%}"),
                         delta_color="off", delta_arrow="off",
                         help="하락 구간(고점 30일 전 ~ 저점) 밖에서 위험회피였던 날의 비율. 오경보 횟수는 진입만 세므로, "
                              "오래 머무는 설계의 비용은 이 값으로 봅니다")
            if "rebound_lag_share" in v10:
                k2[2].metric("└ 반등 지연", f"{v10['rebound_lag_share']:.1%}", cmp("rebound_lag_share", lambda x: f"{x:.1%}"),
                             delta_color="off", delta_arrow="off",
                             help="헛 위험회피 중 저점 뒤 63거래일 안 — 하락은 끝났는데 아직 위험회피로 남아 반등 초기를 늦게 인정한 날")
                k2[3].metric("└ 순수 헛경보", f"{v10['pure_false_share']:.1%}", cmp("pure_false_share", lambda x: f"{x:.1%}"),
                             delta_color="off", delta_arrow="off",
                             help="헛 위험회피 중 나머지 — 하락 구간과도 반등기와도 무관하게 위험회피였던 날")
            k2[1].metric("하락 구간 중 위험회피", f"{v10['riskoff_in_episodes']:.0%}", cmp("riskoff_in_episodes", lambda x: f"{x:.0%}"),
                         delta_color="off", delta_arrow="off", help="하락 구간(고점 30일 전 ~ 저점) 날 중 위험회피였던 비율 — 높을수록 하락을 오래 잡고 있음")
        if v10.get("p_dd10_riskoff") is not None:
            k3 = st.columns(4)
            k3[0].metric("−10% 낙폭 확률 · 위험회피", f"{v10['p_dd10_riskoff']:.0%}", cmp("p_dd10_riskoff", lambda x: f"{x:.0%}"),
                         delta_color="off", delta_arrow="off",
                         help="위험회피였던 날부터 63거래일 안에 S&P 500이 −10% 이상 빠진 비율 — 그 외 날보다 높을수록 위험을 잘 가른다는 뜻")
            k3[1].metric("· 그 외", f"{v10['p_dd10_other']:.0%}", cmp("p_dd10_other", lambda x: f"{x:.0%}"),
                         delta_color="off", delta_arrow="off", help="위험회피가 아니었던 날의 같은 비율 (기준선)")

        def cell(r):
            if r["detected"] is None:
                return "놓침"
            if r["already_on"]:
                return "고점 전부터 위험회피"
            return f"{r['detected']} (고점 후 {r['lag_from_peak']}일 · −10% 대비 {r['vs_confirm10']:+d}일)"

        rows = []
        for i, e in enumerate(ev["episodes"]):
            row = {"고점": e["peak"], "저점": e["trough"], "낙폭": f"{e['depth'] * 100:.1f}%", "기존안(6개)": cell(v6["per_episode"][i])}
            if vi:
                row[f"{vi_name}"] = cell(vi["per_episode"][i])
            row["현재안"] = cell(v10["per_episode"][i])
            rows.append(row)
        st.dataframe(pd.DataFrame(rows), hide_index=True, width="stretch")
        st.caption(f"하락 구간 = S&P 500이 52주 고점 대비 {ev['rules']['episode_dd'] * 100:.0f}% 이상 빠진 구간. "
                   "기존안은 매크로 6개·경계 ±3, v0.22는 10개·경계 ±4 + 급변 규칙(해제: VIX 25 미만·나스닥100 −15%보다 회복이 "
                   "5거래일 연속), 현재안(v0.25)은 여기에 회복 해제(VIX 진입 뒤 최고의 절반 이하·나스닥100 진입 뒤 최저 +20%)와 "
                   "새 충격만 재진입을 더한 것. "
                   f"{ev.get('note', '')}. 과거 구간에 맞춰 경계를 고르면 과적합이 될 수 있어, 경계를 바꿀 때는 근거를 PLAN에 기록합니다.")

        # ── 참고: 회사채 금리와 주가 하락 (서술 통계, v0.27) ──
        bc = ev.get("bond_check")
        if bc:
            with st.container(border=True):
                st.markdown("**참고 — 우량 회사채 금리가 오르면 주가가 크게 빠지나?** (서술 통계 · 신호 아님)",
                            help=tip("bond_check"))
                nw, b = bc["now"], bc["base"]
                c = st.columns(3)
                c[0].metric("AAA 회사채 금리", f"{nw['aaa']:.2f}%", help=f"Moody's AAA (FRED {bc['series']}) · {nw['date']}")
                c[1].metric("1년 저점 대비", f"{nw['rise']:+.2f}%p",
                            help="금리가 1%p 오르면 듀레이션 8 정도의 우량 회사채 가격은 약 8% 내립니다")
                c[2].metric("고점 근처 날 중 위치", f"상위 {max(1, round((1 - nw['pct']) * 100))}%",
                            help=f"S&P 500이 고점 −3% 이내였던 {b['n_days']:,}일의 같은 값 분포에서 (중앙 {b['median']:+.2f}%p · 90% {b['p90']:+.2f}%p)")
                st.caption(f"S&P 500 52주 고점 대비 −10% 이상 하락 {bc['n_episodes']}번({bc['period'][0][:4]}~) — 고점일의 금리 상승 중앙 "
                           f"**{bc['pre_median']:+.2f}%p**, 평소 고점 근처 날 중앙 {b['median']:+.2f}%p (하락 직전 값의 평균 백분위 {bc['pre_pct_mean']:.2f}, 우연이면 0.50)")
                rows = [{"상승 기준": f"+{x['thr']:.2f}%p 이상", "켜진 날 비율": f"{x['share_days']:.0%}",
                         "그 뒤 126거래일 안 −10% 하락": "—" if x["precision"] is None else f"{x['precision']:.0%}",
                         "하락 중 고점 전 63일 안 켜짐": f"{x['caught']}/{bc['n_episodes']}"} for x in bc["signals"]]
                rows.insert(0, {"상승 기준": "기준선 (조건 없음)", "켜진 날 비율": "—",
                                "그 뒤 126거래일 안 −10% 하락": f"{b['fall_rate']:.0%}", "하락 중 고점 전 63일 안 켜짐": "—"})
                st.dataframe(pd.DataFrame(rows), hide_index=True, width="stretch")
                st.caption("하락 구간별 직전 회사채 금리 (최근 순)")
                er = pd.DataFrame([{"고점": e["peak"], "저점": e["trough"], "낙폭": f"{e['depth']:.0%}", "AAA 금리": f"{e['aaa']:.2f}%",
                                    "1년 저점 대비(고점일)": f"{e['rise']:+.2f}%p", "고점 전 63일 최대": f"{e['rise_pre_max']:+.2f}%p",
                                    "고점 근처 날 중 백분위": f"{e['pct']:.2f}"} for e in reversed(bc["episodes"])])
                st.dataframe(er, hide_index=True, width="stretch", height=240)
                eps_s = sorted(bc["episodes"], key=lambda e: e["rise"])
                big = " · ".join(f"{e['peak'][:7]}({e['rise']:+.2f})" for e in eps_s[-2:][::-1])
                small = " · ".join(f"{e['peak'][:7]}({e['rise']:+.2f})" for e in eps_s[:2])
                precs = [x["precision"] for x in bc["signals"] if x["precision"] is not None]
                gap = max((abs(x - b["fall_rate"]) for x in precs), default=None)
                verdict = ("상승 기준에 닿은 날이 없어 기준선과 비교할 수 없습니다" if gap is None else
                           "그 수준이 된 뒤 하락 비율이 기준선과 거의 같습니다(차이 5%p 이내)" if gap <= 0.05 else
                           "그 수준이 된 뒤 하락 비율이 기준선과 다르지만 하락 구간 수가 적어 신호로 쓰지 않습니다")
                st.caption(f"읽는 법: 직전 상승이 컸던 하락 {big}, 작았던 하락 {small}. {verdict}. "
                           "국면 점수·확률 모형에는 넣지 않고 과거 맥락으로만 보여줍니다. Moody's AAA 금리는 비공개 운영 단계 전용 데이터입니다.")

# ── 지수 비교 (Nasdaq-100 · S&P 100) ─────────────────────
mk = d.get("markets")
if mk:
    st.markdown("**지수 비교 — Nasdaq-100 · S&P 100** (같은 2년, 시작 주 = 100)")
    k = st.columns(len(mk["series"]) + 1)
    for i, t in enumerate(mk["series"]):
        k[i].metric(mk["names"][t], f"{mk['change'][t] * 100:+.1f}%", help="2년 전 같은 주 대비 (주간 종가 기준)")
    k[-1].metric("QQQ/OEF 비율", f"{mk['ratio'][-1] - 100:+.1f}%", help="+면 기술주 중심(Nasdaq-100)이 대형주 전체(S&P 100)보다 강했다는 뜻")
    st.plotly_chart(market_compare(mk, h["dates"], eff, th["expansion"], th["riskoff"]),
                    width="stretch", config={"displayModeBar": False})
    st.caption("QQQ/OEF 비율 (시작 = 100) — 오르면 기술주 쪽이 더 강함")
    st.plotly_chart(ratio_chart(mk), width="stretch", config={"displayModeBar": False})
    st.caption("배경 = 국면 점수 추이의 확장(파랑)·위험회피(빨강) 주. 국면 점수에는 쓰지 않는 참고 비교이며, "
               "QQQ/OEF 비율은 시장 폭(RSP/SPY)처럼 상승이 기술주에 쏠렸는지 보는 보조선입니다. "
               "ETF 시세(Yahoo) 기반 — 비공개 운영 단계 전용.")
else:
    st.caption("지수 비교(Nasdaq-100·S&P 100)는 다음 매일 배치 뒤 표시됩니다.")

src = "합성 데이터(오프라인)" if d["source"].startswith("synthetic") else "FRED · Yahoo(개인 분석용)"
st.caption(f"출처: {src}. {d['notice']['fred']} [FRED API 약관]({d['notice']['terms_url']})")
