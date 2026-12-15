"""실적 반응 예측 검증 (F10) — 몬테카를로(V 화면) vs 머신러닝 vs 기준선, walk-forward.

질문: V. 종목 상세의 '반응일 상승 확률'과 '90% 범위'는 실제로 맞았나? 머신러닝이 더 나은가?

대상: 반응일 1일 초과수익 CAR1 (V 화면과 같은 값, pf.events.reactions).
방식: 분기마다 그 분기 시작 전에 끝난 이벤트로만 다시 학습하고, 그 분기 이벤트를 예측한다 (미래 정보 없음).
  기준 A  동전        P(상승) = 0.5
  기준 B  과거 비율    그 종목의 지난 반응 상승 비율(5건 가상 표본으로 50%에 축소), 범위 = 지난 반응의 5·95 분위
  MC      현재 V 화면  3성분 t 혼합(그룹 사전분포, κ=5) → 2만 회 추출 → P(상승)·5·95 분위
  ML      발표 전에 알 수 있는 값만 쓴 L2 로지스틱(P(상승)) + 릿지(|반응| 크기) → 범위 = 표준화 잔차 분위 × 예측 크기
  MC 보정 MC 값을 지난 분기들의 시험 결과로만 보정 — P(상승)은 50% 쪽으로 축소(k = 지난 결과의 기울기),
          범위는 중앙값 기준으로 c배 넓힘(c = 최근 8분기에서 90%를 맞히는 배수). 둘 다 그 분기 전에 정한다
  사후    ML + 실제 EPS 서프라이즈 — 발표 뒤에야 아는 값이라 예측에 못 쓴다. '서프라이즈를 미리 안다면' 상한 참고용
지표: P(상승) — Brier(낮을수록 좋음, 동전 0.25)·로그 손실·AUC(0.5 = 무작위)·구간별 보정.
      분포 — 90% 범위 적중률(목표 90%)·평균 폭·구간 점수(폭 + 벗어난 만큼 벌점, 낮을수록 좋음)·CRPS(낮을수록 좋음).
      ML − MC 차이는 분기 묶음 부트스트랩 90% 구간.
의존성: NumPy만 (로지스틱은 뉴턴법, 릿지는 닫힌 해).
"""

from __future__ import annotations

import json
import time
from datetime import datetime, timezone

import numpy as np
import pandas as pd

from pf import __version__
from pf.config import load_coverage, load_model
from pf.data import store
from pf.data.sources import get_source
from pf.events.reactions import build_reactions
from pf.settings import DATA_DIR
from pf.sim import mixture
from pf.sim.reaction_mc import draw_reaction

OUT = DATA_DIR / "publish" / "earnings_eval.json"
TEST_START = "2018-01-01"
MIN_PRIOR = 4            # 그 종목 과거 반응이 이만큼은 있어야 시험 대상 (V 화면도 그룹 사전분포로 이 정도부터 계산)
N_DRAW = 20_000
KAPPA_RATE = 5.0         # 과거 비율 축소 가상 표본
LAM_LOGIT, LAM_RIDGE = 5.0, 5.0
FEATURES = ["n_prior", "up_rate", "mean_prior", "absmean_prior", "last_car1", "pre_ret20", "vol60",
            "mkt_ret20", "bmo", "beat_rate", "last_surprise", "vix"]
METHODS = ("coin", "base", "mc", "mcc", "ml")
DIST = ("base", "mc", "mcc", "ml")
CAL_RECENT_Q = 8        # MC 보정의 폭 계수는 최근 8분기 결과로 (반응이 커진 최근 해를 따라가게)
NAMES = {"coin": "동전(50%)", "base": "과거 비율", "mc": "몬테카를로(현재)", "mcc": "MC 보정", "ml": "머신러닝", "oracle": "사후(서프라이즈 앎)"}


# ── 데이터 ─────────────────────────────────────────────────────────

