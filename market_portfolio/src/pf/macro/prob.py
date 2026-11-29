"""확률로 보는 국면 (v0.26) — 향후 21거래일 변동성·낙폭 확률, walk-forward 검증 포함.

국면 점수(우호 조건의 개수)를 대신하지 않고 옆에 둔다. LLM 미사용, 숫자는 전부 여기서.

예측 대상 (S&P 500, 그날 종가 기준):
  vol  이후 21거래일 실현변동성(일간 로그수익률 표준편차 × √252) ≥ 20%
  dd   이후 21거래일 안 고점 대비 −5% 이상 하락 (그날 종가 포함 최고점 대비 최저)
  63거래일 −10% 낙폭은 실데이터 walk-forward에서 기본 비율 대비 개선이 거의 없어(Brier 개선 ≤ 0.06,
  AUC 0.5~0.6) 넣지 않았다 — 변동성은 예측되지만 큰 하락의 시점은 잘 예측되지 않는다 (PLAN v0.26).

모형: 로지스틱 회귀(L2, IRLS — 의존성 없이 numpy). 입력은 시장 층의 연속값 6개
  log VIX, S&P 500 200일선 대비, S&P 500 52주 고점 대비, 200일선 위 섹터 비율, 2년물 21거래일 변화, 10Y−2Y.
  지표 10개의 ±1 신호를 넣은 모형은 표본 밖에서 과적합(Brier가 기본 비율보다 나빠짐)이라 쓰지 않는다.
  λ = 50은 5·50·500 격자에서 두 대상 모두 평탄한 가운데 값.

검증 (walk-forward): 2012년부터 해마다, 그 해 첫날보다 1.5×기간 이전까지 라벨이 확정된 날로만 학습
  (라벨 겹침 제거) → 그 해를 예측. Brier skill(기본 비율 대비), AUC, log loss, 보정(예측 구간별 실제 비율).
지금 값: 라벨이 확정된 모든 날로 학습한 모형의 오늘 예측. 90% 구간은 계수 불확실성(라플라스 근사)만 반영한다
  — 모형이 틀릴 위험은 검증 점수로 따로 본다.
"""

from __future__ import annotations

import numpy as np
import pandas as pd

HORIZON = 21
LAMBDA = 50.0
START_YEAR = 2012
Z90 = 1.6449
FEATURES = {  # 열 이름 → (설명, 변환)
    "lvix": "log VIX",
    "spx_ma": "S&P 500 200일선 대비",
    "spx_dd": "S&P 500 52주 고점 대비",
    "sect": "200일선 위 섹터 비율",
    "d2y": "2년물 21거래일 변화",
    "curve": "10Y−2Y",
}
TARGETS = {
    "vol": {"name": "변동성 20% 이상", "desc": f"이후 {HORIZON}거래일 S&P 500 실현변동성(연율) ≥ 20%"},
    "dd": {"name": "−5% 이상 하락", "desc": f"이후 {HORIZON}거래일 안 S&P 500 고점 대비 −5% 이상 하락"},
}


def strength(skill: float | None) -> str:
    """표본 밖 Brier skill(기본 비율 대비 개선) → 예측력 표시."""
    if skill is None or skill < 0.10:
        return "참고 어려움"
    return "예측력 있음" if skill >= 0.30 else "예측력 약함"


def features(df: pd.DataFrame) -> pd.DataFrame:
    vix = df["val_vix_level"].where(df["val_vix_level"] > 0)
    x = pd.DataFrame({
        "lvix": np.log(vix),
        "spx_ma": df["val_trend_spx_vs_ma"],
        "spx_dd": df["val_trend_spx_dd"],
        "sect": df["val_sectors_share"],
        "d2y": df["val_rates_d1m"],
        "curve": df["val_curve"],
    }, index=df.index)
    return x.ffill(limit=5)


