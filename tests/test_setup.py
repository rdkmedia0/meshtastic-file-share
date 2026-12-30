# SPDX-FileCopyrightText: 2026 Meshtastic File Share contributors
#
# SPDX-License-Identifier: MIT

"""Setting the add-on up next to the Meshtastic integration, and what it does when that is missing or changes."""

from __future__ import annotations

import asyncio
import json
from pathlib import Path
from types import SimpleNamespace
from typing import TYPE_CHECKING, Any

import pytest
from custom_components.meshtastic.aiomeshtastic.connection import ClientApiConnection
from custom_components.meshtastic.aiomeshtastic.connection.errors import ClientApiNotConnectedError
from custom_components.meshtastic.aiomeshtastic.interface import MeshInterface
from custom_components.meshtastic.aiomeshtastic.protobuf import mesh_pb2, portnums_pb2
from homeassistant.components.frontend import DATA_EXTRA_MODULE_URL
from homeassistant.config_entries import ConfigEntryState
from homeassistant.data_entry_flow import FlowResultType
from pytest_homeassistant.common import MockConfigEntry

from custom_components.meshtastic_file_share import frontend
from custom_components.meshtastic_file_share.bridge import (
    ChatBridge,
    GatewayConnectionError,
    routing_hint,
)
from custom_components.meshtastic_file_share.const import CONF_GATEWAY_ENTRY_ID, DOMAIN
from custom_components.meshtastic_file_share.transfer import FileStatus, FileTransfers

from .test_transfer import A_TO_B, ANNA, B_TO_A, GATEWAY, NOTE, PHOTO, _start, _two_gateways, _wait_status, mesh, until

if TYPE_CHECKING:
    from homeassistant.core import HomeAssistant
    from pytest_homeassistant.typing import WebSocketGenerator

    from .test_transfer import FakeMesh

__all__ = ["mesh"]

DEFAULTS = {
    "files_max_kb": 32,
    "files_image_px": "320",
    "files_window": 1,
    "files_busy_percent": 25,
    "files_storage_mb": 50,
}


async def test_config_flow(hass: HomeAssistant, mesh: FakeMesh) -> None:  # noqa: ARG001
    result = await hass.config_entries.flow.async_init(DOMAIN, context={"source": "user"})
    assert (result["type"], result["reason"]) == (FlowResultType.ABORT, "no_gateway")

    # a gateway that ran a build with file transfer built in brings its settings along
    gateway = MockConfigEntry(
        domain="meshtastic", title="Home", options={"chat": {"files_enable": True, "files_max_kb": 64, "enable": True}}
    )
    gateway.add_to_hass(hass)
    result = await hass.config_entries.flow.async_init(DOMAIN, context={"source": "user"})
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {CONF_GATEWAY_ENTRY_ID: gateway.entry_id}
    )
    assert result["step_id"] == "options"
    result = await hass.config_entries.flow.async_configure(result["flow_id"], {})
    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert (result["title"], result["data"]) == ("Home", {CONF_GATEWAY_ENTRY_ID: gateway.entry_id})
    assert result["options"] == {**DEFAULTS, "files_max_kb": 64}
    await hass.async_block_till_done()

    entry = hass.config_entries.async_entries(DOMAIN)[0]
    assert entry.state is ConfigEntryState.SETUP_RETRY  # the gateway is not loaded
    result = await hass.config_entries.flow.async_init(DOMAIN, context={"source": "user"})
    assert (result["type"], result["reason"]) == (FlowResultType.ABORT, "already_configured")

    result = await hass.config_entries.options.async_init(entry.entry_id)
    result = await hass.config_entries.options.async_configure(result["flow_id"], {**DEFAULTS, "files_image_px": "160"})
    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert entry.options["files_image_px"] == "160"
    await hass.config_entries.async_unload(entry.entry_id)


async def test_the_options_apply(hass: HomeAssistant, mesh: FakeMesh) -> None:
    a = await _start(hass, mesh, GATEWAY, "Home Gateway", **DEFAULTS, files_accept="old")
    info = await a.files.async_info()
    assert (info["max_bytes"], info["image_max_px"], info["window"]) == (32768, 320, 1)
    files = a.files
    hass.config_entries.async_update_entry(a.addon, options={**DEFAULTS, "files_max_kb": 8, "files_image_px": "640"})
    await hass.async_block_till_done()
    assert a.files is not files
    info = await a.files.async_info()
    assert (info["max_bytes"], info["image_max_px"]) == (8192, 640)


