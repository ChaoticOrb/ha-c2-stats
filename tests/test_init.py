"""Setup, sync and statistics tests."""

from __future__ import annotations

import time
from datetime import timedelta

import pytest
from freezegun.api import FrozenDateTimeFactory
from homeassistant.components.recorder import Recorder
from homeassistant.components.recorder.statistics import statistics_during_period
from homeassistant.config_entries import ConfigEntryState
from homeassistant.core import HomeAssistant
from homeassistant.data_entry_flow import FlowResultType
from homeassistant.setup import async_setup_component
from homeassistant.util import dt as dt_util
from pytest_homeassistant_custom_component.common import (
    MockConfigEntry,
    async_fire_time_changed,
)
from pytest_homeassistant_custom_component.components.diagnostics import (
    get_diagnostics_for_config_entry,
)
from pytest_homeassistant_custom_component.components.recorder.common import (
    async_wait_recording_done,
)
from pytest_homeassistant_custom_component.test_util.aiohttp import (
    AiohttpClientMocker,
)
from pytest_homeassistant_custom_component.typing import ClientSessionGenerator

from custom_components.concept2_logbook.const import (
    API_BASE,
    OAUTH2_TOKEN,
    UPDATE_INTERVAL,
)

from .conftest import USER, result

RESULTS_URL = f"{API_BASE}/users/me/results"


def page(data, current=1, total_pages=1, total=None):
    return {
        "data": data,
        "meta": {
            "pagination": {
                "current_page": current,
                "total_pages": total_pages,
                "total": total if total is not None else len(data) * total_pages,
            }
        },
    }


@pytest.fixture(autouse=True)
async def tz(hass: HomeAssistant) -> None:
    await hass.config.async_set_time_zone("America/New_York")


async def _setup(hass, config_entry):
    config_entry.add_to_hass(hass)
    await hass.config_entries.async_setup(config_entry.entry_id)
    await hass.async_block_till_done()