def targets(px: pd.Series, h: int = HORIZON) -> pd.DataFrame:
    """날짜 t의 라벨은 t+1 ~ t+h 종가로만 정해진다. 끝 h일은 NaN(아직 모름)."""
    a = px.to_numpy(float)
    n = len(a)
    vol, dd = np.full(n, np.nan), np.full(n, np.nan)
    r = np.diff(np.log(a))
    for i in range(n - h):
        vol[i] = float(np.std(r[i:i + h], ddof=1) * np.sqrt(252) >= 0.20)
        w = a[i:i + h + 1]
        dd[i] = float((w / np.maximum.accumulate(w) - 1).min() <= -0.05)
    return pd.DataFrame({"vol": vol, "dd": dd}, index=px.index)


def fit(X: np.ndarray, y: np.ndarray, lam: float = LAMBDA, iters: int = 100) -> tuple[np.ndarray, np.ndarray]:
    """L2 로지스틱 회귀(절편은 벌점 없음). (계수, 사후 공분산 ≈ 헤시안 역행렬)."""
    X1 = np.c_[np.ones(len(X)), X]
    b = np.zeros(X1.shape[1])
    R = np.eye(len(b)) * lam
    R[0, 0] = 0.0
    H = R.copy()
    for _ in range(iters):
        p = 1 / (1 + np.exp(-np.clip(X1 @ b, -30, 30)))
        H = X1.T @ (X1 * (p * (1 - p))[:, None]) + R
        step = np.linalg.solve(H, X1.T @ (y - p) - R @ b)
        b = b + step
        if np.abs(step).max() < 1e-9:
            break
    return b, np.linalg.inv(H)


def _logit(b: np.ndarray, X: np.ndarray) -> np.ndarray:
    return np.c_[np.ones(len(X)), X] @ b


def _sig(z):
    return 1 / (1 + np.exp(-np.clip(z, -30, 30)))


def auc(p: np.ndarray, y: np.ndarray) -> float | None:
    n1 = int(y.sum())
    n0 = len(y) - n1
    if n1 == 0 or n0 == 0:
        return None
    r = pd.Series(p).rank().to_numpy()
    return float((r[y == 1].sum() - n1 * (n1 + 1) / 2) / (n1 * n0))


class _Std:
    def __init__(self, X: pd.DataFrame):
        self.mu, self.sd = X.mean(), X.std().replace(0, 1).fillna(1)

    def __call__(self, X: pd.DataFrame) -> np.ndarray:
        return ((X - self.mu) / self.sd).fillna(0.0).to_numpy()  # 빠진 값은 학습 평균(0)


def walk_forward(X: pd.DataFrame, y: pd.Series, h: int = HORIZON, lam: float = LAMBDA,
                 start_year: int = START_YEAR) -> tuple[pd.Series, pd.Series]:
    """해마다 다시 학습해 그 해를 예측. (표본 밖 예측, 그때까지의 기본 비율)."""
    out = pd.Series(np.nan, index=X.index)
    base = out.copy()
    years = sorted({d.year for d in X.index if d.year >= start_year})
    gap = pd.Timedelta(days=int(h * 1.5) + 2)  # h거래일 ≈ 1.45h 달력일 → 라벨이 그 해에 걸치는 날 제외
    for yr in years:
        test = X.index.year == yr
        cut = X.index[test][0]
        tr = (X.index < cut - gap) & y.notna().to_numpy()
        if tr.sum() < 250 or y[tr].nunique() < 2:
            continue
        sc = _Std(X[tr])
        b, _ = fit(sc(X[tr]), y[tr].to_numpy(), lam)
        out[test] = _sig(_logit(b, sc(X[test])))
        base[test] = float(y[tr].mean())
    return out, base


def calibration(p: np.ndarray, y: np.ndarray, edges=(0, 0.1, 0.2, 0.3, 0.5, 0.7, 1.0)) -> list[dict]:
    rows = []
    for lo, hi in zip(edges[:-1], edges[1:]):
        m = (p > lo) & (p <= hi) if lo > 0 else (p <= hi)
        if m.sum() == 0:
            continue
        rows.append({"bin": [lo, hi], "n": int(m.sum()), "pred": round(float(p[m].mean()), 3), "obs": round(float(y[m].mean()), 3)})
    return rows