async def test_it_follows_the_gateway(hass: HomeAssistant, mesh: FakeMesh) -> None:
    a = await _start(hass, mesh, GATEWAY, "Home Gateway")
    a.entry.mock_state(hass, ConfigEntryState.NOT_LOADED)
    await hass.async_block_till_done()
    assert a.addon.state is ConfigEntryState.SETUP_RETRY
    a.entry.mock_state(hass, ConfigEntryState.LOADED)
    await hass.config_entries.async_reload(a.addon.entry_id)
    assert a.addon.state is ConfigEntryState.LOADED


async def test_mesh_chat_turned_off(hass: HomeAssistant, mesh: FakeMesh) -> None:
    a = await _start(hass, mesh, GATEWAY, "Home Gateway")
    chat = hass.data["meshtastic_chat"].pop(a.entry.entry_id)
    await hass.config_entries.async_reload(a.addon.entry_id)
    assert a.addon.state is ConfigEntryState.SETUP_RETRY
    assert a.addon.error_reason_translation_key == "chat_not_running"
    hass.data["meshtastic_chat"][a.entry.entry_id] = chat


@pytest.mark.parametrize(
    ("change", "key"),
    [
        (lambda chat: setattr(chat, "files", None), "built_in"),
        (lambda chat: delattr(chat.entry.runtime_data.client._interface, "_hold_outgoing_write"), "incompatible"),
    ],
)
async def test_an_unsuitable_meshtastic_integration_is_named(
    hass: HomeAssistant, mesh: FakeMesh, change: Any, key: str
) -> None:
    a = await _start(hass, mesh, GATEWAY, "Home Gateway")
    change(a.chat)
    await hass.config_entries.async_reload(a.addon.entry_id)
    assert a.addon.state is ConfigEntryState.SETUP_ERROR
    assert a.addon.error_reason_translation_key == key


async def test_files_are_deleted_with_their_gateway_only(hass: HomeAssistant, mesh: FakeMesh) -> None:
    a, b = await _two_gateways(hass, mesh)
    message = await a.files.async_send(A_TO_B, PHOTO, name="photo.jpg", mime="image/jpeg")
    await _wait_status(a, A_TO_B, message["id"], FileStatus.DELIVERED, FileStatus.FAILED)
    path = Path(b.file_message(B_TO_A)["file"]["path"])

    await hass.config_entries.async_remove(b.addon.entry_id)
    assert path.is_file()  # noqa: ASYNC240  (the chat still lists it, and the add-on may come back)

    await FileTransfers.async_remove(hass, b.entry.entry_id)
    assert not path.parent.exists()


async def test_a_message_that_leaves_the_history_takes_its_file_along(hass: HomeAssistant, mesh: FakeMesh) -> None:
    a, b = await _two_gateways(hass, mesh)
    message = await a.files.async_send(A_TO_B, PHOTO, name="photo.jpg", mime="image/jpeg")
    await _wait_status(a, A_TO_B, message["id"], FileStatus.DELIVERED, FileStatus.FAILED)
    path = Path(b.file_message(B_TO_A)["file"]["path"])
    b.chat._history_size = 1
    b.files.chat.add_message(B_TO_A, {**message, "id": "new", "kind": "text", "text": "hi"})
    await until(lambda: not path.is_file())


async def test_a_transfer_nobody_knows_any_more_has_failed(hass: HomeAssistant, mesh: FakeMesh) -> None:
    a, b = await _two_gateways(hass, mesh)
    mesh.hold = lambda _from, _to, payload: len(payload) > 150
    message = await a.files.async_send(A_TO_B, NOTE, name="trail.gpx")
    await until(lambda: b.file_message(B_TO_A) is not None)
    await b.stop()
    b.chat._conversations[B_TO_A][0]["status"] = "receiving"
    await a.stop()
    for gateway in (a, b):
        store = FileTransfers(hass, gateway.addon, SimpleNamespace(entry=gateway.entry))._store
        await store.async_save({"outgoing": {}, "incoming": {}})
    await a.start()
    await b.start()
    assert a.message(A_TO_B, message["id"])["status"] == "failed"
    assert b.file_message(B_TO_A)["status"] == "failed"
    assert b.file_message(B_TO_A)["file"]["error"] == "interrupted"


