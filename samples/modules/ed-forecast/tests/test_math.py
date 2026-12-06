"""The forecaster against statsmodels (test-only), the census model against the synthetic hospital it is
meant to describe, and the scenario directions.

    pip install statsmodels pytest
    python -m pytest samples/modules/ed-forecast/tests -q
"""
import hashlib
import math
import sys
import warnings
from pathlib import Path

import numpy as np
import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src" / "edfc"))
import census  # noqa: E402
import hospital  # noqa: E402
import sarima  # noqa: E402

warnings.filterwarnings("ignore")
D = hospital.daily()
N = len(D["arrivals"])


def _adjusted(origin=N):
    y = D["arrivals"][:origin].astype(float)
    return y[-census.FIT_DAYS:] / census.calendar_factor(origin - census.FIT_DAYS, census.FIT_DAYS, origin)


def test_the_forecaster_is_the_cost_forecast_copy():
    text = (Path(census.__file__).parent / "sarima.py").read_text(encoding="utf-8")
    assert text.startswith("# Copied unchanged from samples/modules/cost-forecast/src/costfc/sarima.py")


def test_weekly_sarima_loglikelihood_and_forecast_equal_statsmodels():
    sm = pytest.importorskip("statsmodels.tsa.statespace.sarimax")
    y = np.log(_adjusted())
    f = sarima.fit(y, (1, 1, 1), (0, 1, 1, 7))
    params = np.r_[f.phi, f.theta, f.Phi, f.Theta, f.sigma2]
    mod = sm.SARIMAX(y, order=(1, 1, 1), seasonal_order=(0, 1, 1, 7), simple_differencing=True)
    assert mod.loglike(params) == pytest.approx(f.loglik, abs=1e-6)
    r = mod.fit(disp=False, maxiter=500)
    assert f.loglik >= r.llf - 2e-3
    mean, cov = sarima.forecast_moments(f, 14)
    fc = sm.SARIMAX(y, order=(1, 1, 1), seasonal_order=(0, 1, 1, 7)).filter(params).get_forecast(14)
    assert np.max(np.abs(mean - fc.predicted_mean)) < 2e-3
    assert np.max(np.abs(np.sqrt(np.diag(cov)) / np.sqrt(fc.var_pred_mean) - 1)) < 0.02


def test_kernel_matches_a_simulation_of_stays():
    rng = np.random.default_rng(5)
    mu, sigma = math.log(24 * 3.1), 0.65
    w = census.admit_hours(N)
    K = census.kernel(mu, sigma, w, 10)
    hours = rng.choice(24, size=200_000, p=w) + rng.uniform(0, 1, 200_000)
    stay = np.exp(mu + sigma * rng.standard_normal(200_000))
    sim = [np.mean(hours + stay > 24 * (m + 1)) for m in range(10)]
    assert np.max(np.abs(K - sim)) < 0.01


def test_length_of_stay_fit_recovers_the_generator():
    fit = census.los_fit(N)
    assert math.exp(fit[0][0]) / 24 == pytest.approx(hospital.ED_LOS[0], rel=0.03)
    assert fit[0][1] == pytest.approx(hospital.ED_LOS[1], rel=0.05)
    assert math.exp(fit[1][0]) / 24 == pytest.approx(hospital.ELECTIVE_LOS[0], rel=0.05)


def test_census_mechanics_are_unbiased_given_the_actual_admissions():
    """Given who was in bed and who was admitted, the model's expected census matches the census the
    generator produced, on average over many origins (the error left is the luck of individual stays)."""
    s = hospital.stays()
    H, errs = 14, []
    for origin in range(N - 14 - 20 * 21, N - 14, 21):
        T = 24.0 * origin
        fit = census.los_fit(origin)
        expected = np.zeros(H)
        for kind in (0, 1):
            mu, sd, _ = fit[kind]
            cur = (s["kind"] == kind) & (s["admit_h"] <= T) & (s["admit_h"] + s["los_h"] > T)
            e = T - s["admit_h"][cur]
            new = (s["kind"] == kind) & (s["admit_h"] > T) & (s["admit_h"] <= T + 24 * H)
            for k in range(H):
                t = T + 24 * (k + 1)
                expected[k] += (census._survival(e + 24 * (k + 1), mu, sd) / census._survival(e, mu, sd)).sum()
                a = s["admit_h"][new & (s["admit_h"] <= t)]
                expected[k] += census._survival(t - a, mu, sd).sum()
        errs.append(expected - D["census"][origin:origin + H])
    errs = np.array(errs)
    assert abs(errs.mean()) < 3.0
    assert errs.std() < 20


def test_backtest_beats_planning_without_a_model_and_the_band_holds():
    bt = census.backtest(runs=12, step=28, horizon=14, level=0.90)
    assert bt["mape_census"] < bt["mape_census_naive"]
    assert bt["mape_arrivals"] < bt["mape_arrivals_naive"]
    assert 0.80 <= bt["inside"] / bt["days"] <= 0.97


def test_scenarios_move_the_right_way():
    base = census.project(census.Plan())
    surge = census.project(census.Plan(surge_pct=15))
    beds = census.project(census.Plan(surge_pct=15, beds=hospital.BEDS + 10))
    shorter = census.project(census.Plan(surge_pct=15, beds=hospital.BEDS + 10, los_pct=-10))
    assert base["expected_days_over"] < surge["expected_days_over"]
    assert beds["expected_days_over"] < surge["expected_days_over"]
    assert shorter["expected_days_over"] < beds["expected_days_over"]
    assert np.all(surge["arrivals"][0] > base["arrivals"][0])
    assert np.allclose(surge["arrivals_base"], base["arrivals"][0], rtol=0.05)
    p = census.project(census.Plan(), seed=11)
    q = census.project(census.Plan(), seed=11)
    assert np.array_equal(p["census"][0], q["census"][0])           # seeded: the page shows the same numbers


def test_calendar_effects_have_the_shapes_the_generator_put_in():
    idx = census.annual_index(N)
    assert idx.mean() == pytest.approx(1.0)
    peak = int(np.argmax(idx)) + 1
    assert peak <= 31 or peak >= 340                                  # the flu season: around the new year
    on, after = census.holiday_effect(N)
    assert on < 0.95 and after > 1.0
    assert 0.0 < census.rate_spread(N) < 0.1


def test_the_synthetic_hospital_is_deterministic():
    d = hospital.daily()
    digest = hashlib.sha256(np.stack([d["arrivals"], d["ed_admissions"], d["elective_admissions"], d["census"]]).tobytes()).hexdigest()
    assert digest == HOSPITAL_SHA256, "the seeded data changed: update HOSPITAL_SHA256 only on purpose"
    assert str(d["day"][0]) == "2024-01-01" and str(d["day"][-1]) == "2026-11-30" and len(d["day"]) == 1065
    occ = d["census"] / hospital.BEDS
    assert 0.75 < occ.mean() < 0.90 and occ.max() > 1.0                # busy, and over capacity at flu peaks


HOSPITAL_SHA256 = "5e305abb3fbd2afff358e2fcdfc44cc35e388d3af525272f1e3429829deb9159"
