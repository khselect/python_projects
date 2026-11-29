"""매크로 국면 판정 (PLAN.md §7.5, F16) — 두 속도 국면 점수 (v0.21, 11-27).

10개 지표를 매 거래일 위험자산 우호(+1)·중립(0)·비우호(−1)로 판정하고 더해 국면 점수(−10~+10)를 만든다.
  매크로 층(느림, 6개): 원 신호가 5거래일 연속 유지돼야 전환 (깜빡임 방지)
  시장 층(빠름, 4개):  VIX · 추세·낙폭 · 섹터 폭 · 단기금리 변동, 2거래일 확정
중립 구간은 config/model.yaml macro.neutral / macro.market.
급변 규칙: VIX ≥ 30 또는 나스닥100 고점 대비 −20% 이하면 점수와 관계없이 "위험회피(급변)" (확정 기간 없음).
  해제는 진정 조건이 5거래일 연속일 때 (v0.22 히스테리시스 — v0.21은 VIX가 30 아래로 내려온 날 바로 풀려
  VIX 28 같은 불안한 구간이 중립으로 보였다, 11-27 운영). 진정 조건은 둘 중 하나 (v0.25):
    수준: VIX 25 미만이고 나스닥100 고점 대비 −15%보다 회복
    회복: VIX가 진입 뒤 최고치의 절반 이하이고 나스닥100이 진입 뒤 최저치보다 +20% 이상 (방향 기준)
  재진입은 새 충격일 때만: VIX ≥ 30이면서 21거래일 최고, 또는 나스닥100 −20% 이하이면서 21거래일 최저.
  v0.22는 진입·해제가 모두 '수준'이라 2009·2020·2022 바닥 뒤 지수가 20~40% 오르는 동안에도 VIX 30 이상·
  나스닥100 −20% 이하가 남아 매일 다시 진입했다(실데이터: 바닥 뒤 63거래일의 위험회피 295일 중 290일이 급변).

v0.20까지는 매크로 층 6개만 있어 주가·변동성을 직접 보는 지표가 없었다 → 나스닥 급락·VIX 급등에도
점수 0이 나올 수 있었다(11-26 운영에서 확인). 시장 층을 더하고 경계를 ±3/6 → ±4/10으로 옮겼다.

| 지표     | +1 (우호)                                    | 0 (중립)                         | −1 (비우호)                                   |
|----------|----------------------------------------------|----------------------------------|-----------------------------------------------|
| 유동성   | 갭 ≥ 0.5%p, 6개월 금리 동결·인하, 갭 급축소 없음 | 갭 0~0.5%p (그 외 조건 충족)       | 갭 ≤ 0, 6개월 금리 인상, 갭 0.5%p 넘게 축소      |
| 원자재   | DBC가 200일선 +1% 위                          | 200일선 ±1%                       | 200일선 −1% 아래                               |
| 시장 폭  | RSP/SPY가 200일선 +1% 위, 괴리 없음            | 200일선 ±1%                       | 200일선 −1% 아래 또는 괴리                       |
| 신용     | 하이일드 스프레드 3개월 −0.10%p 넘게 축소        | 3개월 변화 ±0.10%p                | 3개월 +0.10%p 넘게 확대                         |
| 금리곡선 | 10Y−2Y ≥ 0.25%p, 마지막 역전 후 182일 이상      | 0~0.25%p, 역전 후 182일 이상        | 역전 중 또는 역전 해소 후 182일 이내              |
| 달러     | 광의 달러지수가 200일선 −1% 아래, 6개월 +3% 미만 | 200일선 ±1%, 6개월 +3% 미만        | 200일선 +1% 위 또는 6개월 +3% 이상               |

괴리: SPY가 52주 고점 3% 이내인데 RSP/SPY는 고점 대비 −5% 이하 (소수 대형주만 오르는 상승).
GDP는 분기 말 약 30일 뒤 발표 → 발표일 기준으로만 반영(미래 정보 누수 방지).
신용 시리즈는 FRED에 최근 3년만 있어, 그 이전은 신호 없음(점수 0 기여)으로 둔다.
"""

