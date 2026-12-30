# SPDX-FileCopyrightText: 2026 Meshtastic File Share contributors
#
# SPDX-License-Identifier: MIT

"""Follows the gateways of the Meshtastic integration: every one with Mesh Chat shares files."""

from __future__ import annotations

import asyncio
import logging
from typing import TYPE_CHECKING, Any

from homeassistant.config_entries import SIGNAL_CONFIG_ENTRY_CHANGED, ConfigEntryChange
from homeassistant.core import callback
from homeassistant.helpers.dispatcher import async_dispatcher_connect

from .bridge import SIGNAL_CHAT_UPDATE, BuiltInError, ChatBridge, IncompatibleError, NotReadyError
from .const import MESHTASTIC_DOMAIN
from .transfer import DATA_TRANSFERS, FileTransfers

if TYPE_CHECKING:
    from collections.abc import Mapping

    from homeassistant.config_entries import ConfigEntry
    from homeassistant.core import CALLBACK_TYPE, HomeAssistant

_LOGGER = logging.getLogger(__name__)


class GatewayManager:
    """Starts and stops the file transfers of the gateways as their Mesh Chat comes and goes."""

    def __init__(self, hass: HomeAssistant, entry: ConfigEntry) -> None:
        self.hass = hass
        self.entry = entry
        self.transfers: dict[str, FileTransfers] = {}  # by the entry id of the gateway
        self._lock = asyncio.Lock()
        self._unsubscribe: list[CALLBACK_TYPE] = []
        self._tasks: set[asyncio.Task[None]] = set()

    async def async_setup(self) -> None:
        """Start the gateways that are ready; raises if this Meshtastic integration cannot be used."""
        gateways = self.hass.config_entries.async_entries(MESHTASTIC_DOMAIN)
        for gateway in gateways:
            self._chat_of(gateway)
        self.hass.data[DATA_TRANSFERS] = self.transfers
        self._unsubscribe = [
            async_dispatcher_connect(self.hass, SIGNAL_CONFIG_ENTRY_CHANGED, self._entry_changed),
            # Mesh Chat announces a gateway when it starts, which can be without a change of the entry
            async_dispatcher_connect(self.hass, SIGNAL_CHAT_UPDATE, self._chat_changed),
        ]
        for gateway in gateways:
            await self._async_follow(gateway)

    async def async_unload(self) -> None:
        while self._unsubscribe:
            self._unsubscribe.pop()()
        if self._tasks:
            await asyncio.gather(*self._tasks, return_exceptions=True)
        async with self._lock:
            for gateway_id in list(self.transfers):
                await self._async_stop(gateway_id)

    def _chat_of(self, gateway: ConfigEntry) -> ChatBridge | None:
        try:
            return ChatBridge(self.hass, gateway)
        except NotReadyError:
            return None

    @callback
    def _entry_changed(self, change: ConfigEntryChange, gateway: ConfigEntry) -> None:
        if gateway.domain == MESHTASTIC_DOMAIN:
            self._schedule(gateway, removed=change is ConfigEntryChange.REMOVED)

    @callback
    def _chat_changed(self, update: Mapping[str, Any]) -> None:
        if update.get("kind") != "gateway":
            return
        if (gateway := self.hass.config_entries.async_get_entry(update["entry_id"])) is not None:
            self._schedule(gateway)

    @callback
    def _schedule(self, gateway: ConfigEntry, *, removed: bool = False) -> None:
        task = self.hass.async_create_task(self._async_follow(gateway, removed=removed), eager_start=False)
        self._tasks.add(task)
        task.add_done_callback(self._tasks.discard)

    async def _async_follow(self, gateway: ConfigEntry, *, removed: bool = False) -> None:
        """Bring the file transfers of a gateway in line with its Mesh Chat."""
        gateway_id = gateway.entry_id
        async with self._lock:
            try:
                chat = None if removed else self._chat_of(gateway)
            except BuiltInError, IncompatibleError:
                await self._async_stop(gateway_id)
                # setting up again tells the user what is wrong
                self.hass.config_entries.async_schedule_reload(self.entry.entry_id)
                return
            running = self.transfers.get(gateway_id)
            if running is not None and (chat is None or not running.chat.is_same_chat(chat)):
                await self._async_stop(gateway_id)
                running = None
            if removed:
                await FileTransfers.async_remove(self.hass, gateway_id)
            elif chat is not None and running is None:
                transfers = FileTransfers(self.hass, self.entry, chat)
                try:
                    await transfers.async_setup()
                except Exception:
                    # the other gateways go on
                    _LOGGER.exception("Could not start sharing files on %s", gateway.title)
                    await transfers.async_unload(save=False)  # keep what is stored
                    return
                self.transfers[gateway_id] = transfers
                chat.refresh_panels()

    async def _async_stop(self, gateway_id: str) -> None:
        if (transfers := self.transfers.pop(gateway_id, None)) is not None:
            await transfers.async_unload()
            transfers.chat.refresh_panels()
