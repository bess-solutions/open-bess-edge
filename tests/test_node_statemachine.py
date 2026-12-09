"""Máquina de estados con Hypothesis sobre EdgeNode con fallas aleatorias de telemetría, medidor y escritura (Fase 1.4)."""
from __future__ import annotations

import asyncio
import math
from typing import Sequence

from hypothesis import settings
from hypothesis import strategies as st
from hypothesis.stateful import RuleBasedStateMachine, initialize, invariant, rule

from open_bess_edge.errors import PlantCommError
from open_bess_edge.modbus.driver import ModbusPlant
from open_bess_edge.modbus.profile import load_profile
from open_bess_edge.models import NodeState
from open_bess_edge.runtime.clock import ManualClock
from open_bess_edge.runtime.node import CycleResult, EdgeNode
from open_bess_edge.sim.bridge import SimBridge
from open_bess_edge.sim.modbus_server import RegisterBank
from open_bess_edge.sim.plant import PlantModel
from tests.conftest import make_cfg
from tests.harness import s16


class _FaultyMemoryTransport:
    """Transporte Modbus en memoria con inyección determinista de fallas de lectura, escritura y enlace."""

    def __init__(self, bank: RegisterBank) -> None:
        self.bank = bank
        self._connected = False
        self.fail_connect = False
        self.fail_read = False
        self.fail_write = False
        self.ignore_write = False

    @property
    def connected(self) -> bool:
        return self._connected

    async def connect(self) -> bool:
        if self.fail_connect:
            self._connected = False
            raise PlantCommError("conexión rechazada simulada")
        self._connected = True
        return True

    async def close(self) -> None:
        self._connected = False

    async def read(self, function: str, address: int, count: int, unit: int) -> list[int]:
        if not self._connected:
            raise PlantCommError("sin conexión")
        if self.fail_read:
            self._connected = False
            raise PlantCommError("fallo de lectura inyectado")
        return self.bank.read(function, address, count)

    async def write(self, address: int, values: Sequence[int], unit: int) -> None:
        if not self._connected:
            raise PlantCommError("sin conexión")
        if self.fail_write:
            self._connected = False
            raise PlantCommError("fallo de escritura inyectado")
        if not self.ignore_write:
            self.bank.write(address, [int(v) & 0xFFFF for v in values])