from __future__ import annotations

from dataclasses import dataclass

import numpy as np
import pandas as pd

CONFIRM_DAYS = 5
D6M, D3M, D1Y, MA = 126, 63, 252, 200


@dataclass(frozen=True)
class Indicator:
    key: str
    name: str
    public: bool = True  # False면 값은 화면에 내지 않고 신호만 (라이선스)
    layer: str = "macro"  # macro(느림, 5일 확정) | market(빠름, 2일 확정)


MACRO_INDICATORS = (
    Indicator("liquidity", "유동성"),
    Indicator("commodity", "원자재"),
    Indicator("breadth", "시장 폭"),
    Indicator("credit", "신용", public=False),
    Indicator("curve", "금리곡선"),
    Indicator("dollar", "달러"),
)
MARKET_INDICATORS = (
    Indicator("vix", "VIX", layer="market"),
    Indicator("trend", "추세·낙폭", layer="market"),
    Indicator("sectors", "섹터 폭", layer="market"),
    Indicator("rates", "단기금리 변동", layer="market"),
)
INDICATORS = MACRO_INDICATORS + MARKET_INDICATORS
LAYER_NAME = {"macro": "매크로 층", "market": "시장 층"}

VIX, SPX, NDX = "^VIX", "^GSPC", "^NDX"
SECTORS = ("XLK", "XLC", "XLY", "XLF", "XLV", "XLI", "XLE", "XLB", "XLP", "XLU", "XLRE")
MARKET_TICKERS = (VIX, SPX, NDX) + SECTORS
STRESS_LABEL = "위험회피(급변)"


def regime_of(score: float, hi: int = 4, lo: int = -4, stress: bool = False) -> str:
    if stress:
        return STRESS_LABEL
    if score >= hi:
        return "확장"
    if score <= lo:
        return "위험회피"
    return "중립·전환"


def confirm(raw: pd.Series, days: int = CONFIRM_DAYS) -> pd.Series:
    """원 신호가 days 거래일 연속 같은 값일 때만 확정 신호를 바꾼다. NaN은 신호 없음(유지 끊김)."""
    out = np.full(len(raw), np.nan)
    cur, cand, run = np.nan, np.nan, 0
    for i, v in enumerate(raw.to_numpy()):
        if np.isnan(v):
            cand, run = np.nan, 0
            cur = np.nan if np.isnan(cur) else cur
        elif np.isnan(cur):
            cand, run = (v, run + 1) if v == cand else (v, 1)
            if run >= days:
                cur = v
        elif v == cur:
            cand, run = np.nan, 0
        else:
            cand, run = (v, run + 1) if v == cand else (v, 1)
            if run >= days:
                cur = v
        out[i] = cur
    return pd.Series(out, index=raw.index)


DEFAULT_NEUTRAL = {"ma_band": 0.01, "liquidity_gap": 0.5, "credit_d3m": 0.10, "curve_flat": 0.25}
DEFAULT_MARKET = {
    "confirm_days": 2,
    "vix": [17, 25],                       # 미만 우호 / 이상 비우호
    "trend_ok_dd": -0.05,                  # 두 지수 모두 200일선 위이고 고점 대비 이 이내 → 우호
    "trend_bad_dd": -0.10,                 # 어느 한 지수라도 200일선 아래 또는 이 이하 → 비우호
    "sectors": [0.40, 0.60],               # 200일선 위 섹터 비율: 미만 비우호 / 이상 우호
    "sectors_min": 8,                      # 계산에 필요한 최소 섹터 수 (XLC 2018~, XLRE 2015~)
    "rates_calm": 0.10,                    # 2년물 21거래일 변화 |Δ| ≤ 0.10%p → 우호(안정)
    "rates_up": 0.25,                      # Δ ≥ +0.25%p → 비우호(긴축 쇼크)
    "rates_down": -0.50,                   # Δ ≤ −0.50%p → 비우호(위기성 급락, 안전자산 쏠림)
    "stress_vix": 30,
    "stress_ndx_dd": -0.20,
    "stress_exit_vix": 25,                 # 해제: VIX가 이 값 미만이고
    "stress_exit_ndx_dd": -0.15,           #       나스닥100이 고점 대비 이보다 회복한 날이
    "stress_exit_days": 5,                 #       이만큼 연속돼야 풀린다 (빨리 들어가고 천천히 나오기)
    "stress_recover_vix_drop": 0.50,       # 회복 해제(v0.25): VIX가 진입 뒤 최고치보다 이만큼 내려오고
    "stress_recover_ndx_rebound": 0.20,    #   나스닥100이 진입 뒤 최저치보다 이만큼 오른 날도 진정으로 센다
    "stress_fresh_days": 21,               # 해제 뒤 재진입: 이 기간 VIX 최고·나스닥100 최저를 새로 쓴 날만
}