def _features(px: pd.Series, bench: pd.Series, r: pd.DataFrame, vix: pd.Series | None) -> pd.DataFrame:
    """이벤트별 발표 전 값. 반응일 전날 종가까지만 쓴다 (장전 발표도 발표 전 정보)."""
    p = pd.concat([px.rename("p"), bench.rename("b")], axis=1).dropna()
    ret = p.pct_change()
    days = p.index
    out = []
    for ev in r.itertuples(index=False):
        j = days.searchsorted(pd.Timestamp(ev.reaction_date))
        lo = max(j - 60, 1)
        ex = ret["p"].iloc[lo:j] - ev.beta * ret["b"].iloc[lo:j]
        r20 = ret.iloc[max(j - 20, 1):j]
        row = {
            "pre_ret20": float((r20["p"] - ev.beta * r20["b"]).sum()),
            "vol60": float(ex.std(ddof=1)) if len(ex) > 10 else np.nan,
            "mkt_ret20": float(r20["b"].sum()),
            "bmo": 1.0 if ev.timing == "BMO" else 0.0,
            "vix": np.nan,
        }
        if vix is not None and j > 0:
            v = vix[vix.index < days[j]]
            row["vix"] = float(np.log(v.iloc[-1])) if len(v) else np.nan
        out.append(row)
    return pd.DataFrame(out, index=r.index)


def _history(df: pd.DataFrame) -> pd.DataFrame:
    """그 종목의 지난 이벤트로 만든 값 (현재 이벤트는 넣지 않는다)."""
    df = df.sort_values("reaction_date").copy()
    x = df["car1"]
    prev = x.shift(1)
    n = prev.notna().cumsum()
    ups = (prev > 0).astype(float).where(prev.notna(), 0).cumsum()
    s = prev.fillna(0).cumsum()
    sa = prev.abs().fillna(0).cumsum()
    df["n_prior"] = n.astype(float)
    df["up_rate"] = (ups + 0.5 * KAPPA_RATE) / (n + KAPPA_RATE)
    df["mean_prior"] = s / (n + KAPPA_RATE)
    df["absmean_prior"] = (sa + 0.04 * KAPPA_RATE) / (n + KAPPA_RATE)
    df["last_car1"] = prev.fillna(0.0)
    sp = df["surprise_pct"].astype(float)
    sprev = sp.shift(1)
    beats = (sprev > 0).astype(float).where(sprev.notna(), 0).cumsum()
    nb = sprev.notna().cumsum()
    df["beat_rate"] = (beats + 0.5 * KAPPA_RATE) / (nb + KAPPA_RATE)
    df["last_surprise"] = sprev.clip(-50, 50).fillna(0.0)
    return df


def dataset(source=None, use_cache: bool = True) -> pd.DataFrame:
    """커버리지 50종목의 실적 이벤트 표 (반응·발표 전 값·서프라이즈)."""
    from pf.publish.ticker import fetch

    cov = load_coverage()
    source = source or get_source()
    tickers = list(dict.fromkeys([t for g in cov.industry for t in (*g.members, g.benchmark)]))
    members = [t for g in cov.industry for t in g.members]
    px, earn = fetch(source, tickers, use_cache=use_cache, earnings_for=members)
    vix = None
    try:
        v = source.prices(["^VIX"])
        vix = v["^VIX"].dropna() if "^VIX" in v else None
    except Exception:
        vix = None
    rows = []
    for g in cov.industry:
        if g.benchmark not in px:
            continue
        for t in g.members:
            if t not in px or earn.get(t) is None or earn[t].empty:
                continue
            r = build_reactions(px[t], px[g.benchmark], earn[t])
            if r.empty:
                continue
            r = r[r["car1"].notna()].reset_index(drop=True)
            r = pd.concat([r, _features(px[t], px[g.benchmark], r, vix)], axis=1)
            r["ticker"], r["group"] = t, g.id
            rows.append(_history(r))
    if not rows:
        return pd.DataFrame()
    df = pd.concat(rows, ignore_index=True)
    df["event_date"] = pd.to_datetime(df["event_date"])
    df["reaction_date"] = pd.to_datetime(df["reaction_date"])
    return df.sort_values("reaction_date").reset_index(drop=True)


# ── 모델 ──────────────────────────────────────────────────────────