def _r(v, nd=4):
    return None if v is None or not np.isfinite(v) else round(float(v), nd)


def evaluate_target(X: pd.DataFrame, y: pd.Series, h: int = HORIZON) -> dict:
    oos, base = walk_forward(X, y, h)
    m = oos.notna() & y.notna()
    yy, pp, bb = y[m].to_numpy(), oos[m].to_numpy(), base[m].to_numpy()
    if len(yy) == 0:
        return {}
    brier, bbrier = float(np.mean((pp - yy) ** 2)), float(np.mean((bb - yy) ** 2))
    eps = 1e-6
    return {
        "period": [oos[m].index[0].date().isoformat(), oos[m].index[-1].date().isoformat()],
        "n_days": int(m.sum()), "n_independent": int(m.sum() // h),
        "rate": _r(yy.mean(), 3),
        "brier": _r(brier), "brier_base": _r(bbrier),
        "skill": _r(1 - brier / bbrier, 3) if bbrier > 0 else None,
        "auc": _r(auc(pp, yy), 3),
        "logloss": _r(-np.mean(yy * np.log(np.clip(pp, eps, 1)) + (1 - yy) * np.log(np.clip(1 - pp, eps, 1))), 3),
        "calibration": calibration(pp, yy),
    }


def current(X: pd.DataFrame, y: pd.Series) -> dict | None:
    """라벨이 확정된 모든 날로 학습 → 마지막 날 예측과 90% 구간(계수 불확실성)."""
    tr = y.notna().to_numpy()
    if tr.sum() < 250 or y[tr].nunique() < 2:
        return None
    sc = _Std(X[tr])
    b, cov = fit(sc(X[tr]), y[tr].to_numpy())
    x = sc(X.iloc[[-1]])
    x1 = np.r_[1.0, x[0]]
    z = float(x1 @ b)
    se = float(np.sqrt(max(x1 @ cov @ x1, 0.0)))
    contrib = {k: _r(float(b[i + 1] * x[0][i]), 3) for i, k in enumerate(X.columns)}  # 로짓 기여 (표준화 값 × 계수)
    return {
        "p": _r(_sig(z), 3), "lo": _r(_sig(z - Z90 * se), 3), "hi": _r(_sig(z + Z90 * se), 3),
        "base": _r(float(y[tr].mean()), 3), "n_train": int(tr.sum()),
        "train": [y[tr].index[0].date().isoformat(), y[tr].index[-1].date().isoformat()],
        "contrib": contrib,
    }


def prob_regime(df: pd.DataFrame, spx: pd.Series) -> dict | None:
    """macro.json `prob`. 시장 층 4개가 모두 계산되기 시작한 날부터."""
    if "raw_vix" in df:
        ready = df[["raw_vix", "raw_trend", "raw_sectors", "raw_rates"]].notna().all(axis=1)
        if not ready.any():
            return None
        df = df[ready.cummax()]
    px = spx.reindex(df.index).ffill()
    if px.notna().sum() < 500:
        return None
    X = features(df)
    Y = targets(px)
    out = {}
    for k, meta in TARGETS.items():
        ev = evaluate_target(X, Y[k])
        cur = current(X, Y[k])
        if not ev or cur is None:
            continue
        # 보정 확인: 과거 표본 밖에서 지금과 같은 예측 구간이었을 때 실제로 일어난 비율 (모형의 과신을 그대로 보여준다)
        same = next((c for c in ev["calibration"] if (c["bin"][0] < cur["p"] <= c["bin"][1]) or (c["bin"][0] == 0 and cur["p"] <= c["bin"][1])), None)
        out[k] = {**meta, **cur, "eval": ev, "strength": strength(ev.get("skill")), "same_bin": same}
    if not out:
        return None
    return {"asof": df.index[-1].date().isoformat(), "horizon": HORIZON, "lambda": LAMBDA,
            "features": FEATURES, "targets": out}