@pytest.mark.freeze_time("2026-11-11 17:00:00+00:00")
async def test_setup_sensors_and_pagination(
    recorder_mock: Recorder,
    hass: HomeAssistant,
    setup_credentials: None,
    config_entry: MockConfigEntry,
    aioclient_mock: AiohttpClientMocker,
) -> None:
    aioclient_mock.get(f"{API_BASE}/users/me", json={"data": USER})
    aioclient_mock.get(
        RESULTS_URL,
        params={"number": 250, "page": 1},
        json=page(
            [
                result(
                    1,
                    "2026-11-11 07:00:00",
                    5000,
                    12000,
                    stroke_rate=24,
                    workout_type="FixedDistanceSplits",
                )
            ],
            1,
            2,
        ),
    )
    aioclient_mock.get(
        RESULTS_URL,
        params={"number": 250, "page": 2},
        json=page(
            [
                result(
                    2,
                    "2026-06-01 07:00:00",
                    8000,
                    19200,
                    "skierg",
                    rest_distance=400,
                    rest_time=1800,
                    calories_total=500,
                )
            ],
            2,
            2,
        ),
    )
    await _setup(hass, config_entry)
    assert config_entry.state is ConfigEntryState.LOADED

    assert (
        hass.states.get("sensor.concept2_test_rower_lifetime_distance").state == "13400"
    )
    assert hass.states.get("sensor.concept2_test_rower_week_distance").state == "5000"
    assert (
        hass.states.get("sensor.concept2_test_rower_rowerg_lifetime_distance").state
        == "5000"
    )
    assert (
        hass.states.get("sensor.concept2_test_rower_skierg_season_distance").state
        == "8400"
    )
    workouts = hass.states.get("sensor.concept2_test_rower_workouts")
    assert workouts.state == "2"
    assert workouts.attributes["logbook_reported_count"] == 2
    lifetime = hass.states.get("sensor.concept2_test_rower_lifetime_distance")
    assert lifetime.attributes["work_distance"] == 13000
    assert lifetime.attributes["rest_distance"] == 400
    assert lifetime.attributes["statistic_id"] == "concept2_logbook:distance_42"
    # The card finds entities by translation key.
    from homeassistant.helpers import entity_registry as er

    registry = er.async_get(hass)
    assert (
        registry.async_get(
            "sensor.concept2_test_rower_lifetime_distance"
        ).translation_key
        == "lifetime_distance"
    )
    assert hass.states.get("sensor.concept2_test_rower_daily_streak").state == "1"
    assert hass.states.get("sensor.concept2_test_rower_workouts_this_week").state == "1"
    assert (
        hass.states.get("sensor.concept2_test_rower_days_since_last_workout").state
        == "0"
    )
    pb = hass.states.get("sensor.concept2_test_rower_rowerg_5k_pb")
    assert pb.state == "20:00.0"
    assert pb.attributes["seconds"] == 1200.0
    assert "unit_of_measurement" not in pb.attributes
    assert pb.attributes["time"] == "20:00.0"
    assert pb.attributes["pace"] == "2:00.0"
    assert pb.attributes["season_best_time"] == "20:00.0"
    assert pb.attributes["event"] == "5k"
    assert pb.attributes["event_kind"] == "distance"
    assert pb.attributes["event_target"] == 5000
    assert pb.attributes["machine"] == "rower"
    assert hass.states.get("sensor.concept2_test_rower_skierg_5k_pb") is None
    last = hass.states.get("sensor.concept2_test_rower_last_workout")
    assert last.state == "2026-11-11T12:00:00+00:00"
    assert last.attributes["pace"] == "2:00.0"
    pace = hass.states.get("sensor.concept2_test_rower_last_workout_pace")
    assert pace.state == "2:00.0"
    assert pace.attributes == {
        **pace.attributes,
        "per": "500m",
        "seconds_per_500m": 120.0,
    }
    assert "unit_of_measurement" not in pace.attributes
    time_state = hass.states.get("sensor.concept2_test_rower_last_workout_time")
    assert time_state.state == "20:00.0"
    assert time_state.attributes["seconds"] == 1200.0
    assert (
        hass.states.get("sensor.concept2_test_rower_last_workout_stroke_rate").state
        == "24"
    )

    # Full history lands in long-term statistics.
    await async_wait_recording_done(hass)
    stats = await hass.async_add_executor_job(
        statistics_during_period,
        hass,
        dt_util.utcnow() - timedelta(days=365),
        None,
        {
            "concept2_logbook:distance_42",
            "concept2_logbook:skierg_distance_42",
            "concept2_logbook:time_42",
            "concept2_logbook:calories_42",
            "concept2_logbook:workouts_42",
        },
        "hour",
        None,
        {"sum", "state"},
    )
    assert [r["sum"] for r in stats["concept2_logbook:distance_42"]] == [8400, 13400]
    assert [r["sum"] for r in stats["concept2_logbook:skierg_distance_42"]] == [8400]
    # Time includes rest: 1920 s work + 180 s rest, then 1200 s.
    assert [round(r["sum"], 4) for r in stats["concept2_logbook:time_42"]] == [
        round(2100 / 3600, 4),
        round(3300 / 3600, 4),
    ]
    # The first row has no calories recorded, so it adds nothing.
    assert [r["sum"] for r in stats["concept2_logbook:calories_42"]] == [500, 500]
    assert [r["sum"] for r in stats["concept2_logbook:workouts_42"]] == [1, 2]
    lifetime_attrs = hass.states.get(
        "sensor.concept2_test_rower_lifetime_distance"
    ).attributes
    assert lifetime_attrs["time_statistic_id"] == "concept2_logbook:time_42"
    assert lifetime_attrs["calories_statistic_id"] == "concept2_logbook:calories_42"
    assert lifetime_attrs["workouts_statistic_id"] == "concept2_logbook:workouts_42"


