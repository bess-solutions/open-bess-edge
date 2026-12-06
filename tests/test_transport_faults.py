"""Pruebas de inyección de fallas TCP, escritura ambigua y concurrencia sobre PyModbusTransport (Fase 1)."""
from __future__ import annotations

import asyncio
import contextlib
import socket
import struct
import time
from collections import deque
from typing import Any
from unittest.mock import patch

import pytest

from open_bess_edge.errors import PlantCommError
from open_bess_edge.modbus.profile import load_profile
from open_bess_edge.modbus.transport import PyModbusTransport
from open_bess_edge.models import NodeState
from open_bess_edge.runtime.clock import ManualClock
from open_bess_edge.runtime.factory import build_node
from open_bess_edge.sim.bridge import SimBridge
from open_bess_edge.sim.modbus_server import RegisterBank, SimModbusServer
from open_bess_edge.sim.plant import PlantModel
from tests.conftest import make_cfg

pytestmark = pytest.mark.e2e


class TcpFaultProxy:
    """Proxy asyncio transparente entre PyModbusTransport y SimModbusServer con inyección de fallas."""

    def __init__(self, target_host: str, target_port: int) -> None:
        self.target_host = target_host
        self.target_port = target_port
        self.port = 0
        self.fault_queue: deque[str] = deque()
        self.default_fault: str | None = None
        self.drop_next_write: bool = False
        self.drip_interval_s = 0.08
        self.delay_before_reply_s = 0.0
        self.frames_forwarded = 0
        self.upstream_replies = 0
        self._server: asyncio.AbstractServer | None = None
        self._tasks: set[asyncio.Task[None]] = set()
        self._writers: set[asyncio.StreamWriter] = set()

    async def start(self) -> int:
        self._server = await asyncio.start_server(self._handle_conn, "127.0.0.1", 0)
        self.port = self._server.sockets[0].getsockname()[1]
        return self.port

    async def stop(self) -> None:
        if self._server is not None:
            self._server.close()
        for w in list(self._writers):
            with contextlib.suppress(Exception):
                w.close()
        for t in list(self._tasks):
            t.cancel()
        if self._tasks:
            await asyncio.gather(*self._tasks, return_exceptions=True)
        if self._server is not None:
            with contextlib.suppress(asyncio.TimeoutError):
                await asyncio.wait_for(self._server.wait_closed(), timeout=2.0)
            self._server = None

    def _pop_fault(self) -> str | None:
        if self.fault_queue:
            return self.fault_queue.popleft()
        return self.default_fault

    async def _handle_conn(self, c_reader: asyncio.StreamReader, c_writer: asyncio.StreamWriter) -> None:
        task = asyncio.current_task()
        if task is not None:
            self._tasks.add(task)
        self._writers.add(c_writer)
        u_writer: asyncio.StreamWriter | None = None
        try:
            u_reader, u_writer = await asyncio.open_connection(self.target_host, self.target_port)
            self._writers.add(u_writer)
            while True:
                hdr = await c_reader.readexactly(7)
                tid, pid, length, unit = struct.unpack(">HHHB", hdr)
                pdu = await c_reader.readexactly(length - 1)
                self.frames_forwarded += 1
                fault = self._pop_fault()

                if fault == "drop_without_upstream":
                    self._abort_writer(c_writer, linger_rst=True)
                    break

                # Reenviar siempre al upstream salvo que ya hayamos abortado arriba
                u_writer.write(hdr + pdu)
                await u_writer.drain()

                u_hdr = await u_reader.readexactly(7)
                u_tid, u_pid, u_len, u_unit = struct.unpack(">HHHB", u_hdr)
                u_pdu = await u_reader.readexactly(u_len - 1)
                self.upstream_replies += 1
                resp = u_hdr + u_pdu

                if self.delay_before_reply_s > 0:
                    await asyncio.sleep(self.delay_before_reply_s)

                if self.drop_next_write and pdu[0] in (0x06, 0x10):
                    self.drop_next_write = False
                    self._abort_writer(c_writer, linger_rst=False)
                    break

                if fault == "drop_after_upstream":
                    # Simula cierre abrupto del servidor DESPUÉS de aplicar la escritura y ANTES de responder
                    self._abort_writer(c_writer, linger_rst=False)
                    break
                if fault == "rst_mid":
                    c_writer.write(resp[:8])
                    await c_writer.drain()
                    self._abort_writer(c_writer, linger_rst=True)
                    break
                if fault == "truncated_mbap":
                    c_writer.write(resp[:7])
                    await c_writer.drain()
                    c_writer.close()
                    break
                if fault == "wrong_tid":
                    bad_hdr = struct.pack(">HHHB", u_tid ^ 0x5A5A, u_pid, u_len, u_unit)
                    c_writer.write(bad_hdr + u_pdu)
                    await c_writer.drain()
                    continue
                if fault == "wrong_unit":
                    bad_unit = (u_unit + 1) & 0xFF or 1
                    bad_hdr = struct.pack(">HHHB", u_tid, u_pid, u_len, bad_unit)
                    c_writer.write(bad_hdr + u_pdu)
                    await c_writer.drain()
                    continue
                if fault == "short_regs" and u_pdu[0] in (0x03, 0x04) and u_pdu[1] >= 4:
                    # Devuelve un registro menos (2 bytes menos) con byte_count y length coherentes
                    short_bc = u_pdu[1] - 2
                    short_pdu = bytes([u_pdu[0], short_bc]) + u_pdu[2 : 2 + short_bc]
                    short_hdr = struct.pack(">HHHB", u_tid, u_pid, len(short_pdu) + 1, u_unit)
                    c_writer.write(short_hdr + short_pdu)
                    await c_writer.drain()
                    continue
                if fault is not None and fault.startswith("exc_"):
                    exc_code = int(fault.split("_", 1)[1], 16)
                    exc_pdu = bytes([pdu[0] | 0x80, exc_code])
                    exc_hdr = struct.pack(">HHHB", tid, pid, len(exc_pdu) + 1, unit)
                    c_writer.write(exc_hdr + exc_pdu)
                    await c_writer.drain()
                    continue
                if fault == "drip_feed":
                    for i in range(len(resp)):
                        c_writer.write(resp[i : i + 1])
                        await c_writer.drain()
                        await asyncio.sleep(self.drip_interval_s)
                    continue

                c_writer.write(resp)
                await c_writer.drain()
        except (asyncio.IncompleteReadError, ConnectionError, OSError, asyncio.CancelledError):
            pass
        finally:
            self._writers.discard(c_writer)
            with contextlib.suppress(Exception):
                c_writer.close()
            if u_writer is not None:
                self._writers.discard(u_writer)
                with contextlib.suppress(Exception):
                    u_writer.close()
            if task is not None:
                self._tasks.discard(task)

    @staticmethod
    def _abort_writer(writer: asyncio.StreamWriter, *, linger_rst: bool) -> None:
        if linger_rst:
            sock = writer.get_extra_info("socket")
            if sock is not None:
                with contextlib.suppress(OSError):
                    sock.setsockopt(socket.SOL_SOCKET, socket.SO_LINGER, struct.pack("hh", 1, 0))
        writer.close()


