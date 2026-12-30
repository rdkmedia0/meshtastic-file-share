# SPDX-FileCopyrightText: 2026 Meshtastic File Share contributors
#
# SPDX-License-Identifier: MIT

"""Send small files between Mesh Chat gateways, as an add-on to the Meshtastic integration."""

from __future__ import annotations

from typing import TYPE_CHECKING

from homeassistant.config_entries import ConfigEntry
from homeassistant.core import callback
from homeassistant.exceptions import ConfigEntryError, ConfigEntryNotReady

from .bridge import BuiltInError, ChatBridge, IncompatibleError, NotReadyError
from .const import CONF_GATEWAY_ENTRY_ID, DOMAIN
from .frontend import async_register_frontend, async_unregister_frontend
from .transfer import DATA_TRANSFERS, FileTransfers
from .websocket import async_register_websocket_commands

if TYPE_CHECKING:
    from homeassistant.core import HomeAssistant

type FileShareConfigEntry = ConfigEntry[FileTransfers]


async def async_setup_entry(hass: HomeAssistant, entry: FileShareConfigEntry) -> bool:
    gateway_id = entry.data[CONF_GATEWAY_ENTRY_ID]
    if (gateway := hass.config_entries.async_get_entry(gateway_id)) is None:
        raise ConfigEntryError(translation_domain=DOMAIN, translation_key="gateway_removed")
    try:
        chat = ChatBridge(hass, gateway)
    except NotReadyError as e:
        raise ConfigEntryNotReady(translation_domain=DOMAIN, translation_key="chat_not_running") from e
    except BuiltInError as e:
        raise ConfigEntryError(translation_domain=DOMAIN, translation_key="built_in") from e
    except IncompatibleError as e:
        raise ConfigEntryError(
            translation_domain=DOMAIN, translation_key="incompatible", translation_placeholders={"missing": str(e)}
        ) from e

    transfers = FileTransfers(hass, entry, chat)
    await transfers.async_setup()
    entry.runtime_data = transfers
    hass.data.setdefault(DATA_TRANSFERS, {})[gateway_id] = transfers
    async_register_websocket_commands(hass)
    await async_register_frontend(hass)
    chat.refresh_panels()

    @callback
    def _gateway_changed() -> None:
        # the chat and the connection are new after a reload of the gateway: start again with those, or wait for them
        hass.config_entries.async_schedule_reload(entry.entry_id)

    entry.async_on_unload(gateway.async_on_state_change(_gateway_changed))
    entry.async_on_unload(entry.add_update_listener(_async_options_changed))
    return True


async def async_unload_entry(hass: HomeAssistant, entry: FileShareConfigEntry) -> bool:
    transfers = hass.data[DATA_TRANSFERS]
    transfers.pop(entry.data[CONF_GATEWAY_ENTRY_ID], None)
    await entry.runtime_data.async_unload()
    entry.runtime_data.chat.refresh_panels()
    if not transfers:
        async_unregister_frontend(hass)
    return True


async def async_remove_entry(hass: HomeAssistant, entry: FileShareConfigEntry) -> None:
    """Delete the files once their gateway is gone; until then its chat still lists them."""
    gateway_id = entry.data[CONF_GATEWAY_ENTRY_ID]
    if hass.config_entries.async_get_entry(gateway_id) is None:
        await FileTransfers.async_remove(hass, gateway_id)


async def _async_options_changed(hass: HomeAssistant, entry: FileShareConfigEntry) -> None:
    await hass.config_entries.async_reload(entry.entry_id)
