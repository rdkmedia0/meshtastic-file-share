# SPDX-FileCopyrightText: 2026 Meshtastic File Share contributors
#
# SPDX-License-Identifier: MIT

"""File transfers between two gateways in one Home Assistant, on a fake mesh that can drop and refuse packets."""

from __future__ import annotations

import asyncio
import base64
import os
from dataclasses import replace
from pathlib import Path
from types import SimpleNamespace
from typing import TYPE_CHECKING, Any
from unittest.mock import patch

import pytest
import voluptuous as vol
from custom_components.meshtastic.aiomeshtastic.connection.errors import ClientApiConnectionInterruptedError
from custom_components.meshtastic.aiomeshtastic.interface import MeshNode
from custom_components.meshtastic.aiomeshtastic.protobuf import mesh_pb2
from custom_components.meshtastic.chat import async_setup_chat, async_unload_chat
from google.protobuf.json_format import MessageToDict
from homeassistant.config_entries import ConfigEntryState
from homeassistant.setup import async_setup_component
from pytest_homeassistant.common import MockConfigEntry, async_capture_events

from custom_components.meshtastic_file_share import protocol
from custom_components.meshtastic_file_share.const import (
    DOMAIN,
    EVENT_FILE_RECEIVED,
    EVENT_FILE_SENT,
)
from custom_components.meshtastic_file_share.protocol import Data, PacketType
from custom_components.meshtastic_file_share.transfer import (
    DATA_TRANSFERS,
    FileStatus,
    Timing,
    estimate_seconds,
    safe_file_name,
)

if TYPE_CHECKING:
    from collections.abc import AsyncGenerator, Callable

    from custom_components.meshtastic.chat import MeshtasticChat
    from homeassistant.core import HomeAssistant
    from pytest_homeassistant.typing import ClientSessionGenerator, WebSocketGenerator

GATEWAY = 0x4904
ANNA = 0xA1B2C3D4
NOTE = "".join(f'<trkpt lat="{47 + i / 1000:.6f}" lon="{8 + i / 997:.6f}"/>\n' for i in range(400)).encode()
PHOTO = os.urandom(3000)
A_TO_B = f"node:{ANNA}"
B_TO_A = f"node:{GATEWAY}"

FAST = Timing(
    offer_timeout=1.0,
    routing_ack_timeout=1.0,
    per_hop=0,
    app_ack_timeout=0.5,
    done_timeout=0.5,
    link_retry_delay=0.01,
    link_retries=3,
    connection_retry_delay=0.01,
    connection_retries=3,
    ack_misses=3,
    duty_cycle_backoff=(0.01,),
    chunk_gap_factor=0,
    utilization_recheck=0.01,
    utilization_max_wait=0.05,
    receiver_ack_delay=0.05,
)

type Predicate = Callable[[int, int, bytes], bool]


class FakeMesh:
    """Two radios and the air between them."""

    def __init__(self, hass: HomeAssistant) -> None:
        self.hass = hass
        self.clients: dict[int, MeshFakeClient] = {}
        self.gateways: list[Gateway] = []
        self.addon = MockConfigEntry(domain=DOMAIN, version=2, unique_id=DOMAIN)
        self.drop_once: list[Predicate] = []  # the radio acknowledges, the other Home Assistant never sees it
        self.hold: Predicate | None = None  # like drop_once, but for as long as it is set
        self.routing: list[str | None] = []  # routing results handed to the next sends, in order
        self.log: list[tuple[int, int, bytes]] = []

    async def deliver(self, from_id: int, to_id: int, payload: bytes) -> tuple[int | None, str | None]:
        self.log.append((from_id, to_id, payload))
        if self.routing:
            result = self.routing.pop(0)
            if result != "NONE":
                return (None, None) if result is None else (to_id, result)
        for predicate in list(self.drop_once):
            if predicate(from_id, to_id, payload):
                self.drop_once.remove(predicate)
                return to_id, "NONE"
        if self.hold is not None and self.hold(from_id, to_id, payload):
            return to_id, "NONE"
        client = self.clients.get(to_id)
        if client is None:
            return to_id, "NONE"  # a radio without Mesh Chat behind it still acknowledges
        packet = mesh_pb2.MeshPacket(to=to_id, id=len(self.log))
        setattr(packet, "from", from_id)
        packet.decoded.portnum = protocol.FILE_TRANSFER_PORT
        packet.decoded.payload = payload
        # as the Meshtastic integration announces every packet
        self.hass.bus.async_fire(
            "meshtastic_api_packet",
            {"config_entry_id": client.entry_id, "node": from_id, "data": MessageToDict(packet)},
        )
        return to_id, "NONE"


