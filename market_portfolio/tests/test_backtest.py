import numpy as np
import pandas as pd

from pf.sim import backtest


def test_logit_and_ridge_recover_signal():
    rng = np.random.default_rng(0)
    x = rng.normal(size=(4000, 1))
    X = np.c_[np.ones(4000), x]
    y = (rng.random(4000) < 1 / (1 + np.exp(-1.5 * x[:, 0]))).astype(float)
    w = backtest.logit_fit(X, y, lam=1.0)
    assert 1.2 < w[1] < 1.8
    yr = 0.5 + 2.0 * x[:, 0] + rng.normal(scale=0.1, size=4000)
    assert abs(backtest.ridge_fit(X, yr, lam=1.0)[1] - 2.0) < 0.05


def test_metrics_basic():
    p, y = np.array([0.9, 0.8, 0.2, 0.1]), np.array([1.0, 1.0, 0.0, 0.0])
    m = backtest.prob_metrics(p, y)
    assert m["auc"] == 1.0 and abs(m["brier"] - 0.025) < 1e-12
    s = np.random.default_rng(1).normal(size=20000)
    assert abs(backtest._crps(s, 0.0) - 0.2337) < 0.01          # 표준정규 CRPS(0) = 0.2337
    i = backtest.interval_metrics(np.array([-1.0, -1.0]), np.array([1.0, 1.0]), np.array([0.1, 0.1]), np.array([0.0, 2.0]))
    assert i["cover90"] == 0.5 and abs(i["interval_score"] - (2 + 10)) < 1e-9


def test_history_uses_only_past_events():
    df = pd.DataFrame({"reaction_date": pd.date_range("2020-01-01", periods=4, freq="QS"),
                       "car1": [0.05, -0.02, 0.03, 0.10], "surprise_pct": [5.0, -1.0, 2.0, 30.0]})
    h = backtest._history(df)
    assert list(h["n_prior"]) == [0, 1, 2, 3]
    assert h["last_car1"].iloc[3] == 0.03 and h["last_surprise"].iloc[3] == 2.0   # 현재 이벤트 값(0.10·30) 안 씀
    assert h["last_car1"].iloc[0] == 0.0


def test_walk_forward_offline_no_leak(tmp_path, monkeypatch):
    # 합성 데이터: 반응이 무작위라 어떤 방법도 동전보다 크게 나을 수 없다 (누수 점검)
    monkeypatch.setattr(backtest, "OUT", tmp_path / "e.json")
    df = backtest.dataset(use_cache=False)
    res = backtest.walk_forward(df[df["group"].isin(["semis", "software"])], "2022-01-01", log=lambda *_: None)
    assert len(res) > 50 and (pd.to_datetime(res["event_date"]) >= "2022-01-01").all()
    s = backtest.summarize(res)
    assert s["prob"]["ml"]["brier"] < 0.27 and s["prob"]["mc"]["auc"] < 0.62
    assert 0.75 < s["interval"]["mc"]["cover90"] < 0.98
