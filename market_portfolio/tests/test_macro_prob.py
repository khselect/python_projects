"""확률로 보기 (pf.macro.prob, v0.26)."""

import numpy as np
import pandas as pd

from pf.macro.prob import auc, calibration, fit, prob_regime, strength, targets, walk_forward


def test_fit_recovers_logistic_coefficients():
    rng = np.random.default_rng(0)
    X = rng.normal(size=(20000, 2))
    p = 1 / (1 + np.exp(-(-1.0 + 1.5 * X[:, 0] - 0.5 * X[:, 1])))
    y = (rng.random(len(p)) < p).astype(float)
    b, cov = fit(X, y, lam=0.0)
    assert np.allclose(b, [-1.0, 1.5, -0.5], atol=0.08)
    assert np.all(np.diag(cov) > 0)


def test_targets_use_only_future_window():
    idx = pd.bdate_range("2020-01-01", periods=60)
    px = pd.Series(100.0, index=idx)
    px.iloc[30] = 94.0                       # 하루 −6%
    y = targets(px, h=21)
    assert y["dd"].iloc[9] == 1 and y["dd"].iloc[8] == 0   # 9+21 = 30일째가 창 안
    assert y["dd"].iloc[30] == 0                             # 그날 이후는 회복만
    assert y["dd"].iloc[-21:].isna().all()                   # 끝 21일은 아직 모름


def test_walk_forward_does_not_see_future():
    rng = np.random.default_rng(1)
    idx = pd.bdate_range("2008-01-01", "2016-12-31")
    X = pd.DataFrame({"a": rng.normal(size=len(idx))}, index=idx)
    y = pd.Series((rng.random(len(idx)) < 1 / (1 + np.exp(-X["a"]))).astype(float), index=idx)
    p1, _ = walk_forward(X, y, h=21)
    y2 = y.copy()
    y2[y2.index >= "2015-01-01"] = 1 - y2[y2.index >= "2015-01-01"]   # 2015년 이후 라벨을 뒤집어도
    p2, _ = walk_forward(X, y2, h=21)
    assert p1[:"2014-12-31"].equals(p2[:"2014-12-31"])                 # 그 전 해의 예측은 그대로


def test_auc_strength_and_calibration():
    assert auc(np.array([0.1, 0.4, 0.35, 0.8]), np.array([0, 0, 1, 1])) == 0.75
    assert strength(0.36) == "예측력 있음" and strength(0.14) == "예측력 약함" and strength(0.03) == "참고 어려움"
    cal = calibration(np.array([0.05, 0.05, 0.6, 0.6]), np.array([0, 0, 1, 0]))
    assert cal[0]["obs"] == 0 and cal[-1]["obs"] == 0.5 and sum(c["n"] for c in cal) == 4


def test_prob_regime_on_synthetic_publish():
    from pf.data.fred import SyntheticFred
    from pf.data.sources import SyntheticSource
    from pf.config import load_model
    from pf.macro.indicators import SPX
    from pf.macro.publish import frame

    df, px, _ = frame(SyntheticSource(), SyntheticFred(), load_model()["macro"], start="2007-01-01")
    r = prob_regime(df, px[SPX])
    assert set(r["targets"]) == {"vol", "dd"}
    for t in r["targets"].values():
        assert 0 <= t["lo"] <= t["p"] <= t["hi"] <= 1 and t["strength"] in ("예측력 있음", "예측력 약함", "참고 어려움")
        assert t["eval"]["n_days"] > 1000 and t["eval"]["period"][0].startswith("2012")