class MeshFakeClient:
    """The parts of the Meshtastic integration's client that the chat and this add-on use."""

    def __init__(self, node_id: int, mesh: FakeMesh) -> None:
        self.node_id = node_id
        self.mesh = mesh
        self.entry_id: str | None = None
        self.data_sent: list[tuple[int, bytes]] = []
        self.connection_drops = 0  # sends that fail because the connection to the radio dropped
        self._interface = SimpleNamespace(_hold_outgoing_write=self._hold, _connection=self)
        mesh.clients[node_id] = self

    async def _hold(self) -> None:
        pass

    async def async_get_node_local_config(self) -> dict[str, Any]:
        return {"lora": {"modemPreset": "LONG_FAST", "hopLimit": 3}}

    async def async_get_channels(self) -> list[dict[str, Any]]:
        return []

    async def async_get_all_nodes(self) -> dict[int, dict[str, Any]]:
        return {}

    def get_node_info(self, node_id: int) -> MeshNode | None:
        name = {GATEWAY: ("4904", "Home Gateway"), ANNA: ("ANNA", "Anna Hiking")}[node_id]
        return MeshNode(id=node_id, user_id=f"!{node_id:08x}", short_name=name[0], long_name=name[1])

    async def send_mesh_packet(
        self, to_node: int, message: bytes, port_num: int, priority: int, *, from_node: int, ack: bool
    ) -> SimpleNamespace:
        assert (port_num, from_node, ack) == (256, self.node_id, True)
        assert priority == mesh_pb2.MeshPacket.Priority.RELIABLE
        self.data_sent.append((to_node, bytes(message)))
        if self.connection_drops:
            self.connection_drops -= 1
            msg = "Connection interrupted"
            raise ClientApiConnectionInterruptedError(msg)
        from_id, error = await self.mesh.deliver(self.node_id, to_node, message)
        if error is None:
            await asyncio.sleep(60)
        return SimpleNamespace(
            from_id=from_id, app_payload=mesh_pb2.Routing(error_reason=mesh_pb2.Routing.Error.Value(error))
        )

    def chunks_sent(self) -> list[int]:
        return [
            Data.decode(payload).seq
            for _, payload in self.data_sent
            if protocol.packet_type(payload) == PacketType.DATA
        ]


class Gateway:
    """A gateway of the Meshtastic integration with its chat."""

    def __init__(self, hass: HomeAssistant, node_id: int, title: str, client: MeshFakeClient, options: Any) -> None:
        self.hass = hass
        self.client = client
        self.options = options  # of the add-on, where a test wants them for this gateway only
        self.entry = MockConfigEntry(domain="meshtastic", title=title, options={"chat": {"enable": True}})
        self.entry.add_to_hass(hass)
        self.entry.runtime_data = SimpleNamespace(
            client=client,
            gateway_node={"num": node_id, "user": {"id": f"!{node_id:08x}", "longName": title}},
            coordinator=SimpleNamespace(
                data={}, gateway_available=True, link_generation=0, async_add_listener=lambda _: lambda: None
            ),
        )
        client.entry_id = self.entry.entry_id
        self.chat: MeshtasticChat = None  # type: ignore[assignment]

    @property
    def is_sharing(self) -> bool:
        return self.entry.entry_id in self.hass.data.get(DATA_TRANSFERS, {})

    async def start(self) -> None:
        self.entry.mock_state(self.hass, ConfigEntryState.SETUP_IN_PROGRESS)
        self.chat = await async_setup_chat(self.hass, self.entry)
        self.entry.mock_state(self.hass, ConfigEntryState.LOADED)
        await until(lambda: self.is_sharing)
        if self.options:
            self.files._options_entry = SimpleNamespace(options=self.options)

    async def stop(self) -> None:
        self.entry.mock_state(self.hass, ConfigEntryState.UNLOAD_IN_PROGRESS)
        await async_unload_chat(self.hass, self.entry)
        self.entry.mock_state(self.hass, ConfigEntryState.NOT_LOADED)
        await until(lambda: not self.is_sharing)

    @property
    def files(self) -> Any:
        return self.hass.data[DATA_TRANSFERS][self.entry.entry_id]

    def message(self, conversation: str, message_id: str) -> dict[str, Any]:
        message = self.chat._find_message(conversation, message_id=message_id)
        assert message is not None
        return message

    def file_message(self, conversation: str) -> dict[str, Any] | None:
        return next((m for m in self.chat.history(conversation) if m.get("kind") == "file"), None)