def _sign(cond: pd.Series, valid: pd.Series) -> pd.Series:
    return pd.Series(np.where(cond, 1.0, -1.0), index=cond.index).where(valid)


def _tri(pos: pd.Series, neg: pd.Series, valid: pd.Series) -> pd.Series:
    """neg가 우선: neg → −1, pos → +1, 둘 다 아니면 0 (중립)."""
    out = np.where(neg, -1.0, np.where(pos, 1.0, 0.0))
    return pd.Series(out, index=valid.index).where(valid)


def gdp_yoy_available(gdp: pd.Series, lag_days: int = 30) -> pd.Series:
    """분기 GDP 전년비(%)를 발표 추정일(분기 말 + lag_days)에 배치."""
    q = gdp.dropna()
    yoy = (q / q.shift(4) - 1) * 100
    avail = q.index + pd.offsets.QuarterEnd(0) + pd.Timedelta(days=lag_days)
    return pd.Series(yoy.to_numpy(), index=avail).dropna()


def days_since_inversion(curve: pd.Series) -> pd.Series:
    """각 날짜 기준 마지막 역전(<0)일로부터 지난 달력일. 역전 이력이 없으면 큰 값."""
    last = curve.index.to_series().where(curve < 0).ffill()
    d = (curve.index.to_series() - last).dt.days
    return d.fillna(10_000).where(curve.notna())


def stress_hold(entry: pd.Series, calm: pd.Series, exit_days: int) -> tuple[pd.Series, pd.Series]:
    """급변 상태: entry인 날 켜지고, calm이 exit_days 거래일 연속이면 꺼진다. (상태, 진정 연속 일수)"""
    on, run = False, 0
    st, rn = np.zeros(len(entry)), np.zeros(len(entry))
    for i, (e, c) in enumerate(zip(entry.to_numpy(), calm.to_numpy())):
        if e:
            on, run = True, 0
        elif on:
            run = run + 1 if c else 0
            if run >= exit_days:
                on, run = False, 0
        st[i], rn[i] = float(on), float(run if on else 0)
    return pd.Series(st, index=entry.index), pd.Series(rn, index=entry.index)