class NodeResilienceStateMachine(RuleBasedStateMachine):
    """Ejercita EdgeNode frente a secuencias aleatorias de fallas y verifica invariantes de seguridad."""

    def __init__(self) -> None:
        super().__init__()
        self.loop = asyncio.new_event_loop()
        self.cfg = make_cfg(
            modbus={"verify_writes": True, "verify_every_n_cycles": 2, "reconnect_min_s": 0.05},
            runtime={"cycle_ms": 100, "comm_loss_hold_s": 0.5, "startup_valid_cycles": 2, "write_fail_safe_after": 2},
            grid_meter={"profile": "open_bess_edge_meter_reference", "host": "127.0.0.1", "port": 5020, "unit_id": 2},
            installation={
                "role": "grid_services",
                "constraints": {"max_grid_import_kw": 2000.0, "max_grid_export_kw": 2000.0, "p_grid_timeout_s": 0.5},
            },
        )
        self.clock = ManualClock()
        self.profile = load_profile("open_bess_edge_reference")
        self.meter_profile = load_profile("open_bess_edge_meter_reference")
        self.model = PlantModel()
        self.bank = RegisterBank()
        self.meter_bank = RegisterBank()
        self.bridge = SimBridge(self.profile, self.model, self.bank)
        self.meter_bridge = SimBridge(self.meter_profile, self.model, self.meter_bank)
        self.plant_tr = _FaultyMemoryTransport(self.bank)
        self.meter_tr = _FaultyMemoryTransport(self.meter_bank)
        self.plant = ModbusPlant(
            self.profile,
            self.plant_tr,
            1,
            reconnect_min_s=0.05,
            reconnect_max_s=0.2,
            mono=self.clock.mono,
            wall=self.clock.wall,
        )
        self.meter = ModbusPlant(
            self.meter_profile,
            self.meter_tr,
            2,
            reconnect_min_s=0.05,
            reconnect_max_s=0.2,
            mono=self.clock.mono,
            wall=self.clock.wall,
        )
        self.node = EdgeNode(self.cfg, self.plant, clock=self.clock, meter=self.meter)
        self.last_res: CycleResult | None = None
        self.last_good_mono: float | None = None
        self.trip_latched_without_reset = False

    def _run(self, coro: object) -> object:
        return self.loop.run_until_complete(coro)  # type: ignore[arg-type]

    @initialize()
    def start_node(self) -> None:
        self.bridge.sync_out()
        self.meter_bridge.sync_out()
        assert self._run(self.node.start(timeout_s=1.0)) is True
        for _ in range(2):
            self._step_once(0.1)

    def teardown(self) -> None:
        try:
            self._run(self.node.stop())
        finally:
            self.loop.close()

    def _step_once(self, dt: float) -> CycleResult:
        self.clock.advance(dt)
        self.model.tick(dt)
        self.bridge.sync_out()
        self.meter_bridge.sync_out()
        res = self.loop.run_until_complete(self.node.step())
        # Permite completar la tarea asíncrona de reconexión programada por poll_connection()
        self.loop.run_until_complete(asyncio.sleep(0))
        self.last_res = res
        if res.status not in ("COMM_HOLD", "TELEMETRY_COMM_ERROR"):
            self.last_good_mono = self.clock.mono()
        if self.node.safety.latched_codes:
            self.trip_latched_without_reset = True
        return res

    @rule(
        f_hz=st.floats(min_value=49.3, max_value=50.7, allow_nan=False, allow_infinity=False),
        v_v=st.floats(min_value=380.0, max_value=420.0, allow_nan=False, allow_infinity=False),
        site_load_kw=st.floats(min_value=-500.0, max_value=1500.0, allow_nan=False, allow_infinity=False),
        dt=st.sampled_from([0.1, 0.2, 0.4]),
    )
    def normal_step(self, f_hz: float, v_v: float, site_load_kw: float, dt: float) -> None:
        self.plant_tr.fail_connect = False
        self.plant_tr.fail_read = False
        self.plant_tr.fail_write = False
        self.plant_tr.ignore_write = False
        self.meter_tr.fail_read = False
        self.model.overrides.pop("cell_t_max_c", None)
        self.model.f_hz = f_hz
        self.model.v_v = v_v
        self.model.site_load_kw = site_load_kw
        self._step_once(dt)

    @rule(
        fail_connect=st.booleans(),
        dt=st.sampled_from([0.1, 0.3, 0.7]),
    )
    def telemetry_comm_fault(self, fail_connect: bool, dt: float) -> None:
        self.plant_tr.fail_connect = fail_connect
        self.plant_tr.fail_read = True
        self._step_once(dt)

    @rule(fail_meter=st.booleans(), dt=st.sampled_from([0.1, 0.3]))
    def meter_fault_step(self, fail_meter: bool, dt: float) -> None:
        self.plant_tr.fail_connect = False
        self.plant_tr.fail_read = False
        self.meter_tr.fail_read = fail_meter
        self._step_once(dt)

    @rule(ignore_only=st.booleans(), dt=st.sampled_from([0.1, 0.2]))
    def write_fault_step(self, ignore_only: bool, dt: float) -> None:
        self.plant_tr.fail_connect = False
        self.plant_tr.fail_read = False
        self.plant_tr.fail_write = not ignore_only
        self.plant_tr.ignore_write = ignore_only
        self._step_once(dt)

    @rule()
    def inject_overtemp_trip(self) -> None:
        self.plant_tr.fail_connect = False
        self.plant_tr.fail_read = False
        self.plant_tr.fail_write = False
        self.plant_tr.ignore_write = False
        self.model.overrides["cell_t_max_c"] = 62.0
        self._step_once(0.1)

    @rule()
    def clear_overtemp_without_reset(self) -> None:
        self.model.overrides.pop("cell_t_max_c", None)
        self._step_once(0.1)

    @rule()
    def explicit_reset(self) -> None:
        ok, _ = self.node.request_reset()
        if ok:
            self.trip_latched_without_reset = False

    @rule(p_kw=st.floats(min_value=-1200.0, max_value=1200.0, allow_nan=False, allow_infinity=False))
    def external_dispatch(self, p_kw: float) -> None:
        self.node.set_dispatch(p_kw)

    @invariant()
    def safety_and_bounds_hold(self) -> None:
        if self.last_res is None:
            return
        res = self.last_res
        p_nom = self.cfg.plant.p_nominal_kw
        q_max = self.cfg.volt_var.q_max_kvar

        # 1. Consignas y registros siempre finitos y dentro de límites nominales
        assert math.isfinite(res.p_setpoint_kw)
        assert math.isfinite(res.q_setpoint_kvar)
        assert -p_nom <= res.p_setpoint_kw <= p_nom
        assert -q_max <= res.q_setpoint_kvar <= q_max
        assert abs(s16(self.bank.holding[200])) <= p_nom
        assert abs(s16(self.bank.holding[201])) <= q_max

        # 2. Si telemetría supera comm_loss_hold_s sin refrescarse -> consigna 0 y estado seguro
        if self.last_good_mono is not None:
            stale_s = self.clock.mono() - self.last_good_mono
            if stale_s > self.cfg.runtime.comm_loss_hold_s:
                assert self.node.state in (NodeState.SAFE_STATE, NodeState.TRIPPED)
                assert res.p_setpoint_kw == 0.0
                assert res.q_setpoint_kvar == 0.0
                if res.commit_ok and self.plant.connected:
                    assert s16(self.bank.holding[200]) == 0
                    assert s16(self.bank.holding[201]) == 0

        # 3. Ningún disparo enclavado se libera sin reset explícito exitoso
        if self.trip_latched_without_reset:
            assert bool(self.node.safety.latched_codes)
            assert self.node.state is not NodeState.RUNNING


_active_settings = settings.default
TestNodeResilienceStateMachine = NodeResilienceStateMachine.TestCase
if _active_settings.max_examples >= 1000:
    TestNodeResilienceStateMachine.settings = settings(
        max_examples=_active_settings.max_examples,
        stateful_step_count=max(_active_settings.stateful_step_count, 50),
        deadline=None,
    )
else:
    TestNodeResilienceStateMachine.settings = settings(
        max_examples=35,
        stateful_step_count=30,
        deadline=None,
    )