def _std(train: pd.DataFrame, test: pd.DataFrame, cols: list[str]):
    a, b = train[cols].astype(float), test[cols].astype(float)
    med = a.median()
    a, b = a.fillna(med).fillna(0), b.fillna(med).fillna(0)
    mu, sd = a.mean(), a.std(ddof=0).replace(0, 1).fillna(1)
    Xa = np.c_[np.ones(len(a)), ((a - mu) / sd).to_numpy()]
    Xb = np.c_[np.ones(len(b)), ((b - mu) / sd).to_numpy()]
    return Xa, Xb


def logit_fit(X: np.ndarray, y: np.ndarray, lam: float = LAM_LOGIT, iters: int = 30) -> np.ndarray:
    w = np.zeros(X.shape[1])
    R = lam * np.eye(X.shape[1])
    R[0, 0] = 0.0
    for _ in range(iters):
        p = 1 / (1 + np.exp(-np.clip(X @ w, -30, 30)))
        g = X.T @ (p - y) + R @ w
        H = (X * (p * (1 - p))[:, None]).T @ X + R + 1e-9 * np.eye(len(w))
        step = np.linalg.solve(H, g)
        w -= step
        if np.max(np.abs(step)) < 1e-8:
            break
    return w


def ridge_fit(X: np.ndarray, y: np.ndarray, lam: float = LAM_RIDGE) -> np.ndarray:
    R = lam * np.eye(X.shape[1])
    R[0, 0] = 0.0
    return np.linalg.solve(X.T @ X + R, X.T @ y)


def _sig(z):
    return 1 / (1 + np.exp(-np.clip(z, -30, 30)))


def _crps(samples: np.ndarray, y: float) -> float:
    s = np.sort(samples)
    n = len(s)
    e1 = np.mean(np.abs(s - y))
    e2 = np.sum((2 * np.arange(1, n + 1) - n - 1) * s) / (n * n)  # = 0.5·E|X−X'|
    return float(e1 - e2)


