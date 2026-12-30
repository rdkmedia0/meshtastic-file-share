# SPDX-FileCopyrightText: 2026 Meshtastic File Share contributors
#
# SPDX-License-Identifier: MIT

"""The commands of the Mesh Chat panel for files."""

from __future__ import annotations

import base64
import binascii
from typing import TYPE_CHECKING, Any

import voluptuous as vol
from homeassistant.components import websocket_api
from homeassistant.core import callback
from homeassistant.util.hass_dict import HassKey

from .const import DATA_INPUT_MAX_LENGTH, DOMAIN, MIME_INPUT_MAX_LENGTH, NAME_INPUT_MAX_LENGTH
from .transfer import DATA_TRANSFERS, FileTransfers

if TYPE_CHECKING:
    from homeassistant.auth.models import User
    from homeassistant.core import HomeAssistant

DATA_REGISTERED: HassKey[bool] = HassKey(f"{DOMAIN}_websocket")


@callback
def async_register_websocket_commands(hass: HomeAssistant) -> None:
    if hass.data.get(DATA_REGISTERED):
        return
    hass.data[DATA_REGISTERED] = True
    for command in (websocket_gateways, websocket_send, websocket_cancel, websocket_resume, websocket_delete):
        websocket_api.async_register_command(hass, command)


def _for_user(hass: HomeAssistant, user: User) -> dict[str, FileTransfers]:
    """Return the gateways whose chat the user may use."""
    return {
        entry_id: transfers
        for entry_id, transfers in hass.data.get(DATA_TRANSFERS, {}).items()
        if user.is_admin or not transfers.chat.requires_admin
    }


def _get(hass: HomeAssistant, connection: websocket_api.ActiveConnection, msg: dict[str, Any]) -> FileTransfers | None:
    transfers = _for_user(hass, connection.user).get(msg["entry_id"])
    if transfers is None:
        connection.send_error(msg["id"], websocket_api.ERR_NOT_FOUND, "File sharing is not available for this gateway")
    return transfers


@websocket_api.websocket_command({vol.Required("type"): f"{DOMAIN}/gateways"})
@websocket_api.async_response
async def websocket_gateways(
    hass: HomeAssistant, connection: websocket_api.ActiveConnection, msg: dict[str, Any]
) -> None:
    """Tell the panel which gateways send files, and with which limits."""
    gateways = _for_user(hass, connection.user)
    connection.send_result(msg["id"], {entry_id: await files.async_info() for entry_id, files in gateways.items()})


@websocket_api.websocket_command(
    {
        vol.Required("type"): f"{DOMAIN}/send",
        vol.Required("entry_id"): str,
        vol.Required("conversation"): str,
        vol.Required("name"): vol.All(str, vol.Length(min=1, max=NAME_INPUT_MAX_LENGTH)),
        vol.Optional("mime", default=""): vol.All(str, vol.Length(max=MIME_INPUT_MAX_LENGTH)),
        vol.Required("data"): vol.All(str, vol.Length(max=DATA_INPUT_MAX_LENGTH)),  # base64
    }
)
@websocket_api.async_response
async def websocket_send(hass: HomeAssistant, connection: websocket_api.ActiveConnection, msg: dict[str, Any]) -> None:
    if (files := _get(hass, connection, msg)) is None:
        return
    try:
        data = base64.b64decode(msg["data"], validate=True)
    except binascii.Error, ValueError:
        connection.send_error(msg["id"], websocket_api.ERR_INVALID_FORMAT, "The file data is not valid base64")
        return
    try:
        message = await files.async_send(
            msg["conversation"], data, name=msg["name"], mime=msg["mime"], user=connection.user
        )
    except vol.Invalid as e:
        connection.send_error(msg["id"], websocket_api.ERR_INVALID_FORMAT, str(e))
        return
    connection.send_result(msg["id"], message)


@websocket_api.websocket_command(
    {vol.Required("type"): f"{DOMAIN}/cancel", vol.Required("entry_id"): str, vol.Required("message_id"): str}
)
@websocket_api.async_response
async def websocket_cancel(
    hass: HomeAssistant, connection: websocket_api.ActiveConnection, msg: dict[str, Any]
) -> None:
    if (files := _get(hass, connection, msg)) is None:
        return
    try:
        await files.async_cancel(msg["message_id"])
    except vol.Invalid as e:
        connection.send_error(msg["id"], websocket_api.ERR_INVALID_FORMAT, str(e))
        return
    connection.send_result(msg["id"])


@websocket_api.websocket_command(
    {vol.Required("type"): f"{DOMAIN}/resume", vol.Required("entry_id"): str, vol.Required("message_id"): str}
)
@websocket_api.async_response
async def websocket_resume(
    hass: HomeAssistant, connection: websocket_api.ActiveConnection, msg: dict[str, Any]
) -> None:
    if (files := _get(hass, connection, msg)) is None:
        return
    try:
        await files.async_resume(msg["message_id"])
    except vol.Invalid as e:
        connection.send_error(msg["id"], websocket_api.ERR_INVALID_FORMAT, str(e))
        return
    connection.send_result(msg["id"])


@websocket_api.websocket_command(
    {
        vol.Required("type"): f"{DOMAIN}/delete",
        vol.Required("entry_id"): str,
        vol.Required("conversation"): str,
        vol.Required("message_id"): str,
    }
)
@websocket_api.require_admin
@callback
def websocket_delete(hass: HomeAssistant, connection: websocket_api.ActiveConnection, msg: dict[str, Any]) -> None:
    if (files := _get(hass, connection, msg)) is None:
        return
    if not files.chat.delete_message(msg["conversation"], msg["message_id"]):
        connection.send_error(msg["id"], websocket_api.ERR_NOT_FOUND, "The message does not exist")
        return
    connection.send_result(msg["id"])
