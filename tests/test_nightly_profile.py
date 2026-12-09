"""Pruebas de perfil nocturno de Hypothesis (>= 1000 ejemplos) con aislamiento por subproceso."""
from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path

from hypothesis import settings

ROOT = Path(__file__).resolve().parents[1]


def test_nightly_profile_registered_and_default_ci_fast() -> None:
    from tests import test_node_statemachine

    nightly = settings.get_profile("nightly")
    assert nightly.max_examples >= 1000
    assert nightly.stateful_step_count >= 50
    assert nightly.deadline is None

    s = test_node_statemachine.TestNodeResilienceStateMachine.settings
    assert s.max_examples == 35
    assert s.stateful_step_count == 30
    assert s.deadline is None


def test_nightly_profile_env_override_subprocess() -> None:
    script = (
        "import tests.conftest\n"
        "from tests.test_node_statemachine import TestNodeResilienceStateMachine\n"
        "s = TestNodeResilienceStateMachine.settings\n"
        "assert s.max_examples >= 1000, s.max_examples\n"
        "assert s.stateful_step_count >= 50, s.stateful_step_count\n"
        "assert s.deadline is None, s.deadline\n"
        "print(f'ok:{s.max_examples}:{s.stateful_step_count}')\n"
    )
    env = {**os.environ, "HYPOTHESIS_PROFILE": "nightly", "PYTHONPATH": f"{ROOT / 'src'}{os.pathsep}{ROOT}"}
    res = subprocess.run(
        [sys.executable, "-c", script],
        capture_output=True,
        text=True,
        timeout=30,
        cwd=ROOT,
        env=env,
    )
    assert res.returncode == 0, res.stderr or res.stdout
    assert "ok:1000:50" in res.stdout


def test_nightly_profile_pytest_cli_flag_subprocess() -> None:
    script = (
        "import pytest\n"
        "rc = pytest.main(['--collect-only', '-q', '--hypothesis-profile=nightly', 'tests/test_node_statemachine.py'])\n"
        "assert rc == 0, rc\n"
        "from tests.test_node_statemachine import TestNodeResilienceStateMachine\n"
        "s = TestNodeResilienceStateMachine.settings\n"
        "assert s.max_examples >= 1000, s.max_examples\n"
        "assert s.stateful_step_count >= 50, s.stateful_step_count\n"
        "assert s.deadline is None, s.deadline\n"
        "print(f'cli_ok:{s.max_examples}:{s.stateful_step_count}')\n"
    )
    env = {k: v for k, v in os.environ.items() if k != "HYPOTHESIS_PROFILE"}
    env["PYTHONPATH"] = f"{ROOT / 'src'}{os.pathsep}{ROOT}"
    res = subprocess.run(
        [sys.executable, "-c", script],
        capture_output=True,
        text=True,
        timeout=30,
        cwd=ROOT,
        env=env,
    )
    assert res.returncode == 0, res.stderr or res.stdout
    assert "cli_ok:1000:50" in res.stdout
