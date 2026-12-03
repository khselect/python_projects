"""회사채 금리와 주가 하락 — 서술 통계 카드 (v0.27, II 검증 섹션).

질문: "주가는 고점인데 우량 회사채 가격이 빠지면(금리 상승) 주가가 크게 떨어지나?" (Bravos Research 차트류)
  1) S&P 500 52주 고점 대비 −10% 이상 하락 구간마다, 고점일에 Moody's AAA 회사채 금리가 1년 저점보다
     얼마나 올라 있었나 (금리 +x%p ≈ 우량 회사채 가격이 고점 대비 듀레이션 × x% 하락)
  2) 그 값이 S&P 500 고점 근처(−3% 이내)였던 평소 날들의 분포에서 어디쯤인가 (백분위)
  3) 신호로 쓰면: 고점 근처 + 상승 ≥ 기준인 날 뒤 126거래일 안 −10% 하락 비율(정밀도) vs 기준선,
     하락 구간 중 고점 전 63거래일 안에 신호가 있었던 비율(재현율)
실데이터(1991~2026, 12-03 검증): 정밀도가 기준선(25%)과 거의 같아 예측 신호로 쓰지 않는다 — 판정 없이 수치만.
Moody's AAA(FRED DAAA)는 저작권 시리즈라 비공개 운영(S0) 전용. 공개(S1) 전 방향만 또는 국채 금리로 바꾼다.
LLM 미사용.
"""

from __future__ import annotations

import numpy as np
import pandas as pd

SERIES_ID = "DAAA"
START = "1990-01-01"
EVENT_START = "1991-01-01"
NEAR_HI = -0.03
LOOKBACK = 252
PRE = 63
FWD = 126
THRESHOLDS = (0.5, 0.75, 1.0)


def _r(v, nd=3):
    return None if v is None or not np.isfinite(v) else round(float(v), nd)


def bond_check(spx: pd.Series, aaa: pd.Series) -> dict | None:
    from pf.macro.evaluate import episodes

    spx = spx.dropna()
    if len(spx) < LOOKBACK * 3 or aaa.dropna().empty:
        return None
    idx = spx.index
    y = aaa.reindex(idx.union(aaa.index)).ffill().reindex(idx)
    rise = y - y.rolling(LOOKBACK, min_periods=200).min()          # 1년 저점 대비 상승 (%p)
    hi = spx / spx.rolling(LOOKBACK, min_periods=200).max() - 1
    base = (hi >= NEAR_HI) & (idx >= pd.Timestamp(EVENT_START)) & rise.notna()
    if base.sum() < 250:
        return None
    dist = np.sort(rise[base].to_numpy())
    pct = lambda v: _r(np.searchsorted(dist, v, side="right") / len(dist), 2)  # noqa: E731

    eps = episodes(spx[idx >= pd.Timestamp(EVENT_START)], depth=-0.10)
    rows = []
    for e in eps:
        p = e["peak"]
        if pd.isna(rise[p]):  # 1년 저점을 잴 자료가 아직 없는 초기 구간은 뺀다
            continue
        k = idx.get_loc(p)
        pre = rise.iloc[max(0, k - PRE):k + 1]
        rows.append({"peak": p.date().isoformat(), "trough": e["trough"].date().isoformat(), "depth": _r(e["depth"], 3),
                     "aaa": _r(y[p], 2), "rise": _r(rise[p], 2), "rise_pre_max": _r(pre.max(), 2), "pct": pct(rise[p])})

    a = spx.to_numpy(float)
    mdd = np.full(len(a), np.nan)
    for i in range(len(a) - FWD):
        w = a[i:i + FWD + 1]
        mdd[i] = (w / np.maximum.accumulate(w) - 1).min()
    mdd = pd.Series(mdd, index=idx)
    ok = base & mdd.notna()
    fall = mdd <= -0.10
    signals = []
    for thr in THRESHOLDS:
        sig = ok & (rise >= thr)
        caught = sum(bool((rise.iloc[max(0, idx.get_loc(pd.Timestamp(r["peak"])) - PRE):idx.get_loc(pd.Timestamp(r["peak"])) + 1] >= thr).any())
                     for r in rows)
        signals.append({"thr": thr, "share_days": _r(sig.sum() / ok.sum(), 3), "n_days": int(sig.sum()),
                        "precision": _r(fall[sig].mean(), 3) if sig.any() else None, "caught": caught})
    pre_pcts = [r["pct"] for r in rows if r["pct"] is not None]
    return {
        "series": SERIES_ID, "period": [idx[base.to_numpy()][0].date().isoformat(), idx[-1].date().isoformat()],
        "n_episodes": len(rows), "episodes": rows,
        "base": {"n_days": int(base.sum()), "median": _r(np.median(dist), 2), "p75": _r(np.quantile(dist, .75), 2),
                 "p90": _r(np.quantile(dist, .90), 2), "fall_rate": _r(fall[ok].mean(), 3)},
        "pre_median": _r(np.median([r["rise"] for r in rows]), 2) if rows else None,
        "pre_pct_mean": _r(np.mean(pre_pcts), 2) if pre_pcts else None,
        "signals": signals,
        "now": {"date": idx[-1].date().isoformat(), "aaa": _r(y.iloc[-1], 2), "rise": _r(rise.iloc[-1], 2),
                "pct": pct(rise.iloc[-1]), "spx_from_high": _r(hi.iloc[-1], 3)},
        "rules": {"near_high": NEAR_HI, "lookback": LOOKBACK, "pre": PRE, "fwd": FWD, "fall": -0.10},
    }


def collect(source, fred) -> dict | None:
    """원천 수집(S&P 500 1990~, DAAA 1990~) → bond_check. 실패하면 None (다른 검증은 유지)."""
    from pf.macro.indicators import SPX

    px = source.prices([SPX], start=START)
    aaa = fred.frame([SERIES_ID], start=START).get(SERIES_ID)
    if aaa is None or SPX not in px:
        return None
    return bond_check(px[SPX], aaa)