@pytest.fixture
async def mesh(hass: HomeAssistant, tmp_path: Path) -> AsyncGenerator[FakeMesh]:
    hass.config.config_dir = str(tmp_path)
    hass.config.components.add("frontend")
    assert await async_setup_component(hass, "websocket_api", {})
    fake = FakeMesh(hass)
    with (
        patch("custom_components.meshtastic_file_share.async_register_frontend"),
        patch("custom_components.meshtastic_file_share.transfer.Timing", lambda: replace(FAST)),
    ):
        fake.addon.add_to_hass(hass)
        assert await hass.config_entries.async_setup(fake.addon.entry_id)
        yield fake
        if fake.addon.state is ConfigEntryState.LOADED:
            await hass.config_entries.async_unload(fake.addon.entry_id)
        for gateway in fake.gateways:
            await async_unload_chat(hass, gateway.entry)


async def _start(hass: HomeAssistant, mesh: FakeMesh, node_id: int, title: str, **options: Any) -> Gateway:
    gateway = Gateway(hass, node_id, title, MeshFakeClient(node_id, mesh), options)
    mesh.gateways.append(gateway)
    await gateway.start()
    return gateway


async def _two_gateways(hass: HomeAssistant, mesh: FakeMesh, **b_options: Any) -> tuple[Gateway, Gateway]:
    a = await _start(hass, mesh, GATEWAY, "Home Gateway")
    b = await _start(hass, mesh, ANNA, "Anna Hiking", **b_options)
    return a, b


async def until(predicate: Callable[[], bool], patience: float = 5) -> None:
    loop = asyncio.get_running_loop()
    deadline = loop.time() + patience
    while not predicate():
        if loop.time() > deadline:
            msg = "Timed out waiting"
            raise AssertionError(msg)
        await asyncio.sleep(0.01)


async def _wait_status(gateway: Gateway, conversation: str, message_id: str, *statuses: str) -> dict[str, Any]:
    await until(lambda: gateway.message(conversation, message_id)["status"] in statuses)
    await asyncio.sleep(0.05)  # let the other side finish its bookkeeping
    return gateway.message(conversation, message_id)


def _is_data(seq: int) -> Predicate:
    def predicate(_from: int, _to: int, payload: bytes) -> bool:
        return protocol.packet_type(payload) == PacketType.DATA and Data.decode(payload).seq == seq

    return predicate


def _is_type(kind: PacketType) -> Predicate:
    return lambda _from, _to, payload: protocol.packet_type(payload) == kind


# --- happy path ----------------------------------------------------------------------------------------------------


async def test_a_file_travels_between_two_gateways(hass: HomeAssistant, mesh: FakeMesh) -> None:
    a, b = await _two_gateways(hass, mesh)
    sent_events = async_capture_events(hass, EVENT_FILE_SENT)
    received_events = async_capture_events(hass, EVENT_FILE_RECEIVED)

    message = await a.files.async_send(A_TO_B, NOTE, name="trail.gpx", mime="application/gpx+xml")
    assert message["kind"] == "file"
    assert message["status"] == FileStatus.OFFERING
    assert message["text"] == "\U0001f4ce trail.gpx"
    file = message["file"]
    assert (file["name"], file["size"], file["compressed"], file["image"]) == ("trail.gpx", len(NOTE), True, False)
    assert file["chunk_count"] == 13
    assert file["url"] == f"/api/meshtastic/chat/files/{a.entry.entry_id}/{file['transfer_id']}"

    done = await _wait_status(a, A_TO_B, message["id"], FileStatus.DELIVERED, FileStatus.FAILED)
    assert done["status"] == FileStatus.DELIVERED, done["file"]
    assert done["file"]["chunks_done"] == 13
    assert done["file"]["error"] is None
    assert done["file"]["estimate_seconds"] == estimate_seconds(13, "LONG_FAST", 0, a.files.window)
    assert done["file"]["seconds_per_chunk"] > 0  # measured while the chunks travelled

    # stop-and-wait: every chunk once, in order, each acknowledged before the next
    assert a.client.chunks_sent() == list(range(13))
    acks = [p for _, p in b.client.data_sent if protocol.packet_type(p) == PacketType.ACK]
    assert len(acks) == 13

    received = b.file_message(B_TO_A)
    assert received is not None
    assert received["status"] == FileStatus.RECEIVED
    assert received["direction"] == "in"
    assert received["from"] == GATEWAY
    assert received["file"]["size"] == len(NOTE)
    assert received["file"]["url"] == f"/api/meshtastic/chat/files/{b.entry.entry_id}/{file['transfer_id']}"
    assert Path(received["file"]["path"]).read_bytes() == NOTE  # noqa: ASYNC240
    assert (
        Path(received["file"]["path"]).parent
        == Path(hass.config.config_dir) / ".storage/meshtastic.files" / b.entry.entry_id
    )
    assert Path(done["file"]["path"]).read_bytes() == NOTE  # noqa: ASYNC240

    assert [(e.data["to"], e.data["status"], e.data["name"]) for e in sent_events] == [(ANNA, "delivered", "trail.gpx")]
    assert [(e.data["from"], e.data["size"], e.data["url"]) for e in received_events] == [
        (GATEWAY, len(NOTE), received["file"]["url"])
    ]
    assert not a.files._outgoing
    assert not b.files._incoming


