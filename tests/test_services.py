from pathlib import Path
import sqlite3

from homeassistant.core import Context, State
from homeassistant.exceptions import HomeAssistantError, Unauthorized
from homeassistant.helpers import entity_registry as er
from homeassistant.util import dt as dt_util
import pytest
from pytest_homeassistant.common import MockConfigEntry

from custom_components.gps_timeline import services
from custom_components.gps_timeline.const import (
    CONF_ACCURACY_THRESHOLD,
    CONF_ACTIVITY_ENTITY,
    CONF_ATTACH_TRACKER_ID,
    CONF_ENTITY_ID,
    CONF_PLACES_ENTITY,
    DB_DIR_NAME,
    DB_FILE_NAME,
    DOMAIN,
    SERVICE_BACKFILL,
    SERVICE_PURGE,
)
from tests.test_init import register_places_device, tracker_id_for


def make_state(entity_id, state, attrs, ts):
    return State(entity_id, state, attrs, last_updated=dt_util.utc_from_timestamp(ts))


TRACKER_ATTRS = {
    "latitude": 50.1234567,
    "longitude": 8.9876543,
    "gps_accuracy": 10,
    "battery_level": 80,
    "source_type": "gps",
}


async def setup_entry(hass, prepare=None):
    entry = MockConfigEntry(
        domain=DOMAIN,
        data={
            CONF_ENTITY_ID: "device_tracker.phone",
            CONF_PLACES_ENTITY: "sensor.places_phone",
            CONF_ACCURACY_THRESHOLD: 100,
        },
        title="GPS Timeline — Phone",
    )
    entry.add_to_hass(hass)
    if prepare is not None:
        prepare(entry)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    return entry


def mirror_entity_for(hass, entry):
    registry = er.async_get(hass)
    for registry_entry in er.async_entries_for_config_entry(registry, entry.entry_id):
        if registry_entry.platform == DOMAIN and registry_entry.domain == "device_tracker":
            return registry_entry.entity_id
    return None


class FakeRecorderInstance:
    async def async_add_executor_job(self, func, *args, **kwargs):
        return func(*args, **kwargs)


async def test_backfill_imports_recorder_states(hass, monkeypatch):
    await setup_entry(hass)
    monkeypatch.setattr(services, "_recorder_instance", lambda hass: FakeRecorderInstance())

    def fake_get_significant_states(
        hass, start_time=None, end_time=None, entity_ids=None, **kwargs
    ):
        assert "device_tracker.phone" in entity_ids
        assert "sensor.places_phone" in entity_ids
        return {
            "device_tracker.phone": [
                make_state(
                    "device_tracker.phone",
                    "home",
                    dict(TRACKER_ATTRS, latitude=50.0, longitude=9.0),
                    1000.0,
                ),
                make_state(
                    "device_tracker.phone",
                    "not_home",
                    dict(TRACKER_ATTRS, latitude=50.25, longitude=9.25),
                    2000.0,
                ),
            ],
            "sensor.places_phone": [
                make_state(
                    "sensor.places_phone", "Starbucks", {"place_name": "Starbucks"}, 1500.0
                ),
            ],
            "sensor.not_tracked": [
                make_state("sensor.not_tracked", "x", {}, 1000.0),
            ],
        }

    monkeypatch.setattr(services, "get_significant_states", fake_get_significant_states)

    await hass.services.async_call(
        DOMAIN, SERVICE_BACKFILL, {CONF_ENTITY_ID: "device_tracker.phone"}, blocking=True
    )

    store = hass.data[DOMAIN]["store"]
    end = dt_util.utcnow().timestamp() + 10000
    result = await store.async_query_states(
        ["device_tracker.phone", "sensor.places_phone"], 0, end
    )
    points = result["device_tracker.phone"]
    assert len(points) == 2
    assert points[0]["a"]["latitude"] == 50.0
    states = result["sensor.places_phone"]
    assert len(states) == 1
    assert states[0]["s"] == "Starbucks"


