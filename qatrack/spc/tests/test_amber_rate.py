"""spc_amber_rate tests (change spc-clinical-boards, task 2.4).

Synthetic population: two clinical daily-tier series with known signal
histories; the per-rule rates in the JSON report are checked against
hand-computed values (amber = latest session of the day satisfies the rule,
consecutive rules look back through earlier sessions at any gap).
"""

import datetime
import io
import json

from django.core.cache import cache
from django.core.management import call_command
from django.utils import timezone

from qatrack.qa.tests import utils as qa_utils
from qatrack.spc import models


def _series(name, family):
    """A synthetic clinical daily-tier series (unknown slug → clinical lane)."""
    unit = qa_utils.create_unit(name=name)
    test = qa_utils.create_test(name=name)
    return models.SpcSeries.objects.create(
        unit=unit,
        test=test,
        derived_kind=models.SpcSeries.KIND_RAW,
        slug=f"u{unit.pk}:{test.slug}:{models.SpcSeries.KIND_RAW}",
        name=name,
        tier="daily",
        metric_family=family,
    )


def _session(series, when, beyond=False, cusum=False):
    point = models.SpcPoint.objects.create(
        series=series,
        work_completed=when,
        value_raw=1.0,
        value_clean=1.0,
    )
    outcomes = {}
    if beyond:
        outcomes["beyond_limits"] = True
    if cusum:
        outcomes["cusum_breach"] = True
    if outcomes:
        models.SpcSignal.objects.create(
            series=series,
            point=point,
            work_completed=when,
            rule_outcomes=outcomes,
            status="action",
        )
    return point


def _run_json(*args):
    buf = io.StringIO()
    cache.delete("spc_lane_series_pks:clinical")
    call_command("spc_amber_rate", "--json", *args, stdout=buf)
    return json.loads(buf.getvalue())


def _rate(report, rule):
    return next(r for r in report if r["rule"] == rule)


class TestAmberRateMeasurement:
    """Per-rule rates on a synthetic two-series population."""

    def test_rates_match_hand_computed(self, db):
        base = timezone.now() - datetime.timedelta(days=3)
        day = datetime.timedelta(days=1)

        # series A: ok, breach, breach → x1 amber on days 2+3, x2 amber on
        # day 3 only (two consecutive breaches), any_signal on days 2+3
        a = _series("RateA: H000001", "6mv_dose_output")
        _session(a, base)
        _session(a, base + day, beyond=True)
        _session(a, base + 2 * day, cusum=True)

        # series B: breach, ok → x1 amber on day 1 only; x2 never
        b = _series("RateB: H000002", "6mv_symmetry")
        _session(b, base, beyond=True)
        _session(b, base + day)

        report = _run_json("--days", "180")
        x1 = _rate(report, "limits_cusum_x1")
        x2 = _rate(report, "limits_cusum_x2")
        anyr = _rate(report, "any_signal")

        # per-day rates: day1 1/2 (B), day2 1/2 (A), day3 1/1 (A)
        assert x1["data_days"] == 3
        assert x1["mean_pct"] == 66.67
        assert x2["mean_pct"] == round(
            100 / 3, 2
        )  # only day 3 amber (A: two consecutive)
        assert anyr["mean_pct"] == x1["mean_pct"]  # same breach sessions
        assert x2["worst_day_pct"] == 100.0  # day 3: 1/1
        assert x1["verdict"] == "REJECTED"  # 67% >> budget
        assert x2["verdict"] == "REJECTED"  # 33% >> budget

    def test_isolated_breach_never_satisfies_x2(self, db):
        base = timezone.now() - datetime.timedelta(days=2)
        a = _series("RateC: H000003", "6mv_dose_output")
        _session(a, base, beyond=True)
        x2 = _run_json("--days", "30", "--rule", "limits_cusum_x2")[0]
        assert x2["data_days"] == 1
        assert x2["mean_pct"] == 0.0  # a single breach never satisfies x2
        assert x2["verdict"] == "within budget"

    def test_consecutive_sessions_across_a_gap_count(self, db):
        """Design D3: consecutive means consecutive *sessions* — a week
        between the two breaching sessions still satisfies x2."""
        base = timezone.now() - datetime.timedelta(days=14)
        a = _series("RateD: H000004", "6mv_dose_output")
        _session(a, base, beyond=True)
        _session(a, base + datetime.timedelta(days=7), cusum=True)
        x2 = _run_json("--days", "30", "--rule", "limits_cusum_x2")[0]
        # two data-days (each 1/1 eligible); only the second session is amber
        assert x2["data_days"] == 2
        assert x2["mean_pct"] == 50.0
        assert x2["worst_day_pct"] == 100.0

    def test_empty_lane_prints_notice(self, db):
        cache.delete("spc_lane_series_pks:clinical")
        buf = io.StringIO()
        call_command("spc_amber_rate", stdout=buf)
        assert "nothing to measure" in buf.getvalue()

    def test_table_output_renders(self, db):
        a = _series("RateE: H000005", "6mv_dose_output")
        _session(a, timezone.now() - datetime.timedelta(days=1))
        buf = io.StringIO()
        cache.delete("spc_lane_series_pks:clinical")
        call_command("spc_amber_rate", "--days", "30", stdout=buf)
        out = buf.getvalue()
        assert "Amber-rate measurement" in out
        assert "limits_cusum_x2" in out
        assert "within budget" in out