async def test_dropped_chunk_and_lost_ack_are_repaired(hass: HomeAssistant, mesh: FakeMesh) -> None:
    a, b = await _two_gateways(hass, mesh)
    mesh.drop_once.append(_is_data(3))  # the radio got it, Anna's Home Assistant did not
    mesh.drop_once.append(_is_type(PacketType.ACK))  # and one acknowledgement vanishes

    message = await a.files.async_send(A_TO_B, NOTE, name="trail.gpx")
    done = await _wait_status(a, A_TO_B, message["id"], FileStatus.DELIVERED, FileStatus.FAILED)
    assert done["status"] == FileStatus.DELIVERED, done["file"]

    sent = a.client.chunks_sent()
    assert sent.count(3) == 2
    assert sorted(set(sent)) == list(range(13))
    assert Path(b.file_message(B_TO_A)["file"]["path"]).read_bytes() == NOTE  # noqa: ASYNC240


async def test_window_of_four_resends_only_the_missing_chunk(hass: HomeAssistant, mesh: FakeMesh) -> None:
    a, b = await _two_gateways(hass, mesh, files_window=4)
    mesh.drop_once.append(_is_data(5))

    message = await a.files.async_send(A_TO_B, NOTE, name="trail.gpx")
    done = await _wait_status(a, A_TO_B, message["id"], FileStatus.DELIVERED, FileStatus.FAILED)
    assert done["status"] == FileStatus.DELIVERED, done["file"]

    sent = a.client.chunks_sent()
    assert sent[:8] == [0, 1, 2, 3, 4, 5, 6, 7]
    assert sent.count(5) == 2
    assert len(sent) == 14
    assert Path(b.file_message(B_TO_A)["file"]["path"]).read_bytes() == NOTE  # noqa: ASYNC240
    acks = [p for _, p in b.client.data_sent if protocol.packet_type(p) == PacketType.ACK]
    assert len(acks) < 13


# --- what the radio reports ------------------------------------------------------------------------------------


async def test_duty_cycle_and_link_errors_are_retried(hass: HomeAssistant, mesh: FakeMesh) -> None:
    a, b = await _two_gateways(hass, mesh)
    mesh.routing = ["DUTY_CYCLE_LIMIT", "MAX_RETRANSMIT", None, "NONE"]

    message = await a.files.async_send(A_TO_B, PHOTO, name="photo.jpg", mime="image/jpeg")
    done = await _wait_status(a, A_TO_B, message["id"], FileStatus.DELIVERED, FileStatus.FAILED)
    assert done["status"] == FileStatus.DELIVERED, done["file"]
    offers = [p for _, p in a.client.data_sent if protocol.packet_type(p) == PacketType.OFFER]
    assert len(offers) == 4
    assert b.file_message(B_TO_A)["file"]["image"] is True


async def test_a_dropped_radio_connection_is_waited_out(hass: HomeAssistant, mesh: FakeMesh) -> None:
    a, b = await _two_gateways(hass, mesh)
    a.client.connection_drops = 3  # the connection comes back before the retries run out

    message = await a.files.async_send(A_TO_B, PHOTO, name="photo.jpg", mime="image/jpeg")
    done = await _wait_status(a, A_TO_B, message["id"], FileStatus.DELIVERED, FileStatus.FAILED)
    assert done["status"] == FileStatus.DELIVERED, done["file"]
    assert b.file_message(B_TO_A)["file"]["image"] is True


