"""Parsing and aggregation of Concept2 results. No Home Assistant I/O here."""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass, field
from datetime import UTC, date, datetime, timedelta, tzinfo
from typing import Any

from .const import (
    PACE_1000M_TYPES,
    PB_DISTANCE_WORKOUT_TYPE,
    PB_DISTANCES,
    PB_TIME_WORKOUT_TYPE,
    PB_TIMES_MIN,
)

ALL = "all"


def _parse_local(value: str) -> datetime:
    return datetime.strptime(value[:19], "%Y-%m-%d %H:%M:%S")


@dataclass(frozen=True, slots=True)
class Workout:
    """One Logbook result, normalised."""

    id: int
    start: datetime  # timezone aware
    type: str
    distance: int  # metres, work distance only
    time: float  # seconds, work time only
    workout_type: str | None = None
    rest_distance: int = 0
    rest_time: float = 0.0
    stroke_rate: int | None = None
    stroke_count: int | None = None
    calories: int | None = None
    drag_factor: int | None = None
    heart_rate_avg: int | None = None
    comments: str | None = None

    @classmethod
    def from_api(
        cls,
        raw: dict[str, Any],
        default_tz: tzinfo,
        zones: Mapping[str, tzinfo] | None = None,
    ) -> Workout:
        """Build from an API result dict.

        Prefers date_utc. Falls back to the local date plus the result's own
        timezone, then to Home Assistant's timezone (older and manually entered
        results often have both as null).
        """
        start: datetime
        if raw.get("date_utc"):
            start = _parse_local(raw["date_utc"]).replace(tzinfo=UTC)
        else:
            tz = (zones or {}).get(raw.get("timezone") or "", default_tz)
            start = _parse_local(raw["date"]).replace(tzinfo=tz)
        hr = raw.get("heart_rate") or {}
        hr_avg = hr.get("average") if isinstance(hr, dict) else None
        return cls(
            id=int(raw["id"]),
            start=start,
            type=str(raw.get("type") or "unknown"),
            distance=int(raw.get("distance") or 0),
            time=(raw.get("time") or 0) / 10,
            workout_type=raw.get("workout_type"),
            rest_distance=int(raw.get("rest_distance") or 0),
            rest_time=(raw.get("rest_time") or 0) / 10,
            stroke_rate=raw.get("stroke_rate"),
            stroke_count=raw.get("stroke_count"),
            calories=raw.get("calories_total"),
            drag_factor=raw.get("drag_factor"),
            heart_rate_avg=int(hr_avg) if hr_avg not in (None, "") else None,
            comments=raw.get("comments"),
        )

    @property
    def total_time(self) -> float:
        """Work plus rest seconds, used for time-based challenges."""
        return self.time + self.rest_time

    @property
    def total_distance(self) -> int:
        """Work plus rest metres, which is what the Logbook's totals count."""
        return self.distance + self.rest_distance

    @property
    def pace_500m(self) -> float | None:
        """Seconds per 500m over the work portion."""
        if not self.distance or not self.time:
            return None
        return self.time / self.distance * 500

    @property
    def pace_display(self) -> str | None:
        """Pace as M:SS.t, per 1000m for the bike and per 500m otherwise."""
        pace = self.pace_500m
        if pace is None:
            return None
        if self.type in PACE_1000M_TYPES:
            pace *= 2
        return format_seconds(pace)

    @property
    def average_watts(self) -> float | None:
        """Average watts from pace, using Concept2's 2.80 / pace^3 formula.

        Only meaningful for the RowErg and SkiErg family, so other machine
        types return None.
        """
        pace = self.pace_500m
        if (
            pace is None
            or self.type in PACE_1000M_TYPES
            or self.type
            in {
                "water",
                "snow",
                "rollerski",
            }
        ):
            return None
        return round(2.80 / (pace / 500) ** 3, 1)


def format_seconds(seconds: float) -> str:
    """Format seconds as H:MM:SS.t or M:SS.t."""
    tenths = round(seconds * 10)
    hours, rem = divmod(tenths, 36000)
    minutes, rem = divmod(rem, 600)
    secs, tenth = divmod(rem, 10)
    if hours:
        return f"{hours}:{minutes:02d}:{secs:02d}.{tenth}"
    return f"{minutes}:{secs:02d}.{tenth}"


def season_start(day: date) -> date:
    """Concept2 seasons run May 1 to April 30."""
    year = day.year if day.month >= 5 else day.year - 1
    return date(year, 5, 1)


@dataclass(slots=True)
class Totals:
    """Aggregates for one machine type, or for all of them."""

    # Distances are work plus rest, matching the Logbook website.
    lifetime_distance: int = 0
    lifetime_rest_distance: int = 0
    lifetime_time: float = 0.0
    workout_count: int = 0
    season_distance: int = 0
    year_distance: int = 0
    month_distance: int = 0
    week_distance: int = 0
    today_distance: int = 0
    week_count: int = 0
    last_workout: Workout | None = None


@dataclass(slots=True)
class Period:
    """Local period boundaries used for the resetting totals."""

    today: datetime
    week: datetime
    month: datetime
    year: datetime
    season: datetime

    @classmethod
    def for_now(cls, now: datetime) -> Period:
        """Compute period starts for an aware local datetime."""
        tz = now.tzinfo
        today = datetime(now.year, now.month, now.day, tzinfo=tz)
        season = season_start(now.date())
        return cls(
            today=today,
            week=today - timedelta(days=today.weekday()),
            month=today.replace(day=1),
            year=today.replace(month=1, day=1),
            season=datetime(season.year, season.month, season.day, tzinfo=tz),
        )