async def test_only_administrators_delete(
    hass: HomeAssistant, mesh: FakeMesh, hass_ws_client: WebSocketGenerator, hass_read_only_access_token: str
) -> None:
    a = await _start(hass, mesh, GATEWAY, "Home Gateway")
    ws = await hass_ws_client(hass, hass_read_only_access_token)
    request = {"entry_id": a.entry.entry_id, "conversation": A_TO_B, "message_id": "m"}
    await ws.send_json({"id": 1, "type": f"{DOMAIN}/delete", **request})
    assert (await ws.receive_json())["error"]["code"] == "unauthorized"


async def test_the_script_is_loaded_while_the_add_on_runs(hass: HomeAssistant) -> None:
    registered = []

    async def register(paths: list[Any]) -> None:
        registered.extend(paths)

    hass.http = SimpleNamespace(async_register_static_paths=register)
    hass.data[DATA_EXTRA_MODULE_URL] = urls = set()
    await frontend.async_register_frontend(hass)
    await frontend.async_register_frontend(hass)  # a second gateway
    assert [Path(p.path).is_file() for p in registered] == [True]  # noqa: ASYNC240
    assert [url.partition("?")[0] for url in urls] == ["/meshtastic_file_share/file-share.js"]
    frontend.async_unregister_frontend(hass)
    assert not urls


class _Radio(ClientApiConnection):
    """The connection of the Meshtastic integration, with a radio that answers what it is told to."""

    def __init__(self, answer: str | None) -> None:
        super().__init__()
        self.answer = answer
        self.sent: list[mesh_pb2.MeshPacket] = []
        self.connected = True
        self.incoming: asyncio.Queue[mesh_pb2.FromRadio] = asyncio.Queue()

    @property
    def is_connected(self) -> bool:
        return self.connected

    async def _connect(self) -> None: ...

    async def _disconnect(self) -> None: ...

    async def _packet_stream(self) -> Any:
        while True:
            yield await self.incoming.get()

    async def _send_packet(self, data: bytes) -> bool:
        packet = mesh_pb2.ToRadio.FromString(data).packet
        self.sent.append(packet)
        if self.answer is not None:
            answer = mesh_pb2.FromRadio()
            setattr(answer.packet, "from", packet.to)
            answer.packet.decoded.portnum = portnums_pb2.PortNum.ROUTING_APP
            answer.packet.decoded.request_id = packet.id
            routing = mesh_pb2.Routing(error_reason=mesh_pb2.Routing.Error.Value(self.answer))
            answer.packet.decoded.payload = routing.SerializeToString()
            self.incoming.put_nowait(answer)
        return True


@pytest.mark.parametrize(("answer", "result"), [("NONE", "NONE"), ("NO_CHANNEL", "NO_CHANNEL"), (None, None)])
async def test_sending_through_the_real_connection(
    hass: HomeAssistant, mesh: FakeMesh, answer: str | None, result: str | None
) -> None:
    a = await _start(hass, mesh, GATEWAY, "Home Gateway")
    radio = _Radio(answer)
    a.client._interface = MeshInterface(connection=radio)
    bridge = ChatBridge(hass, a.entry)

    assert await bridge.send_data(b"chunk", ANNA, ack_timeout=0.3) == result
    packet = radio.sent[0]
    assert (packet.to, getattr(packet, "from"), packet.want_ack) == (ANNA, GATEWAY, True)
    assert (packet.decoded.portnum, packet.decoded.payload) == (256, b"chunk")

    radio.connected = False
    with pytest.raises(GatewayConnectionError):
        await bridge.send_data(b"chunk", ANNA, ack_timeout=0.3)
    await radio._stop_on_demand_steaming_task()


def test_routing_hint() -> None:
    assert "out of range" in routing_hint("MAX_RETRANSMIT")
    assert routing_hint("SOMETHING_NEW") is None
    assert ClientApiNotConnectedError


def test_the_manifest_and_the_texts_fit() -> None:
    root = Path(frontend.__file__).parent
    manifest = json.loads((root / "manifest.json").read_text())
    texts = json.loads((root / "translations" / "en.json").read_text(encoding="utf-8"))
    assert manifest["domain"] == DOMAIN
    assert set(texts["options"]["step"]["init"]["data"]) == set(DEFAULTS)
    assert set(texts["exceptions"]) == {"gateway_removed", "chat_not_running", "built_in", "incompatible"}