def stress_state(vix: pd.Series, ndx: pd.Series, ndx_dd: pd.Series, mk: dict) -> pd.DataFrame:
    """급변 상태 (v0.25). 진입은 즉시, 해제는 진정 조건(수준 또는 회복)이 exit_days 거래일 연속.

    처음 진입: VIX ≥ stress_vix 또는 나스닥100 고점 대비 ≤ stress_ndx_dd (수준).
    켜져 있는 동안 진입 뒤 VIX 최고치·나스닥100 최저치를 따라간다. 새 충격(21거래일 VIX 최고·나스닥100 최저를
    같이 쓰는 진입 조건)이 오면 진정 연속 일수를 0으로 되돌린다. 꺼진 뒤에는 새 충격일 때만 다시 켜진다 —
    수준만 남은 날(바닥 뒤 반등 중인데 VIX 30·−20%가 아직 남은 날)은 재진입으로 세지 않는다.
    반환 열: stress, stress_calm_run, stress_vix_peak, stress_ndx_low (꺼진 날은 NaN)."""
    v, n, dd = vix.to_numpy(float), ndx.to_numpy(float), ndx_dd.to_numpy(float)
    w = int(mk["stress_fresh_days"])
    vmax = vix.rolling(w, min_periods=1).max().to_numpy(float)
    nmin = ndx.rolling(w, min_periods=1).min().to_numpy(float)
    drop, reb = float(mk["stress_recover_vix_drop"]), float(mk["stress_recover_ndx_rebound"])
    exit_days = int(mk["stress_exit_days"])
    on, ever_off, run, pk, lo = False, False, 0, np.nan, np.nan
    st, rn, pks, los = (np.full(len(v), np.nan) for _ in range(4))
    for i in range(len(v)):
        vi, ni, di = v[i], n[i], dd[i]
        lv_v = vi >= mk["stress_vix"]
        lv_d = di <= mk["stress_ndx_dd"]
        fresh = (lv_v and vi >= vmax[i]) or (lv_d and ni <= nmin[i])
        if not on:
            if fresh or ((lv_v or lv_d) and not ever_off):  # 처음 한 번은 수준만으로, 해제 뒤에는 새 충격만
                on, run, pk, lo = True, 0, vi, ni
        else:
            pk = np.nanmax([pk, vi])
            lo = np.nanmin([lo, ni])
            if fresh:
                run = 0
            else:
                level_calm = vi < mk["stress_exit_vix"] and di > mk["stress_exit_ndx_dd"]
                recovered = vi <= (1 - drop) * pk and ni >= (1 + reb) * lo
                run = run + 1 if (level_calm or recovered) else 0
                if run >= exit_days:
                    on, ever_off, run = False, True, 0
        st[i], rn[i] = float(on), float(run if on else 0)
        pks[i], los[i] = (pk, lo) if on else (np.nan, np.nan)
    idx = vix.index
    return pd.DataFrame({"stress": st, "stress_calm_run": rn, "stress_vix_peak": pks, "stress_ndx_low": los}, index=idx)


