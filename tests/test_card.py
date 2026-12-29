import json
from pathlib import Path

from homeassistant.components.lovelace import LovelaceData
from homeassistant.components.lovelace.const import (
    LOVELACE_DATA,
    MODE_STORAGE,
    MODE_YAML,
)
from homeassistant.components.lovelace.dashboard import LovelaceStorage
from homeassistant.components.lovelace.resources import (
    ResourceStorageCollection,
    ResourceYAMLCollection,
)

from custom_components.gps_timeline.card import (
    CARD_FILENAME,
    CARD_URL,
    CARD_URL_BASE,
)
from tests.test_init import setup_entry

CARD_VERSION = json.loads(
    (Path(__file__).parents[1] / "custom_components/gps_timeline/manifest.json").read_text()
)["version"]


def install_lovelace(hass, resource_mode, resources):
    hass.data[LOVELACE_DATA] = LovelaceData(
        resource_mode=resource_mode,
        dashboards={},
        resources=resources,
        yaml_dashboards={},
    )


async def test_card_is_served_from_integration(hass, hass_client_no_auth):
    await setup_entry(hass)
    client = await hass_client_no_auth()
    response = await client.get(f"{CARD_URL_BASE}/{CARD_FILENAME}")

    assert response.status == 200
    assert "customElements.define" in await response.text()


async def test_card_resource_registered_once_in_storage_mode(hass):
    resources = ResourceStorageCollection(hass, LovelaceStorage(hass, None))
    install_lovelace(hass, MODE_STORAGE, resources)

    await setup_entry(hass, entity_id="device_tracker.phone")
    await setup_entry(hass, entity_id="device_tracker.tablet")

    items = resources.async_items()
    assert items == [
        {
            "id": items[0]["id"],
            "type": "module",
            "url": f"{CARD_URL}?v={CARD_VERSION}",
        }
    ]


async def test_card_resource_updated_for_new_version(hass):
    resources = ResourceStorageCollection(hass, LovelaceStorage(hass, None))
    await resources.async_create_item({"res_type": "module", "url": f"{CARD_URL}?v=0.0.0"})
    install_lovelace(hass, MODE_STORAGE, resources)

    await setup_entry(hass)

    items = resources.async_items()
    assert len(items) == 1
    assert items[0]["type"] == "module"
    assert items[0]["url"] == f"{CARD_URL}?v={CARD_VERSION}"


async def test_card_resource_not_modified_in_yaml_mode(hass, caplog):
    resources = ResourceYAMLCollection([])
    install_lovelace(hass, MODE_YAML, resources)

    await setup_entry(hass)

    assert resources.async_items() == []
    assert f"{CARD_URL}?v={CARD_VERSION}" in caplog.text
