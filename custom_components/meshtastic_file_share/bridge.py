# SPDX-FileCopyrightText: 2026 Meshtastic File Share contributors
#
# SPDX-License-Identifier: MIT

"""
Everything this add-on needs from the Meshtastic integration, in one place.

Packets arrive through its documented ``meshtastic_api_packet`` event. It has no public way to send data on the private
app port or to add a message to the Mesh Chat history, so those two use its internals; ``check_compatible`` looks for
them at every start, so that a change there ends in a clear message instead of a half working transfer.
"""

from __future__ import annotations

import asyncio
import base64
import binascii
import logging
from typing import TYPE_CHECKING, Any

from homeassistant.config_entries import ConfigEntryState
from homeassistant.core import callback
from homeassistant.helpers import device_registry as dr
from homeassistant.helpers import entity_registry as er
from homeassistant.helpers.dispatcher import async_dispatcher_connect, async_dispatcher_send

from .const import MESHTASTIC_DOMAIN
from .protocol import FILE_TRANSFER_PORT

if TYPE_CHECKING:
    from collections.abc import Callable, Coroutine, Mapping

    from homeassistant.config_entries import ConfigEntry
    from homeassistant.core import CALLBACK_TYPE, Event, HomeAssistant

_LOGGER = logging.getLogger(__name__)

DATA_CHAT = "meshtastic_chat"
SIGNAL_CHAT_UPDATE = "meshtastic_chat_update"
EVENT_PACKET = "meshtastic_api_packet"
FILE_TRANSFER_PORT_NAME = "PRIVATE_APP"
MESSAGE_KIND_FILE = "file"

_CHAT_ATTRIBUTES = (
    "_append",
    "_conversations",
    "_find_message",
    "_log_sent_message",
    "_node_names",
    "_publish",
    "gateway_id",
    "requires_admin",
)
_CLIENT_ATTRIBUTES = ("_interface", "async_get_node_local_config", "get_node_info")


class GatewaySendError(Exception):
    """The gateway did not take a packet."""


class GatewayConnectionError(GatewaySendError):
    """The connection to the radio dropped; the Meshtastic integration reconnects by itself."""


class NotReadyError(Exception):
    """The gateway or its Mesh Chat is not running (yet)."""


class IncompatibleError(Exception):
    """The installed version of the Meshtastic integration cannot be used."""


class BuiltInError(Exception):
    """The installed Meshtastic integration is a test build that has file transfer built in."""


