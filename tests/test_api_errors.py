"""Broken or changed MSN responses end as MsnWeatherError, never as another exception."""

from __future__ import annotations

from datetime import datetime
from unittest.mock import patch

import pytest
from homeassistant.core import HomeAssistant
from homeassistant.helpers.aiohttp_client import async_get_clientsession
from pytest_homeassistant_custom_component.test_util.aiohttp import AiohttpClientMocker

from custom_components.msn_weather.api import MsnWeatherClient, MsnWeatherError
from custom_components.msn_weather.const import (
    API_URL,
    HURRICANE_DETAIL_URL,
    HURRICANE_LIST_URL,
    WEATHERTRENDS_URL,
)

from .conftest import LAT, LON, load


def _client(hass: HomeAssistant) -> MsnWeatherClient:
    return MsnWeatherClient(async_get_clientsession(hass), LAT, LON, "en-us", "key")


async def test_html_instead_of_json(hass: HomeAssistant, aioclient_mock: AiohttpClientMocker) -> None:
    aioclient_mock.get(API_URL, text="<html>maintenance</html>")
    aioclient_mock.get(HURRICANE_LIST_URL, text="<html>maintenance</html>")
    client = _client(hass)
    with pytest.raises(MsnWeatherError):
        await client.async_get()
    with pytest.raises(MsnWeatherError):
        await client.async_get_storms()


async def test_changed_cyclone_format(hass: HomeAssistant, aioclient_mock: AiohttpClientMocker) -> None:
    aioclient_mock.get(HURRICANE_LIST_URL, json={"features": "not a list"})
    with pytest.raises(MsnWeatherError):
        await _client(hass).async_get_storms()


async def test_broken_cyclone_detail_is_skipped(
    hass: HomeAssistant, aioclient_mock: AiohttpClientMocker
) -> None:
    listing = load("hurricane_list.json")
    aioclient_mock.get(HURRICANE_LIST_URL, json=listing)
    aioclient_mock.get(HURRICANE_DETAIL_URL, text="<html></html>")
    storms = await _client(hass).async_get_storms()
    assert isinstance(storms, list)


async def test_climate_keeps_the_part_that_works(
    hass: HomeAssistant, aioclient_mock: AiohttpClientMocker
) -> None:
    aioclient_mock.get(WEATHERTRENDS_URL, json=load("calendar.json"))
    with patch("custom_components.msn_weather.api.parse_climate", side_effect=KeyError("changed")):
        climate, monthly = await _client(hass).async_get_climate(datetime(2026, 12, 16))
    assert climate == {}
    assert monthly


async def test_climate_fails_when_both_parts_fail(
    hass: HomeAssistant, aioclient_mock: AiohttpClientMocker
) -> None:
    aioclient_mock.get(WEATHERTRENDS_URL, text="<html></html>")
    with pytest.raises(MsnWeatherError):
        await _client(hass).async_get_climate(datetime(2026, 12, 16))


async def test_climate_uses_the_given_date(
    hass: HomeAssistant, aioclient_mock: AiohttpClientMocker
) -> None:
    aioclient_mock.get(WEATHERTRENDS_URL, json={})
    await _client(hass).async_get_climate(datetime(2026, 12, 31, 23, 30))
    dates = {str(call[1].query.get("endDate")) for call in aioclient_mock.mock_calls}
    assert "20261231" in dates