async def test_a_radio_connection_that_stays_down_fails_the_transfer(hass: HomeAssistant, mesh: FakeMesh) -> None:
    a, _ = await _two_gateways(hass, mesh)
    a.client.connection_drops = 100

    message = await a.files.async_send(A_TO_B, PHOTO, name="photo.jpg")
    done = await _wait_status(a, A_TO_B, message["id"], FileStatus.DELIVERED, FileStatus.FAILED)
    assert done["status"] == FileStatus.FAILED
    assert done["file"]["error"] == "Connection interrupted"


async def test_a_failed_file_can_be_resumed_by_the_user(hass: HomeAssistant, mesh: FakeMesh) -> None:
    a, b = await _two_gateways(hass, mesh)
    a.client.connection_drops = 100

    message = await a.files.async_send(A_TO_B, PHOTO, name="photo.jpg", mime="image/jpeg")
    failed = await _wait_status(a, A_TO_B, message["id"], FileStatus.DELIVERED, FileStatus.FAILED)
    assert failed["status"] == FileStatus.FAILED

    a.client.connection_drops = 0  # the radio is back
    await a.files.async_resume(message["id"])
    done = await _wait_status(a, A_TO_B, message["id"], FileStatus.DELIVERED, FileStatus.FAILED)
    assert done["status"] == FileStatus.DELIVERED, done["file"]
    assert done["file"]["error"] is None
    assert b.file_message(B_TO_A)["file"]["image"] is True

    with pytest.raises(vol.Invalid, match="cannot be sent again"):
        await a.files.async_resume(message["id"])  # delivered files are not offered again
    with pytest.raises(vol.Invalid, match="cannot be sent again"):
        await a.files.async_resume("no-such-message")


async def test_persistent_link_error_fails_the_transfer(hass: HomeAssistant, mesh: FakeMesh) -> None:
    a, _ = await _two_gateways(hass, mesh)
    mesh.routing = ["MAX_RETRANSMIT", "MAX_RETRANSMIT", "MAX_RETRANSMIT"]

    message = await a.files.async_send(A_TO_B, PHOTO, name="photo.jpg")
    done = await _wait_status(a, A_TO_B, message["id"], FileStatus.DELIVERED, FileStatus.FAILED)
    assert done["status"] == FileStatus.FAILED
    assert done["file"]["error"].startswith("MAX_RETRANSMIT (no acknowledgement after")


async def test_configuration_error_fails_at_once(hass: HomeAssistant, mesh: FakeMesh) -> None:
    a, _ = await _two_gateways(hass, mesh)
    mesh.routing = ["PKI_UNKNOWN_PUBKEY"]

    message = await a.files.async_send(A_TO_B, PHOTO, name="photo.jpg")
    done = await _wait_status(a, A_TO_B, message["id"], FileStatus.DELIVERED, FileStatus.FAILED)
    assert done["status"] == FileStatus.FAILED
    assert "PKI_UNKNOWN_PUBKEY" in done["file"]["error"]
    assert len(a.client.data_sent) == 1


async def test_a_node_without_mesh_chat_never_answers(hass: HomeAssistant, mesh: FakeMesh) -> None:
    a = await _start(hass, mesh, GATEWAY, "Home Gateway")

    message = await a.files.async_send(A_TO_B, PHOTO, name="photo.jpg")
    done = await _wait_status(a, A_TO_B, message["id"], FileStatus.DELIVERED, FileStatus.FAILED)
    assert done["status"] == FileStatus.FAILED
    assert done["file"]["error"] == "No Mesh Chat with file transfer answered at this node"


async def test_receiver_that_stops_answering(hass: HomeAssistant, mesh: FakeMesh) -> None:
    a, b = await _two_gateways(hass, mesh)
    mesh.hold = _is_type(PacketType.DATA)  # Anna's radio acknowledges every chunk, her Home Assistant sees none

    message = await a.files.async_send(A_TO_B, PHOTO, name="photo.jpg")
    done = await _wait_status(a, A_TO_B, message["id"], FileStatus.DELIVERED, FileStatus.FAILED)
    assert b.file_message(B_TO_A)["status"] == FileStatus.RECEIVING
    assert done["status"] == FileStatus.FAILED
    assert done["file"]["error"] == "The Mesh Chat at this node stopped answering"
    assert a.client.chunks_sent() == [0, 0, 0]