async def test_backfill_with_mirror_entity_uses_source(hass, monkeypatch):
    entry = await setup_entry(hass)
    mirror_entity_id = mirror_entity_for(hass, entry)
    assert mirror_entity_id is not None
    assert mirror_entity_id != "device_tracker.phone"

    monkeypatch.setattr(services, "_recorder_instance", lambda hass: FakeRecorderInstance())

    def fake_get_significant_states(
        hass, start_time=None, end_time=None, entity_ids=None, **kwargs
    ):
        assert "device_tracker.phone" in entity_ids
        assert mirror_entity_id not in entity_ids
        return {
            "device_tracker.phone": [
                make_state(
                    "device_tracker.phone",
                    "not_home",
                    dict(TRACKER_ATTRS, latitude=50.25, longitude=9.25),
                    2000.0,
                ),
            ],
            "sensor.places_phone": [
                make_state(
                    "sensor.places_phone", "Starbucks", {"place_name": "Starbucks"}, 1500.0
                ),
            ],
        }

    monkeypatch.setattr(services, "get_significant_states", fake_get_significant_states)

    await hass.services.async_call(
        DOMAIN,
        SERVICE_BACKFILL,
        {CONF_ENTITY_ID: mirror_entity_id},
        blocking=True,
    )

    store = hass.data[DOMAIN]["store"]
    end = dt_util.utcnow().timestamp() + 10000
    result = await store.async_query_states(
        ["device_tracker.phone", "sensor.places_phone"], 0, end
    )
    assert len(result["device_tracker.phone"]) == 1
    assert result["device_tracker.phone"][0]["a"]["latitude"] == 50.25
    assert result["sensor.places_phone"][0]["s"] == "Starbucks"
    assert mirror_entity_id not in await store.async_query_states([mirror_entity_id], 0, end)
    assert await store.async_get_tracked_entity_ids() == ["device_tracker.phone"]


async def test_backfill_imports_places_children(hass, monkeypatch):
    def prepare(entry):
        register_places_device(
            hass,
            entry.entry_id,
            [
                "sensor.places_phone",
                "sensor.places_phone_place_name",
                "sensor.places_phone_city",
            ],
        )

    await setup_entry(hass, prepare=prepare)
    monkeypatch.setattr(services, "_recorder_instance", lambda hass: FakeRecorderInstance())

    def fake_get_significant_states(
        hass, start_time=None, end_time=None, entity_ids=None, **kwargs
    ):
        assert "sensor.places_phone_place_name" in entity_ids
        assert "sensor.places_phone_city" in entity_ids
        return {
            "device_tracker.phone": [],
            "sensor.places_phone_place_name": [
                make_state("sensor.places_phone_place_name", "Starbucks", {}, 1500.0),
            ],
            "sensor.places_phone_city": [
                make_state("sensor.places_phone_city", "Berlin", {}, 1500.0),
            ],
        }

    monkeypatch.setattr(services, "get_significant_states", fake_get_significant_states)

    await hass.services.async_call(
        DOMAIN, SERVICE_BACKFILL, {CONF_ENTITY_ID: "device_tracker.phone"}, blocking=True
    )

    store = hass.data[DOMAIN]["store"]
    end = dt_util.utcnow().timestamp() + 10000
    result = await store.async_query_states(
        ["sensor.places_phone_place_name", "sensor.places_phone_city"], 0, end
    )
    assert result["sensor.places_phone_place_name"][0]["s"] == "Starbucks"
    assert result["sensor.places_phone_city"][0]["s"] == "Berlin"


async def test_backfill_unknown_entity_errors(hass):
    await setup_entry(hass)
    with pytest.raises(HomeAssistantError):
        await hass.services.async_call(
            DOMAIN, SERVICE_BACKFILL, {CONF_ENTITY_ID: "device_tracker.other"}, blocking=True
        )


async def test_backfill_unrelated_registry_entity_errors(hass):
    await setup_entry(hass)
    unrelated = er.async_get(hass).async_get_or_create(
        "device_tracker",
        "other_integration",
        "unrelated",
        suggested_object_id="unrelated",
    )
    assert unrelated.entity_id == "device_tracker.unrelated"

    with pytest.raises(
        HomeAssistantError,
        match=r"device_tracker\.unrelated is not tracked by GPS Timeline",
    ):
        await hass.services.async_call(
            DOMAIN,
            SERVICE_BACKFILL,
            {CONF_ENTITY_ID: unrelated.entity_id},
            blocking=True,
        )


async def test_backfill_without_recorder_errors(hass, monkeypatch):
    await setup_entry(hass)

    def no_recorder(hass):
        raise KeyError("Expected recorder to be loaded")

    monkeypatch.setattr(services, "get_instance", no_recorder)
    with pytest.raises(HomeAssistantError, match="recorder"):
        await hass.services.async_call(
            DOMAIN, SERVICE_BACKFILL, {CONF_ENTITY_ID: "device_tracker.phone"}, blocking=True
        )


async def test_backfill_invalid_time_range_errors(hass, monkeypatch):
    await setup_entry(hass)
    monkeypatch.setattr(services, "_recorder_instance", lambda hass: FakeRecorderInstance())
    monkeypatch.setattr(
        services,
        "get_significant_states",
        lambda *args, **kwargs: {},
    )
    with pytest.raises(HomeAssistantError):
        await hass.services.async_call(
            DOMAIN,
            SERVICE_BACKFILL,
            {
                CONF_ENTITY_ID: "device_tracker.phone",
                "start_time": "2026-01-02T00:00:00+00:00",
                "end_time": "2026-01-01T00:00:00+00:00",
            },
            blocking=True,
        )


