from __future__ import annotations

import logging
from pathlib import Path

from homeassistant.components.http import StaticPathConfig
from homeassistant.components.lovelace.const import LOVELACE_DATA, MODE_STORAGE
from homeassistant.const import EVENT_HOMEASSISTANT_STARTED
from homeassistant.core import Event, HomeAssistant, callback
from homeassistant.loader import async_get_integration

from .const import DOMAIN

_LOGGER = logging.getLogger(__name__)

CARD_URL_BASE = "/gps_timeline_card"
CARD_FILENAME = "gps-timeline-card.js"
CARD_URL = f"{CARD_URL_BASE}/{CARD_FILENAME}"
CARD_DIR = Path(__file__).parent / "www"


async def async_register_card(hass: HomeAssistant) -> None:
    """Serve the bundled card and register it as a dashboard resource."""
    await _async_register_static_path(hass)
    data = hass.data.setdefault(DOMAIN, {})
    if data.get("card_resource_registered") or data.get("card_resource_scheduled"):
        return
    if not hass.is_running:
        data["card_resource_scheduled"] = True

        @callback
        def _async_register_on_start(_event: Event) -> None:
            data.pop("card_resource_scheduled", None)
            hass.async_create_task(_async_register_resource(hass))

        hass.bus.async_listen_once(EVENT_HOMEASSISTANT_STARTED, _async_register_on_start)
        return
    await _async_register_resource(hass)


async def _async_register_static_path(hass: HomeAssistant) -> None:
    data = hass.data.setdefault(DOMAIN, {})
    if data.get("card_static_registered"):
        return
    if hass.http is None:
        _LOGGER.debug("HTTP component unavailable; GPS Timeline Card not served")
        return
    data["card_static_registered"] = True
    lovelace = hass.data.get(LOVELACE_DATA)
    cache_headers = lovelace is not None and lovelace.resource_mode == MODE_STORAGE
    try:
        await hass.http.async_register_static_paths(
            [StaticPathConfig(CARD_URL_BASE, str(CARD_DIR), cache_headers)]
        )
    except RuntimeError:
        _LOGGER.debug("GPS Timeline Card static path already registered")


async def _async_register_resource(hass: HomeAssistant) -> None:
    data = hass.data.setdefault(DOMAIN, {})
    if data.get("card_resource_registered"):
        return
    lovelace = hass.data.get(LOVELACE_DATA)
    if lovelace is None:
        _LOGGER.debug("Lovelace not loaded; GPS Timeline Card resource not registered")
        return
    integration = await async_get_integration(hass, DOMAIN)
    url = f"{CARD_URL}?v={integration.version or '0'}"
    if lovelace.resource_mode != MODE_STORAGE:
        _LOGGER.info(
            "Dashboard resources are managed in YAML; add %s as a module resource "
            "to use GPS Timeline Card",
            url,
        )
        data["card_resource_registered"] = True
        return
    resources = lovelace.resources
    if not resources.loaded:
        await resources.async_get_info()
    existing = [
        item
        for item in resources.async_items()
        if str(item.get("url", "")).split("?", 1)[0] == CARD_URL
    ]
    if not existing:
        await resources.async_create_item({"res_type": "module", "url": url})
        _LOGGER.info("Registered GPS Timeline Card dashboard resource %s", url)
    else:
        keep, *duplicates = existing
        if keep.get("url") != url or keep.get("type") != "module":
            await resources.async_update_item(keep["id"], {"res_type": "module", "url": url})
            _LOGGER.info("Updated GPS Timeline Card dashboard resource to %s", url)
        for duplicate in duplicates:
            await resources.async_delete_item(duplicate["id"])
    data["card_resource_registered"] = True
