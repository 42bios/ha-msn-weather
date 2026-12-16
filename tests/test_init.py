"""Setting up the integration with recorded data."""

from __future__ import annotations

from unittest.mock import AsyncMock, patch

from homeassistant.config_entries import ConfigEntryState
from homeassistant.const import CONF_LATITUDE, CONF_LONGITUDE, CONF_NAME
from homeassistant.core import HomeAssistant
from homeassistant.helpers import entity_registry as er, issue_registry as ir
from homeassistant.util.unit_system import US_CUSTOMARY_SYSTEM
from pytest_homeassistant_custom_component.common import MockConfigEntry

from custom_components.msn_weather.api import MsnWeatherAuthError
from custom_components.msn_weather.const import (
    CONF_API_KEY,
    CONF_CYCLONE_RADIUS,
    CONF_IMAGE_SECRET,
    CONF_LANGUAGE,
    CONF_USE_HOME,
    DEFAULT_API_KEY,
    DOMAIN,
)
from custom_components.msn_weather.coordinator import STORAGE_KEY
from custom_components.msn_weather.repairs import async_create_fix_flow
from homeassistant.data_entry_flow import FlowResultType

from .conftest import LAT, LON


async def _setup(hass: HomeAssistant, options: dict | None = None) -> MockConfigEntry:
    entry = MockConfigEntry(
        domain=DOMAIN,
        title="Upper East Side",
        unique_id="40.774_-73.957_en-us",
        data={
            CONF_NAME: "Upper East Side",
            CONF_LATITUDE: LAT,
            CONF_LONGITUDE: LON,
            CONF_LANGUAGE: "en-us",
            CONF_IMAGE_SECRET: "test-secret",
        },
        options=options or {},
    )
    entry.add_to_hass(hass)
    await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    return entry


async def test_setup_and_unload(hass: HomeAssistant, mock_client, mock_frontend) -> None:
    entry = await _setup(hass)
    assert entry.state is ConfigEntryState.LOADED

    weather = hass.states.get("weather.upper_east_side")
    assert weather is not None
    assert weather.attributes["temperature_unit"] == "°C"
    assert weather.attributes["wind_speed_unit"] == "km/h"
    # entity ids are language independent
    for entity_id in (
        "sensor.upper_east_side_umbrella",
        "sensor.upper_east_side_tropical_cyclones",
        "binary_sensor.upper_east_side_alert_active",
        "binary_sensor.upper_east_side_cyclone_nearby",
        "number.upper_east_side_map_forecast_hours",
        "select.upper_east_side_cyclone_map_storm",
        "image.upper_east_side_map_precipitation",
    ):
        assert hass.states.get(entity_id) is not None, entity_id
    assert len(er.async_entries_for_config_entry(er.async_get(hass), entry.entry_id)) > 60
    assert mock_client.client_cls.call_args.kwargs["imperial"] is False

    assert await hass.config_entries.async_unload(entry.entry_id)
    assert entry.state is ConfigEntryState.NOT_LOADED


async def test_imperial_units(hass: HomeAssistant, mock_client, mock_frontend) -> None:
    hass.config.units = US_CUSTOMARY_SYSTEM
    await _setup(hass)
    assert mock_client.client_cls.call_args.kwargs["imperial"] is True
    weather = hass.states.get("weather.upper_east_side")
    assert weather.attributes["temperature_unit"] == "°F"
    assert weather.attributes["wind_speed_unit"] == "mph"
    assert weather.attributes["pressure_unit"] == "inHg"


async def test_cyclones_worldwide(hass: HomeAssistant, mock_client, mock_frontend, storms) -> None:
    await _setup(hass)
    assert hass.states.get("sensor.upper_east_side_tropical_cyclones").state == "2"
    assert hass.states.get("binary_sensor.upper_east_side_cyclone_nearby").state == "on"
    select = hass.states.get("select.upper_east_side_cyclone_map_storm")
    assert select.state == "auto"
    assert select.attributes["options"] == ["auto", *sorted(
        (s["name"] for s in storms), key=lambda n: -next(s["max_wind"] for s in storms if s["name"] == n)
    )]

    other = select.attributes["options"][-1]
    await hass.services.async_call(
        "select", "select_option",
        {"entity_id": "select.upper_east_side_cyclone_map_storm", "option": other}, blocking=True,
    )
    assert hass.states.get("select.upper_east_side_cyclone_map_storm").state == other


async def test_cyclone_radius(hass: HomeAssistant, mock_client, mock_frontend) -> None:
    await _setup(hass, {CONF_CYCLONE_RADIUS: 100})
    assert hass.states.get("sensor.upper_east_side_tropical_cyclones").state == "0"
    assert hass.states.get("binary_sensor.upper_east_side_cyclone_nearby").state == "off"
    assert hass.states.get("select.upper_east_side_cyclone_map_storm").attributes["options"] == ["auto"]


async def test_api_key_rotation(hass: HomeAssistant, mock_client, mock_frontend, hass_storage) -> None:
    good = mock_client.async_get.side_effect

    async def get():
        if mock_client.api_key == "old-key":
            raise MsnWeatherAuthError("HTTP 401")
        return good()

    mock_client.async_get.side_effect = get
    with patch(
        "custom_components.msn_weather.coordinator.async_discover_api_key",
        AsyncMock(return_value="new-key"),
    ):
        entry = await _setup(hass)
    assert entry.state is ConfigEntryState.LOADED
    assert mock_client.api_key == "new-key"
    # the key found on msn.com is kept for the next start
    await hass.async_block_till_done()
    assert hass.data[DOMAIN].api_key == "new-key"
    assert hass_storage[STORAGE_KEY]["data"] == {"api_key": "new-key"}


