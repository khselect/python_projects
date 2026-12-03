"""회사채 금리와 주가 하락 카드 (pf.macro.bondcheck, v0.27)."""

import numpy as np
import pandas as pd

from pf.macro.bondcheck import bond_check, collect


def _series(n=3000, seed=0):
    idx = pd.bdate_range("1991-01-01", periods=n)
    rng = np.random.default_rng(seed)
    spx = pd.Series(100 * np.exp(np.cumsum(rng.normal(0.0004, 0.011, n))), index=idx)
    aaa = pd.Series(5 + np.cumsum(rng.normal(0, 0.03, n)), index=idx)
    return spx, aaa


def test_bond_check_shapes_and_ranges():
    spx, aaa = _series()
    r = bond_check(spx, aaa)
    assert r is not None and r["n_episodes"] == len(r["episodes"]) > 0
    assert 0 <= r["base"]["fall_rate"] <= 1 and r["base"]["n_days"] > 250
    for s in r["signals"]:
        assert 0 <= s["share_days"] <= 1 and 0 <= s["caught"] <= r["n_episodes"]
    assert [s["share_days"] for s in r["signals"]] == sorted((s["share_days"] for s in r["signals"]), reverse=True)  # 기준이 높을수록 덜 켜짐
    for e in r["episodes"]:
        assert e["depth"] <= -0.10 and 0 <= e["pct"] <= 1 and e["rise_pre_max"] >= e["rise"]


def test_rise_is_measured_from_trailing_low_only():
    spx, _ = _series()
    aaa = pd.Series(5.0, index=spx.index)
    aaa.iloc[-10:] = 6.0                                  # 마지막 10일만 +1%p
    r = bond_check(spx, aaa)
    assert r["now"]["rise"] == 1.0                        # 1년 저점(5.0) 대비
    aaa2 = aaa.copy()
    aaa2.iloc[-5:] = 9.0                                  # 미래 값이 바뀌어도 그 전 고점일 값은 그대로
    r2 = bond_check(spx, aaa2)
    assert [e["rise"] for e in r["episodes"]] == [e["rise"] for e in r2["episodes"]]


def test_collect_offline_synthetic():
    from pf.data.fred import SyntheticFred
    from pf.data.sources import SyntheticSource

    r = collect(SyntheticSource(), SyntheticFred())
    assert r is not None and r["series"] == "DAAA" and r["period"][0] >= "1991-01-01"