def _market_layer(df: pd.DataFrame, prices: pd.DataFrame, fred: dict[str, pd.Series], mk: dict) -> None:
    """시장 층 4개 (빠름). 입력이 없으면 그 지표는 신호 없음(NaN)."""
    idx = df.index
    col = lambda t: prices[t] if t in prices else pd.Series(np.nan, index=idx)  # noqa: E731

    # VIX
    vix = col(VIX)
    lo, hi = mk["vix"]
    df["val_vix_level"] = vix
    df["val_vix_max_1m"] = vix.rolling(21, min_periods=1).max()
    df["val_vix_max_1y"] = vix.rolling(D1Y, min_periods=60).max()
    # 최근 1년(그날 포함 252거래일) 중 그날보다 낮았던 날의 비율 — AI 근거 비교 문장용
    df["val_vix_pct_1y"] = vix.rolling(D1Y, min_periods=60).apply(lambda w: (w[:-1] < w[-1]).mean(), raw=True)
    df["raw_vix"] = _tri(vix < lo, vix >= hi, vix.notna())

    # 추세·낙폭: S&P 500, 나스닥100
    above, dd = {}, {}
    for t, k in ((SPX, "spx"), (NDX, "ndx")):
        px = col(t)
        ma = px.rolling(MA).mean()
        df[f"val_trend_{k}_vs_ma"] = px / ma - 1
        dd[k] = px / px.rolling(D1Y, min_periods=MA).max() - 1
        df[f"val_trend_{k}_dd"] = dd[k]
        above[k] = px > ma
    ok = df["val_trend_spx_vs_ma"].notna() & df["val_trend_ndx_vs_ma"].notna() & dd["spx"].notna() & dd["ndx"].notna()
    pos = above["spx"] & above["ndx"] & (dd["spx"] > mk["trend_ok_dd"]) & (dd["ndx"] > mk["trend_ok_dd"])
    neg = ~above["spx"] | ~above["ndx"] | (dd["spx"] <= mk["trend_bad_dd"]) | (dd["ndx"] <= mk["trend_bad_dd"])
    df["raw_trend"] = _tri(pos, neg, ok)

    # 섹터 폭: 200일선 위 섹터 비율
    secs = [t for t in SECTORS if t in prices]
    if secs:
        px = prices[secs]
        ma = px.rolling(MA).mean()
        valid = ma.notna()
        n = valid.sum(axis=1)
        share = ((px > ma) & valid).sum(axis=1) / n.where(n > 0)
    else:
        n, share = pd.Series(0, index=idx), pd.Series(np.nan, index=idx)
    df["val_sectors_share"], df["val_sectors_n"] = share, n.astype(float)
    s_lo, s_hi = mk["sectors"]
    df["raw_sectors"] = _tri(share >= s_hi, share < s_lo, share.notna() & (n >= mk["sectors_min"]))

    # 단기금리 변동: 2년물 21거래일 변화
    if "DGS2" in fred:
        y2 = fred["DGS2"].reindex(idx.union(fred["DGS2"].index)).ffill().reindex(idx)
    else:
        y2 = pd.Series(np.nan, index=idx)
    d21 = y2 - y2.shift(21)
    df["val_rates_y2"], df["val_rates_d1m"] = y2, d21
    df["raw_rates"] = _tri(d21.abs() <= mk["rates_calm"], (d21 >= mk["rates_up"]) | (d21 <= mk["rates_down"]), d21.notna())

    # 급변 — 진입은 즉시, 해제는 진정(수준 또는 회복)이 연속돼야, 해제 뒤 재진입은 새 충격만 (v0.25)
    stress_vix = vix >= mk["stress_vix"]
    stress_dd = dd["ndx"] <= mk["stress_ndx_dd"]
    entry = stress_vix | stress_dd
    calm = (vix < mk["stress_exit_vix"]) & (dd["ndx"] > mk["stress_exit_ndx_dd"])
    df["stress_vix"], df["stress_dd"] = stress_vix.astype(float), stress_dd.astype(float)
    df["stress_entry"] = entry.astype(float)  # v0.21 방식(즉시 해제) — 검증 비교용
    df["stress_v22"], _ = stress_hold(entry, calm, int(mk["stress_exit_days"]))  # v0.22 방식(수준 해제) — 검증 비교용
    ndx = col(NDX)
    if ndx.notna().any() and vix.notna().any():
        ss = stress_state(vix.ffill(), ndx.ffill(), dd["ndx"].fillna(0.0), mk)
    else:
        ss = pd.DataFrame({"stress": 0.0, "stress_calm_run": 0.0, "stress_vix_peak": np.nan, "stress_ndx_low": np.nan}, index=idx)
    for c in ss:
        df[c] = ss[c]
    df["val_ndx"] = ndx