async def test_stored_api_key_is_used(hass: HomeAssistant, mock_client, mock_frontend, hass_storage) -> None:
    """A key found earlier is used right away after a restart."""
    hass_storage[STORAGE_KEY] = {"version": 1, "minor_version": 1, "key": STORAGE_KEY, "data": {"api_key": "stored-key"}}
    await _setup(hass)
    assert mock_client.client_cls.call_args.args[4] == "stored-key"


async def test_own_api_key_wins(hass: HomeAssistant, mock_client, mock_frontend, hass_storage) -> None:
    hass_storage[STORAGE_KEY] = {"version": 1, "minor_version": 1, "key": STORAGE_KEY, "data": {"api_key": "stored-key"}}
    await _setup(hass, {CONF_API_KEY: "my-key"})
    assert mock_client.client_cls.call_args.args[4] == "my-key"


async def test_built_in_key_is_dropped_from_options(hass: HomeAssistant, mock_client, mock_frontend) -> None:
    """Older versions saved the built-in key with the options."""
    entry = await _setup(hass, {CONF_API_KEY: DEFAULT_API_KEY, CONF_CYCLONE_RADIUS: 100})
    assert entry.state is ConfigEntryState.LOADED
    assert entry.options == {CONF_CYCLONE_RADIUS: 100}
    assert mock_client.client_cls.call_args.args[4] == DEFAULT_API_KEY


async def test_api_key_rejected(hass: HomeAssistant, mock_client, mock_frontend) -> None:
    mock_client.async_get.side_effect = MsnWeatherAuthError("HTTP 401")
    with patch(
        "custom_components.msn_weather.coordinator.async_discover_api_key",
        AsyncMock(return_value=None),
    ):
        entry = await _setup(hass)
    assert entry.state is ConfigEntryState.SETUP_RETRY
    assert ir.async_get(hass).async_get_issue(DOMAIN, f"api_key_{entry.entry_id}") is not None


async def test_api_key_repair_flow(hass: HomeAssistant, mock_client, mock_frontend, hass_storage) -> None:
    """The repair issue asks for a key, checks it and reloads the entry with it."""
    good = mock_client.async_get.side_effect
    mock_client.async_get.side_effect = MsnWeatherAuthError("HTTP 401")
    with patch(
        "custom_components.msn_weather.coordinator.async_discover_api_key",
        AsyncMock(return_value=None),
    ):
        entry = await _setup(hass, {CONF_API_KEY: "my-old-key", CONF_CYCLONE_RADIUS: 100})
    issue_id = f"api_key_{entry.entry_id}"
    issue = ir.async_get(hass).async_get_issue(DOMAIN, issue_id)
    assert issue.is_fixable
    assert issue.data == {"entry_id": entry.entry_id}

    flow = await async_create_fix_flow(hass, issue_id, issue.data)
    flow.hass = hass
    result = await flow.async_step_init()
    assert result["type"] is FlowResultType.FORM
    assert result["description_placeholders"] == {"name": "Upper East Side"}

    with patch("custom_components.msn_weather.repairs.MsnWeatherClient") as cls:
        cls.return_value.async_get = AsyncMock(side_effect=MsnWeatherAuthError("HTTP 401"))
        result = await flow.async_step_init({CONF_API_KEY: "wrong-key"})
        assert result["errors"] == {CONF_API_KEY: "invalid_auth"}

        cls.return_value.async_get = AsyncMock(return_value=None)
        mock_client.async_get.side_effect = good
        result = await flow.async_step_init({CONF_API_KEY: " new-key "})
        await hass.async_block_till_done()
    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert cls.call_args.args[4] == "new-key"
    assert hass_storage[STORAGE_KEY]["data"] == {"api_key": "new-key"}
    assert ir.async_get(hass).async_get_issue(DOMAIN, issue_id) is None
    # the rejected key is gone from the options, everything else stays
    assert entry.options == {CONF_CYCLONE_RADIUS: 100}
    assert entry.state is ConfigEntryState.LOADED
    assert mock_client.client_cls.call_args.args[4] == "new-key"


async def test_follows_home_location(hass: HomeAssistant, mock_client, mock_frontend) -> None:
    """Entries created with "use the Home Assistant location" pick up a moved location."""
    hass.config.latitude, hass.config.longitude = 41.0, -73.0
    entry = MockConfigEntry(
        domain=DOMAIN, title="Home",
        data={CONF_NAME: "Home", CONF_LATITUDE: LAT, CONF_LONGITUDE: LON, CONF_LANGUAGE: "en-us",
              CONF_IMAGE_SECRET: "s", CONF_USE_HOME: True},
    )
    entry.add_to_hass(hass)
    await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    assert (entry.data[CONF_LATITUDE], entry.data[CONF_LONGITUDE]) == (41.0, -73.0)


async def test_climate_dates_follow_the_location(hass: HomeAssistant, mock_client, mock_frontend) -> None:
    """The climate request uses today's date at the location, not the system clock."""
    await _setup(hass)
    today = mock_client.async_get_climate.call_args.args[0]
    assert str(today.tzinfo) == "America/New_York"