def walk_forward(df: pd.DataFrame, start: str = TEST_START, log=print) -> pd.DataFrame:
    """분기별 재학습 → 그 분기 이벤트 예측. 행 = 시험 이벤트, 열 = 방법별 예측."""
    mcfg = load_model()["mixture"]
    feats = [f for f in FEATURES if f in df and df[f].notna().any()]
    if "vix" in feats and df["vix"].notna().mean() < 0.5:
        feats.remove("vix")
    df = df.copy()
    df["y"] = (df["car1"] > 0).astype(float)
    df["q"] = df["event_date"].dt.to_period("Q")
    out = []
    rng = np.random.default_rng(20261215)
    t0 = time.perf_counter()
    for q in sorted(df.loc[df["event_date"] >= start, "q"].unique()):
        qs = q.start_time
        train = df[df["reaction_date"] < qs]
        test = df[(df["q"] == q) & (df["n_prior"] >= MIN_PRIOR)]
        if len(train) < 200 or test.empty:
            continue
        # ML: 발표 전 값만
        Xa, Xb = _std(train, test, feats)
        p_ml = _sig(Xb @ logit_fit(Xa, train["y"].to_numpy()))
        la = np.log(np.abs(train["car1"].to_numpy()) + 0.002)
        wr = ridge_fit(Xa, la)
        sc_a, sc_b = np.exp(Xa @ wr), np.exp(Xb @ wr)
        z = train["car1"].to_numpy() / sc_a
        z5, z95 = np.percentile(z, [5, 95])
        zs = np.sort(z)[np.linspace(0, len(z) - 1, 2000).astype(int)]
        # 사후 참고: 서프라이즈를 안다고 치면
        sur = [f for f in feats] + ["s_now", "beat_now"]
        tr2, te2 = train.assign(s_now=train["surprise_pct"].astype(float).clip(-50, 50),
                                beat_now=(train["surprise_pct"].astype(float) > 0).astype(float)), \
            test.assign(s_now=test["surprise_pct"].astype(float).clip(-50, 50),
                        beat_now=(test["surprise_pct"].astype(float) > 0).astype(float))
        Xa2, Xb2 = _std(tr2, te2, sur)
        p_or = _sig(Xb2 @ logit_fit(Xa2, train["y"].to_numpy()))
        # MC: 그룹 사전분포 (분기 시작 전 이벤트)
        priors = {}
        for gid, gx in train.groupby("group")["car1"]:
            if len(gx) >= mcfg["min_group_events"]:
                priors[gid] = mixture.fit(gx.to_numpy(), nu=mcfg["nu"])
        k_sh, c_w = _mc_calibration(out, str(q))
        for i, (idx, ev) in enumerate(test.iterrows()):
            hist = df[(df["ticker"] == ev["ticker"]) & (df["reaction_date"] < ev["event_date"])]["car1"].to_numpy()
            row = {"ticker": ev["ticker"], "group": ev["group"], "event_date": ev["event_date"].date().isoformat(),
                   "q": str(q), "car1": float(ev["car1"]), "y": ev["y"], "n_prior": len(hist),
                   "surprise": None if pd.isna(ev["surprise_pct"]) else float(ev["surprise_pct"])}
            # 기준
            row["coin_p"] = 0.5
            row["base_p"] = float(ev["up_rate"])
            row["base_lo"], row["base_hi"] = np.percentile(hist, [5, 95])
            row["base_crps"] = _crps(hist, ev["car1"])
            # MC
            try:
                mix = mixture.fit(hist, prior=priors.get(ev["group"]), kappa=mcfg["kappa"], nu=mcfg["nu"])
                d = draw_reaction(mix, N_DRAW, rng)
                row["mc_p"] = float(np.mean(d > 0))
                row["mc_lo"], row["mc_hi"] = np.percentile(d, [5, 95])
                row["mc_crps"] = _crps(d[:2000], ev["car1"])
                med = float(np.median(d))
                row["mc_med"] = med
                dc = med + c_w * (d - med)
                row["mcc_p"] = 0.5 + k_sh * (row["mc_p"] - 0.5)
                row["mcc_lo"], row["mcc_hi"] = np.percentile(dc, [5, 95])
                row["mcc_crps"] = _crps(dc[:2000], ev["car1"])
                row["cal_k"], row["cal_c"] = k_sh, c_w
            except Exception:
                for f in ("mc_p", "mc_lo", "mc_hi", "mc_crps", "mc_med", "mcc_p", "mcc_lo", "mcc_hi", "mcc_crps"):
                    row[f] = np.nan
            # ML
            k = test.index.get_loc(idx)
            row["ml_p"] = float(p_ml[k])
            row["ml_lo"], row["ml_hi"] = z5 * sc_b[k], z95 * sc_b[k]
            row["ml_crps"] = _crps(zs * sc_b[k], ev["car1"])
            row["oracle_p"] = float(p_or[k]) if row["surprise"] is not None else np.nan
            out.append(row)
        log(f"  {q}: 학습 {len(train)} · 시험 {len(test)} ({time.perf_counter() - t0:.0f}s)")
    return pd.DataFrame(out)


def _mc_calibration(out: list[dict], q_now: str) -> tuple[float, float]:
    """지난 분기 시험 결과(이미 예측·확인된 것)만으로 MC 보정값 (축소 k, 폭 c). 자료가 적으면 (1, 1)."""
    past = [r for r in out if r["q"] < q_now and np.isfinite(r.get("mc_p", np.nan))]
    if len(past) < 150:
        return 1.0, 1.0
    p = np.array([r["mc_p"] for r in past]) - 0.5
    y = np.array([r["y"] for r in past]) - 0.5
    k = float(np.clip((p @ y) / max(p @ p, 1e-12), 0.0, 1.0))
    qs = sorted({r["q"] for r in past})[-CAL_RECENT_Q:]
    rec = [r for r in past if r["q"] in qs]
    m = []
    for r in rec:
        med, x = r["mc_med"], r["car1"]
        half = (r["mc_hi"] - med) if x >= med else (med - r["mc_lo"])
        if half > 1e-9:
            m.append(abs(x - med) / half)
    c = float(np.clip(np.quantile(m, 0.90), 0.8, 2.0)) if len(m) >= 100 else 1.0
    return k, c