async def test_purge_service_purges_orphan(hass):
    entry = await setup_entry(hass)
    hass.states.async_set(
        "device_tracker.tablet",
        "not_home",
        {**TRACKER_ATTRS, "latitude": 51.0, "longitude": 9.0},
    )
    tablet_entry = MockConfigEntry(
        domain=DOMAIN,
        data={
            CONF_ENTITY_ID: "device_tracker.tablet",
            CONF_PLACES_ENTITY: None,
            CONF_ACTIVITY_ENTITY: None,
            CONF_ACCURACY_THRESHOLD: 100,
        },
        title="GPS Timeline — Tablet",
    )
    tablet_entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(tablet_entry.entry_id)
    await hass.async_block_till_done()
    hass.states.async_set("device_tracker.tablet", "home", TRACKER_ATTRS)
    await hass.data[DOMAIN]["store"].async_flush()

    await hass.config_entries.async_remove(entry.entry_id)
    await hass.async_block_till_done()

    conn = sqlite3.connect(str(Path(hass.config.path(DB_DIR_NAME, DB_FILE_NAME))))
    assert conn.execute("SELECT COUNT(*) FROM trackers").fetchone()[0] == 2
    conn.close()

    await hass.services.async_call(
        DOMAIN, SERVICE_PURGE, {CONF_ENTITY_ID: "device_tracker.phone"}, blocking=True
    )

    conn = sqlite3.connect(str(Path(hass.config.path(DB_DIR_NAME, DB_FILE_NAME))))
    assert conn.execute("SELECT COUNT(*) FROM trackers").fetchone()[0] == 1
    assert conn.execute("SELECT COUNT(*) FROM points").fetchone()[0] == 1
    conn.close()


async def test_purge_service_requires_admin(hass, hass_read_only_user, hass_admin_user):
    await setup_entry(hass)
    hass.states.async_set("device_tracker.phone", "not_home", TRACKER_ATTRS)
    await hass.data[DOMAIN]["store"].async_flush()

    with pytest.raises(Unauthorized):
        await hass.services.async_call(
            DOMAIN,
            SERVICE_PURGE,
            {CONF_ENTITY_ID: "device_tracker.phone"},
            blocking=True,
            context=Context(user_id=hass_read_only_user.id),
        )

    conn = sqlite3.connect(str(Path(hass.config.path(DB_DIR_NAME, DB_FILE_NAME))))
    assert conn.execute("SELECT COUNT(*) FROM points").fetchone()[0] == 1
    conn.close()

    await hass.services.async_call(
        DOMAIN,
        SERVICE_PURGE,
        {CONF_ENTITY_ID: "device_tracker.phone"},
        blocking=True,
        context=Context(user_id=hass_admin_user.id),
    )
    await hass.async_block_till_done()

    conn = sqlite3.connect(str(Path(hass.config.path(DB_DIR_NAME, DB_FILE_NAME))))
    assert conn.execute("SELECT COUNT(*) FROM points").fetchone()[0] == 0
    conn.close()


async def test_purge_service_unknown_entity_errors(hass):
    await setup_entry(hass)
    with pytest.raises(HomeAssistantError, match="No archived"):
        await hass.services.async_call(
            DOMAIN, SERVICE_PURGE, {CONF_ENTITY_ID: "device_tracker.other"}, blocking=True
        )


async def test_purge_service_without_store_errors(hass):
    entry = await setup_entry(hass)
    assert await hass.config_entries.async_unload(entry.entry_id)
    await hass.async_block_till_done()

    with pytest.raises(HomeAssistantError, match="not available"):
        await hass.services.async_call(
            DOMAIN, SERVICE_PURGE, {CONF_ENTITY_ID: "device_tracker.phone"}, blocking=True
        )


async def test_purge_service_wipes_live_entry_history(hass):
    await setup_entry(hass)
    hass.states.async_set("device_tracker.phone", "not_home", TRACKER_ATTRS)
    hass.states.async_set("sensor.places_phone", "Starbucks", {"place_name": "Starbucks"})
    await hass.data[DOMAIN]["store"].async_flush()

    conn = sqlite3.connect(str(Path(hass.config.path(DB_DIR_NAME, DB_FILE_NAME))))
    assert conn.execute("SELECT COUNT(*) FROM points").fetchone()[0] == 1
    conn.close()

    await hass.services.async_call(
        DOMAIN, SERVICE_PURGE, {CONF_ENTITY_ID: "device_tracker.phone"}, blocking=True
    )
    await hass.async_block_till_done()

    conn = sqlite3.connect(str(Path(hass.config.path(DB_DIR_NAME, DB_FILE_NAME))))
    assert conn.execute("SELECT COUNT(*) FROM points").fetchone()[0] == 0
    assert conn.execute("SELECT COUNT(*) FROM entity_states").fetchone()[0] == 0
    assert conn.execute("SELECT COUNT(*) FROM trackers").fetchone()[0] == 1
    conn.close()
    assert DOMAIN in hass.data and "store" in hass.data[DOMAIN]


