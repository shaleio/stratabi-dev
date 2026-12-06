"""The module's numpy models against statsmodels (a test-only dependency: the Lambda package has neither
statsmodels nor scipy), and the synthetic ledger against the generator's own truth.

    pip install statsmodels pytest
    python -m pytest samples/modules/cost-forecast/tests -q
"""
import hashlib
import sys
import warnings
from pathlib import Path

import numpy as np
import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src" / "costfc"))
import decompose  # noqa: E402
import ledger  # noqa: E402
import regression  # noqa: E402
import sarima  # noqa: E402

sm = pytest.importorskip("statsmodels.api")
from statsmodels.tsa.seasonal import seasonal_decompose  # noqa: E402
from statsmodels.tsa.statespace.sarimax import SARIMAX  # noqa: E402

warnings.filterwarnings("ignore")
MOY = (ledger.months().astype(int) % 12) + 1


def _sm_params(f: sarima.Fit, with_trend: bool) -> np.ndarray:
    """My fit as a statsmodels SARIMAX parameter vector (intercept, ar, ma, seasonal ar, seasonal ma, sigma2).
    SARIMAX puts the constant in the ARMA equation, so its intercept is mu * phi(1) * Phi(1)."""
    out = []
    if with_trend:
        out.append(f.mu * (1 - f.phi.sum()) * (1 - f.Phi.sum()))
    return np.r_[out, f.phi, f.theta, f.Phi, f.Theta, f.sigma2]


CASES = [  # (series, order, seasonal_order)
    (("ALL", "ALL"), (0, 1, 1), (0, 1, 1, 12)),
    (("ALL", "ALL"), (1, 1, 1), (0, 1, 1, 12)),
    (("Manufacturing", "Materials"), (1, 1, 0), (1, 1, 1, 12)),
    (("Logistics", "Freight"), (2, 1, 1), (0, 1, 1, 12)),
    (("Corporate", "Overhead"), (1, 1, 1), (0, 0, 0, 12)),      # no seasonality: d + D = 1, with drift
]


@pytest.mark.parametrize("line,order,seasonal", CASES, ids=lambda c: str(c))
def test_exact_loglikelihood_equals_statsmodels(line, order, seasonal):
    y = np.log(ledger.series(*line))
    f = sarima.fit(y, order, seasonal)
    w = sarima.difference(y, order[1], seasonal[1], seasonal[3])
    drift = f.spec.drift
    mod = SARIMAX(y, order=order, seasonal_order=seasonal, simple_differencing=True, trend="c" if drift else "n")
    assert sarima.loglike(w, f.spec, f.phi, f.theta, f.Phi, f.Theta, f.sigma2, f.mu) == pytest.approx(f.loglik, abs=1e-8)
    assert mod.loglike(_sm_params(f, drift)) == pytest.approx(f.loglik, abs=1e-6)


@pytest.mark.parametrize("line,order,seasonal", CASES, ids=lambda c: str(c))
def test_maximum_likelihood_matches_statsmodels(line, order, seasonal):
    """The same maximum. Where an MA root reaches the unit circle (an MA coefficient near -1) the likelihood
    is a flat ridge and statsmodels' optimiser can stop short of it, so there this one must only be no worse;
    where the optimum is inside the region the two must agree, coefficients included."""
    y = np.log(ledger.series(*line))
    f = sarima.fit(y, order, seasonal)
    mod = SARIMAX(y, order=order, seasonal_order=seasonal, simple_differencing=True,
                  trend="c" if f.spec.drift else "n")
    r = mod.fit(disp=False, maxiter=500)
    assert f.loglik >= r.llf - 2e-3
    interior = np.max(np.abs(np.r_[f.theta, f.Theta]), initial=0) < 0.95
    if interior:
        assert f.loglik - r.llf < 0.01
        mine = _sm_params(f, f.spec.drift)
        assert np.max(np.abs(mine[:-1] - r.params[:-1])) < 0.03