class _ProxyRig:
    def __init__(self, timeout: float = 0.25) -> None:
        self.profile = load_profile("open_bess_edge_reference")
        self.model = PlantModel()
        self.bank = RegisterBank()
        self.bridge = SimBridge(self.profile, self.model, self.bank)
        self.server = SimModbusServer(self.bank, unit_ids=(1,))
        self.proxy: TcpFaultProxy | None = None
        self.transport: PyModbusTransport | None = None
        self.timeout = timeout

    async def __aenter__(self) -> _ProxyRig:
        srv_port = await self.server.start()
        self.proxy = TcpFaultProxy("127.0.0.1", srv_port)
        proxy_port = await self.proxy.start()
        self.transport = PyModbusTransport("127.0.0.1", proxy_port, self.timeout)
        await self.transport.connect()
        self.bridge.sync_out()
        return self

    async def __aexit__(self, *args: Any) -> None:
        if self.transport is not None:
            await self.transport.close()
        if self.proxy is not None:
            await self.proxy.stop()
        await self.server.stop()


def _free_closed_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.bind(("127.0.0.1", 0))
        return int(s.getsockname()[1])


async def test_connect_refused_and_blackhole_bounded() -> None:
    timeout = 0.2
    outer = timeout * 1.5 + 0.1
    closed_port = _free_closed_port()
    tr = PyModbusTransport("127.0.0.1", closed_port, timeout)
    t0 = time.monotonic()
    with pytest.raises(PlantCommError):
        await tr.connect()
    assert time.monotonic() - t0 <= outer + 0.5
    assert not tr.connected

    # Blackhole en connect: AsyncModbusTcpClient.connect nunca retorna
    tr2 = PyModbusTransport("127.0.0.1", closed_port, timeout)

    async def stall_connect(self: Any) -> bool:
        await asyncio.sleep(5.0)
        return True

    with patch("open_bess_edge.modbus.transport.AsyncModbusTcpClient.connect", stall_connect):
        t0 = time.monotonic()
        with pytest.raises(PlantCommError, match="fallida"):
            await tr2.connect()
        elapsed = time.monotonic() - t0
    assert elapsed <= outer + 0.25
    assert not tr2.connected


