import asyncio
import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

from open_bess_edge import __version__
from open_bess_edge.cli import main
from open_bess_edge.runtime.audit import GENESIS, AuditLog, verify_chain
from open_bess_edge.runtime.health import HealthServer
from tests.harness import Harness

ROOT = Path(__file__).resolve().parents[1]


# ---------------------------------------------------------------- auditoría
def test_audit_chain_verifies_and_detects_tampering(tmp_path):
    p = tmp_path / "a.jsonl"
    a = AuditLog(p)
    for i in range(20):
        a.event("X", 1000.0 + i, i=i)
    cp = a.checkpoint()
    a.close()
    assert verify_chain([p])[0]
    lines = p.read_text().splitlines()
    # 1. alteración de contenido
    bad = json.loads(lines[5]); bad["data"]["i"] = 999
    t1 = tmp_path / "t1.jsonl"; t1.write_text("\n".join(lines[:5] + [json.dumps(bad)] + lines[6:]) + "\n")
    ok, msg = verify_chain([t1]); assert not ok and "alterado" in msg
    # 2. borrado de un registro
    t2 = tmp_path / "t2.jsonl"; t2.write_text("\n".join(lines[:5] + lines[6:]) + "\n")
    ok, msg = verify_chain([t2]); assert not ok
    # 3. reordenamiento
    t3 = tmp_path / "t3.jsonl"; t3.write_text("\n".join(lines[:4] + [lines[5], lines[4]] + lines[6:]) + "\n")
    assert not verify_chain([t3])[0]
    # 4. línea ilegible
    t4 = tmp_path / "t4.jsonl"; t4.write_text("\n".join(lines[:3]) + "\nno-json\n")
    assert not verify_chain([t4])[0]
    # 5. truncado de la cola: sin anclaje externo el prefijo valida, con checkpoint falla
    t5 = tmp_path / "t5.jsonl"; t5.write_text("\n".join(lines[:-1]) + "\n")
    assert verify_chain([t5])[0]
    ok_seq, msg_seq = verify_chain([t5], expected_seq=cp["seq"])
    assert not ok_seq and "truncado" in msg_seq
    ok_hash, msg_hash = verify_chain([t5], expected_hash=cp["hash"])
    assert not ok_hash and "truncado" in msg_hash
    assert verify_chain([p], expected_seq=cp["seq"], expected_hash=cp["hash"])[0]


def test_audit_resume_and_rotation(tmp_path):
    p = tmp_path / "a.jsonl"
    a = AuditLog(p, max_bytes=10_000, backups=3)
    for i in range(200):
        a.event("X", 1.0 + i, pad="x" * 100)
    a.close()
    files = sorted(tmp_path.glob("a.jsonl*"))
    assert len(files) >= 2
    # reanudar: la cadena continúa
    b = AuditLog(p, max_bytes=10_000, backups=3)
    rec = b.event("AFTER", 999.0)
    b.close()
    chain = [tmp_path / "a.jsonl.3", tmp_path / "a.jsonl.2", tmp_path / "a.jsonl.1", p]
    existing = [c for c in chain if c.exists()]
    ok, msg = verify_chain(existing[-2:])
    assert ok, msg
    assert rec["seq"] > 200


def test_audit_memory_only_ring():
    a = AuditLog(None, ring=5)
    for i in range(10):
        a.event("K", float(i))
    assert len(a.ring) == 5 and a.ring[-1]["seq"] == 10


# ---------------------------------------------------------------- salud HTTP
async def http(port, method, path, headers=None):
    r, w = await asyncio.open_connection("127.0.0.1", port)
    hdr = "".join(f"{k}: {v}\r\n" for k, v in (headers or {}).items())
    w.write(f"{method} {path} HTTP/1.1\r\nHost: x\r\n{hdr}\r\n".encode())
    await w.drain()
    data = await asyncio.wait_for(r.read(), 3.0)
    w.close()
    head, _, body = data.partition(b"\r\n\r\n")
    return int(head.split()[1]), body.decode()


@pytest.mark.e2e
async def test_health_endpoints_and_reset():
    hh = await Harness().start()
    hs = HealthServer(hh.node, "127.0.0.1", 0, reset_token=None)
    port = await hs.start()
    try:
        assert (await http(port, "GET", "/health"))[0] == 200          # arrancando (INIT/STARTING)
        await hh.cycle(5)
        code, body = await http(port, "GET", "/ready"); assert code == 200 and body.strip() == "RUNNING"
        code, body = await http(port, "GET", "/status")
        st = json.loads(body)
        assert code == 200 and st["state"] == "RUNNING" and st["profile"] == "open_bess_edge_reference"
        code, body = await http(port, "GET", "/metrics")
        assert code == 200 and "obe_cycles_total" in body and 'obe_node_state{state="RUNNING"} 1' in body
        assert (await http(port, "GET", "/nada"))[0] == 404
        assert (await http(port, "POST", "/health"))[0] == 404
        # disparo -> readiness 503 y reset condicionado
        hh.env.plant.overrides["cell_t_max_c"] = 60.0
        await hh.cycle()
        assert (await http(port, "GET", "/ready"))[0] == 503
        code, body = await http(port, "POST", "/reset")
        assert code == 409 and json.loads(body)["ok"] is False
        hh.env.plant.overrides["cell_t_max_c"] = 30.0
        await hh.cycle()
        code, body = await http(port, "POST", "/reset")
        assert code == 200 and json.loads(body)["ok"] is True
        # el lazo se detiene => liveness 503
        hh.clock.advance(10.0)
        assert (await http(port, "GET", "/health"))[0] == 503
    finally:
        await hs.stop()
        await hh.stop()