async def test_incremental_then_daily_full_sync(
    recorder_mock: Recorder,
    hass: HomeAssistant,
    setup_credentials: None,
    config_entry: MockConfigEntry,
    aioclient_mock: AiohttpClientMocker,
    freezer: FrozenDateTimeFactory,
) -> None:
    freezer.move_to("2026-11-11 17:00:00+00:00")
    aioclient_mock.get(f"{API_BASE}/users/me", json={"data": USER})
    aioclient_mock.get(
        RESULTS_URL,
        params={"number": 250, "page": 1},
        json=page([result(1, "2026-11-10 07:00:00", 5000, 12000)]),
    )
    await _setup(hass, config_entry)
    entity = "sensor.concept2_test_rower_lifetime_distance"
    assert hass.states.get(entity).state == "5000"

    aioclient_mock.clear_requests()
    aioclient_mock.get(
        RESULTS_URL,
        params={"number": 250, "page": 1, "updated_after": "2026-11-11 15:00:00"},
        json=page([result(2, "2026-11-11 11:00:00", 2000, 4800)]),
    )
    freezer.tick(UPDATE_INTERVAL)
    async_fire_time_changed(hass)
    await hass.async_block_till_done()
    assert hass.states.get(entity).state == "7000"
    assert len(aioclient_mock.mock_calls) == 1
    assert "updated_after" in str(aioclient_mock.mock_calls[0][1])

    # A day later the token has expired, gets refreshed, and a full sync runs
    # and drops the deleted result 1.
    aioclient_mock.clear_requests()
    aioclient_mock.post(
        OAUTH2_TOKEN,
        json={
            "access_token": "new",
            "refresh_token": "r2",
            "token_type": "Bearer",
            "expires_in": 3600,
        },
    )
    aioclient_mock.get(f"{API_BASE}/users/me", json={"data": USER})
    aioclient_mock.get(
        RESULTS_URL,
        params={"number": 250, "page": 1},
        json=page([result(2, "2026-11-11 11:00:00", 2000, 4800)]),
    )
    freezer.tick(timedelta(hours=24))
    async_fire_time_changed(hass)
    await hass.async_block_till_done()
    assert hass.states.get(entity).state == "2000"


async def test_auth_failure_starts_reauth(
    recorder_mock: Recorder,
    hass: HomeAssistant,
    setup_credentials: None,
    config_entry: MockConfigEntry,
    aioclient_mock: AiohttpClientMocker,
) -> None:
    aioclient_mock.get(f"{API_BASE}/users/me", status=401)
    await _setup(hass, config_entry)
    assert config_entry.state is ConfigEntryState.SETUP_ERROR
    flows = hass.config_entries.flow.async_progress()
    assert flows and flows[0]["context"]["source"] == "reauth"


async def test_refresh_sends_scope(
    recorder_mock: Recorder,
    hass: HomeAssistant,
    setup_credentials: None,
    config_entry: MockConfigEntry,
    aioclient_mock: AiohttpClientMocker,
) -> None:
    config_entry.add_to_hass(hass)
    hass.config_entries.async_update_entry(
        config_entry,
        data={
            **config_entry.data,
            "token": {**config_entry.data["token"], "expires_at": time.time() - 10},
        },
    )
    aioclient_mock.post(
        OAUTH2_TOKEN,
        json={
            "access_token": "new",
            "refresh_token": "new-refresh",
            "token_type": "Bearer",
            "expires_in": 3600,
        },
    )
    aioclient_mock.get(f"{API_BASE}/users/me", json={"data": USER})
    aioclient_mock.get(RESULTS_URL, json=page([]))
    await hass.config_entries.async_setup(config_entry.entry_id)
    await hass.async_block_till_done()

    token_call = next(c for c in aioclient_mock.mock_calls if str(c[1]) == OAUTH2_TOKEN)
    assert token_call[2]["grant_type"] == "refresh_token"
    assert token_call[2]["scope"] == "user:read,results:read"
    assert config_entry.data["token"]["access_token"] == "new"
    # No workouts yet: last workout sensors are unavailable, totals are zero.
    assert (
        hass.states.get("sensor.concept2_test_rower_last_workout").state
        == "unavailable"
    )
    assert hass.states.get("sensor.concept2_test_rower_lifetime_distance").state == "0"


async def test_diagnostics(
    hass: HomeAssistant,
    hass_client: ClientSessionGenerator,
    setup_credentials: None,
    config_entry: MockConfigEntry,
    aioclient_mock: AiohttpClientMocker,
) -> None:
    aioclient_mock.get(f"{API_BASE}/users/me", json={"data": USER})
    aioclient_mock.get(
        RESULTS_URL,
        json=page(
            [
                result(1, "2026-11-10 07:00:00", 5000, 12000, rest_distance=150),
                result(2, "2026-11-09 07:00:00", 0, 0),
            ],
            total=3,
        ),
    )
    assert await async_setup_component(hass, "diagnostics", {})
    await _setup(hass, config_entry)
    diag = await get_diagnostics_for_config_entry(hass, hass_client, config_entry)
    assert diag["logbook_reported_count"] == 3
    assert diag["cached_count"] == 2
    assert diag["totals"]["all"] == {
        "total_distance": 5150,
        "rest_distance": 150,
        "workouts": 2,
    }
    assert diag["zero_distance_workouts"] == 1
    assert "token" not in str(diag)