async def test_connect_returns_not_connected_raises() -> None:
    tr = PyModbusTransport("127.0.0.1", _free_closed_port(), 0.2)

    class _FakeClient:
        connected = False

        async def connect(self) -> bool:
            return False

        def close(self) -> None:
            pass

    with patch("open_bess_edge.modbus.transport.AsyncModbusTcpClient", return_value=_FakeClient()):
        with pytest.raises(PlantCommError, match="no establecida"):
            await tr.connect()
    assert not tr.connected


@pytest.mark.parametrize(
    "fault",
    ["rst_mid", "truncated_mbap", "wrong_tid", "wrong_unit", "short_regs"],
)
async def test_proxy_protocol_faults_raise_and_close_socket(fault: str) -> None:
    async with _ProxyRig(timeout=0.25) as rig:
        assert rig.proxy is not None and rig.transport is not None
        outer = rig.timeout * 1.5 + 0.1
        rig.proxy.fault_queue.append(fault)
        t0 = time.monotonic()
        with pytest.raises(PlantCommError):
            await rig.transport.read("holding", 100, 4, 1)
        assert time.monotonic() - t0 <= outer + 0.35
        assert not rig.transport.connected

        # Reconexión limpia funciona tras cerrar el socket fallido
        assert await rig.transport.connect()
        regs = await rig.transport.read("holding", 100, 4, 1)
        assert len(regs) == 4


@pytest.mark.parametrize("code", ["02", "04", "06"])
async def test_proxy_modbus_exceptions_preserve_connection(code: str) -> None:
    async with _ProxyRig(timeout=0.25) as rig:
        assert rig.proxy is not None and rig.transport is not None
        rig.proxy.fault_queue.append(f"exc_{code}")
        with pytest.raises(PlantCommError, match=f"código={int(code, 16)}"):
            await rig.transport.read("holding", 100, 2, 1)
        # Excepción Modbus protocolar válida no cierra el enlace TCP
        assert rig.transport.connected
        regs = await rig.transport.read("holding", 100, 2, 1)
        assert len(regs) == 2