# ── 지표 ──────────────────────────────────────────────────────────

def _auc(p: np.ndarray, y: np.ndarray) -> float:
    pos, neg = p[y == 1], p[y == 0]
    if len(pos) == 0 or len(neg) == 0:
        return float("nan")
    ranks = pd.Series(np.r_[pos, neg]).rank().to_numpy()
    return float((ranks[: len(pos)].sum() - len(pos) * (len(pos) + 1) / 2) / (len(pos) * len(neg)))


def prob_metrics(p: np.ndarray, y: np.ndarray) -> dict:
    ok = np.isfinite(p)
    p, y = p[ok], y[ok]
    pc = np.clip(p, 1e-4, 1 - 1e-4)
    return {"n": int(len(p)), "brier": float(np.mean((p - y) ** 2)),
            "logloss": float(-np.mean(y * np.log(pc) + (1 - y) * np.log(1 - pc))), "auc": _auc(p, y)}


def interval_metrics(lo, hi, crps, y) -> dict:
    ok = np.isfinite(lo) & np.isfinite(hi)
    lo, hi, y, crps = lo[ok], hi[ok], y[ok], crps[ok]
    a = 0.10
    score = (hi - lo) + (2 / a) * np.maximum(lo - y, 0) + (2 / a) * np.maximum(y - hi, 0)
    return {"n": int(len(y)), "cover90": float(np.mean((y >= lo) & (y <= hi))), "width90": float(np.mean(hi - lo)),
            "interval_score": float(np.mean(score)), "crps": float(np.mean(crps))}


def calibration(p: np.ndarray, y: np.ndarray, edges=(0, .4, .45, .5, .55, .6, 1.0001)) -> list[dict]:
    rows = []
    for a, b in zip(edges[:-1], edges[1:]):
        m = np.isfinite(p) & (p >= a) & (p < b)
        if m.sum():
            rows.append({"bin": f"{a:.2f}~{min(b, 1):.2f}", "n": int(m.sum()),
                         "p_mean": float(p[m].mean()), "up_rate": float(y[m].mean())})
    return rows


def _boot_diff(res: pd.DataFrame, f, reps: int = 1000, seed: int = 7) -> list[float]:
    """분기 묶음 부트스트랩 — f(표본) 차이의 5·50·95 분위."""
    rng = np.random.default_rng(seed)
    qs = res["q"].unique()
    groups = {q: res[res["q"] == q] for q in qs}
    vals = []
    for _ in range(reps):
        pick = rng.choice(qs, len(qs))
        vals.append(f(pd.concat([groups[q] for q in pick])))
    return [float(v) for v in np.percentile(vals, [5, 50, 95])]


