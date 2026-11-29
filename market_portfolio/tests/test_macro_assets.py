"""F17 자산군 가이드 (pf.macro.assets)."""

import numpy as np
import pandas as pd

from pf.macro.assets import ALL, asset_guide, badge, forward_returns, stats
from pf.synth.rules import check_wording


def test_badge_rules_follow_plan():
    assert badge(0.02, 0.55) == "과거 강세 우위"
    assert badge(0.02, 0.54) == "뚜렷한 차이 없음"
    assert badge(-0.01, 0.45) == "과거 약세 우위"
    assert badge(-0.01, 0.50) == "뚜렷한 차이 없음"
    assert badge(None, None) == "자료 없음"


def test_forward_return_uses_horizon_days_ahead_only():
    idx = pd.bdate_range("2020-01-01", periods=200)
    px = pd.DataFrame({"SPY": np.arange(200, dtype=float) + 100}, index=idx)
    f = forward_returns(px, idx, 63)["SPY"]
    assert f.iloc[0] == 163 / 100 - 1
    assert f.iloc[-63:].isna().all() and f.iloc[-64:-63].notna().all()  # 끝 63일은 미래 값이 없어 제외


def test_stats_counts_episodes_and_marks_reference():
    idx = pd.bdate_range("2020-01-01", periods=30)
    fwd = pd.Series(np.r_[np.full(15, 0.05), np.full(15, -0.01)], index=idx)
    ep = pd.Series(np.r_[np.zeros(15), np.ones(15)], index=idx)
    s = stats(fwd, ep, np.random.default_rng(0), base_median=-0.5)
    assert s["n_days"] == 30 and s["n_episodes"] == 2 and s["reference"]  # 20구간 미만
    assert s["p_up"] == 0.5 and s["ci"][0] <= s["median"] <= s["ci"][1]
    assert s["vs_all"] == "높음"  # 신뢰구간 하단 > 전체 기간 중앙값


def _frame(n=540):
    idx = pd.bdate_range("2015-01-01", periods=n)
    score = np.where(np.arange(n) % 120 < 60, 5, -5)  # 60일마다 확장 ↔ 위험회피
    df = pd.DataFrame({"score": score, "stress": 0.0}, index=idx)
    spy = 100 * np.exp(np.cumsum(np.where(score > 0, 0.001, -0.001)))
    px = pd.DataFrame({"SPY": spy, "IEF": 100.0 + np.arange(n) * 0.01}, index=idx)
    return df, px


def test_asset_guide_groups_by_regime_and_keeps_all_period():
    df, px = _frame()
    g = asset_guide(df, px, 4, -4)
    assert g["current"] == "확장" and g["cards"] == ["SPY", "IEF"]
    ex, ro, al = g["stats"]["확장"]["SPY"], g["stats"]["위험회피"]["SPY"], g["stats"][ALL]["SPY"]
    assert ex["n_days"] + ro["n_days"] == al["n_days"] == 540 - 63
    assert ex["n_episodes"] == 4 and ro["n_episodes"] == 4 and ex["reference"]
    assert g["stats"]["중립·전환"]["SPY"]["n_days"] == 0
    assert g["stats"]["확장"]["IEF"]["badge"] == "과거 강세 우위"  # 꾸준히 오르는 채권


def test_asset_guide_without_prices_is_none():
    df, _ = _frame()
    assert asset_guide(df, None, 4, -4) is None


def test_digest_has_asset_facts_without_banned_words():
    df, px = _frame()
    g = asset_guide(df, px, 4, -4)
    from pf.ai.digest import _asset_facts

    facts = _asset_facts(g)
    assert facts and "확장" in facts[0] and any("주식(SPY)" in f for f in facts)
    assert not check_wording(" ".join(facts))