async def test_proxy_drip_feed_bounded_by_outer_timeout() -> None:
    async with _ProxyRig(timeout=0.2) as rig:
        assert rig.proxy is not None and rig.transport is not None
        outer = rig.timeout * 1.5 + 0.1  # 0.40s
        rig.proxy.drip_interval_s = 0.09  # 17 bytes * 0.09s = 1.53s >> outer
        rig.proxy.fault_queue.append("drip_feed")
        t0 = time.monotonic()
        with pytest.raises(PlantCommError, match="(?i)timeout|no response"):
            await rig.transport.read("holding", 100, 4, 1)
        elapsed = time.monotonic() - t0
        assert elapsed <= outer + 0.3
        assert not rig.transport.connected


async def test_transport_outer_timeout_and_attribute_error_propagation() -> None:
    tr = PyModbusTransport("127.0.0.1", _free_closed_port(), 0.05)

    class _SlowClient:
        connected = True

        async def read_holding_registers(self, *args: Any, **kwargs: Any) -> Any:
            await asyncio.sleep(2.0)
            return None

        def close(self) -> None:
            self.connected = False

    tr._client = _SlowClient()  # type: ignore[assignment]
    t0 = time.monotonic()
    with pytest.raises(PlantCommError, match="timeout Modbus"):
        await tr.read("holding", 100, 1, 1)
    assert time.monotonic() - t0 <= tr._outer_s + 0.25
    assert not tr.connected

    class _OtherAttrErrClient:
        connected = True

        async def read_holding_registers(self, *args: Any, **kwargs: Any) -> Any:
            raise AttributeError("unexpected bug")

        def close(self) -> None:
            self.connected = False

    tr._client = _OtherAttrErrClient()  # type: ignore[assignment]
    with pytest.raises(AttributeError, match="unexpected bug"):
        await tr.read("holding", 100, 1, 1)


async def test_proxy_ambiguous_write_closes_after_applying() -> None:
    async with _ProxyRig(timeout=0.25) as rig:
        assert rig.proxy is not None and rig.transport is not None
        rig.proxy.fault_queue.append("drop_after_upstream")
        with pytest.raises(PlantCommError):
            await rig.transport.write(200, [123], 1)
        # El servidor sí aplicó la escritura antes del cierre de enlace
        assert rig.bank.holding[200] == 123
        assert not rig.transport.connected


async def test_proxy_multi_register_write_fc16() -> None:
    async with _ProxyRig(timeout=0.25) as rig:
        assert rig.transport is not None
        await rig.transport.write(200, [10, 20], 1)
        assert rig.bank.holding[200] == 10
        assert rig.bank.holding[201] == 20


async def test_transport_unit_error_paths() -> None:
    tr = PyModbusTransport("127.0.0.1", _free_closed_port(), 0.2)
    with pytest.raises(PlantCommError, match="sin conexión"):
        await tr.read("holding", 100, 1, 1)

    class _NoneRespClient:
        connected = True

        async def read_holding_registers(self, *args: Any, **kwargs: Any) -> Any:
            return None

        def close(self) -> None:
            self.connected = False

    tr._client = _NoneRespClient()  # type: ignore[assignment]
    with pytest.raises(PlantCommError, match="respuesta vacía"):
        await tr.read("holding", 100, 1, 1)
    assert not tr.connected

    class _AttrErrClient:
        connected = True

        async def read_holding_registers(self, *args: Any, **kwargs: Any) -> Any:
            raise AttributeError("'NoneType' object has no attribute 'write'")

        def close(self) -> None:
            self.connected = False

    tr._client = _AttrErrClient()  # type: ignore[assignment]
    with pytest.raises(PlantCommError, match="socket desconectado"):
        await tr.read("holding", 100, 1, 1)
    assert not tr.connected


