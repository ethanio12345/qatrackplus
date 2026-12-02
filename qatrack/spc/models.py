"""Models for the SPC engine (design D2 of the ``spc-engine`` change).

State lives here: tracked series, per-point cleaned values, segments,
events, signals, forecasts and fleet statistics. Nothing in this app
writes to clinical QA data — tolerances and test lists stay owned by
``qatrack.qa``; the VA shares and myQA are read-only by project rule.
"""

from django.conf import settings
from django.db import models

from qatrack.qa import models as qa_models
from qatrack.service_log import models as service_models
from qatrack.units import models as unit_models


class SpcSeries(models.Model):
    """A tracked time series: (unit, test, derived_kind).

    ``test`` is null for derived series (``bank_residual`` / ``deviation``),
    which point at their source via ``source_series`` and record their
    transform definition in ``transform`` so recomputation is reproducible.
    Energy is a *grouping attribute* parsed from the test name — it is not
    part of identity, so list migrations never split history.
    """

    KIND_RAW = "raw"
    KIND_BANK_RESIDUAL = "bank_residual"
    KIND_DEVIATION = "deviation"
    DERIVED_KINDS = (
        (KIND_RAW, "Raw measurement"),
        (KIND_BANK_RESIDUAL, "Bank residual"),
        (KIND_DEVIATION, "Deviation from nominal"),
    )

    TIER_DAILY = "daily"
    TIER_WEEKLY = "weekly"
    TIER_MONTHLY = "monthly"
    TIER_QUARTERLY = "quarterly"
    TIERS = (
        (TIER_DAILY, "Daily"),
        (TIER_WEEKLY, "Weekly"),
        (TIER_MONTHLY, "Monthly"),
        (TIER_QUARTERLY, "Quarterly"),
    )

    unit = models.ForeignKey(
        unit_models.Unit, on_delete=models.CASCADE, related_name="spc_series"
    )
    test = models.ForeignKey(
        qa_models.Test,
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name="spc_series",
    )
    derived_kind = models.CharField(
        max_length=20, choices=DERIVED_KINDS, default=KIND_RAW
    )
    source_series = models.ForeignKey(
        "self",
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name="derived_series",
    )
    transform = models.JSONField(null=True, blank=True)

    # Stable identity key (unit number, test slug, derived kind [+ source id]).
    slug = models.CharField(max_length=255, unique=True, db_index=True)
    name = models.CharField(max_length=255)
    energy = models.CharField(max_length=20, blank=True, default="")
    # Slug up to the energy marker; can be the full slug for energy-less
    # monthly suites (e.g. IGRT coincidence tests) — needs the full 255.
    metric_family = models.CharField(max_length=255, blank=True, default="")

    tier = models.CharField(max_length=10, choices=TIERS, default=TIER_DAILY)
    enabled = models.BooleanField(default=True)

    plausibility = models.JSONField(
        null=True,
        blank=True,
        help_text="Physical range and Hampel config, e.g. {'min': -5, 'max': 5, 'hampel_window': 21, 'hampel_k': 3.0}",
    )
    forecast_levels = models.JSONField(
        null=True,
        blank=True,
        help_text="Crossing levels as fractions, e.g. [0.01, 0.02, 0.03]",
    )
    forecast_eligible = models.BooleanField(default=False)
    fleet_eligible = models.BooleanField(default=False)

    last_full_check = models.DateTimeField(
        null=True,
        blank=True,
        help_text=(
            "When the series' full history was last re-segmented (verification "
            "slice; design D10). Null = never fully verified."
        ),
    )
    last_watermark = models.DateTimeField(null=True, blank=True)
    created = models.DateTimeField(auto_now_add=True)
    modified = models.DateTimeField(auto_now=True)

    class Meta:
        verbose_name = "SPC series"
        constraints = (
            models.UniqueConstraint(
                fields=("unit", "test", "derived_kind"), name="uniq_spc_series_identity"
            ),
        )

    def __str__(self):
        return self.slug


class SpcPoint(models.Model):
    """One appended measurement for a series, with cleaning results.

    Filtered points are retained (never deleted) and flagged so the review
    surface can show them without letting them into any statistic.
    """

    series = models.ForeignKey(
        SpcSeries, on_delete=models.CASCADE, related_name="points"
    )
    test_instance = models.ForeignKey(
        qa_models.TestInstance,
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name="spc_points",
    )
    work_completed = models.DateTimeField(db_index=True)
    value_raw = models.FloatField(null=True, blank=True)
    value_clean = models.FloatField(null=True, blank=True)
    filtered = models.BooleanField(default=False)
    filter_reason = models.CharField(max_length=255, blank=True, default="")
    segment = models.ForeignKey(
        "SpcSegment",
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name="points",
    )
    ewma = models.FloatField(null=True, blank=True)
    cusum_pos = models.FloatField(null=True, blank=True)
    cusum_neg = models.FloatField(null=True, blank=True)
    provisional = models.BooleanField(
        default=False,
        help_text="Evaluated against a provisional (inherited-sigma) baseline",
    )
    created = models.DateTimeField(auto_now_add=True)

    class Meta:
        verbose_name = "SPC point"
        indexes = (models.Index(fields=("series", "work_completed")),)
        constraints = (
            models.UniqueConstraint(
                fields=("series", "test_instance"), name="uniq_spc_point_instance"
            ),
        )

    def __str__(self):
        return f"{self.series_id}@{self.work_completed:%Y-%m-%d %H:%M}"