def compute(prices: pd.DataFrame, fred: dict[str, pd.Series], neutral: dict | None = None,
            market: dict | None = None) -> pd.DataFrame:
    """prices: DBC·RSP·SPY(+ 시장 층: ^VIX·^GSPC·^NDX·섹터 ETF) 수정 종가(거래일 index).
    fred: SERIES 키별 시계열. neutral: 매크로 층 중립 구간. market: 시장 층 경계."""
    nb = {**DEFAULT_NEUTRAL, **(neutral or {})}
    mk = {**DEFAULT_MARKET, **(market or {})}
    band = nb["ma_band"]
    idx = prices.index
    on = lambda s: s.reindex(idx.union(s.index)).ffill().reindex(idx)  # noqa: E731
    df = pd.DataFrame(index=idx)

    # 유동성
    rate = on(fred["DFEDTARU"])
    gdp = on(gdp_yoy_available(fred["GDP"]))
    gap = gdp - rate
    d_rate = rate - rate.shift(D6M)
    d_gap = gap - gap.shift(D6M)
    df["val_liquidity_gdp"], df["val_liquidity_rate"] = gdp, rate
    df["val_liquidity_gap"], df["val_liquidity_drate6m"], df["val_liquidity_dgap6m"] = gap, d_rate, d_gap
    liq_ok = gap.notna() & d_rate.notna() & d_gap.notna()
    liq_neg = (gap <= 0) | (d_rate > 0) | (d_gap < -0.5)
    df["raw_liquidity"] = _tri(gap >= nb["liquidity_gap"], liq_neg, liq_ok)

    # 원자재
    dbc = prices["DBC"]
    ma = dbc.rolling(MA).mean()
    c_ma = dbc / ma - 1
    df["val_commodity_vs_ma"] = c_ma
    df["val_commodity_vs_high"] = dbc / dbc.rolling(D1Y).max() - 1
    df["raw_commodity"] = _tri(c_ma > band, c_ma < -band, ma.notna())

    # 시장 폭
    ratio = prices["RSP"] / prices["SPY"]
    rma = ratio.rolling(MA).mean()
    spy_hi = prices["SPY"] / prices["SPY"].rolling(D1Y).max() - 1
    r_hi = ratio / ratio.rolling(D1Y).max() - 1
    diverge = (spy_hi >= -0.03) & (r_hi <= -0.05)
    b_ma = ratio / rma - 1
    df["val_breadth_vs_ma"], df["val_breadth_vs_high"], df["val_breadth_spy_vs_high"] = b_ma, r_hi, spy_hi
    df["val_breadth_divergence"] = diverge.astype(float)
    df["raw_breadth"] = _tri(b_ma > band, (b_ma < -band) | diverge, rma.notna() & r_hi.notna())

    # 신용 (값은 내부 전용)
    hy = on(fred["BAMLH0A0HYM2"])
    hy = hy.where(idx >= fred["BAMLH0A0HYM2"].dropna().index.min()) if fred["BAMLH0A0HYM2"].notna().any() else hy * np.nan
    d_hy = hy - hy.shift(D3M)
    df["val_credit_d3m"] = d_hy
    df["raw_credit"] = _tri(d_hy < -nb["credit_d3m"], d_hy > nb["credit_d3m"], d_hy.notna())

    # 금리곡선
    curve = on(fred["T10Y2Y"])
    since = days_since_inversion(curve)
    df["val_curve"], df["val_curve_days_since_inv"] = curve, since
    df["raw_curve"] = _tri(curve >= nb["curve_flat"], (curve < 0) | (since < 182), curve.notna())

    # 달러
    usd = on(fred["DTWEXBGS"])
    uma = usd.rolling(MA, min_periods=150).mean()
    u6 = usd / usd.shift(D6M) - 1
    d_ma = usd / uma - 1
    df["val_dollar_vs_ma"], df["val_dollar_6m"] = d_ma, u6
    df["raw_dollar"] = _tri(d_ma < -band, (d_ma > band) | (u6 >= 0.03), uma.notna() & u6.notna())

    _market_layer(df, prices, fred, mk)

    for ind in INDICATORS:
        days = CONFIRM_DAYS if ind.layer == "macro" else int(mk["confirm_days"])
        df[f"sig_{ind.key}"] = confirm(df[f"raw_{ind.key}"], days)
    sigs = df[[f"sig_{i.key}" for i in INDICATORS]]
    df["n_signals"] = sigs.notna().sum(axis=1)
    for layer in ("macro", "market"):
        df[f"score_{layer}"] = df[[f"sig_{i.key}" for i in INDICATORS if i.layer == layer]].fillna(0).sum(axis=1)
    df["score"] = sigs.fillna(0).sum(axis=1)
    return df


def last_switch(sig: pd.Series) -> str | None:
    """확정 신호가 마지막으로 바뀐 날짜 (처음 생긴 날 제외)."""
    s = sig.dropna()
    ch = s[s.ne(s.shift())].index[1:]
    return ch[-1].date().isoformat() if len(ch) else None
