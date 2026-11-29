"""F17 자산군 가이드 — 같은 국면이었던 과거 날짜들의 이후 63거래일 자산군 수익률 (PLAN.md §7.5).

- 국면 라벨은 화면과 같은 계산(pf.macro.indicators, 확정 신호·급변 규칙)이라 그날까지의 정보만 쓴다.
- 표본: 국면이 이어진 날들(일간)과 그 날들이 묶인 구간(연속 구간 = 독립에 가까운 단위)을 함께 센다.
  이후 63거래일 수익률은 날짜끼리 겹치므로 일수보다 구간 수가 실제 정보량에 가깝다.
- 중앙값의 90% 신뢰구간은 구간 단위 부트스트랩(구간을 복원 추출). 구간 20개 미만은 "참고용".
- 배지(§7.5): 중앙값 > 0 이고 상승 확률 ≥ 55% → 과거 강세 우위, 중앙값 < 0 이고 ≤ 45% → 과거 약세 우위, 그 외 뚜렷한 차이 없음.
- 전체 기간 대비: 신뢰구간이 전체 기간 중앙값을 벗어나면 높음/낮음, 아니면 비슷.
LLM 미사용. 문구는 서술형만.
"""

from __future__ import annotations

import numpy as np
import pandas as pd

from pf.macro.indicators import regime_of

HORIZON = 63
MIN_EPISODES = 20
N_BOOT = 1000
CI = 0.90
ALL = "전체 기간"
REGIMES = ["확장", "중립·전환", "위험회피", "위험회피(급변)"]
ASSETS = [  # (티커, 자산군, 표시 이름)
    ("SPY", "주식", "S&P 500 (SPY)"),
    ("IEF", "채권", "미 국채 7–10년 (IEF)"),
    ("TLT", "장기채", "미 국채 20년+ (TLT)"),
    ("DBC", "원자재", "원자재 바스켓 (DBC)"),
    ("UUP", "달러", "달러 인덱스 (UUP)"),
    ("BIL", "현금", "미 단기국채 1–3개월 (BIL)"),
]
TICKERS = [a[0] for a in ASSETS]
CARDS = ["SPY", "IEF", "DBC", "UUP"]  # 화면 카드 4개: 주식·채권·원자재·달러


def regime_labels(df: pd.DataFrame, hi: int, lo: int) -> pd.Series:
    st = df["stress"] if "stress" in df else pd.Series(0.0, index=df.index)
    return pd.Series([regime_of(s, hi, lo, x == 1) for s, x in zip(df["score"], st)], index=df.index)


def badge(median: float | None, p_up: float | None) -> str:
    if median is None or p_up is None:
        return "자료 없음"
    if median > 0 and p_up >= 0.55:
        return "과거 강세 우위"
    if median < 0 and p_up <= 0.45:
        return "과거 약세 우위"
    return "뚜렷한 차이 없음"


def _r(v) -> float | None:
    return None if v is None or not np.isfinite(v) else round(float(v), 4)


def _boot_ci(groups: list[np.ndarray], rng: np.random.Generator, n_boot: int = N_BOOT) -> tuple[float, float] | None:
    """구간 단위 부트스트랩 — 구간을 복원 추출해 이어 붙인 표본의 중앙값 분포."""
    if len(groups) < 2:
        return None
    k = len(groups)
    meds = np.empty(n_boot)
    for b in range(n_boot):
        meds[b] = np.median(np.concatenate([groups[i] for i in rng.integers(0, k, k)]))
    a = (1 - CI) / 2
    return float(np.quantile(meds, a)), float(np.quantile(meds, 1 - a))


def stats(fwd: pd.Series, episode: pd.Series, rng: np.random.Generator, base_median: float | None = None) -> dict:
    """fwd: 날짜별 이후 63거래일 수익률(NaN 제외됨), episode: 같은 인덱스의 구간 번호."""
    n = int(len(fwd))
    if n == 0:
        return {"n_days": 0, "n_episodes": 0, "median": None, "p_up": None, "q10": None, "q90": None,
                "ci": None, "badge": "자료 없음", "vs_all": None, "reference": True}
    x = fwd.to_numpy()
    groups = [g.to_numpy() for _, g in fwd.groupby(episode.to_numpy(), sort=False)]
    med, p_up = float(np.median(x)), float((x > 0).mean())
    ci = _boot_ci(groups, rng)
    vs = None
    if base_median is not None and ci is not None:
        vs = "높음" if ci[0] > base_median else ("낮음" if ci[1] < base_median else "비슷")
    return {
        "n_days": n, "n_episodes": len(groups),
        "median": _r(med), "p_up": _r(p_up),
        "q10": _r(np.quantile(x, 0.10)), "q90": _r(np.quantile(x, 0.90)),
        "ci": None if ci is None else [_r(ci[0]), _r(ci[1])],
        "badge": badge(med, p_up), "vs_all": vs, "reference": len(groups) < MIN_EPISODES,
    }


def forward_returns(prices: pd.DataFrame, index: pd.DatetimeIndex, horizon: int = HORIZON) -> pd.DataFrame:
    """각 날짜 종가에서 horizon 거래일 뒤 종가까지 수익률. 상장 전·끝 horizon일은 NaN."""
    cols = [t for t in TICKERS if t in prices and prices[t].notna().sum() > horizon]
    p = prices[cols].reindex(index).ffill(limit=5)
    return p.shift(-horizon) / p - 1


def asset_guide(df: pd.DataFrame, prices: pd.DataFrame | None, hi: int, lo: int, horizon: int = HORIZON,
                seed: int = 17) -> dict | None:
    if prices is None:
        return None
    # 시장 층 4개가 모두 계산되기 시작한 날부터 (그 전 점수는 매크로 층뿐이라 국면 정의가 다름)
    if "raw_vix" in df:
        ready = df[[f"raw_{k}" for k in ("vix", "trend", "sectors", "rates")]].notna().all(axis=1)
        df = df[ready.cummax()] if ready.any() else df
    if len(df) <= horizon:
        return None
    lab = regime_labels(df, hi, lo)
    ep = lab.ne(lab.shift()).cumsum()  # 같은 국면이 이어진 구간 번호
    blocks = pd.Series(np.arange(len(df)) // horizon, index=df.index)  # 전체 기간: 겹치지 않는 63일 묶음
    fwd = forward_returns(prices, df.index, horizon)
    if fwd.empty:
        return None
    rng = np.random.default_rng(seed)
    out: dict[str, dict] = {ALL: {}}
    for t in fwd.columns:
        f = fwd[t].dropna()
        out[ALL][t] = stats(f, blocks.reindex(f.index), rng)
    for r in REGIMES:
        out[r] = {}
        for t in fwd.columns:
            f = fwd[t].dropna()
            f = f[lab.reindex(f.index) == r]
            out[r][t] = stats(f, ep.reindex(f.index), rng, out[ALL][t]["median"])
    last_full = fwd.dropna(how="all").index
    return {
        "horizon": horizon,
        "since": df.index[0].date().isoformat(),
        "until": last_full[-1].date().isoformat() if len(last_full) else None,  # 이후 63일 수익률이 있는 마지막 날
        "current": lab.iloc[-1],
        "min_episodes": MIN_EPISODES, "ci": CI, "n_boot": N_BOOT,
        "assets": [{"ticker": t, "class": c, "name": n} for t, c, n in ASSETS if t in fwd.columns],
        "cards": [t for t in CARDS if t in fwd.columns],
        "regimes": REGIMES + [ALL],
        "stats": out,
    }