async def test_concurrent_close_and_connect_with_inflight_read() -> None:
    async with _ProxyRig(timeout=0.4) as rig:
        assert rig.proxy is not None and rig.transport is not None
        rig.proxy.delay_before_reply_s = 0.08
        read_task = asyncio.create_task(rig.transport.read("holding", 100, 2, 1))
        await asyncio.sleep(0.01)
        close_task = asyncio.create_task(rig.transport.close())
        results = await asyncio.gather(read_task, close_task, return_exceptions=True)
        # Solo se admite éxito o PlantCommError; jamás excepción no manejada (ej. AttributeError/RuntimeError)
        assert results[1] is None
        if isinstance(results[0], Exception):
            assert isinstance(results[0], PlantCommError)

        # Conectar concurrentemente con otra lectura tampoco rompe el estado
        rig.proxy.delay_before_reply_s = 0.0
        await rig.transport.connect()
        t1 = asyncio.create_task(rig.transport.read("holding", 100, 2, 1))
        t2 = asyncio.create_task(rig.transport.connect())
        res2 = await asyncio.gather(t1, t2, return_exceptions=True)
        if isinstance(res2[0], Exception):
            assert isinstance(res2[0], PlantCommError)
        assert res2[1] is True
        assert len(await rig.transport.read("holding", 100, 2, 1)) == 2


async def test_node_ambiguous_write_forces_verify_and_comm_loss_zeroes_output() -> None:
    """1.1 + 1.2: ante escritura ambigua, el nodo lee de vuelta, fuerza verify=True o va a 0 tras comm_loss_hold_s."""
    cfg = make_cfg(
        modbus={"verify_writes": True, "verify_every_n_cycles": 10, "timeout_s": 0.2, "reconnect_min_s": 0.05},
        runtime={"cycle_ms": 100, "comm_loss_hold_s": 0.3, "startup_valid_cycles": 2, "write_fail_safe_after": 3},
    )
    profile = load_profile("open_bess_edge_reference")
    model = PlantModel()
    model.f_hz = 49.6  # subfrecuencia -> consigna P > 0
    bank = RegisterBank()
    bridge = SimBridge(profile, model, bank)
    srv = SimModbusServer(bank, unit_ids=(1,))
    srv_port = await srv.start()
    proxy = TcpFaultProxy("127.0.0.1", srv_port)
    proxy_port = await proxy.start()
    clock = ManualClock()
    node = build_node(cfg, host="127.0.0.1", port=proxy_port, clock=clock)
    bridge.sync_out()
    try:
        assert await node.start(timeout_s=2.0)
        # Superar startup_valid_cycles (2 ciclos)
        for _ in range(3):
            clock.advance(0.1)
            bridge.sync_out()
            res = await node.step()

        assert node.state is NodeState.RUNNING
        assert res.p_setpoint_kw > 0

        # Ciclo 4: escritura ambigua (proxy reenvía escritura FC06 a PCS pero cierra antes de responder)
        # cycle_ms=100, verify_every_n_cycles=10 -> normalmente ciclo 5 NO verificaría
        proxy.drop_next_write = True
        clock.advance(0.1)
        bridge.sync_out()
        res_amb = await node.step()
        assert not res_amb.commit_ok
        assert res_amb.status == "WRITE_FAILURE"
        assert bank.holding[200] > 0  # El PCS sí recibió la escritura aunque el enlace cayó
        assert node._zero_confirmed is False

        # Ciclo 5: el nodo detecta enlace caído, programa reconexión en background y entra en DEGRADED (COMM_HOLD)
        clock.advance(0.1)
        bridge.sync_out()
        res_hold = await node.step()
        assert res_hold.status == "COMM_HOLD"
        for _ in range(30):
            if node.plant.connected:
                break
            await asyncio.sleep(0.02)
        assert node.plant.connected

        # Ciclo 6: el nodo ya reconectado relee telemetría y al escribir DEBE forzar verify=True
        # (pues _write_failures > 0), sin esperar al ciclo 10
        clock.advance(0.1)
        bridge.sync_out()
        res_rec = await node.step()
        assert res_rec.commit_ok is True
        assert res_rec.verified is True  # Verificación obligatoria tras escritura ambigua

        # Caso B: caída sostenida más allá de comm_loss_hold_s (0.3 s) -> SAFE_STATE y consigna 0
        proxy.default_fault = "drop_without_upstream"
        for _ in range(6):
            clock.advance(0.1)
            res_loss = await node.step()
        assert node.state is NodeState.SAFE_STATE
        assert res_loss.p_setpoint_kw == 0.0

        # Al volver el enlace, el nodo fuerza 0 en el PCS en el siguiente ciclo
        proxy.default_fault = None
        clock.advance(0.6)
        bridge.sync_out()
        await node.step()  # dispara poll_connection
        for _ in range(30):
            if node.plant.connected:
                break
            await asyncio.sleep(0.02)
        assert node.plant.connected
        clock.advance(0.1)
        bridge.sync_out()
        await node.step()
        assert bank.holding[200] == 0
    finally:
        await node.stop()
        await proxy.stop()
        await srv.stop()