@pytest.mark.e2e
async def test_reset_requires_token_and_remote_bind_is_refused_without_token():
    hh = await Harness().start()
    hs = HealthServer(hh.node, "127.0.0.1", 0, reset_token="s3cret-token")
    port = await hs.start()
    hs2 = HealthServer(hh.node, "0.0.0.0", 0, reset_token=None)     # noqa: S104 - prueba del rechazo
    port2 = await hs2.start()
    try:
        assert (await http(port, "POST", "/reset"))[0] == 403
        assert (await http(port, "POST", "/reset", {"X-Reset-Token": "wrong"}))[0] == 403
        assert (await http(port, "POST", "/reset", {"X-Reset-Token": "s3cret-token"}))[0] in (200, 409)
        assert (await http(port2, "POST", "/reset"))[0] == 403
    finally:
        await hs.stop(); await hs2.stop(); await hh.stop()


@pytest.mark.e2e
async def test_health_survives_garbage_requests():
    hh = await Harness().start()
    hs = HealthServer(hh.node, "127.0.0.1", 0)
    port = await hs.start()
    try:
        for payload in (b"\x00\x01\x02garbage\r\n\r\n", b"GET\r\n\r\n", b"A" * 20000 + b"\r\n\r\n"):
            r, w = await asyncio.open_connection("127.0.0.1", port)
            w.write(payload); await w.drain()
            try:
                await asyncio.wait_for(r.read(), 3.0)
            except (asyncio.TimeoutError, ConnectionError):
                pass
            w.close()
        assert (await http(port, "GET", "/health"))[0] == 200
    finally:
        await hs.stop(); await hh.stop()


# ---------------------------------------------------------------- CLI
def test_cli_version_profile_info_check_config_and_errors(capsys, tmp_path):
    assert main(["version"]) == 0 and __version__ in capsys.readouterr().out
    assert main(["profile-info"]) == 0 and "open_bess_edge_reference" in capsys.readouterr().out
    assert main(["profile-info", "huawei_sun2000"]) == 0
    info = json.loads(capsys.readouterr().out)
    assert info["mode"] == "monitor-only" and info["verification"] == "unverified"
    assert main(["profile-info", "open_bess_edge_reference"]) == 0 and '"control"' in capsys.readouterr().out
    assert main(["check-config", str(ROOT / "config" / "edge_config.yaml")]) == 0
    assert "Configuración válida" in capsys.readouterr().out
    bad = tmp_path / "bad.yaml"; bad.write_text("plant: {p_nominal_kw: -1}\n")
    assert main(["check-config", str(bad)]) == 2 and "ERROR" in capsys.readouterr().err
    assert main(["profile-info", "no_existe"]) == 2
    assert main(["run", "--config", str(tmp_path / "nada.yaml")]) == 2


def test_cli_verify_audit(tmp_path, capsys):
    p = tmp_path / "a.jsonl"
    a = AuditLog(p); a.event("X", 1.0); a.event("Y", 2.0); a.close()
    assert main(["verify-audit", str(p)]) == 0 and "OK" in capsys.readouterr().out
    p.write_text(p.read_text().replace('"X"', '"Z"'))
    assert main(["verify-audit", str(p)]) == 2 and "FALLO" in capsys.readouterr().out


def test_verify_chain_empty_log_with_zero_checkpoint(tmp_path):
    p = tmp_path / "empty.jsonl"
    a = AuditLog(p)
    cp = a.checkpoint()
    a.close()
    assert cp == {"seq": 0, "hash": GENESIS}

    assert verify_chain([p])[0] is True
    assert verify_chain([p], expected_seq=0)[0] is True
    assert verify_chain([p], expected_hash=cp["hash"])[0] is True
    assert verify_chain([p], expected_seq=cp["seq"], expected_hash=cp["hash"])[0] is True

    ok_seq, msg_seq = verify_chain([p], expected_seq=1)
    assert ok_seq is False and "truncado" in msg_seq
    ok_hash, msg_hash = verify_chain([p], expected_hash="a" * 64)
    assert ok_hash is False and "truncado" in msg_hash

    p_nonempty = tmp_path / "one.jsonl"
    b = AuditLog(p_nonempty)
    b.event("EVT", 1.0)
    b.close()
    ok_nonempty, msg_nonempty = verify_chain([p_nonempty], expected_seq=0)
    assert ok_nonempty is False and "truncado" in msg_nonempty