class ChatBridge:
    """The Mesh Chat and the radio of one gateway."""

    def __init__(self, hass: HomeAssistant, entry: ConfigEntry) -> None:
        self.hass = hass
        self.entry = entry
        if entry.state is not ConfigEntryState.LOADED:
            raise NotReadyError
        chat = hass.data.get(DATA_CHAT, {}).get(entry.entry_id)
        if chat is None:
            raise NotReadyError
        self._chat = chat
        self.check_compatible()

    def check_compatible(self) -> None:
        if hasattr(self._chat, "files"):
            raise BuiltInError
        client = self._client
        missing = [f"chat.{name}" for name in _CHAT_ATTRIBUTES if not hasattr(self._chat, name)]
        missing += [f"client.{name}" for name in _CLIENT_ATTRIBUTES if not hasattr(client, name)]
        interface = getattr(client, "_interface", None)
        if not hasattr(getattr(interface, "_connection", None), "send_mesh_packet"):
            missing.append("connection.send_mesh_packet")
        if missing:
            raise IncompatibleError(", ".join(missing))

    def is_same_chat(self, other: ChatBridge) -> bool:
        """Tell whether the gateway still runs the same Mesh Chat; a reload makes a new one."""
        return self._chat is other._chat

    @property
    def _client(self) -> Any:
        return self.entry.runtime_data.client

    # --- the chat ------------------------------------------------------------------------------------------------

    @property
    def gateway_id(self) -> int | None:
        return self._chat.gateway_id

    @property
    def requires_admin(self) -> bool:
        return self._chat.requires_admin

    @staticmethod
    def node_conversation(node_id: int) -> str:
        return f"node:{node_id}"

    @staticmethod
    def conversation_node(conversation: str) -> int | None:
        """Return the node of a direct message conversation, None for a channel."""
        kind, _, number = conversation.partition(":")
        return int(number) if kind == "node" and number.isdecimal() else None

    def node_names(self, node_id: int) -> tuple[str, str, str]:
        return self._chat._node_names(node_id)  # noqa: SLF001

    def add_message(self, conversation: str, message: dict[str, Any]) -> None:
        self._chat._append(conversation, message)  # noqa: SLF001

    def publish_update(self, conversation: str, message: dict[str, Any]) -> None:
        self._chat._publish("update", conversation, message)  # noqa: SLF001

    def find_message(self, conversation: str, message_id: str) -> dict[str, Any] | None:
        return self._chat._find_message(conversation, message_id=message_id)  # noqa: SLF001

    def file_messages(self) -> list[dict[str, Any]]:
        return [
            message
            for messages in self._chat._conversations.values()  # noqa: SLF001
            for message in messages
            if message.get("kind") == MESSAGE_KIND_FILE
        ]

    def delete_message(self, conversation: str, message_id: str) -> bool:
        """Remove one message from the stored history."""
        messages = self._chat._conversations.get(conversation, [])  # noqa: SLF001
        for index, message in enumerate(messages):
            if message["id"] == message_id:
                del messages[index]
                self._chat._publish("deleted", conversation, message)  # noqa: SLF001
                return True
        return False

    @callback
    def refresh_panels(self) -> None:
        """Let open panels load the gateways again, and with them whether files can be sent."""
        if self.entry.state is ConfigEntryState.LOADED:
            if hasattr(self._chat, "publish_gateway"):
                self._chat.publish_gateway()
            else:  # Meshtastic 0.10.1; the script in the panel acts on it
                async_dispatcher_send(
                    self.hass, SIGNAL_CHAT_UPDATE, {"entry_id": self.entry.entry_id, "kind": "gateway"}
                )

    @callback
    def on_history_change(self, listener: Callable[[], None]) -> CALLBACK_TYPE:
        """Call ``listener`` when messages may have left the history: it is full, or was cleared."""

        @callback
        def _updated(update: Mapping[str, Any]) -> None:
            if update["entry_id"] == self.entry.entry_id and update["kind"] in ("message", "cleared", "deleted"):
                listener()

        return async_dispatcher_connect(self.hass, SIGNAL_CHAT_UPDATE, _updated)

    def log_file(self, message: dict[str, Any], node: int) -> None:
        """Record a transferred file in the logbook, next to the direct messages."""
        try:
            if message["direction"] == "out":
                self._chat._log_sent_message(message, node, None)  # noqa: SLF001
            else:
                self._log_received(message, node)
        except Exception:
            _LOGGER.warning("Could not record a file in the logbook", exc_info=True)

    def _log_received(self, message: dict[str, Any], sender: int) -> None:
        from custom_components.meshtastic.const import EVENT_MESHTASTIC_DOMAIN_MESSAGE_LOG  # noqa: PLC0415
        from custom_components.meshtastic.entity import GatewayDirectMessageEntity  # noqa: PLC0415

        if (gateway_id := self.gateway_id) is None:
            return
        unique_id = GatewayDirectMessageEntity.build_unique_id(self.entry.entry_id, gateway_id)
        entity_id = er.async_get(self.hass).async_get_entity_id(MESHTASTIC_DOMAIN, MESHTASTIC_DOMAIN, unique_id)
        if entity_id is None:
            return
        long_name, short_name, user_id = self.node_names(sender)
        device = dr.async_get(self.hass).async_get_device_by_identifier(
            (MESHTASTIC_DOMAIN, str(gateway_id)), self.entry.entry_id
        )
        self.hass.bus.async_fire(
            event_type=EVENT_MESHTASTIC_DOMAIN_MESSAGE_LOG,
            event_data={
                "entity_id": entity_id,
                "device_id": device.id if device else None,
                "from_name": f"{long_name} ({user_id})",
                "from_id": user_id,
                "from_short_name": short_name,
                "from_long_name": long_name,
                "pki": True,
                "message": message["text"],
            },
        )

    # --- the radio -----------------------------------------------------------------------------------------------

    async def lora_config(self) -> Mapping[str, Any]:
        return (await self._client.async_get_node_local_config()).get("lora", {})

    def _node_data(self, node_id: int) -> Mapping[str, Any]:
        coordinator = getattr(self.entry.runtime_data, "coordinator", None)
        return (getattr(coordinator, "data", None) or {}).get(node_id) or {}

    def hops_away(self, node_id: int) -> int:
        hops = self._node_data(node_id).get("hopsAway")
        return hops if isinstance(hops, int) else 0

    def channel_utilization(self) -> float | None:
        if self.gateway_id is None:
            return None
        value = self._node_data(self.gateway_id).get("deviceMetrics", {}).get("channelUtilization")
        return float(value) if value is not None else None

    @callback
    def listen(self, listener: Callable[[int, int, bytes], Coroutine[Any, Any, None]]) -> CALLBACK_TYPE:
        """Call ``listener`` with the sender, the recipient and the payload of every private app packet."""

        @callback
        def _is_ours(event_data: Mapping[str, Any]) -> bool:
            decoded = (event_data.get("data") or {}).get("decoded") or {}
            return (
                event_data.get("config_entry_id") == self.entry.entry_id
                and decoded.get("portnum") == FILE_TRANSFER_PORT_NAME
            )

        @callback
        def _received(event: Event) -> None:
            packet = event.data["data"]
            try:
                payload = base64.b64decode(packet["decoded"].get("payload", ""), validate=True)
            except binascii.Error, ValueError:
                return
            if "from" in packet and "to" in packet:
                self.hass.async_create_task(listener(packet["from"], packet["to"], payload), eager_start=True)

        return self.hass.bus.async_listen(EVENT_PACKET, _received, event_filter=_is_ours)

    async def send_data(self, payload: bytes, node_id: int, *, ack_timeout: float) -> str | None:
        """
        Send a private app packet to a node and wait for the routing acknowledgement.

        Returns the name of the routing error, "NONE" for success, or None when nothing arrived in time.
        """
        from custom_components.meshtastic.aiomeshtastic.connection.errors import (  # noqa: PLC0415
            ClientApiConnectionError,
        )
        from custom_components.meshtastic.aiomeshtastic.protobuf import mesh_pb2  # noqa: PLC0415

        try:
            async with asyncio.timeout(ack_timeout):
                interface = self._client._interface  # noqa: SLF001
                # after a reconnect: until it is certain that this is still the same radio (not in Meshtastic 0.10.1)
                if hasattr(interface, "_hold_outgoing_write"):
                    await interface._hold_outgoing_write()  # noqa: SLF001
                answer = await interface._connection.send_mesh_packet(  # noqa: SLF001
                    node_id,
                    payload,
                    FILE_TRANSFER_PORT,
                    mesh_pb2.MeshPacket.Priority.RELIABLE,
                    from_node=self.gateway_id,
                    ack=True,  # the firmware then fills in the hop limit of the radio
                )
        except TimeoutError:
            return None
        except ClientApiConnectionError as e:
            raise GatewayConnectionError(str(e) or "Not connected to the radio") from e
        except Exception as e:
            raise GatewaySendError(str(e)) from e
        if answer is None:
            return None
        if isinstance(answer.app_payload, mesh_pb2.Routing):
            return mesh_pb2.Routing.Error.Name(answer.app_payload.error_reason)
        return "NONE"


def routing_hint(error: str) -> str | None:
    """Explain a routing error in the words of the Meshtastic integration."""
    try:
        from custom_components.meshtastic.aiomeshtastic.errors import ROUTING_ERROR_HINTS  # noqa: PLC0415
    except ImportError:
        return None
    return ROUTING_ERROR_HINTS.get(error)