@dataclass(frozen=True, slots=True)
class PbEvent:
    """A standard event: a fixed distance in metres or a fixed time in minutes."""

    kind: str  # "distance" or "time"
    target: int

    @property
    def key(self) -> str:
        """Stable id fragment, e.g. 2000m or 30min."""
        return f"{self.target}m" if self.kind == "distance" else f"{self.target}min"

    @property
    def label(self) -> str:
        """Display label."""
        names = {21097: "Half marathon", 42195: "Marathon"}
        if self.kind == "distance":
            if self.target in names:
                return names[self.target]
            return (
                f"{self.target}m"
                if self.target < 1000 or self.target % 1000
                else f"{self.target // 1000}k"
            )
        return f"{self.target} min"

    def qualifies(self, w: Workout) -> bool:
        """True if the workout was set up as exactly this piece."""
        if self.kind == "distance":
            return (
                w.workout_type == PB_DISTANCE_WORKOUT_TYPE
                and w.distance == self.target
                and w.time > 0
            )
        return (
            w.workout_type == PB_TIME_WORKOUT_TYPE
            and round(w.time * 10) == self.target * 600
            and w.distance > 0
        )

    def better(self, a: Workout, b: Workout | None) -> bool:
        """True if a beats b. Ties keep the earlier result."""
        if b is None:
            return True
        if self.kind == "distance":
            return a.time < b.time
        return a.distance > b.distance


PB_EVENTS: tuple[PbEvent, ...] = (
    *(PbEvent("distance", d) for d in PB_DISTANCES),
    *(PbEvent("time", t) for t in PB_TIMES_MIN),
)


@dataclass(slots=True)
class PersonalBest:
    """All-time and current-season best for one machine and event."""

    event: PbEvent
    best: Workout
    season_best: Workout | None = None


@dataclass(slots=True)
class Streaks:
    """Consistency stats across all machines, in local calendar days and weeks.

    A current streak stays alive through today (or this week) even if you
    haven't trained yet, as long as yesterday (or last week) had a workout.
    """

    current_daily: int = 0
    longest_daily: int = 0
    current_weekly: int = 0
    longest_weekly: int = 0
    days_since_last: int | None = None


def _runs(values: list[int]) -> tuple[int, int, int]:
    """Return (longest run, last run, last value) over sorted unique ints."""
    longest = run = 0
    prev: int | None = None
    for v in values:
        run = run + 1 if prev is not None and v == prev + 1 else 1
        longest = max(longest, run)
        prev = v
    return longest, run, prev if prev is not None else 0


def streaks(workouts: list[Workout], now: datetime) -> Streaks:
    """Compute streaks. `now` must be aware and in the local timezone."""
    if not workouts:
        return Streaks()
    days = sorted({w.start.astimezone(now.tzinfo).date().toordinal() for w in workouts})
    # Monday-based week number: the ordinal of that week's Monday // 7 works
    # because ordinal 1 (0001-01-01) is a Monday.
    weeks = sorted({(d - 1) // 7 for d in days})
    today = now.date().toordinal()
    this_week = (today - 1) // 7

    longest_d, last_run_d, last_day = _runs(days)
    longest_w, last_run_w, last_week = _runs(weeks)
    return Streaks(
        current_daily=last_run_d if today - last_day <= 1 else 0,
        longest_daily=longest_d,
        current_weekly=last_run_w if this_week - last_week <= 1 else 0,
        longest_weekly=longest_w,
        days_since_last=max(today - last_day, 0),
    )


@dataclass(slots=True)
class Summary:
    """Everything the sensors need."""

    totals: dict[str, Totals] = field(default_factory=dict)
    periods: Period | None = None
    # Keyed by (machine type, event key).
    pbs: dict[tuple[str, str], PersonalBest] = field(default_factory=dict)
    streaks: Streaks = field(default_factory=lambda: Streaks())

    @property
    def machine_types(self) -> list[str]:
        """Machine types that have at least one result."""
        return sorted(k for k in self.totals if k != ALL)


def summarize(workouts: list[Workout], now: datetime) -> Summary:
    """Aggregate workouts. `now` must be aware and in the local timezone."""
    periods = Period.for_now(now)
    totals: dict[str, Totals] = {ALL: Totals()}
    for w in sorted(workouts, key=lambda w: w.start):
        local = w.start.astimezone(now.tzinfo)
        for key in (ALL, w.type):
            t = totals.setdefault(key, Totals())
            t.lifetime_distance += w.total_distance
            t.lifetime_rest_distance += w.rest_distance
            t.lifetime_time += w.time
            t.workout_count += 1
            t.last_workout = w
            if local >= periods.season:
                t.season_distance += w.total_distance
            if local >= periods.year:
                t.year_distance += w.total_distance
            if local >= periods.month:
                t.month_distance += w.total_distance
            if local >= periods.week:
                t.week_distance += w.total_distance
                t.week_count += 1
            if local >= periods.today:
                t.today_distance += w.total_distance
    return Summary(
        totals=totals,
        periods=periods,
        pbs=personal_bests(workouts, periods.season),
        streaks=streaks(workouts, now),
    )


def personal_bests(
    workouts: list[Workout], season: datetime
) -> dict[tuple[str, str], PersonalBest]:
    """Best result per machine and standard event, all-time and this season."""
    pbs: dict[tuple[str, str], PersonalBest] = {}
    for w in sorted(workouts, key=lambda w: w.start):
        for event in PB_EVENTS:
            if not event.qualifies(w):
                continue
            key = (w.type, event.key)
            pb = pbs.get(key)
            if pb is None:
                pb = pbs[key] = PersonalBest(event=event, best=w)
            elif event.better(w, pb.best):
                pb.best = w
            if w.start >= season and event.better(w, pb.season_best):
                pb.season_best = w
    return pbs