@pytest.mark.parametrize("horizon", [6, 12, 24])
def test_forecast_and_interval_match_statsmodels(horizon):
    """Exact finite-sample forecasts of the differenced model, integrated back, against statsmodels' state
    space forecasts of the levels at the same parameters (its diffuse start leaves a tiny difference)."""
    y = np.log(ledger.series("ALL", "ALL"))
    f = sarima.fit(y, (1, 1, 1), (0, 1, 1, 12))
    mean, cov = sarima.forecast_moments(f, horizon)
    res = SARIMAX(y, order=(1, 1, 1), seasonal_order=(0, 1, 1, 12)).filter(_sm_params(f, False))
    fc = res.get_forecast(horizon)
    assert np.max(np.abs(mean - fc.predicted_mean)) < 2e-3
    sd_sm = np.sqrt(fc.var_pred_mean)
    assert np.max(np.abs(np.sqrt(np.diag(cov)) / sd_sm - 1)) < 0.02
    ci = fc.conf_int(alpha=0.05)
    z = sarima.z_value(0.95)
    assert np.max(np.abs(mean - z * np.sqrt(np.diag(cov)) - ci[:, 0])) < 3e-3


def test_parameters_recovered_from_a_simulated_airline_process():
    rng = np.random.default_rng(3)
    n, theta, Theta, s = 240, -0.4, -0.6, 12
    e = rng.normal(0, 0.03, n + 13)
    w = e[13:] + theta * e[12:-1] + Theta * e[1:-12] + theta * Theta * e[:-13]
    y = np.zeros(n + 13)
    for t in range(13, n + 13):
        y[t] = w[t - 13] + y[t - 1] + y[t - 12] - y[t - 13]
    f = sarima.fit(y[13:], (0, 1, 1), (0, 1, 1, 12))
    assert f.theta[0] == pytest.approx(theta, abs=0.12)
    assert f.Theta[0] == pytest.approx(Theta, abs=0.15)
    assert f.sigma2 == pytest.approx(0.03 ** 2, rel=0.25)


def test_order_selection_tries_neighbours_and_keeps_the_lowest_aicc():
    y = np.log(ledger.series("ALL", "ALL"))
    best, table = sarima.select(y)
    assert table[0]["model"] == best.spec.label()
    assert all(table[0]["aicc"] <= r["aicc"] for r in table)
    assert 6 <= len(table) <= 30            # stepwise: far fewer than the full 36-model grid


def test_classical_decomposition_equals_statsmodels():
    y = ledger.series("Manufacturing", "Maintenance")
    mine = decompose.decompose(y, 12)
    ref = seasonal_decompose(y, model="multiplicative", period=12, extrapolate_trend=11)   # 11 = "freq" / "period"
    for key, theirs in (("trend", ref.trend), ("seasonal", ref.seasonal), ("residual", ref.resid)):
        assert np.allclose(mine[key], theirs, rtol=1e-10, atol=1e-12), key


def test_ols_with_newey_west_covariance_equals_statsmodels():
    y = ledger.series("Logistics", "Freight")
    reg = regression.fit(y, ledger.drivers(), ledger.DRIVERS, MOY)
    X = regression.design(ledger.drivers(), ledger.DRIVERS, MOY)
    ref = sm.OLS(np.log(y), X).fit(cov_type="HAC", cov_kwds={"maxlags": reg.maxlags, "use_correction": True})
    assert np.allclose(reg.coef, ref.params, rtol=1e-9, atol=1e-11)
    assert np.allclose(reg.cov, ref.cov_params(), rtol=1e-8, atol=1e-14)
    assert reg.r2 == pytest.approx(ref.rsquared, abs=1e-12)
    ci = ref.conf_int(alpha=0.05)
    for i, row in enumerate(reg.elasticities(0.95), start=1):
        assert row["lo"] == pytest.approx(ci[i, 0], abs=1e-9)
        assert row["hi"] == pytest.approx(ci[i, 1], abs=1e-9)