class SpcSegment(models.Model):
    """A baseline epoch for one series, bounded by events or change points."""

    SOURCE_INITIAL = "initial"
    SOURCE_EVENT = "event"
    SOURCE_CHANGE_POINT = "change_point"
    SOURCE_MANUAL = "manual"
    SOURCES = (
        (SOURCE_INITIAL, "Initial"),
        (SOURCE_EVENT, "Event"),
        (SOURCE_CHANGE_POINT, "Change point"),
        (SOURCE_MANUAL, "Manual"),
    )

    STATUS_PROVISIONAL = "provisional"
    STATUS_CONFIRMED = "confirmed"
    STATUS_RETIRED = "retired"
    STATUSES = (
        (STATUS_PROVISIONAL, "Provisional"),
        (STATUS_CONFIRMED, "Confirmed"),
        (STATUS_RETIRED, "Retired"),
    )

    series = models.ForeignKey(
        SpcSeries, on_delete=models.CASCADE, related_name="segments"
    )
    valid_from = models.DateTimeField()
    valid_to = models.DateTimeField(null=True, blank=True)
    source = models.CharField(max_length=20, choices=SOURCES, default=SOURCE_INITIAL)
    event = models.ForeignKey(
        "SpcEvent",
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name="segments",
    )
    centre = models.FloatField(null=True, blank=True)
    sigma_mr = models.FloatField(
        null=True,
        blank=True,
        help_text=(
            "Segment sigma: standard deviation of the settling-window clean "
            "points (task 3.17 basis; limits centre ± 3σ). Field name is "
            "historical — originally the MR-based I-MR estimate."
        ),
    )
    n_points = models.PositiveIntegerField(default=0)
    status = models.CharField(
        max_length=15, choices=STATUSES, default=STATUS_PROVISIONAL
    )
    created = models.DateTimeField(auto_now_add=True)
    modified = models.DateTimeField(auto_now=True)

    class Meta:
        verbose_name = "SPC segment"
        indexes = (models.Index(fields=("series", "valid_from")),)
        ordering = ("series", "valid_from")

    def __str__(self):
        return f"{self.series_id} {self.valid_from:%Y-%m-%d}–{self.valid_to or 'open'}"


class SpcEvent(models.Model):
    """A typed, sourced, confirmable explanation for a process change."""

    TYPE_MPC_REBASELINE = "mpc_rebaseline"
    TYPE_SOFTWARE_UPGRADE = "software_upgrade"
    TYPE_MACHINE_CALIBRATION = "machine_calibration"
    TYPE_PLANNED_SERVICE = "planned_service"
    TYPE_COMPONENT_REPLACED = "component_replaced"
    TYPE_EPID_CALIBRATION = "epid_calibration"
    TYPE_DATA_ERROR = "data_error"
    TYPE_UNKNOWN = "unknown"
    TYPES = (
        (TYPE_MPC_REBASELINE, "MPC re-baseline"),
        (TYPE_SOFTWARE_UPGRADE, "Software upgrade"),
        (TYPE_MACHINE_CALIBRATION, "Machine calibration"),
        (TYPE_PLANNED_SERVICE, "Planned service"),
        (TYPE_COMPONENT_REPLACED, "Component replaced"),
        (TYPE_EPID_CALIBRATION, "EPID calibration"),
        (TYPE_DATA_ERROR, "Data error"),
        (TYPE_UNKNOWN, "Unknown"),
    )

    SOURCE_CHECK_XML = "check_xml"
    SOURCE_UPGRADE_BACKUP = "upgrade_backup"
    SOURCE_INFERRED = "inferred"
    SOURCE_MANUAL = "manual"
    SOURCES = (
        (SOURCE_CHECK_XML, "Check.xml scan"),
        (SOURCE_UPGRADE_BACKUP, "Upgrade backup scan"),
        (SOURCE_INFERRED, "Inferred from step"),
        (SOURCE_MANUAL, "Manual entry"),
    )

    STATUS_CANDIDATE = "candidate"
    STATUS_CONFIRMED = "confirmed"
    STATUS_REJECTED = "rejected"
    STATUS_VOID = "void"
    STATUSES = (
        (STATUS_CANDIDATE, "Candidate"),
        (STATUS_CONFIRMED, "Confirmed"),
        (STATUS_REJECTED, "Rejected"),
        (STATUS_VOID, "Void"),
    )

    unit = models.ForeignKey(
        unit_models.Unit, on_delete=models.CASCADE, related_name="spc_events"
    )
    date = models.DateField(db_index=True)
    type = models.CharField(max_length=25, choices=TYPES, default=TYPE_UNKNOWN)
    source = models.CharField(max_length=20, choices=SOURCES, default=SOURCE_INFERRED)
    status = models.CharField(max_length=12, choices=STATUSES, default=STATUS_CANDIDATE)
    check_type = models.CharField(max_length=100, blank=True, default="")

    confirmed_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name="spc_events_confirmed",
    )
    confirmed_at = models.DateTimeField(null=True, blank=True)
    adjustment_amount = models.FloatField(
        null=True,
        blank=True,
        help_text="Signed change applied to the affected series by this event",
    )
    note = models.TextField(blank=True, default="")
    affected_series = models.ManyToManyField(
        SpcSeries, blank=True, related_name="events"
    )
    service_event = models.ForeignKey(
        service_models.ServiceEvent,
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name="spc_events",
    )
    voided_at = models.DateTimeField(null=True, blank=True)
    voided_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name="spc_events_voided",
    )

    created_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name="spc_events_created",
    )
    created = models.DateTimeField(auto_now_add=True)
    modified = models.DateTimeField(auto_now=True)

    class Meta:
        verbose_name = "SPC event"
        indexes = (models.Index(fields=("unit", "date")),)
        ordering = ("-date", "-id")

    def __str__(self):
        return f"{self.get_type_display()} {self.unit_id} {self.date:%Y-%m-%d} ({self.status})"


