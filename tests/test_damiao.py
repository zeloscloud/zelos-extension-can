"""Damiao USB2CAN: frames from an adapter on a pty, through the extension, to decoded values."""

import contextlib
import json
import os
import sys
import threading
import time
import tty
from pathlib import Path

import pytest
import zelos_sdk
from zelos_can.damiao import COMM_ERROR
from zelos_sdk.extensions import load_config

from zelos_extension_can.cli.app import _create_codecs, resolve_advanced

GM6020_DBC = Path(__file__).parent / "files" / "gm6020.dbc"
SCHEMA_PATH = Path(__file__).parents[1] / "config.schema.json"
# Captured GM6020 motor 1 feedback: std id 0x205, angle 6182, 0 rpm, current -89, 24 C.
CAPTURED = bytes.fromhex("AA 11 08 05 02 00 00 18 26 00 00 FF A7 18 00 55")


def _frame(cmd=0x11, flags=8, can_id=0x205, data=bytes(8)):
    return bytes([0xAA, cmd, flags]) + can_id.to_bytes(4, "little") + data + b"\x55"


def _wait(probe, timeout=5.0):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        try:
            if (value := probe()) is not None:
                return value
        except (KeyError, AttributeError):
            pass
        time.sleep(0.02)
    pytest.fail("timed out")


@pytest.mark.skipif(sys.platform == "win32", reason="needs a pty")
def test_adapter_frames_decode_through_the_extension(tmp_path, caplog):
    """An adapter emulated on a pty, configured by its form label, decoded from the DBC."""
    master, slave = os.openpty()
    tty.setraw(slave)  # binary-safe before pyserial opens it
    os.set_blocking(master, False)  # a stalled reader must not hang the emulator
    stop = threading.Event()
    noise = b"\x00\xaa\x13" + _frame(cmd=0x00) + _frame(cmd=COMM_ERROR)

    def adapter():
        while not stop.is_set():
            with contextlib.suppress(BlockingIOError):
                os.write(master, noise + CAPTURED)
            time.sleep(0.01)

    emulator = threading.Thread(target=adapter, daemon=True)
    bus = {
        "interface": "Damiao USB2CAN (serial)",
        "name": "dm",
        "channel": os.ttyname(slave),
        "database_files": [str(GM6020_DBC)],
        # A macOS pty refuses non-standard rates such as the default 921600.
        "config_json": json.dumps({"serial_baudrate": 115200}),
    }
    config_path = tmp_path / "config.json"
    config_path.write_text(json.dumps({"buses": [bus]}))
    config = load_config(config_path=config_path, schema_path=SCHEMA_PATH)
    cache = zelos_sdk.TraceSourceCache("CAN")
    ((codec, _),) = _create_codecs(config, GM6020_DBC, resolve_advanced(config), cache)
    emulator.start()
    try:
        codec.start()

        def value(signal):
            return lambda: cache[f"dm/GM6020_Feedback_1/{signal}"].get()

        assert _wait(value("angle")) == 6182
        assert _wait(value("speed")) == 0
        assert _wait(value("torque_current")) == -89
        assert _wait(value("temperature")) == 24
        # Sending is refused at the adapter, after the action queued it.
        codec.send_raw("0x200", "00 00 00 00 00 00 00 00")
        assert "not supported" in _wait(
            lambda: codec.get_tx_state()["bus"]["health"].get("detail") or None
        )
    finally:
        stop.set()
        emulator.join(timeout=2)
        if codec.running:
            codec.stop()
        os.close(master)
        os.close(slave)
    errors = [r for r in caplog.records if "communication error" in r.getMessage()]
    assert len(errors) == 1  # one per minute