def summarize(res: pd.DataFrame) -> dict:
    y = res["y"].to_numpy()
    car = res["car1"].to_numpy()
    out = {"n_events": int(len(res)), "n_tickers": int(res["ticker"].nunique()),
           "period": [res["event_date"].min(), res["event_date"].max()],
           "up_rate": float(y.mean()), "prob": {}, "interval": {}, "calibration": {}}
    for m in (*METHODS, "oracle"):
        out["prob"][m] = prob_metrics(res[f"{m}_p"].to_numpy(), y)
    for m in DIST:
        out["interval"][m] = interval_metrics(res[f"{m}_lo"].to_numpy(), res[f"{m}_hi"].to_numpy(),
                                              res[f"{m}_crps"].to_numpy(), car)
        out["calibration"][m] = calibration(res[f"{m}_p"].to_numpy(), y)
    ok = res["mc_p"].notna()
    r2 = res[ok]
    out["diff_ml_minus_mc"] = {
        "brier": _boot_diff(r2, lambda d: np.mean((d["ml_p"] - d["y"]) ** 2) - np.mean((d["mc_p"] - d["y"]) ** 2)),
        "crps": _boot_diff(r2, lambda d: d["ml_crps"].mean() - d["mc_crps"].mean()),
    }
    out["diff_mcc_minus_mc"] = {
        "brier": _boot_diff(r2, lambda d: np.mean((d["mcc_p"] - d["y"]) ** 2) - np.mean((d["mc_p"] - d["y"]) ** 2)),
        "crps": _boot_diff(r2, lambda d: d["mcc_crps"].mean() - d["mc_crps"].mean()),
    }
    out["diff_mcc_minus_coin_brier"] = _boot_diff(r2, lambda d: np.mean((d["mcc_p"] - d["y"]) ** 2) - 0.25)
    last = res[ok].iloc[-1]
    out["mc_calibration_now"] = {"k": float(last["cal_k"]), "c": float(last["cal_c"])}
    out["diff_mc_minus_coin_brier"] = _boot_diff(r2, lambda d: np.mean((d["mc_p"] - d["y"]) ** 2) - 0.25)
    # 크기 예측: 예측 폭과 실제 |반응|의 순위 상관
    out["size_rank_corr"] = {m: float(pd.Series(res[f"{m}_hi"] - res[f"{m}_lo"]).rank().corr(res["car1"].abs().rank()))
                             for m in DIST}  # 스피어만 = 순위의 피어슨 (SciPy 없이)
    # 종목별 MC (V 화면 '보정 관문'에 쓸 값)
    tick = {}
    for t, d in res[ok].groupby("ticker"):
        tick[t] = {"n": int(len(d)), "brier": float(np.mean((d["mc_p"] - d["y"]) ** 2)),
                   "cover90": float(np.mean((d["car1"] >= d["mc_lo"]) & (d["car1"] <= d["mc_hi"]))),
                   "brier_coin": 0.25,
                   "mcc_brier": float(np.mean((d["mcc_p"] - d["y"]) ** 2)),
                   "mcc_cover90": float(np.mean((d["car1"] >= d["mcc_lo"]) & (d["car1"] <= d["mcc_hi"])))}
    out["by_ticker_mc"] = tick
    by_year = {}
    res = res.assign(year=res["event_date"].str[:4])
    for yv, d in res.groupby("year"):
        by_year[yv] = {"n": int(len(d)), **{f"{m}_brier": float(np.mean((d[f"{m}_p"] - d["y"]) ** 2))
                                            for m in ("base", "mc", "mcc", "ml") if d[f"{m}_p"].notna().all()},
                       "mc_cover90": float(np.mean((d["car1"] >= d["mc_lo"]) & (d["car1"] <= d["mc_hi"]))),
                       "mcc_cover90": float(np.mean((d["car1"] >= d["mcc_lo"]) & (d["car1"] <= d["mcc_hi"])))}
    out["by_year"] = by_year
    return out


def run(start: str = TEST_START, use_cache: bool = True, source=None, log=print) -> dict:
    t0 = time.perf_counter()
    df = dataset(source, use_cache=use_cache)
    if df.empty:
        raise RuntimeError("실적 이벤트 없음 (publish 먼저 — 시세·실적일 캐시 필요)")
    log(f"[earnings-eval] 이벤트 {len(df)}건 · 종목 {df['ticker'].nunique()} · 시험 시작 {start}")
    res = walk_forward(df, start, log=log)
    s = summarize(res)
    s.update({"schema": 1, "generated_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
              "test_start": start, "min_prior": MIN_PRIOR, "features": [f for f in FEATURES if f in df],
              "seconds": round(time.perf_counter() - t0, 1), "code_version": __version__,
              "source": getattr(source or get_source(), "name", "?")})
    OUT.parent.mkdir(parents=True, exist_ok=True)
    OUT.write_text(json.dumps(s, ensure_ascii=False, default=float), encoding="utf-8")
    res.to_parquet(store._dir(s["source"]) / "earnings_eval_events.parquet", index=False)
    return s


def load() -> dict | None:
    return json.loads(OUT.read_text(encoding="utf-8")) if OUT.exists() else None