# --- the receiver's say ----------------------------------------------------------------------------------------


async def test_receiver_accepts_without_anyone_watching(hass: HomeAssistant, mesh: FakeMesh) -> None:
    # an option left over from the "ask first" mode must not make the sender wait for a person
    a, b = await _two_gateways(hass, mesh, files_accept="ask")
    message = await a.files.async_send(A_TO_B, PHOTO, name="photo.jpg")
    done = await _wait_status(a, A_TO_B, message["id"], FileStatus.DELIVERED, FileStatus.FAILED)
    assert done["status"] == FileStatus.DELIVERED, done["file"]
    assert b.file_message(B_TO_A)["status"] == FileStatus.RECEIVED


async def test_receiver_rejects_what_it_cannot_take(hass: HomeAssistant, mesh: FakeMesh) -> None:
    a, b = await _two_gateways(hass, mesh, files_max_kb=1)

    message = await a.files.async_send(A_TO_B, PHOTO, name="photo.jpg")
    done = await _wait_status(a, A_TO_B, message["id"], FileStatus.REJECTED, FileStatus.FAILED)
    assert (done["status"], done["file"]["error"]) == (FileStatus.REJECTED, "the file is larger than the node accepts")
    assert b.file_message(B_TO_A) is None

    async def full() -> int:
        return b.files.storage_bytes

    b.files._async_usage = full
    message = await a.files.async_send(A_TO_B, b"tiny", name="note.txt")
    done = await _wait_status(a, A_TO_B, message["id"], FileStatus.REJECTED, FileStatus.FAILED)
    assert done["file"]["error"] == "the node has no storage left for files"

    # the sender's own limits
    with pytest.raises(Exception, match="direct message"):
        await a.files.async_send("channel:0", b"x", name="x")
    with pytest.raises(Exception, match="larger than 32 kB"):
        await a.files.async_send(A_TO_B, os.urandom(32 * 1024 + 1), name="big.bin")
    with pytest.raises(Exception, match="empty"):
        await a.files.async_send(A_TO_B, b"", name="empty")


# --- cancel and resume -----------------------------------------------------------------------------------------


async def test_cancel_from_either_side(hass: HomeAssistant, mesh: FakeMesh) -> None:
    a, b = await _two_gateways(hass, mesh)
    mesh.hold = _is_data(2)

    message = await a.files.async_send(A_TO_B, NOTE, name="trail.gpx")
    await until(lambda: b.file_message(B_TO_A) is not None and b.file_message(B_TO_A)["file"]["chunks_done"] == 2)
    await a.files.async_cancel(message["id"])
    assert a.message(A_TO_B, message["id"])["status"] == FileStatus.CANCELLED
    cancelled = await _wait_status(b, B_TO_A, b.file_message(B_TO_A)["id"], FileStatus.CANCELLED)
    assert cancelled["file"]["error"] == "cancelled by the other side"
    with pytest.raises(Exception, match="No transfer is running"):
        await a.files.async_cancel(message["id"])

    # the other way round
    mesh.hold = _is_data(2)
    message = await a.files.async_send(A_TO_B, NOTE, name="trail.gpx")
    await until(lambda: len(b.chat.history(B_TO_A)) == 2 and b.chat.history(B_TO_A)[-1]["file"]["chunks_done"] == 2)
    await b.files.async_cancel(b.chat.history(B_TO_A)[-1]["id"])
    done = await _wait_status(a, A_TO_B, message["id"], FileStatus.CANCELLED, FileStatus.FAILED)
    assert (done["status"], done["file"]["error"]) == (FileStatus.CANCELLED, "cancelled by the other side")


async def test_sender_resumes_after_a_restart(hass: HomeAssistant, mesh: FakeMesh, hass_storage: dict) -> None:
    a, b = await _two_gateways(hass, mesh)
    mesh.hold = lambda _f, _t, p: protocol.packet_type(p) == PacketType.DATA and Data.decode(p).seq >= 5

    message = await a.files.async_send(A_TO_B, NOTE, name="trail.gpx")
    await until(lambda: b.file_message(B_TO_A) is not None and b.file_message(B_TO_A)["file"]["chunks_done"] == 5)
    await a.stop()
    stored = hass_storage[f"meshtastic.chat_files.{a.entry.entry_id}"]["data"]["outgoing"]
    assert [r["name"] for r in stored.values()] == ["trail.gpx"]
    assert a.message(A_TO_B, message["id"])["status"] == FileStatus.SENDING

    mesh.hold = None
    a.client.data_sent.clear()
    await a.start()
    done = await _wait_status(a, A_TO_B, message["id"], FileStatus.DELIVERED, FileStatus.FAILED)
    assert done["status"] == FileStatus.DELIVERED, done["file"]
    assert a.client.chunks_sent() == list(range(5, 13))  # the receiver said what it had
    assert Path(b.file_message(B_TO_A)["file"]["path"]).read_bytes() == NOTE  # noqa: ASYNC240