async def test_buttons_and_options(
    hass: HomeAssistant,
    setup_credentials: None,
    config_entry: MockConfigEntry,
    aioclient_mock: AiohttpClientMocker,
    freezer: FrozenDateTimeFactory,
) -> None:
    freezer.move_to("2026-11-11 17:00:00+00:00")
    aioclient_mock.get(f"{API_BASE}/users/me", json={"data": USER})
    aioclient_mock.get(
        RESULTS_URL,
        params={"number": 250, "page": 1},
        json=page([result(1, "2026-11-10 07:00:00", 5000, 12000)]),
    )
    await _setup(hass, config_entry)
    coordinator = config_entry.runtime_data
    assert coordinator.update_interval == timedelta(minutes=30)

    # Sync now: an incremental fetch.
    aioclient_mock.clear_requests()
    aioclient_mock.get(
        RESULTS_URL,
        params={"number": 250, "page": 1, "updated_after": "2026-11-11 15:00:00"},
        json=page([result(2, "2026-11-11 11:00:00", 2000, 4800)]),
    )
    await hass.services.async_call(
        "button",
        "press",
        {"entity_id": "button.concept2_test_rower_sync_now"},
        blocking=True,
    )
    assert "updated_after" in str(aioclient_mock.mock_calls[0][1])
    lifetime = "sensor.concept2_test_rower_lifetime_distance"
    assert hass.states.get(lifetime).state == "7000"

    # Full resync: fetches everything, so a deleted result drops out.
    aioclient_mock.clear_requests()
    aioclient_mock.get(f"{API_BASE}/users/me", json={"data": USER})
    aioclient_mock.get(
        RESULTS_URL,
        params={"number": 250, "page": 1},
        json=page([result(2, "2026-11-11 11:00:00", 2000, 4800)]),
    )
    await hass.services.async_call(
        "button",
        "press",
        {"entity_id": "button.concept2_test_rower_full_resync"},
        blocking=True,
    )
    assert all("updated_after" not in str(c[1]) for c in aioclient_mock.mock_calls)
    assert hass.states.get(lifetime).state == "2000"

    # Options change the poll interval and reload the entry.
    result_flow = await hass.config_entries.options.async_init(config_entry.entry_id)
    assert result_flow["type"] is FlowResultType.FORM
    result_flow = await hass.config_entries.options.async_configure(
        result_flow["flow_id"], {"scan_interval": 10}
    )
    assert result_flow["type"] is FlowResultType.CREATE_ENTRY
    await hass.async_block_till_done()
    assert config_entry.options == {"scan_interval": 10}
    assert config_entry.runtime_data.update_interval == timedelta(minutes=10)


async def test_card_registered_when_frontend_loaded(
    hass: HomeAssistant,
) -> None:
    """The bundled card is served and added to every dashboard."""
    from unittest.mock import AsyncMock, MagicMock, patch

    from custom_components.concept2_logbook import CARD_URL_BASE, async_setup

    hass.config.components.add("frontend")
    hass.http = MagicMock()
    hass.http.async_register_static_paths = AsyncMock()
    with patch("homeassistant.components.frontend.add_extra_js_url") as add_js:
        assert await async_setup(hass, {})
    (configs,) = hass.http.async_register_static_paths.call_args.args
    assert configs[0].url_path == CARD_URL_BASE
    assert configs[0].path.endswith("frontend/concept2-logbook-card.js")
    url = add_js.call_args.args[1]
    assert url.startswith(f"{CARD_URL_BASE}?v=")


async def test_card_skipped_without_frontend(hass: HomeAssistant) -> None:
    from custom_components.concept2_logbook import async_setup

    assert await async_setup(hass, {})
