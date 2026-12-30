# SPDX-FileCopyrightText: 2026 Meshtastic File Share contributors
#
# SPDX-License-Identifier: MIT

from __future__ import annotations

from typing import TYPE_CHECKING, Any

import voluptuous as vol
from homeassistant.config_entries import ConfigFlow, OptionsFlow
from homeassistant.core import callback
from homeassistant.helpers import selector

from .const import (
    BUSY_RANGE,
    CONF_BUSY,
    CONF_GATEWAY_ENTRY_ID,
    CONF_IMAGE_PX,
    CONF_MAX_KB,
    CONF_STORAGE_MB,
    CONF_WINDOW,
    DEFAULT_BUSY,
    DEFAULT_IMAGE_PX,
    DEFAULT_MAX_KB,
    DEFAULT_STORAGE_MB,
    DEFAULT_WINDOW,
    DOMAIN,
    IMAGE_PX_CHOICES,
    MAX_KB_RANGE,
    MESHTASTIC_DOMAIN,
    STORAGE_MB_RANGE,
    WINDOW_RANGE,
)

if TYPE_CHECKING:
    from collections.abc import Mapping

    from homeassistant.config_entries import ConfigEntry, ConfigFlowResult

OPTION_KEYS = (CONF_MAX_KB, CONF_IMAGE_PX, CONF_WINDOW, CONF_BUSY, CONF_STORAGE_MB)


def _whole_number(limits: tuple[int, int]) -> vol.All:
    return vol.All(vol.Coerce(int), vol.Range(min=limits[0], max=limits[1]))


def _options_schema(options: Mapping[str, Any]) -> dict[Any, Any]:
    return {
        vol.Required(CONF_MAX_KB, default=options.get(CONF_MAX_KB, DEFAULT_MAX_KB)): _whole_number(MAX_KB_RANGE),
        vol.Required(CONF_IMAGE_PX, default=str(options.get(CONF_IMAGE_PX, DEFAULT_IMAGE_PX))): selector.SelectSelector(
            selector.SelectSelectorConfig(
                options=[selector.SelectOptionDict(value=str(px), label=f"{px} px") for px in IMAGE_PX_CHOICES],
                mode=selector.SelectSelectorMode.DROPDOWN,
            )
        ),
        vol.Required(CONF_WINDOW, default=options.get(CONF_WINDOW, DEFAULT_WINDOW)): _whole_number(WINDOW_RANGE),
        vol.Required(CONF_BUSY, default=options.get(CONF_BUSY, DEFAULT_BUSY)): _whole_number(BUSY_RANGE),
        vol.Required(CONF_STORAGE_MB, default=options.get(CONF_STORAGE_MB, DEFAULT_STORAGE_MB)): _whole_number(
            STORAGE_MB_RANGE
        ),
    }


class FileShareConfigFlow(ConfigFlow, domain=DOMAIN):
    VERSION = 1

    def __init__(self) -> None:
        self._gateway: ConfigEntry | None = None

    async def async_step_user(self, user_input: dict[str, Any] | None = None) -> ConfigFlowResult:
        configured = {entry.data[CONF_GATEWAY_ENTRY_ID] for entry in self._async_current_entries()}
        gateways = self.hass.config_entries.async_entries(MESHTASTIC_DOMAIN)
        if not gateways:
            return self.async_abort(reason="no_gateway")
        free = {entry.entry_id: entry.title for entry in gateways if entry.entry_id not in configured}
        if not free:
            return self.async_abort(reason="already_configured")
        if user_input is not None:
            self._gateway = self.hass.config_entries.async_get_known_entry(user_input[CONF_GATEWAY_ENTRY_ID])
            await self.async_set_unique_id(self._gateway.entry_id)
            self._abort_if_unique_id_configured()
            return await self.async_step_options()
        gateway = selector.SelectSelector(
            selector.SelectSelectorConfig(
                options=[selector.SelectOptionDict(value=entry_id, label=title) for entry_id, title in free.items()],
                mode=selector.SelectSelectorMode.DROPDOWN,
            )
        )
        default = next(iter(free)) if len(free) == 1 else vol.UNDEFINED
        return self.async_show_form(
            step_id="user",
            data_schema=vol.Schema({vol.Required(CONF_GATEWAY_ENTRY_ID, default=default): gateway}),
        )

    async def async_step_options(self, user_input: dict[str, Any] | None = None) -> ConfigFlowResult:
        assert self._gateway is not None  # noqa: S101
        if user_input is not None:
            return self.async_create_entry(
                title=self._gateway.title, data={CONF_GATEWAY_ENTRY_ID: self._gateway.entry_id}, options=user_input
            )
        # the test builds of Mesh Chat that had file transfer built in kept these settings under the same names
        chat = self._gateway.options.get("chat", {})
        known = {key: chat[key] for key in OPTION_KEYS if key in chat}
        return self.async_show_form(step_id="options", data_schema=vol.Schema(_options_schema(known)))

    @staticmethod
    @callback
    def async_get_options_flow(config_entry: ConfigEntry) -> OptionsFlow:  # noqa: ARG004
        return FileShareOptionsFlow()


class FileShareOptionsFlow(OptionsFlow):
    async def async_step_init(self, user_input: dict[str, Any] | None = None) -> ConfigFlowResult:
        if user_input is not None:
            return self.async_create_entry(data=user_input)
        return self.async_show_form(step_id="init", data_schema=vol.Schema(_options_schema(self.config_entry.options)))