async def test_receiver_resumes_after_a_restart(hass: HomeAssistant, mesh: FakeMesh, hass_storage: dict) -> None:
    a, b = await _two_gateways(hass, mesh)
    mesh.hold = lambda _f, _t, p: protocol.packet_type(p) == PacketType.DATA and Data.decode(p).seq >= 4

    message = await a.files.async_send(A_TO_B, NOTE, name="trail.gpx")
    await until(lambda: b.file_message(B_TO_A) is not None and b.file_message(B_TO_A)["file"]["chunks_done"] == 4)
    await b.stop()
    stored = hass_storage[f"meshtastic.chat_files.{b.entry.entry_id}"]["data"]["incoming"]
    assert [sorted(int(s) for s in r["chunks"]) for r in stored.values()] == [[0, 1, 2, 3]]

    mesh.hold = None
    await b.start()
    done = await _wait_status(a, A_TO_B, message["id"], FileStatus.DELIVERED, FileStatus.FAILED)
    assert done["status"] == FileStatus.DELIVERED, done["file"]
    assert Path(b.file_message(B_TO_A)["file"]["path"]).read_bytes() == NOTE  # noqa: ASYNC240


# --- storage, view, websocket ----------------------------------------------------------------------------------


async def test_files_are_served_and_removed_with_their_messages(
    hass: HomeAssistant, mesh: FakeMesh, hass_client: ClientSessionGenerator, hass_read_only_access_token: str
) -> None:
    a, b = await _two_gateways(hass, mesh)
    photo = await a.files.async_send(A_TO_B, PHOTO, name="../../evil name.jpg", mime="image/jpeg")
    assert photo["file"]["name"] == "evil_name.jpg"
    await _wait_status(a, A_TO_B, photo["id"], FileStatus.DELIVERED, FileStatus.FAILED)
    note = await a.files.async_send(A_TO_B, b"<html>hi</html>", name="page.html", mime="text/html")
    await _wait_status(a, A_TO_B, note["id"], FileStatus.DELIVERED, FileStatus.FAILED)

    client = await hass_client()
    response = await client.get(b.file_message(B_TO_A)["file"]["url"])
    assert response.status == 200
    assert await response.read() == PHOTO
    assert response.headers["Content-Type"] == "image/jpeg"
    assert response.headers["Content-Disposition"] == 'inline; filename="evil_name.jpg"'
    assert response.headers["X-Content-Type-Options"] == "nosniff"

    # the sender keeps its copy too; anything but an image downloads as a plain file
    response = await client.get(note["file"]["url"])
    assert response.status == 200
    assert response.headers["Content-Type"] == "application/octet-stream"
    assert response.headers["Content-Disposition"] == 'attachment; filename="page.html"'

    assert (await client.get(f"/api/meshtastic/chat/files/{a.entry.entry_id}/12345")).status == 404
    assert (await client.get(f"/api/meshtastic/chat/files/nope/{photo['file']['transfer_id']}")).status == 404
    assert (await client.get(f"/api/meshtastic/chat/files/{a.entry.entry_id}/x")).status == 404
    read_only = await hass_client(hass_read_only_access_token)
    assert (await read_only.get(note["file"]["url"])).status == 403

    photo_path = Path(b.file_message(B_TO_A)["file"]["path"])
    assert photo_path.is_file()  # noqa: ASYNC240
    b.chat.clear(B_TO_A)
    await until(lambda: not photo_path.is_file())
    assert (await client.get(photo["file"]["url"].replace(a.entry.entry_id, b.entry.entry_id))).status == 404