def report(s: dict) -> str:
    """digest (Claude에는 이것만)."""
    L = [f"[earnings-eval] {s['period'][0]} ~ {s['period'][1]} · 시험 이벤트 {s['n_events']}건 · {s['n_tickers']}종목 · "
         f"실제 상승 비율 {s['up_rate']:.1%} · 출처 {s.get('source')} · {s.get('seconds')}s",
         "P(반응일 초과수익 > 0)   Brier(동전 0.250, 낮을수록 좋음)  로그손실  AUC(0.5=무작위)"]
    for m in (*METHODS, "oracle"):
        p = s["prob"][m]
        L.append(f"  {NAMES[m]:<14} n={p['n']:<5} {p['brier']:.4f}   {p['logloss']:.4f}   {p['auc']:.3f}")
    L.append("90% 범위   적중률(목표 0.90)  평균 폭  구간 점수(낮을수록)  CRPS(낮을수록)  폭↔|반응| 순위상관")
    for m in DIST:
        i = s["interval"][m]
        L.append(f"  {NAMES[m]:<14} {i['cover90']:.3f}   {i['width90']:.2%}   {i['interval_score']:.4f}   "
                 f"{i['crps']:.4f}   {s['size_rank_corr'][m]:.3f}")
    d = s["diff_ml_minus_mc"]
    L.append(f"ML − MC (분기 묶음 부트스트랩 5·50·95%): Brier {d['brier'][0]:+.4f} / {d['brier'][1]:+.4f} / {d['brier'][2]:+.4f}"
             f" · CRPS {d['crps'][0]:+.4f} / {d['crps'][1]:+.4f} / {d['crps'][2]:+.4f}  (음수 = ML이 나음)")
    c = s["diff_mc_minus_coin_brier"]
    L.append(f"MC − 동전 Brier: {c[0]:+.4f} / {c[1]:+.4f} / {c[2]:+.4f}  (음수 = 동전보다 나음)")
    if "diff_mcc_minus_mc" in s:
        d2, c2, kc = s["diff_mcc_minus_mc"], s["diff_mcc_minus_coin_brier"], s["mc_calibration_now"]
        L.append(f"MC 보정 − MC: Brier {d2['brier'][0]:+.4f} / {d2['brier'][1]:+.4f} / {d2['brier'][2]:+.4f} · CRPS "
                 f"{d2['crps'][0]:+.4f} / {d2['crps'][1]:+.4f} / {d2['crps'][2]:+.4f} · MC 보정 − 동전 Brier "
                 f"{c2[0]:+.4f} / {c2[1]:+.4f} / {c2[2]:+.4f} · 지금 보정값 k={kc['k']:.2f} c={kc['c']:.2f}")
    L.append("보정 (예측 구간 → 실제 상승 비율)")
    for m in ("mc", "mcc", "ml"):
        L.append(f"  {NAMES[m]}: " + " | ".join(f"{r['bin']} n{r['n']} 예측{r['p_mean']:.2f}→실제{r['up_rate']:.2f}"
                                               for r in s["calibration"][m]))
    L.append("연도별 Brier(과거비율/MC/MC보정/ML)·90% 적중(MC/MC보정): " + " | ".join(
        f"{y} n{v['n']} {v.get('base_brier', float('nan')):.3f}/{v.get('mc_brier', float('nan')):.3f}/"
        f"{v.get('mcc_brier', float('nan')):.3f}/{v.get('ml_brier', float('nan')):.3f}·"
        f"{v['mc_cover90']:.2f}/{v.get('mcc_cover90', float('nan')):.2f}" for y, v in s["by_year"].items()))
    tk = s["by_ticker_mc"]
    good = [t for t, v in tk.items() if v["n"] >= 20 and v["brier"] <= 0.25 and 0.85 <= v["cover90"] <= 0.95]
    L.append(f"종목별 MC 관문(표본 20↑·Brier ≤ 0.25·90% 적중 0.85~0.95) 통과 {len(good)}/{len(tk)}: {', '.join(sorted(good)) or '없음'}")
    good2 = [t for t, v in tk.items() if v["n"] >= 20 and v.get("mcc_brier", 1) <= 0.25 and 0.85 <= v.get("mcc_cover90", 0) <= 0.95]
    L.append(f"종목별 MC 보정 관문 통과 {len(good2)}/{len(tk)}: {', '.join(sorted(good2)) or '없음'}")
    return "\n".join(L)