async def test_purge_with_mirror_entity_maps_to_source(hass):
    phone_entry = await setup_entry(hass)
    mirror_entity_id = mirror_entity_for(hass, phone_entry)
    assert mirror_entity_id is not None

    tablet_entry = MockConfigEntry(
        domain=DOMAIN,
        data={
            CONF_ENTITY_ID: "device_tracker.tablet",
            CONF_PLACES_ENTITY: None,
            CONF_ACTIVITY_ENTITY: None,
            CONF_ACCURACY_THRESHOLD: 100,
        },
        title="GPS Timeline — Tablet",
    )
    tablet_entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(tablet_entry.entry_id)
    await hass.async_block_till_done()

    hass.states.async_set("device_tracker.phone", "not_home", TRACKER_ATTRS)
    hass.states.async_set("sensor.places_phone", "Starbucks", {"place_name": "Starbucks"})
    hass.states.async_set(
        "device_tracker.tablet",
        "home",
        {**TRACKER_ATTRS, "latitude": 51.0, "longitude": 9.0},
    )
    store = hass.data[DOMAIN]["store"]
    await store.async_flush()

    tablet_tracker_id = tracker_id_for(hass, "device_tracker.tablet")
    assert tablet_tracker_id is not None
    assert tracker_id_for(hass, mirror_entity_id) is None

    await hass.services.async_call(
        DOMAIN, SERVICE_PURGE, {CONF_ENTITY_ID: mirror_entity_id}, blocking=True
    )
    await hass.async_block_till_done()

    phone_tracker_id = tracker_id_for(hass, "device_tracker.phone")
    assert phone_tracker_id is not None
    assert tracker_id_for(hass, "device_tracker.tablet") == tablet_tracker_id

    conn = sqlite3.connect(str(Path(hass.config.path(DB_DIR_NAME, DB_FILE_NAME))))
    assert (
        conn.execute(
            "SELECT COUNT(*) FROM points WHERE tracker_id = ?", (phone_tracker_id,)
        ).fetchone()[0]
        == 0
    )
    assert (
        conn.execute(
            "SELECT COUNT(*) FROM entity_states WHERE tracker_id = ?", (phone_tracker_id,)
        ).fetchone()[0]
        == 0
    )
    assert (
        conn.execute(
            "SELECT COUNT(*) FROM points WHERE tracker_id = ?", (tablet_tracker_id,)
        ).fetchone()[0]
        == 1
    )
    conn.close()


async def test_purge_service_clears_stale_adoption_provenance(hass):
    """A live entry adopted from an orphan: purging drops the stale attach id."""
    entry = await setup_entry(hass)
    hass.states.async_set("device_tracker.phone", "not_home", TRACKER_ATTRS)
    await hass.data[DOMAIN]["store"].async_flush()
    orphan_id = tracker_id_for(hass, "device_tracker.phone")

    await hass.config_entries.async_remove(entry.entry_id)
    await hass.async_block_till_done()

    adopted = MockConfigEntry(
        domain=DOMAIN,
        data={
            CONF_ENTITY_ID: "device_tracker.phone_new",
            CONF_PLACES_ENTITY: None,
            CONF_ACTIVITY_ENTITY: None,
            CONF_ACCURACY_THRESHOLD: 100,
            CONF_ATTACH_TRACKER_ID: orphan_id,
        },
        title="GPS Timeline — Phone",
    )
    adopted.add_to_hass(hass)
    assert await hass.config_entries.async_setup(adopted.entry_id)
    await hass.async_block_till_done()
    assert CONF_ATTACH_TRACKER_ID in adopted.data

    hass.states.async_set(
        "device_tracker.phone_new",
        "home",
        {**TRACKER_ATTRS, "latitude": 52.0, "longitude": 10.0},
    )
    await hass.data[DOMAIN]["store"].async_flush()

    await hass.services.async_call(
        DOMAIN, SERVICE_PURGE, {CONF_ENTITY_ID: "device_tracker.phone_new"}, blocking=True
    )
    await hass.async_block_till_done()

    assert CONF_ATTACH_TRACKER_ID not in adopted.data
    conn = sqlite3.connect(str(Path(hass.config.path(DB_DIR_NAME, DB_FILE_NAME))))
    assert conn.execute("SELECT COUNT(*) FROM points").fetchone()[0] == 0
    assert conn.execute("SELECT COUNT(*) FROM trackers").fetchone()[0] == 1
    conn.close()
    assert DOMAIN in hass.data and "store" in hass.data[DOMAIN]