class SpcSignal(models.Model):
    """Per-point rule outcomes for one series (stored only when non-ok in bulk)."""

    STATUS_OK = "ok"
    STATUS_WARN = "warn"
    STATUS_ACTION = "action"
    STATUSES = (
        (STATUS_OK, "OK"),
        (STATUS_WARN, "Warn"),
        (STATUS_ACTION, "Action"),
    )

    series = models.ForeignKey(
        SpcSeries, on_delete=models.CASCADE, related_name="signals"
    )
    point = models.ForeignKey(
        SpcPoint, on_delete=models.CASCADE, related_name="signals"
    )
    work_completed = models.DateTimeField(db_index=True)
    rule_outcomes = models.JSONField(
        null=True,
        blank=True,
        help_text="Per-rule detail; stored only when any rule is non-ok",
    )
    status = models.CharField(max_length=8, choices=STATUSES, default=STATUS_OK)
    noise_changed = models.BooleanField(default=False)
    created = models.DateTimeField(auto_now_add=True)

    class Meta:
        verbose_name = "SPC signal"
        indexes = (models.Index(fields=("series", "work_completed")),)
        constraints = (
            models.UniqueConstraint(
                fields=("series", "point"), name="uniq_spc_signal_point"
            ),
        )

    def __str__(self):
        return f"{self.series_id}@{self.work_completed:%Y-%m-%d} {self.status}"


class SpcForecast(models.Model):
    """Persisted forecast state for one series as of a computation time."""

    STATE_OK = "ok"
    STATE_AMBER = "amber"
    STATE_RED = "red"
    STATE_INSUFFICIENT = "insufficient"
    STATE_NOT_FORECAST = "not_forecast"
    STATES = (
        (STATE_OK, "OK"),
        (STATE_AMBER, "Amber"),
        (STATE_RED, "Red"),
        (STATE_INSUFFICIENT, "Insufficient data"),
        (STATE_NOT_FORECAST, "Not forecast"),
    )

    series = models.ForeignKey(
        SpcSeries, on_delete=models.CASCADE, related_name="forecasts"
    )
    as_of = models.DateTimeField()
    selection = models.JSONField(
        null=True, blank=True, help_text="Selected method and its parameters"
    )
    backtest = models.JSONField(
        null=True, blank=True, help_text="Per-method backtest scores at both horizons"
    )
    levels = models.JSONField(
        null=True,
        blank=True,
        help_text="Per level: p_within_7d, p_within_30d, median_date, earliest_date",
    )
    state = models.CharField(max_length=15, choices=STATES, default=STATE_INSUFFICIENT)
    insufficient_since = models.DateField(null=True, blank=True)
    seed = models.IntegerField(null=True, blank=True)
    created = models.DateTimeField(auto_now_add=True)

    class Meta:
        verbose_name = "SPC forecast"
        verbose_name_plural = "SPC forecasts"
        indexes = (models.Index(fields=("series", "as_of")),)
        ordering = ("-as_of",)

    def __str__(self):
        return f"{self.series_id}@{self.as_of:%Y-%m-%d} {self.state}"


class FleetStat(models.Model):
    """Fleet median/MAD snapshot for one geometry metric family and date."""

    # Mirrors SpcSeries.metric_family (full slug for energy-less suites).
    metric_family = models.CharField(max_length=255, db_index=True)
    date = models.DateField(db_index=True)
    median = models.FloatField(null=True, blank=True)
    mad = models.FloatField(null=True, blank=True)
    deviations = models.JSONField(
        help_text="Per-machine deviation in MAD units, e.g. {'unit_number': z}"
    )
    created = models.DateTimeField(auto_now_add=True)

    class Meta:
        verbose_name = "SPC fleet statistic"
        verbose_name_plural = "SPC fleet statistics"
        indexes = (models.Index(fields=("metric_family", "date")),)
        ordering = ("-date", "metric_family")

    def __str__(self):
        return f"{self.metric_family} {self.date:%Y-%m-%d}"