async def test_close_waits_bounded_during_stalled_call_and_node_stop() -> None:
    timeout_s = 0.08
    tr = PyModbusTransport("127.0.0.1", _free_closed_port(), timeout_s)
    assert tr._outer_s == pytest.approx(timeout_s * 1.5 + 0.1)

    class _SlowClient:
        connected = True

        async def read_holding_registers(self, *args: Any, **kwargs: Any) -> Any:
            await asyncio.sleep(2.0)
            return None

        def close(self) -> None:
            self.connected = False

    tr._client = _SlowClient()  # type: ignore[assignment]
    read_task = asyncio.create_task(tr.read("holding", 100, 1, 1))
    await asyncio.sleep(0.01)

    t0 = time.monotonic()
    await tr.close()
    close_elapsed = time.monotonic() - t0

    # close() no es instantáneo: espera hasta que _call termine por _outer_s
    assert close_elapsed >= tr._outer_s * 0.6
    assert close_elapsed <= tr._outer_s + 0.3
    assert not tr.connected
    with pytest.raises(PlantCommError, match="timeout Modbus"):
        await read_task

    # EdgeNode.stop() completa limpiamente aunque exista un _connect_task colgado en poll_connection()
    cfg = make_cfg(
        modbus={"timeout_s": timeout_s, "reconnect_min_s": 0.05},
        runtime={"cycle_ms": 100, "comm_loss_hold_s": 0.5, "startup_valid_cycles": 2},
    )
    node = build_node(cfg, host="127.0.0.1", port=_free_closed_port(), clock=ManualClock())

    async def stall_connect(self: Any) -> bool:
        await asyncio.sleep(2.0)
        return True

    with patch("open_bess_edge.modbus.transport.AsyncModbusTcpClient.connect", stall_connect):
        assert node.plant.poll_connection() is False
        await asyncio.sleep(0.01)
        assert node.plant._connect_task is not None
        t0 = time.monotonic()
        await node.stop()
        stop_elapsed = time.monotonic() - t0
    assert stop_elapsed <= 0.5
    assert node.state is NodeState.STOPPED
    assert not node.plant.connected
    assert node.plant._connect_task is None

    # También con un cliente atascado en escritura durante write_zero() en stop()
    node2 = build_node(cfg, host="127.0.0.1", port=_free_closed_port(), clock=ManualClock())
    node2.control_enabled = True

    class _SlowWriteClient:
        connected = True

        async def write_register(self, *args: Any, **kwargs: Any) -> Any:
            await asyncio.sleep(2.0)
            return None

        def close(self) -> None:
            self.connected = False

    node2.plant.transport._client = _SlowWriteClient()  # type: ignore[attr-defined]
    t0 = time.monotonic()
    await node2.stop()
    stop2_elapsed = time.monotonic() - t0
    assert stop2_elapsed <= cfg.modbus.timeout_s * 2 + tr._outer_s + 0.4
    assert node2.state is NodeState.STOPPED
    assert not node2.plant.connected
