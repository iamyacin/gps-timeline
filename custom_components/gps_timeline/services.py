from __future__ import annotations

from datetime import timedelta
import functools
import logging

from homeassistant.components.recorder import get_instance
from homeassistant.components.recorder.history import get_significant_states
from homeassistant.core import HomeAssistant, ServiceCall, callback
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers import config_validation as cv, entity_registry as er
from homeassistant.helpers.service import async_register_admin_service
from homeassistant.util import dt as dt_util
import voluptuous as vol

from .const import (
    CONF_ACCURACY_THRESHOLD,
    CONF_ATTACH_TRACKER_ID,
    CONF_ENTITY_ID,
    DEFAULT_ACCURACY_THRESHOLD,
    DOMAIN,
    SERVICE_BACKFILL,
    SERVICE_PURGE,
)
from .helpers import (
    async_purge_entry_data,
    entry_setting,
    live_entry_ids,
    tracked_entity_ids,
)
from .store import Store, normalize_entity_state, normalize_point

BACKFILL_SCHEMA = vol.Schema(
    {
        vol.Required(CONF_ENTITY_ID): cv.entity_id,
        vol.Optional("start_time"): cv.datetime,
        vol.Optional("end_time"): cv.datetime,
    }
)

PURGE_SCHEMA = vol.Schema(
    {
        vol.Required(CONF_ENTITY_ID): cv.entity_id,
    }
)

DEFAULT_BACKFILL_DAYS = 10

_LOGGER = logging.getLogger(__name__)


def _find_entry(hass: HomeAssistant, entity_id: str):
    entity_id = entity_id.lower()

    # Direct source match
    for entry in hass.config_entries.async_entries(DOMAIN):
        if entry.data.get(CONF_ENTITY_ID, "").lower() == entity_id:
            return entry

    # Mirror entity match: the integration-created device_tracker points back
    # to its config entry through the entity registry.
    registry_entry = er.async_get(hass).async_get(entity_id)
    if (
        registry_entry is not None
        and registry_entry.platform == DOMAIN
        and registry_entry.config_entry_id is not None
    ):
        return hass.config_entries.async_get_entry(registry_entry.config_entry_id)

    return None


def _recorder_instance(hass: HomeAssistant):
    try:
        return get_instance(hass)
    except KeyError as err:
        raise HomeAssistantError(
            "The recorder integration is not available; backfill requires it"
        ) from err


@callback
def async_register_services(hass: HomeAssistant) -> None:
    hass.services.async_register(
        DOMAIN, SERVICE_BACKFILL, _async_handle_backfill, schema=BACKFILL_SCHEMA
    )
    async_register_admin_service(
        hass, DOMAIN, SERVICE_PURGE, _async_handle_purge, schema=PURGE_SCHEMA
    )


async def _async_handle_backfill(call: ServiceCall) -> None:
    hass = call.hass
    entity_id = call.data[CONF_ENTITY_ID].lower()
    entry = _find_entry(hass, entity_id)
    if entry is None:
        raise HomeAssistantError(f"{entity_id} is not tracked by GPS Timeline")

    source_entity_id = entry.data[CONF_ENTITY_ID].lower()

    store: Store | None = hass.data[DOMAIN].get("store")
    if store is None:
        raise HomeAssistantError("GPS Timeline store is not available")

    end_time = dt_util.as_utc(call.data.get("end_time") or dt_util.utcnow())
    start_time = dt_util.as_utc(
        call.data.get("start_time") or (end_time - timedelta(days=DEFAULT_BACKFILL_DAYS))
    )
    if start_time > end_time:
        raise HomeAssistantError("start_time must be before end_time")

    tracker_id = await store.async_bind_tracker(entry.entry_id, source_entity_id)
    query_entity_ids = tracked_entity_ids(hass, entry)
    threshold = entry_setting(entry, CONF_ACCURACY_THRESHOLD, DEFAULT_ACCURACY_THRESHOLD)

    result = await _recorder_instance(hass).async_add_executor_job(
        functools.partial(
            get_significant_states,
            hass,
            start_time=start_time,
            end_time=end_time,
            entity_ids=query_entity_ids,
            include_start_time_state=False,
            significant_changes_only=False,
            no_attributes=False,
        )
    )

    points: list[tuple[int, tuple]] = []
    states: list[tuple[int, str, tuple]] = []
    for state_entity_id, history_states in result.items():
        if state_entity_id.lower() == source_entity_id:
            for state in history_states:
                if row := normalize_point(state, threshold):
                    points.append((tracker_id, row))
        else:
            for state in history_states:
                if row := normalize_entity_state(state):
                    states.append((tracker_id, state_entity_id, row))

    inserted, total = await store.async_write_backfill(points, states)
    _LOGGER.info(
        "Backfill for %s: %s of %s rows imported (%s points, %s companion states)",
        entity_id,
        inserted,
        total,
        len(points),
        len(states),
    )


async def _async_handle_purge(call: ServiceCall) -> None:
    """Delete archived tracker data for an entity (destructive)."""
    hass = call.hass
    entity_id = call.data[CONF_ENTITY_ID].lower()

    data = hass.data.get(DOMAIN)
    store: Store | None = data.get("store") if isinstance(data, dict) else None
    if store is None:
        raise HomeAssistantError(
            "GPS Timeline store is not available; it only runs while at least"
            " one tracker is loaded"
        )

    entry = _find_entry(hass, entity_id)
    if entry is not None:
        entity_id = entry.data[CONF_ENTITY_ID].lower()

    tracker = await store.async_get_tracker_by_entity(entity_id)
    if tracker is None:
        raise HomeAssistantError(f"No archived GPS Timeline data for {entity_id}")

    owner_entry_id = tracker.get("entry_id")
    if owner_entry_id in set(live_entry_ids(hass)):
        # Purging a live tracker wipes its history; drop the stale adoption
        # provenance (its data no longer exists) and reload so archiving
        # continues with a fresh, empty timeline.
        entry = hass.config_entries.async_get_entry(owner_entry_id)
        if entry is not None and CONF_ATTACH_TRACKER_ID in entry.data:
            hass.config_entries.async_update_entry(
                entry,
                data={
                    key: value
                    for key, value in entry.data.items()
                    if key != CONF_ATTACH_TRACKER_ID
                },
            )
        await async_purge_entry_data(
            hass, entry_id=owner_entry_id, exclude_entry_id=owner_entry_id
        )
        hass.config_entries.async_schedule_reload(owner_entry_id)
        return

    await async_purge_entry_data(hass, tracker_id=int(tracker["tracker_id"]))