def test_regression_recovers_the_generators_elasticities():
    """Every single-category ledger line: how often the 95% interval holds the elasticity the generator
    used. Shocks the drivers do not explain (a site consolidation, a repair) cost a few misses."""
    hits = total = 0
    for center in ledger.CENTERS:
        for cat in ledger.CATEGORIES:
            reg = regression.fit(ledger.series(center, cat), ledger.drivers(), ledger.DRIVERS, MOY)
            for row, true in zip(reg.elasticities(0.95), ledger.ELASTICITY[cat]):
                hits += row["lo"] <= true <= row["hi"]
                total += 1
    assert hits / total >= 0.85, f"{hits} of {total}"


def test_scenario_factor_is_the_product_of_driver_effects():
    reg = regression.fit(ledger.series("ALL", "ALL"), ledger.drivers(), ledger.DRIVERS, MOY)
    out = reg.scenario_factor({"energy": 0.10, "volume": -0.05}, 0.95)
    b = dict(zip(reg.names, reg.coef[1:5]))
    expect = 1.10 ** b["energy"] * 0.95 ** b["volume"]
    assert out["factor"] == pytest.approx(expect, rel=1e-12)
    assert out["lo"] < out["factor"] < out["hi"]
    assert reg.scenario_factor({}, 0.95)["factor"] == 1.0


def test_ramp_passes_through_the_knots():
    r = regression.ramp([4, 8, 8, 2], 12)
    assert r[2] == pytest.approx(4) and r[5] == pytest.approx(8) and r[8] == pytest.approx(8) and r[11] == pytest.approx(2)
    assert r[0] == pytest.approx(4 / 3)


def test_backtest_beats_seasonal_naive_on_the_totals():
    lines = [("ALL", "ALL")] + [(c, "ALL") for c in ledger.CENTERS] + [("ALL", k) for k in ledger.CATEGORIES]
    wins = 0
    for line in lines:
        bt = sarima.backtest(ledger.series(*line))
        wins += bt["mape"] < bt["mape_naive"]
        if line == ("ALL", "ALL"):
            assert bt["mape"] < 3.0 < bt["mape_naive"]
            assert bt["coverage"] >= 10 / 12
    assert wins >= len(lines) - 2


def test_ledger_is_deterministic_and_synthetic_shaped():
    lines = ledger.ledger()
    assert len(lines) == 24 and all(len(v) == ledger.N_MONTHS == 95 for v in lines.values())
    assert all((v > 0).all() for v in lines.values())
    digest = hashlib.sha256(np.round(np.stack([lines[k] for k in sorted(lines)]), 2).tobytes()).hexdigest()
    assert digest == LEDGER_SHA256, "the seeded ledger changed: update LEDGER_SHA256 only on purpose"
    assert str(ledger.months()[0]) == "2019-01" and str(ledger.months()[-1]) == "2026-11"


def test_generic_forecast_on_a_weekly_seasonal_series():
    """Not only monthly costs: two years of a daily series with a weekly cycle (a hospital census, say)."""
    rng = np.random.default_rng(11)
    t = np.arange(16 * 7)
    y = 120 + 0.05 * t + np.tile([6, 4, 0, -2, -3, -9, 4], 16) + rng.normal(0, 2, len(t))
    fc = sarima.forecast(y, 14, 0.9, seasonal=True, s=7, log=True)
    assert len(fc.mean) == 14 and np.all(fc.lo < fc.mean) and np.all(fc.mean < fc.hi)
    weekday = np.argmax(fc.mean[:7])
    assert (len(y) + weekday) % 7 == 0      # the busiest day of the cycle stays the busiest


LEDGER_SHA256 = "d8024b216859c396b1ff4d1ef2806241fc386748b66dac4b6d0916b5910f35dd"