async def test_websocket_file_commands(hass: HomeAssistant, mesh: FakeMesh, hass_ws_client: WebSocketGenerator) -> None:
    a, _b = await _two_gateways(hass, mesh)
    ws = await hass_ws_client(hass)

    await ws.send_json({"id": 1, "type": "meshtastic_file_share/gateways"})
    gateways = (await ws.receive_json())["result"]
    assert gateways[a.entry.entry_id] == {
        "max_bytes": 32 * 1024,
        "window": 1,
        "image_max_px": 320,
        "chunk_bytes": 200,
        "preset": "LONG_FAST",
        "airtime": 2.2,
        "overhead": 1.0,
        "gap": 1.5,
        "url": f"/api/meshtastic/chat/files/{a.entry.entry_id}",
    }

    await ws.send_json(
        {
            "id": 2,
            "type": "meshtastic_file_share/send",
            "entry_id": a.entry.entry_id,
            "conversation": A_TO_B,
            "name": "photo.jpg",
            "mime": "image/jpeg",
            "data": base64.b64encode(PHOTO).decode(),
        }
    )
    response = await ws.receive_json()
    assert response["success"], response
    message = response["result"]
    assert message["file"]["name"] == "photo.jpg"
    done = await _wait_status(a, A_TO_B, message["id"], FileStatus.DELIVERED, FileStatus.FAILED)
    assert done["status"] == FileStatus.DELIVERED

    await ws.send_json(
        {"id": 4, "type": "meshtastic_file_share/cancel", "entry_id": a.entry.entry_id, "message_id": message["id"]}
    )
    response = await ws.receive_json()
    assert response["error"]["code"] == "invalid_format"

    await ws.send_json(
        {
            "id": 5,
            "type": "meshtastic_file_share/send",
            "entry_id": a.entry.entry_id,
            "conversation": A_TO_B,
            "name": "x",
            "data": "not base64!",
        }
    )
    assert (await ws.receive_json())["error"]["message"] == "The file data is not valid base64"

    await ws.send_json({"id": 6, "type": "meshtastic_file_share/cancel", "entry_id": "nope", "message_id": "m"})
    assert (await ws.receive_json())["error"]["code"] == "not_found"


async def test_delete_one_message_removes_its_file(
    hass: HomeAssistant, mesh: FakeMesh, hass_ws_client: WebSocketGenerator
) -> None:
    a, _b = await _two_gateways(hass, mesh)
    ws = await hass_ws_client(hass)
    message = await a.files.async_send(A_TO_B, PHOTO, name="photo.jpg", mime="image/jpeg")
    await _wait_status(a, A_TO_B, message["id"], FileStatus.DELIVERED, FileStatus.FAILED)
    path = Path(a.message(A_TO_B, message["id"])["file"]["path"])
    assert path.is_file()  # noqa: ASYNC240
    a.files.chat.add_message(A_TO_B, {**a.message(A_TO_B, message["id"]), "id": "keep", "kind": "text", "text": "hi"})

    await ws.send_json(
        {
            "id": 1,
            "type": "meshtastic_file_share/delete",
            "entry_id": a.entry.entry_id,
            "conversation": A_TO_B,
            "message_id": message["id"],
        }
    )
    assert (await ws.receive_json())["success"]
    assert a.chat._find_message(A_TO_B, message_id=message["id"]) is None
    assert a.chat._find_message(A_TO_B, message_id="keep") is not None
    await until(lambda: not path.is_file())

    await ws.send_json(
        {
            "id": 2,
            "type": "meshtastic_file_share/delete",
            "entry_id": a.entry.entry_id,
            "conversation": A_TO_B,
            "message_id": message["id"],
        }
    )
    assert (await ws.receive_json())["error"]["code"] == "not_found"


def test_helpers() -> None:
    assert safe_file_name("C:\\Users\\me\\My Photo (1).JPG") == "My_Photo_1_.JPG"
    assert safe_file_name("../../.hidden") == "hidden"
    assert safe_file_name("???") == "file"
    assert len(safe_file_name("x" * 100)) == 64
    assert estimate_seconds(160, "LONG_FAST", 0) == 1392
    assert estimate_seconds(160, "SHORT_FAST", 2) == 400
    assert estimate_seconds(160, "LONG_FAST", 0, window=4) < estimate_seconds(160, "LONG_FAST", 0)
    assert estimate_seconds(10, None, None) == estimate_seconds(10, "LONG_FAST", 0)


async def test_the_busy_limit_is_an_option(hass: HomeAssistant, mesh: FakeMesh) -> None:
    a, _ = await _two_gateways(hass, mesh)
    assert a.files.busy_limit == FAST.utilization_limit
    hass.config_entries.async_update_entry(mesh.addon, options={"files_busy_percent": 60})
    await hass.async_block_till_done()
    assert a.files.busy_limit == 60
