# SPDX-FileCopyrightText: 2026 Meshtastic File Share contributors
#
# SPDX-License-Identifier: MIT

"""Send small files between Mesh Chat gateways, as an add-on to the Meshtastic integration."""

from __future__ import annotations

from typing import TYPE_CHECKING

from homeassistant.config_entries import ConfigEntry
from homeassistant.exceptions import ConfigEntryError

from .bridge import BuiltInError, IncompatibleError
from .const import DOMAIN
from .frontend import async_register_frontend, async_unregister_frontend
from .manager import GatewayManager
from .websocket import async_register_websocket_commands

if TYPE_CHECKING:
    from homeassistant.core import HomeAssistant

type FileShareConfigEntry = ConfigEntry[GatewayManager]


async def async_setup_entry(hass: HomeAssistant, entry: FileShareConfigEntry) -> bool:
    """Share files on every gateway that has Mesh Chat, now and later."""
    manager = GatewayManager(hass, entry)
    try:
        await manager.async_setup()
    except BuiltInError as e:
        raise ConfigEntryError(translation_domain=DOMAIN, translation_key="built_in") from e
    except IncompatibleError as e:
        raise ConfigEntryError(
            translation_domain=DOMAIN, translation_key="incompatible", translation_placeholders={"missing": str(e)}
        ) from e
    entry.runtime_data = manager
    async_register_websocket_commands(hass)
    await async_register_frontend(hass)
    entry.async_on_unload(entry.add_update_listener(_async_options_changed))
    return True


async def async_unload_entry(hass: HomeAssistant, entry: FileShareConfigEntry) -> bool:
    await entry.runtime_data.async_unload()
    async_unregister_frontend(hass)
    return True


async def async_migrate_entry(hass: HomeAssistant, entry: FileShareConfigEntry) -> bool:
    """Turn the entries of 0.1.0-beta.1, one for each gateway, into the one entry for all of them."""
    if entry.version > 2:  # noqa: PLR2004
        return False
    if entry.version == 1:
        others = [e for e in hass.config_entries.async_entries(DOMAIN) if e is not entry]
        if any(e.version > 1 for e in others):
            return False  # that one covers every gateway and removes this one
        for other in others:
            hass.async_create_task(hass.config_entries.async_remove(other.entry_id))
        hass.config_entries.async_update_entry(
            entry, title="Meshtastic File Share", data={}, unique_id=DOMAIN, version=2
        )
    return True


async def _async_options_changed(hass: HomeAssistant, entry: FileShareConfigEntry) -> None:
    await hass.config_entries.async_reload(entry.entry_id)