def test_cli_verify_audit_expected_and_checkpoint_flags(tmp_path, capsys):
    p = tmp_path / "audit.jsonl"
    a = AuditLog(p)
    for i in range(3):
        a.event("EVT", 10.0 + i, idx=i)
    cp = a.checkpoint()
    a.close()

    cp_path = tmp_path / "checkpoint.json"
    cp_path.write_text(json.dumps(cp), encoding="utf-8")

    assert main(["verify-audit", str(p), "--expected-seq", str(cp["seq"]), "--expected-hash", cp["hash"]]) == 0
    assert "OK:" in capsys.readouterr().out

    assert main(["verify-audit", str(p), "--checkpoint", str(cp_path)]) == 0
    assert "OK:" in capsys.readouterr().out

    # Checkpoints con un solo campo
    cp_seq_only = tmp_path / "cp_seq.json"
    cp_seq_only.write_text(json.dumps({"seq": cp["seq"]}), encoding="utf-8")
    assert main(["verify-audit", str(p), "--checkpoint", str(cp_seq_only)]) == 0
    assert "OK:" in capsys.readouterr().out

    cp_hash_only = tmp_path / "cp_hash.json"
    cp_hash_only.write_text(json.dumps({"hash": cp["hash"]}), encoding="utf-8")
    assert main(["verify-audit", str(p), "--checkpoint", str(cp_hash_only)]) == 0
    assert "OK:" in capsys.readouterr().out

    # Log vacío con checkpoint seq=0 / GENESIS vía CLI
    empty_p = tmp_path / "empty.jsonl"
    empty_log = AuditLog(empty_p)
    empty_cp = empty_log.checkpoint()
    empty_log.close()
    empty_cp_path = tmp_path / "empty_cp.json"
    empty_cp_path.write_text(json.dumps(empty_cp), encoding="utf-8")
    assert main(["verify-audit", str(empty_p), "--checkpoint", str(empty_cp_path)]) == 0
    assert "OK:" in capsys.readouterr().out
    assert main(["verify-audit", str(empty_p), "--expected-seq", "0", "--expected-hash", GENESIS]) == 0
    assert "OK:" in capsys.readouterr().out

    # Truncar última línea -> FALLO con código 2
    lines = p.read_text(encoding="utf-8").splitlines()
    p.write_text("\n".join(lines[:-1]) + "\n", encoding="utf-8")

    assert main(["verify-audit", str(p), "--expected-seq", str(cp["seq"]), "--expected-hash", cp["hash"]]) == 2
    assert "FALLO" in capsys.readouterr().out

    assert main(["verify-audit", str(p), "--checkpoint", str(cp_path)]) == 2
    assert "FALLO" in capsys.readouterr().out

    # Rutas de error (todas devuelven 2 con ERROR en stderr)
    assert main(["verify-audit", str(p), "--checkpoint", str(cp_path), "--expected-seq", str(cp["seq"])]) == 2
    assert "ERROR:" in capsys.readouterr().err
    assert main(["verify-audit", str(p), "--checkpoint", str(cp_path), "--expected-hash", cp["hash"]]) == 2
    assert "ERROR:" in capsys.readouterr().err

    assert main(["verify-audit", str(p), "--checkpoint", str(tmp_path / "no_cp.json")]) == 2
    assert "ERROR:" in capsys.readouterr().err

    bad_json = tmp_path / "bad_json.json"
    bad_json.write_text("{malformed", encoding="utf-8")
    assert main(["verify-audit", str(p), "--checkpoint", str(bad_json)]) == 2
    assert "ERROR:" in capsys.readouterr().err

    for idx, payload in enumerate([
        [],
        {},
        {"seq": None},
        {"hash": None},
        {"seq": None, "hash": None},
        {"seq": True},
        {"seq": -1},
        {"hash": ""},
        {"hash": "   "},
        {"hash": 123},
    ]):
        invalid_cp = tmp_path / f"invalid_cp_{idx}.json"
        invalid_cp.write_text(json.dumps(payload), encoding="utf-8")
        assert main(["verify-audit", str(p), "--checkpoint", str(invalid_cp)]) == 2
        assert "ERROR:" in capsys.readouterr().err

    assert main(["verify-audit", str(p), "--expected-seq", "-1"]) == 2
    assert "ERROR:" in capsys.readouterr().err
    assert main(["verify-audit", str(p), "--expected-hash", ""]) == 2
    assert "ERROR:" in capsys.readouterr().err
    assert main(["verify-audit", str(p), "--expected-hash", "   "]) == 2
    assert "ERROR:" in capsys.readouterr().err
    assert main(["verify-audit", str(tmp_path / "missing_audit.jsonl")]) == 2
    assert "ERROR:" in capsys.readouterr().err


@pytest.mark.slow
def test_cli_simulate_end_to_end_subprocess():
    env = {**os.environ, "PYTHONPATH": str(ROOT / "src")}
    out = subprocess.run([sys.executable, "-m", "open_bess_edge", "simulate", "--duration", "10"], capture_output=True,
                         text=True, timeout=60, cwd=ROOT, env=env)
    assert out.returncode == 0, out.stderr
    assert "FFR_CONTINGENCY" in out.stdout and "213.3" in out.stdout and "overruns=" in out.stdout
