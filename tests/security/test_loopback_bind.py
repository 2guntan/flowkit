"""Process-level contract: FlowKit must never bind outside loopback."""

import os
import subprocess
import sys


def _import_config_with(**environment):
    return subprocess.run(
        [sys.executable, "-c", "import agent.config"],
        cwd=os.getcwd(),
        env={**os.environ, **environment},
        capture_output=True,
        text=True,
        check=False,
    )


def test_api_host_rejects_all_interfaces():
    result = _import_config_with(API_HOST="0.0.0.0")

    assert result.returncode != 0
    assert "API_HOST must be a loopback address" in result.stderr


def test_websocket_host_rejects_lan_interface():
    result = _import_config_with(WS_HOST="192.168.1.50")

    assert result.returncode != 0
    assert "WS_HOST must be a loopback address" in result.stderr


def test_loopback_addresses_are_accepted():
    result = _import_config_with(API_HOST="127.0.0.1", WS_HOST="::1")

    assert result.returncode == 0
