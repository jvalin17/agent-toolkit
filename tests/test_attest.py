"""Tests for gate/attest.py helpers."""

import json
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).parent.parent))

from gate import attest
from gate.attest import _normalize_python_cmd


def test_normalize_python_cmd_uses_active_interpreter():
    assert _normalize_python_cmd(["python3", "-m", "pytest", "-q"])[0] == sys.executable
    assert _normalize_python_cmd(["python", "-V"])[0] == sys.executable


def test_normalize_python_cmd_leaves_other_commands():
    assert _normalize_python_cmd(["npm", "test"]) == ["npm", "test"]


@pytest.mark.parametrize("package", [
    {"name": "shop"}, {"name": "shop", "scripts": {"build": "vite build"}},
    {"name": "shop", "scripts": {"test": 'echo "Error: no test specified" && exit 1'}},
])
def test_a_package_without_a_test_script_is_said_to_have_run_no_tests(tmp_path, monkeypatch, package):
    monkeypatch.delenv("PYTEST_CURRENT_TEST", raising=False)
    monkeypatch.setattr(attest, "run_command", lambda *_args, **_kwargs: pytest.fail("nothing to run"))
    (tmp_path / "package.json").write_text(json.dumps(package))

    result = attest.detect_and_run_tests(tmp_path, {})

    assert result.passed and attest.not_run(result.detail)
