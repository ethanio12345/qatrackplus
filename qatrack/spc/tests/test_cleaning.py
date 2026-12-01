"""Unit tests for the detection-engine cleaning stage (change spc-engine 3.1).

Pure-numpy tests — no database.
"""

import numpy as np

from qatrack.spc.engine.cleaning import (
    clean_segment,
    hampel_mask,
    physical_range_mask,
)


def _plateau_with_outliers(n=60, centre=1.0, outliers=None, seed=7):
    """In-control flat series + isolated injected spikes at given indices."""
    rng = np.random.default_rng(seed)
    values = centre + rng.normal(0, 0.05, n)
    for idx, val in (outliers or {}).items():
        values[idx] = val
    return values


class TestPhysicalRange:
    def test_bounds_enforced(self):
        mask = physical_range_mask([0.5, 1.0, 2.0, 3.0], {"min": 1.0, "max": 2.0})
        assert list(mask) == [False, True, True, False]

    def test_one_sided_bounds(self):
        assert list(physical_range_mask([-1.0, 0.5, 5.0], {"min": 0.0})) == [
            False,
            True,
            True,
        ]
        assert list(physical_range_mask([-1.0, 0.5, 5.0], {"max": 1.0})) == [
            True,
            True,
            False,
        ]

    def test_no_config_keeps_all(self):
        values = [99999.0, -42.0, 1.0]
        assert list(physical_range_mask(values)) == [True, True, True]

    def test_empty(self):
        assert physical_range_mask([], {"min": 0, "max": 1}).size == 0

    def test_hazard_values_rejected(self):
        """The real hazard values seen in QA history are counted as filtered."""
        values = [3.49, 83.49, 499.96, 26096.0, 99999.0]
        mask = physical_range_mask(values, {"min": 0.0, "max": 10.0})
        assert list(mask) == [True, False, False, False, False]


class TestHampel:
    def test_isolated_outliers_flagged(self):
        values = _plateau_with_outliers(outliers={10: 5.0, 40: -4.0})
        keep = hampel_mask(values)
        assert not keep[10]
        assert not keep[40]
        assert keep.sum() == len(values) - 2

    def test_genuine_step_kept(self):
        """A sustained level shift must survive — every point agrees with its
        local neighbourhood on both sides of the step."""
        values = np.concatenate([np.full(30, 1.0), np.full(30, 2.0)])
        keep = hampel_mask(values)
        assert keep.all()

    def test_doublet_spike_flagged(self):
        values = _plateau_with_outliers(outliers={30: 4.0, 31: 4.2})
        keep = hampel_mask(values)
        assert not keep[30]
        assert not keep[31]

    def test_spike_on_constant_series(self):
        """MAD == 0 (flat line): any deviation from the median is rejected."""
        values = np.full(25, 2.0)
        values[12] = 9.0
        keep = hampel_mask(values)
        assert not keep[12]
        assert keep.sum() == len(values) - 1

    def test_edges_shrunk_not_crashed(self):
        values = _plateau_with_outliers(n=5, outliers={0: 100.0})
        keep = hampel_mask(values)
        assert not keep[0]
        assert keep[1:].all()

    def test_short_series_kept(self):
        assert hampel_mask([1.0, 2.0, 3.0]).all()

    def test_empty(self):
        assert hampel_mask([]).size == 0


class TestCleanSegment:
    def test_range_first_then_hampel(self):
        """Range rejects before Hampel; both reasons recorded distinctly."""
        values = [1.0, 1.1, 0.9, 50.0, 1.05, 1.0, 1.2]
        clean, reasons = clean_segment(values, {"min": 0.0, "max": 2.0})
        assert reasons[3] == "physical range"
        assert np.isnan(clean[3])
        assert reasons.count("") == len(values) - 1

    def test_hampel_outlier_reason(self):
        values = list(_plateau_with_outliers(outliers={20: 6.0}))
        clean, reasons = clean_segment(values, {"min": 0.0, "max": 100.0})
        assert reasons[20] == "hampel outlier"
        assert np.isnan(clean[20])
        assert np.isnan(clean).sum() == 1

    def test_step_kept_with_hampel_per_segment(self):
        """Design invariant: Hampel within segments only — a step survives."""
        values = np.concatenate([np.full(30, 1.0), np.full(30, 2.0)])
        clean, reasons = clean_segment(values)
        assert np.isnan(clean).sum() == 0
        assert all(r == "" for r in reasons)
        assert clean[29] == 1.0 and clean[30] == 2.0

    def test_short_excursion_erased_by_whole_series_hampel_survives_as_segment(self):
        """Design motivation, demonstrated: Hampel against a long plateau
        erases a brief level excursion entirely — the candidate change point
        would be destroyed before segmentation ever saw it. Treating the
        excursion as its own segment (what segmentation provides) keeps every
        point."""
        rng = np.random.default_rng(5)
        values = (
            list(1.0 + rng.normal(0, 0.05, 40))
            + list(1.8 + rng.normal(0, 0.05, 8))
            + list(1.0 + rng.normal(0, 0.05, 40))
        )
        whole, _ = clean_segment(values)
        whole_flags = set(np.flatnonzero(np.isnan(whole)).tolist())
        assert set(range(40, 48)) <= whole_flags  # excursion erased wholesale

        excursion, excursion_reasons = clean_segment(values[40:48])
        assert np.isnan(excursion).sum() == 0
        assert all(r == "" for r in excursion_reasons)
        assert abs(float(np.nanmedian(excursion)) - 1.8) < 0.02

    def test_hampel_params_from_plausibility(self):
        """k tunes sensitivity: a mild 5σ excursion is caught at k=1, kept at k=9."""
        values = list(_plateau_with_outliers(outliers={10: 1.25}))
        tight = dict(min=0.0, max=100.0, hampel_window=21, hampel_k=1.0)
        clean, reasons = clean_segment(values, tight)
        assert reasons[10] == "hampel outlier"
        loose = dict(min=0.0, max=100.0, hampel_window=21, hampel_k=9.0)
        clean2, reasons2 = clean_segment(values, loose)
        assert reasons2[10] == ""
        # gross spikes are caught at any sane k
        gross = list(_plateau_with_outliers(outliers={10: 5.0}))
        _, reasons3 = clean_segment(gross, dict(min=0.0, max=100.0, hampel_k=9.0))
        assert reasons3[10] == "hampel outlier"

    def test_all_range_rejected(self):
        clean, reasons = clean_segment([99.0, 100.0], {"min": 0.0, "max": 10.0})
        assert np.isnan(clean).all()
        assert reasons == ["physical range", "physical range"]

    def test_empty_segment(self):
        clean, reasons = clean_segment([])
        assert clean.size == 0 and reasons == []
