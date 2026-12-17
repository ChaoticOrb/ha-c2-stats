"""Import the full Logbook history into long-term statistics.

Sensors only start recording history from the day the integration is set up.
External statistics let the statistics-graph card show every workout back to
the first one, bucketed by day, week or month.
"""

from __future__ import annotations

from collections import defaultdict
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime

from homeassistant.components.recorder.models import (
    StatisticData,
    StatisticMeanType,
    StatisticMetaData,
)
from homeassistant.components.recorder.statistics import async_add_external_statistics
from homeassistant.const import UnitOfLength, UnitOfTime
from homeassistant.core import HomeAssistant
from homeassistant.util.unit_conversion import DistanceConverter, DurationConverter

from .const import DOMAIN, MACHINE_TYPES
from .models import ALL, Workout


def statistic_id(user_id: int | str, machine: str) -> str:
    """Return the distance statistic id for a user and machine type."""
    suffix = "distance" if machine == ALL else f"{machine}_distance"
    return f"{DOMAIN}:{suffix}_{user_id}"


@dataclass(frozen=True, slots=True)
class Metric:
    """A per-workout value summed into an all-machines statistic."""

    key: str
    label: str
    value: Callable[[Workout], float]
    unit: str | None
    unit_class: str | None


# All-machines totals besides distance, for challenges with other targets.
# Time includes rest, calories count as zero where a result has none.
EXTRA_METRICS: tuple[Metric, ...] = (
    Metric(
        "time",
        "time",
        lambda w: w.total_time / 3600,
        UnitOfTime.HOURS,
        DurationConverter.UNIT_CLASS,
    ),
    Metric("calories", "calories", lambda w: w.calories or 0, "kcal", None),
    Metric("workouts", "workouts", lambda w: 1, None, None),
)


def metric_statistic_id(user_id: int | str, metric: str) -> str:
    """Return the statistic id for an all-machines metric."""
    if metric == "distance":
        return statistic_id(user_id, ALL)
    return f"{DOMAIN}:{metric}_{user_id}"


def _hour(dt: datetime) -> datetime:
    return dt.astimezone(UTC).replace(minute=0, second=0, microsecond=0)


def build_statistics(
    workouts: list[Workout],
    value: Callable[[Workout], float],
    previous_hours: set[datetime],
) -> tuple[list[StatisticData], set[datetime]]:
    """Return hourly rows of `value` summed per hour, plus the set of hours used.

    Hours that held data on a previous import but no longer do (a deleted or
    re-dated result) get a zero row carrying the running sum, so the stored
    cumulative sum never goes stale.
    """
    buckets: dict[datetime, float] = defaultdict(float)
    for w in workouts:
        buckets[_hour(w.start)] += value(w)
    hours = set(buckets)
    rows: list[StatisticData] = []
    running = 0.0
    for hour in sorted(hours | previous_hours):
        change = buckets.get(hour, 0)
        running += change
        rows.append(StatisticData(start=hour, state=change, sum=running))
    return rows, hours


def import_statistics(
    hass: HomeAssistant,
    user_id: int | str,
    name: str,
    workouts: list[Workout],
    previous: dict[str, set[datetime]],
) -> dict[str, set[datetime]]:
    """Push distance for all machines and each machine type, plus extra metrics.

    `previous` and the return value map a key to the hours that held data, so
    the next import can detect removed buckets. Distance uses the machine type
    as its key, the extra metrics use "metric:<key>".
    """
    used: dict[str, set[datetime]] = {}

    def push(
        key: str, metadata: StatisticMetaData, subset: list[Workout], value
    ) -> None:
        rows, hours = build_statistics(subset, value, previous.get(key, set()))
        if hours:
            used[key] = hours
        if rows:
            async_add_external_statistics(hass, metadata, rows)

    machines = {ALL, *(w.type for w in workouts)}
    machines |= {k for k in previous if not k.startswith("metric:")}
    for machine in sorted(machines):
        label = (
            "all machines" if machine == ALL else MACHINE_TYPES.get(machine, machine)
        )
        push(
            machine,
            StatisticMetaData(
                mean_type=StatisticMeanType.NONE,
                has_sum=True,
                name=f"{name} distance ({label})",
                source=DOMAIN,
                statistic_id=statistic_id(user_id, machine),
                unit_class=DistanceConverter.UNIT_CLASS,
                unit_of_measurement=UnitOfLength.METERS,
            ),
            [w for w in workouts if machine == ALL or w.type == machine],
            lambda w: w.total_distance,
        )

    for metric in EXTRA_METRICS:
        push(
            f"metric:{metric.key}",
            StatisticMetaData(
                mean_type=StatisticMeanType.NONE,
                has_sum=True,
                name=f"{name} {metric.label} (all machines)",
                source=DOMAIN,
                statistic_id=metric_statistic_id(user_id, metric.key),
                unit_class=metric.unit_class,
                unit_of_measurement=metric.unit,
            ),
            workouts,
            metric.value,
        )
    return used
