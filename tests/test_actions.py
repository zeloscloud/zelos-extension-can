"""Tests for the free-floating action surface in ``zelos_extension_can.actions``.

The action functions are thin shims over ``CanCodec`` methods, but the routing
layer they add (``CAN_CODECS`` dict lookup, error on unknown codec, the
discovery action) is its own thing and worth covering directly.
"""

from __future__ import annotations

import itertools
import json
import logging
import sys
import time
import tomllib
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

import pytest
import zelos_sdk
from zelos_can.bus import driver_library
from zelos_can.codec import CanCodec
from zelos_sdk.extensions.actions import get_standalone_actions

from zelos_extension_can import ACTION_PREFIX, actions

_REAL_DISCOVER = actions.gs_usb.discover

DBC_PATH = Path(__file__).parent / "files" / "test.dbc"


_channels = itertools.count()


def _make_codec(bus_name: str) -> CanCodec:
    """A started codec on its own python-can virtual channel and trace namespace."""
    channel = f"ext-actions-{next(_channels)}"
    cfg = {"interface": "virtual", "channel": channel, "database_files": [str(DBC_PATH)]}
    codec = CanCodec(cfg, namespace=zelos_sdk.TraceNamespace(channel), bus_name=bus_name)
    codec.start()
    return codec


def _eventually(pred, timeout: float = 3.0) -> bool:
    deadline = time.monotonic() + timeout
    while not pred() and time.monotonic() < deadline:
        time.sleep(0.01)
    return pred()


@pytest.fixture
def two_codecs():
    """Two registered codecs ('busA', 'busB') in actions.CAN_CODECS; both
    cleaned up + the registry drained on teardown."""
    a = _make_codec("busA")
    b = _make_codec("busB")
    actions.CAN_CODECS["busA"] = a
    actions.CAN_CODECS["busB"] = b
    yield a, b
    actions.CAN_CODECS.pop("busA", None)
    actions.CAN_CODECS.pop("busB", None)
    a.stop()
    b.stop()


class TestRegistry:
    def test_list_codecs_reflects_registry(self, two_codecs):
        assert actions.list_codecs() == {"codecs": ["busA", "busB"]}

    def test_list_codecs_returns_sorted_output_regardless_of_insert_order(self):
        # Insert in reverse to prove the sort isn't an artifact of dict order.
        b = _make_codec("busB")
        a = _make_codec("busA")
        actions.CAN_CODECS["busB"] = b
        actions.CAN_CODECS["busA"] = a
        try:
            assert actions.list_codecs() == {"codecs": ["busA", "busB"]}
        finally:
            actions.CAN_CODECS.pop("busA", None)
            actions.CAN_CODECS.pop("busB", None)
            a.stop()
            b.stop()

    def test_list_codecs_empty_when_nothing_registered(self):
        # The fixture isn't applied here — CAN_CODECS should be empty between
        # tests. Defensive: assert it's empty so a leak from another test
        # fails loudly here instead of silently.
        assert actions.CAN_CODECS == {}
        assert actions.list_codecs() == {"codecs": []}

    def test_unknown_codec_raises_with_available_list(self, two_codecs):
        with pytest.raises(ValueError, match="Unknown CAN codec 'nope'"):
            actions.get_tx_state("nope")


class TestDispatch:
    def test_get_tx_state_routes_to_named_codec(self, two_codecs):
        a, b = two_codecs
        assert actions.get_tx_state("busA")["bus"]["name"] == "busA"
        assert actions.get_tx_state("busB")["bus"]["name"] == "busB"

    def test_list_messages_routes_to_named_codec(self, two_codecs):
        # Both codecs use the same DBC, so the count matches; the `bus` field
        # is what proves dispatch landed on the right instance.
        assert actions.list_messages("busA")["bus"] == "busA"
        assert actions.list_messages("busB")["bus"] == "busB"

    def test_describe_message_routes_to_named_codec(self, two_codecs):
        msg_name = actions.list_messages("busA")["messages"][0]["name"]
        desc = actions.describe_message("busA", msg_name)
        assert desc["bus"] == "busA"
        assert desc["message"]["name"] == msg_name

    def test_encode_preview_routes_to_named_codec(self, two_codecs):
        result = actions.encode_preview("busA", "DUT_Command", '{"state_request": 1}')
        assert "data_hex" in result
        assert "can_id" in result

    def test_send_raw_routes_to_named_codec(self, two_codecs):
        # Each codec receives its own sends, on its own channel only.
        def received(bus):
            return actions.get_tx_state(bus)["bus"]["metrics"]["messages_received"]

        actions.send_raw("busA", "0x100", "01 02 03 04")
        assert _eventually(lambda: received("busA") == 1)
        assert received("busB") == 0

    def test_stop_periodic_routes_to_named_codec(self, two_codecs):
        # stop_periodic on an unknown task_id is a no-op success — we only need
        # to confirm it executes through the named codec without raising.
        result = actions.stop_periodic("busB", "nonexistent")
        assert result == {"task_id": "nonexistent", "stopped": False}


class TestUnsetCodec:
    """Called as the agent calls them: without `codec`, the only bus answers; with two
    configured, the action names them."""

    def test_no_action_requires_codec(self):
        schemas = [v._action.to_schema() for v in vars(actions).values() if hasattr(v, "_action")]
        takes_codec = [s for s in schemas if "codec" in s["properties"]]
        assert len(takes_codec) == 27
        assert not [s["title"] for s in takes_codec if "codec" in s.get("required", [])]

    def test_unset_codec_is_the_only_bus(self):
        codec = _make_codec("busA")
        actions.CAN_CODECS["busA"] = codec
        execute = zelos_sdk.actions_registry.execute
        try:
            assert execute("get_tx_state", {}).value["bus"]["name"] == "busA"
            assert execute("get_tx_state", {"codec": None}).value["bus"]["name"] == "busA"
            assert execute("list_messages", {}).value["bus"] == "busA"
        finally:
            actions.CAN_CODECS.pop("busA", None)
            codec.stop()

    def test_unset_codec_among_several_names_them(self, two_codecs):
        with pytest.raises(RuntimeError, match=r"Set codec\. Available: \['busA', 'busB'\]"):
            zelos_sdk.actions_registry.execute("get_tx_state", {})


class TestStandaloneConvert:
    """The ``convert`` action.

    Declared ``standalone=True``, so it also runs in a one-shot interpreter with
    no extension process, no bus, and nothing listening for its logs. Raising is the only
    failure signal a caller gets, because a plain return means "no verdict",
    which the wire maps to DONE.
    """

    def _log(self, tmp_path: Path) -> Path:
        src = tmp_path / "capture.log"
        src.write_text("(0.0) can0 100#0011223344556677\n")
        return src

    def test_missing_input_raises(self, tmp_path):
        with pytest.raises(FileNotFoundError, match="Input file not found"):
            actions.convert(input_file=str(tmp_path / "missing.log"))

    def test_unsupported_format_raises(self, tmp_path):
        src = tmp_path / "capture.wat"
        src.write_text("nope")
        with pytest.raises(ValueError, match="Unsupported format"):
            actions.convert(input_file=str(src))

    def test_no_database_anywhere_converts_raw_only(self, tmp_path):
        src = self._log(tmp_path)
        with patch.object(actions, "_configured_databases", return_value=([], None)):
            result = actions.convert(input_file=str(src))
        assert result["database_files"] == []
        assert Path(result["output_file"]).is_file()

    def test_a_multi_cluster_arxml_needs_its_cluster(self, tmp_path):
        src, arxml = self._log(tmp_path), str(DBC_PATH.parent / "two-clusters.arxml")
        with pytest.raises(Exception, match="select one with `cluster`"):
            actions.convert(input_file=str(src), database_files=[arxml])
        result = actions.convert(
            input_file=str(src), database_files=[arxml], cluster="CanB", force=True
        )
        assert Path(result["output_file"]).is_file()

    def test_missing_database_raises(self, tmp_path):
        src = self._log(tmp_path)
        with pytest.raises(FileNotFoundError, match="CAN database file not found"):
            actions.convert(input_file=str(src), database_files=[str(tmp_path / "nope.dbc")])

    def test_every_database_decodes(self, tmp_path):
        # 0x64 is test.dbc's; 0x100 only the second file's.
        src = tmp_path / "capture.log"
        src.write_text("(0.0) can0 064#0000000000000000\n(0.1) can0 100#00\n")
        extra = tmp_path / "extra.dbc"
        extra.write_text(
            'VERSION ""\nBU_: A\nBO_ 256 Extra: 1 A\n SG_ x : 0|8@1+ (1,0) [0|0] "" A\n'
        )
        params = {"input_file": str(src), "database_files": [str(DBC_PATH), str(extra)]}
        result = zelos_sdk.actions_registry.execute("convert", params).value
        assert result["database_files"] == [str(DBC_PATH), str(extra)]
        assert (result["frames_decoded"], result["frames_undefined"]) == (2, 0)

    def test_output_onto_input_refused(self, tmp_path):
        src = self._log(tmp_path)
        with pytest.raises(ValueError, match="same as input"):
            actions.convert(input_file=str(src), output_file=str(src), force=True)
        assert src.is_file()

    def test_existing_output_without_force_raises(self, tmp_path):
        src = self._log(tmp_path)
        dest = tmp_path / "capture.trz"
        dest.write_text("occupied")
        with pytest.raises(FileExistsError, match="Output exists"):
            actions.convert(
                input_file=str(src), database_files=[str(DBC_PATH)], output_file=str(dest)
            )


class TestCsvHeader:
    """python-can's CSVReader skips the header unread, so a CSV from another
    tool must be rejected before conversion, not mid-file."""

    FOREIGN_HEADER = "Time Stamp,ID,Extended,Dir,Bus,LEN,D1,D2\n"

    def _foreign_csv(self, tmp_path: Path) -> Path:
        src = tmp_path / "savvycan.csv"
        src.write_text(self.FOREIGN_HEADER + "166064,00000064,false,Rx,0,2,01,02\n")
        return src

    def _assert_names_both_layouts(self, err: pytest.ExceptionInfo) -> None:
        message = str(err.value)
        assert "timestamp,arbitration_id,extended,remote,error,dlc,data" in message
        assert "arbitration_id in hex" in message
        assert "base64" in message
        assert "Found columns: Time Stamp,ID,Extended,Dir,Bus,LEN,D1,D2." in message

    def test_action_rejects_a_foreign_header(self, tmp_path):
        src = self._foreign_csv(tmp_path)
        with pytest.raises(ValueError) as err:
            actions.convert(input_file=str(src), database_files=[str(DBC_PATH)])
        self._assert_names_both_layouts(err)
        assert not src.with_suffix(".trz").exists()

    def test_cli_path_rejects_a_foreign_header(self, tmp_path):
        from zelos_can.converter import _convert_with_progress

        src = self._foreign_csv(tmp_path)
        output = tmp_path / "out.trz"
        with pytest.raises(ValueError) as err:
            _convert_with_progress(src, [DBC_PATH], output, verbose=False)
        self._assert_names_both_layouts(err)
        assert not output.exists()

    def test_python_can_csv_converts(self, tmp_path):
        import can

        src = tmp_path / "capture.csv"
        with can.CSVWriter(str(src)) as writer:
            for i in range(3):
                writer.on_message_received(
                    can.Message(
                        timestamp=1704067200.0 + i,
                        arbitration_id=0x64,
                        is_extended_id=False,
                        data=bytes(8),
                    )
                )

        result = actions.convert(input_file=str(src), database_files=[str(DBC_PATH)])

        assert (result["frames"], result["frames_decoded"], result["frames_undefined"]) == (3, 3, 0)
        assert Path(result["output_file"]).is_file()


class TestOpenInApp:
    """`_open_in_app`'s opener contract.

    Both Popen kwargs asserted here are load-bearing, not cosmetic. A standalone
    action runs in a setsid one-shot whose *process group* the supervisor kills
    on abnormal exit, and whose stdout/stderr it drains to EOF before considering
    the run finished. A child in that group dies with it; a child inheriting
    those pipes holds them open past the action's return, stalling the run and
    then tripping the terminate path.
    """

    def test_posix_spawn_is_detached_with_no_inherited_pipes(self, tmp_path):
        # Runs the darwin/linux branch — the win32 branch is covered below.
        import subprocess

        target = tmp_path / "out.trz"
        with patch.object(actions.sys, "platform", "linux"), patch("subprocess.Popen") as popen:
            actions._open_in_app(target)

        assert popen.call_count == 1
        args, kwargs = popen.call_args
        assert kwargs["start_new_session"] is True, "opener must escape the killed process group"
        for stream in ("stdin", "stdout", "stderr"):
            assert kwargs[stream] is subprocess.DEVNULL, f"{stream} must not hold the run's pipes"
        # execve'd argv, no shell: `open`/`xdg-open` get the path as one argument.
        assert isinstance(args[0], list)
        assert str(target) in args[0]

    def test_windows_hands_the_path_to_shell_execute_not_cmd(self, tmp_path):
        # `cmd /c start` re-parses its command line and list2cmdline quotes only
        # for whitespace, so this space-free path would select a command there.
        target = tmp_path / "out&calc.exe.trz"
        with (
            patch.object(actions.sys, "platform", "win32"),
            patch.object(actions.os, "startfile", create=True) as startfile,
            patch("subprocess.Popen") as popen,
        ):
            actions._open_in_app(target)

        startfile.assert_called_once_with(target)
        popen.assert_not_called()

    def test_open_failure_does_not_fail_a_finished_conversion(self, tmp_path):
        src = tmp_path / "capture.log"
        src.write_text("(0.0) can0 100#0011223344556677\n")
        dest = tmp_path / "capture.trz"

        class _Stats:
            def to_dict(self):
                return {}

        def _write_trace(_input, _database, output, **_kwargs):
            # The action publishes the file the converter wrote, so the stub has
            # to write one.
            output.write_text("trace")
            return _Stats()

        # `convert` imports convert_can_trace inside the function body, so it
        # must be patched where it is defined, not on the actions module.
        with (
            patch("zelos_can.converter.convert_can_trace", _write_trace),
            patch.object(actions, "_open_in_app", side_effect=OSError("no opener")),
        ):
            result = actions.convert(
                input_file=str(src),
                database_files=[str(DBC_PATH)],
                output_file=str(dest),
                open_on_complete=True,
            )

        # The trace exists by this point. A failed open reported as a failed
        # conversion would send the caller to re-run work that already finished.
        assert result["status"] == "success"
        assert result["opened"] is False
        assert "no opener" in result["open_error"]
        assert dest.read_text() == "trace"  # staged output landed at the destination


def _sys_class_net(root: Path) -> Path:
    """A /sys/class/net tree: can0 (up) and can1 (down) on gs_usb, a vcan0, an eth0."""
    net = root / "net"
    gs_usb = root / "bus" / "usb" / "drivers" / "gs_usb"
    gs_usb.mkdir(parents=True)

    can0 = net / "can0"
    (can0 / "device").mkdir(parents=True)
    (can0 / "type").write_text("280\n")
    (can0 / "operstate").write_text("up\n")
    (can0 / "device" / "driver").symlink_to(gs_usb)  # sysfs: link INTO the driver

    can1 = net / "can1"  # a real adapter that is not up yet
    (can1 / "device").mkdir(parents=True)
    (can1 / "type").write_text("280\n")
    (can1 / "operstate").write_text("down\n")
    (can1 / "device" / "driver").symlink_to(gs_usb)

    vcan0 = net / "vcan0"  # virtual: no device, and operstate never leaves "unknown"
    vcan0.mkdir(parents=True)
    (vcan0 / "type").write_text("280\n")
    (vcan0 / "operstate").write_text("unknown\n")

    eth0 = net / "eth0"  # ARPHRD_ETHER — not a CAN interface
    eth0.mkdir(parents=True)
    (eth0 / "type").write_text("1\n")
    (eth0 / "operstate").write_text("up\n")
    return net


def _port(device: str, vid: int | None, pid: int | None, description: str = "") -> SimpleNamespace:
    """A pyserial ListPortInfo, reduced to the fields detection reads."""
    return SimpleNamespace(device=device, vid=vid, pid=pid, description=description)


#: A PCAN-USB Pro FD as python-can 4.6.1 reports it on Windows: two CAN channels.
_PCAN_PRO_FD = [
    {
        "interface": "pcan",
        "channel": f"PCAN_USBBUS{n}",
        "supports_fd": True,
        "device_name": "PCAN-USB Pro FD",
    }
    for n in (1, 2)
]


class TestConfigFormHooks:
    """The two schema hooks the app calls on a form that has never started."""

    @pytest.fixture(autouse=True)
    def _no_adapters(self, monkeypatch):
        """Hide this machine's adapters, serial ports and gs_usb devices; a test adds its own."""
        monkeypatch.setattr(actions, "_vendor_adapters", list)
        monkeypatch.setattr(actions, "_slcan_adapters", list)
        monkeypatch.setattr(actions.gs_usb, "discover", lambda: ([], {}, ""))

    def test_list_interfaces_offers_can_devices_only_hardware_first(self, monkeypatch, tmp_path):
        monkeypatch.setattr(actions.sys, "platform", "linux")
        monkeypatch.setattr(actions, "_SYS_CLASS_NET", _sys_class_net(tmp_path))

        assert actions.list_interfaces() == {
            "status": "success",
            "choices": [
                {"value": "can0", "detail": "up, gs_usb"},
                {"value": "can1", "detail": "down, gs_usb"},
                {"value": "vcan0", "detail": "virtual"},
            ],
        }

    def test_list_rp1210_adapters_offers_every_installed_drivers_devices(self, monkeypatch):
        from zelos_can import rp1210

        usb, wireless = (
            rp1210.Device(1, "Adapter, USB", ("J1939",)),
            rp1210.Device(2, "Adapter, Wireless", ()),
        )
        driver = rp1210.Driver("VEND32", "Vendor Inc", 1000.0, (usb, wireless))
        monkeypatch.setattr(rp1210, "installed_drivers", lambda directory=None: [driver])
        assert actions.list_rp1210_adapters() == {
            "status": "success",
            "choices": [
                {"value": "VEND32:1", "detail": "Vendor Inc: Adapter, USB"},
                {"value": "VEND32:2", "detail": "Vendor Inc: Adapter, Wireless"},
            ],
        }
        monkeypatch.undo()
        if sys.platform != "win32":
            assert actions.list_rp1210_adapters() == {"status": "success", "choices": []}

    def test_list_j2534_devices_offers_each_registered_driver_once(self, monkeypatch):
        from zelos_can import j2534

        entries = [
            (
                "04.04",
                64,
                "Vend CAN",
                {"Vendor": "Vend", "Name": "Pass-thru", "FunctionLibrary": "j64.dll", "CAN": 1},
            ),
            (
                "04.04",
                32,
                "Vend CAN",
                {"Vendor": "Vend", "Name": "Pass-thru", "FunctionLibrary": "j32.dll", "CAN": 1},
            ),
        ]
        drivers = j2534.installed_drivers(entries)
        monkeypatch.setattr(j2534, "installed_drivers", lambda entries=None: drivers)
        assert actions.list_j2534_devices() == {
            "status": "success",
            "choices": [
                {"value": "Vend CAN", "detail": "Vend: Pass-thru (04.04 64-bit, 04.04 32-bit)"}
            ],
        }

    def test_list_interfaces_is_empty_where_there_is_no_socketcan(self, monkeypatch, tmp_path):
        """macOS/Windows: an empty list, not an error — nothing to enumerate."""
        monkeypatch.setattr(actions.sys, "platform", "darwin")
        monkeypatch.setattr(actions, "_SYS_CLASS_NET", _sys_class_net(tmp_path))

        assert actions.list_interfaces() == {"status": "success", "choices": []}

    def test_auto_config_builds_one_native_bus_per_interface(self, monkeypatch, tmp_path):
        monkeypatch.setattr(actions.sys, "platform", "linux")
        monkeypatch.setattr(actions, "_SYS_CLASS_NET", _sys_class_net(tmp_path))

        # Only `buses`: the contract replaces the keys returned, so anything the
        # person set under Advanced survives. No `message` either — a down
        # interface is configured as it is and the picker already says `down`.
        assert actions.auto_config() == {
            "status": "success",
            "config": {
                "buses": [
                    {"interface": "SocketCAN", "channel": "can0", "database_files": []},
                    {"interface": "SocketCAN", "channel": "can1", "database_files": []},
                    {"interface": "SocketCAN", "channel": "vcan0", "database_files": []},
                ]
            },
        }

    @pytest.mark.parametrize("platform", ["linux", "darwin", "win32"])
    def test_auto_config_without_an_interface_is_a_demo_bus(self, monkeypatch, tmp_path, platform):
        monkeypatch.setattr(actions.sys, "platform", platform)
        monkeypatch.setattr(actions, "_SYS_CLASS_NET", tmp_path / "empty")

        result = actions.auto_config()

        assert result["config"] == {"buses": [{"name": "demo", "interface": "Demo"}]}
        assert "SocketCAN over SSH" in result["message"]  # the way out on a laptop

    def test_auto_config_adds_one_bus_per_adapter_channel(self, monkeypatch, tmp_path):
        monkeypatch.setattr(actions.sys, "platform", "win32")
        monkeypatch.setattr(actions, "_SYS_CLASS_NET", tmp_path / "empty")
        monkeypatch.setattr(
            actions,
            "_vendor_adapters",
            lambda: [
                {"interface": "pcan", "channel": c["channel"], "name": c["device_name"]}
                for c in _PCAN_PRO_FD
            ],
        )

        assert actions.auto_config() == {
            "status": "success",
            "config": {
                "buses": [
                    {
                        "interface": "PCAN",
                        "channel": "PCAN_USBBUS1",
                        "bitrate": 500_000,
                        "database_files": [],
                    },
                    {
                        "interface": "PCAN",
                        "channel": "PCAN_USBBUS2",
                        "bitrate": 500_000,
                        "database_files": [],
                    },
                ]
            },
            "message": (
                "Found PCAN-USB Pro FD on PCAN_USBBUS1, PCAN-USB Pro FD on PCAN_USBBUS2. "
                "Each is set to 500 kbit/s. Change Bitrate to match your bus."
            ),
        }

    def test_auto_config_keeps_a_running_bus_detection_cannot_see(self, monkeypatch, tmp_path):
        """PCAN on macOS lists only free channels, so the one this extension holds drops
        out; it keeps its bitrate, and the driver still names it."""
        monkeypatch.setattr(actions.sys, "platform", "darwin")
        monkeypatch.setattr(actions, "_SYS_CLASS_NET", tmp_path / "empty")
        monkeypatch.setattr(actions, "_pcan_hardware_name", lambda channel: "PCAN-USB FD")
        monkeypatch.setattr(
            actions,
            "_vendor_adapters",
            lambda: [{"interface": "pcan", "channel": "PCAN_USBBUS2", "name": "PCAN-USB FD"}],
        )
        running = SimpleNamespace(
            config={"interface": "pcan", "channel": "PCAN_USBBUS1", "bitrate": 250_000}
        )
        monkeypatch.setitem(actions.CAN_CODECS, "PCAN_USBBUS1", running)

        result = actions.auto_config()

        assert result["config"]["buses"] == [
            {
                "interface": "PCAN",
                "channel": "PCAN_USBBUS2",
                "bitrate": 500_000,
                "database_files": [],
            },
            {
                "interface": "PCAN",
                "channel": "PCAN_USBBUS1",
                "bitrate": 250_000,
                "database_files": [],
            },
        ]
        assert result["message"] == (
            "Found PCAN-USB FD on PCAN_USBBUS2, PCAN-USB FD on PCAN_USBBUS1. Running buses "
            "keep their bitrate; new ones are set to 500 kbit/s. Change Bitrate to match your bus."
        )

    def test_auto_config_keeps_the_bitrate_of_a_detected_running_bus(self, monkeypatch, tmp_path):
        """Windows lists an occupied PCAN channel too; its bitrate must not reset to 500k."""
        monkeypatch.setattr(actions.sys, "platform", "win32")
        monkeypatch.setattr(actions, "_SYS_CLASS_NET", tmp_path / "empty")
        monkeypatch.setattr(
            actions,
            "_vendor_adapters",
            lambda: [{"interface": "pcan", "channel": "PCAN_USBBUS1", "name": "PCAN-USB"}],
        )
        running = SimpleNamespace(
            config={"interface": "pcan", "channel": "PCAN_USBBUS1", "bitrate": 1_000_000}
        )
        monkeypatch.setitem(actions.CAN_CODECS, "PCAN_USBBUS1", running)

        buses = actions.auto_config()["config"]["buses"]

        assert buses == [
            {
                "interface": "PCAN",
                "channel": "PCAN_USBBUS1",
                "bitrate": 1_000_000,
                "database_files": [],
            }
        ]

    def test_a_running_socketcan_or_demo_bus_adds_no_adapter(self, monkeypatch, tmp_path):
        monkeypatch.setattr(actions.sys, "platform", "win32")
        monkeypatch.setattr(actions, "_SYS_CLASS_NET", tmp_path / "empty")
        monkeypatch.setitem(
            actions.CAN_CODECS,
            "demo",
            SimpleNamespace(config={"interface": "demo", "name": "demo"}),
        )

        assert actions.auto_config()["config"] == {"buses": [{"name": "demo", "interface": "Demo"}]}

    def test_auto_config_buses_are_valid_config(self, monkeypatch, tmp_path):
        """What the button writes must pass the schema the form saves against."""
        jsonschema = pytest.importorskip("jsonschema")
        monkeypatch.setattr(actions.sys, "platform", "linux")
        monkeypatch.setattr(actions, "_SYS_CLASS_NET", _sys_class_net(tmp_path))
        monkeypatch.setattr(
            actions,
            "_vendor_adapters",
            lambda: [{"interface": "kvaser", "channel": "0", "name": "Kvaser"}],
        )
        monkeypatch.setattr(
            actions,
            "_slcan_adapters",
            lambda: [{"interface": "slcan", "channel": "COM3", "name": "CANable"}],
        )
        schema = json.loads((Path(__file__).parents[1] / "config.schema.json").read_text())

        jsonschema.Draft7Validator(schema).validate(actions.auto_config()["config"])

    def test_auto_config_skips_serial_ports_slcand_already_attached(self, monkeypatch, tmp_path):
        net = _sys_class_net(tmp_path)
        slcan0 = net / "slcan0"
        slcan0.mkdir()
        (slcan0 / "type").write_text("280\n")
        (slcan0 / "operstate").write_text("up\n")
        monkeypatch.setattr(actions.sys, "platform", "linux")
        monkeypatch.setattr(actions, "_SYS_CLASS_NET", net)
        monkeypatch.setattr(
            actions,
            "_slcan_adapters",
            lambda: [{"interface": "slcan", "channel": "/dev/ttyACM0", "name": "CANable"}],
        )

        buses = actions.auto_config()["config"]["buses"]

        assert {bus["interface"] for bus in buses} == {"SocketCAN"}
        assert "slcan0" in {bus["channel"] for bus in buses}

    def test_schema_hooks_name_actions_that_exist(self):
        """Both hooks wire the form to an action by name, so a rename breaks the
        form silently. `get_standalone_actions` is the same index the packaged
        `actions.json` is dumped from, keyed without the prefix.
        """
        schema = json.loads((Path(__file__).parents[1] / "config.schema.json").read_text())
        branches = schema["properties"]["buses"]["items"]["dependencies"]["interface"]["oneOf"]
        channels = [b["properties"].get("channel", {}) for b in branches]
        named = {schema["ui:options"]["autoconfig"]} | {
            ch["ui:options"]["action"] for ch in channels if "action" in ch.get("ui:options", {})
        }

        assert named == {
            f"{ACTION_PREFIX}/auto_config",
            f"{ACTION_PREFIX}/list_interfaces",
            f"{ACTION_PREFIX}/list_rp1210_adapters",
            f"{ACTION_PREFIX}/list_j2534_devices",
        }
        assert {n.split("/", 1)[1] for n in named} <= set(get_standalone_actions())

    # ── gs_usb discovery and the form hint ──

    def _hang(self, monkeypatch, code):
        """The real discover, with the child scan replaced by `code`."""
        monkeypatch.setattr(actions.gs_usb, "discover", _REAL_DISCOVER)
        monkeypatch.setattr(actions.gs_usb, "extra_installed", lambda: True)
        monkeypatch.setattr(actions.gs_usb, "SCAN_SECONDS", 0.5)
        monkeypatch.setattr(actions.gs_usb, "kernel_bound", dict)
        monkeypatch.setattr(actions, "_local_can_interfaces", list)
        monkeypatch.setattr(
            actions.gs_usb, "_scan_command", lambda skip: [sys.executable, "-c", code]
        )
        monkeypatch.setattr(
            actions,
            "_vendor_adapters",
            lambda: [{"interface": "pcan", "channel": "PCAN_USBBUS1", "name": "PCAN-USB"}],
        )

    def test_auto_config_gives_up_on_a_hung_gs_usb_scan(self, monkeypatch):
        self._hang(monkeypatch, "import time; time.sleep(30)")
        start = time.monotonic()
        result = actions.auto_config()
        assert time.monotonic() - start < 2.5
        assert [b["interface"] for b in result["config"]["buses"]] == ["PCAN"]
        assert result["message"].endswith("gs_usb scan skipped: no answer within 0.5 s.")

    def test_auto_config_survives_a_failing_gs_usb_scan(self, monkeypatch):
        self._hang(monkeypatch, "raise SystemExit('No backend available')")
        result = actions.auto_config()
        assert [b["interface"] for b in result["config"]["buses"]] == ["PCAN"]
        assert result["message"].endswith("gs_usb scan skipped: No backend available.")

    def test_auto_config_lists_gs_usb_adapters_by_index(self, monkeypatch):
        found = ([{"index": 1, "name": "candleLight"}], {}, "")
        monkeypatch.setattr(actions.gs_usb, "discover", lambda: found)
        monkeypatch.setattr(actions, "_local_can_interfaces", list)
        result = actions.auto_config()
        assert result["config"]["buses"] == [
            {"interface": "gs_usb (USB)", "channel": 1, "bitrate": 500000, "database_files": []}
        ]
        assert result["message"].startswith("Found candleLight on gs_usb index 1. Each is set to")
        form = {"buses": [{"interface": "gs_usb (USB)", "channel": 1, "bitrate": 250000}]}
        result = actions.auto_config(form)
        assert result["config"]["buses"] == form["buses"]
        assert (
            "Buses already in the form keep their settings; new ones are set to"
            in result["message"]
        )

    def test_auto_config_keeps_a_found_bus_as_the_form_has_it(self, monkeypatch, tmp_path):
        monkeypatch.setattr(actions.sys, "platform", "linux")
        monkeypatch.setattr(actions, "_SYS_CLASS_NET", _sys_class_net(tmp_path))
        mine = {
            "interface": "SocketCAN",
            "channel": "can0",
            "name": "chassis",
            "database_files": ["a.dbc"],
        }
        gone = {"interface": "SocketCAN", "channel": "can9", "name": "gone"}
        buses = actions.auto_config({"buses": [mine, gone]})["config"]["buses"]
        assert buses[0] == mine
        assert [b["channel"] for b in buses] == ["can0", "can1", "vcan0"]

    def test_auto_config_keeps_the_forms_gs_usb_for_a_kernel_held_adapter(
        self, monkeypatch, tmp_path
    ):
        """can0 is a gs_usb adapter the kernel holds: the form's gs_usb bus wins over SocketCAN."""
        monkeypatch.setattr(actions.sys, "platform", "linux")
        monkeypatch.setattr(actions, "_SYS_CLASS_NET", _sys_class_net(tmp_path))
        monkeypatch.setattr(actions.gs_usb, "discover", lambda: ([], {0: ["can0"]}, ""))
        gs = {"interface": "gs_usb (USB)", "channel": 0, "bitrate": 250000}
        buses = actions.auto_config({"buses": [gs]})["config"]["buses"]
        assert buses[0] == gs
        assert [b["channel"] for b in buses[1:]] == ["can1", "vcan0"]
        # Without it in the form, today's default: SocketCAN.
        assert actions.auto_config({"buses": []})["config"]["buses"][0]["interface"] == "SocketCAN"

    @pytest.mark.parametrize(
        "form",
        [
            None,
            {},
            "nope",
            {"buses": "x"},
            {"buses": [1, None, {"interface": 3}, {"interface": "SocketCAN", "channel": {}}]},
            {"buses": [{"interface": "SocketCAN", "channel": True}]},
        ],
    )
    def test_auto_config_ignores_a_malformed_form(self, monkeypatch, tmp_path, form):
        monkeypatch.setattr(actions.sys, "platform", "linux")
        monkeypatch.setattr(actions, "_SYS_CLASS_NET", _sys_class_net(tmp_path))
        expected = actions.auto_config()
        assert actions.auto_config(form) == expected


def test_every_action_declares_its_flags():
    """Pins each action's flags, so a new action or a changed flag is a deliberate choice."""
    declared = {
        name: (obj._action.read_only, obj._action.hidden)
        for name, obj in vars(actions).items()
        if callable(obj) and hasattr(obj, "_action")
    }
    assert declared == {
        "list_codecs": (True, True),
        "get_tx_state": (True, True),
        "list_messages": (True, True),
        "describe_message": (True, True),
        "send_raw": (False, False),
        "start_periodic_raw": (False, False),
        "send_message": (False, False),
        "encode_preview": (True, True),
        "start_periodic_message": (False, False),
        "j1939_claim": (False, False),
        "j1939_send": (False, False),
        "j1939_encode_preview": (True, True),
        "j1939_send_periodic": (False, False),
        "j1939_send_raw": (False, False),
        "j1939_request": (False, False),
        "j1939_request_diagnostic": (False, False),
        "j1939_clear_faults": (False, False),
        "j1939_clear_fault": (False, False),
        "j1939_command_test": (False, False),
        "j1939_broadcast": (False, False),
        "j1939_memory_request": (False, False),
        "j1939_memory_data": (False, False),
        "canopen_nodes": (True, True),
        "canopen_describe": (True, True),
        "canopen_sdo_read": (True, False),
        "canopen_sdo_write": (False, False),
        "canopen_nmt": (False, False),
        "stop_periodic": (False, False),
        "export_trace_to_log": (False, False),
        "list_interfaces": (True, True),
        "list_rp1210_adapters": (True, True),
        "list_j2534_devices": (True, True),
        "auto_config": (True, True),
        "convert": (False, False),
    }


def test_j1939_diagnostics_sit_in_a_folder_and_send_the_dm():
    """`CAN/J1939/<action>`: a Request for the DM's PGN, or the command DM itself."""
    sent = []
    codec = SimpleNamespace(
        j1939_request=lambda *a: sent.append(("request", *a)) or {},
        j1939_send_raw=lambda *a: sent.append(("raw", *a)) or {},
    )
    actions.CAN_CODECS["busA"] = codec
    execute = zelos_sdk.actions_registry.execute
    try:
        execute("J1939/request_diagnostic", {"message": "DM2 previously active faults"})
        execute("J1939/clear_faults", {"faults": "Active faults (DM11)", "destination_address": 0})
        execute("J1939/clear_fault", {"spn": 1234, "fmi": 31, "destination_address": 0})
        execute("J1939/command_test", {"spn": 110, "fmi": 31, "destination_address": 0})
        execute(
            "J1939/memory_request",
            {
                "command": "Read",
                "length": 1,
                "pointer": "3",
                "pointer_extension": 0x92,
                "key": "7",
                "pointer_type": 1,
                "destination_address": 0,
            },
        )
        execute("J1939/memory_data", {"data": "44 33 22 11", "destination_address": 0})
        execute("J1939/broadcast", {"command": "Stop", "destination_address": 255})
    finally:
        actions.CAN_CODECS.pop("busA", None)
    assert sent == [
        ("request", "FECB", 255, 6),
        ("request", "FED3", 0, 6),
        ("raw", "C300", "11ffffffffd2041f", 0, 6, False),
        ("raw", "E300", "f76e001fffffffff", 0, 6, False),
        ("raw", "D900", "0113030000920700", 0, 6, False),
        ("raw", "D700", "0444332211", 0, 6, False),
        ("raw", "DF00", "fcffffffffffffff", 255, 6, False),
    ]


def test_actions_register_under_the_manifest_name():
    """`zelos_sdk.init` takes ACTION_PREFIX, and the app resolves actions by the manifest name."""
    manifest = tomllib.loads((Path(__file__).parents[1] / "extension.toml").read_text())
    assert manifest["name"] == ACTION_PREFIX


class TestAdapterDetection:
    """What each detection source reports, with the vendor libraries and serial ports stubbed."""

    @pytest.fixture(autouse=True)
    def _no_gs_usb(self, monkeypatch):
        """Hide this machine's gs_usb devices; they would join every message."""
        monkeypatch.setattr(actions.gs_usb, "discover", lambda: ([], {}, ""))

    def test_vendor_adapters_list_each_channel_as_the_interface_enum_names_it(self, monkeypatch):
        answers = {
            "pcan": _PCAN_PRO_FD,
            "kvaser": [{"interface": "kvaser", "channel": 0}],
            "vector": [],
        }
        monkeypatch.setattr(actions.sys, "platform", "win32")

        with patch(
            "can.detect_available_configs", side_effect=lambda interfaces: answers[interfaces[0]]
        ):
            found = actions._vendor_adapters()

        assert found == [
            {"interface": "pcan", "channel": "PCAN_USBBUS1", "name": "PCAN-USB Pro FD"},
            {"interface": "pcan", "channel": "PCAN_USBBUS2", "name": "PCAN-USB Pro FD"},
            {"interface": "kvaser", "channel": "0", "name": "kvaser"},
        ]

    def test_vector_channels_are_their_device_serial_and_channel(self, monkeypatch, tmp_path):
        """Every Vector device numbers its channels from 0, so the serial tells them apart.

        python-can reports the channel on the device as `channel`; the global index it
        also reports shifts as devices come and go, so it is not kept.
        """

        def vector(serial, hw_channel, index, name):
            return {
                "interface": "vector",
                "channel": hw_channel,
                "serial": serial,
                "channel_index": index,
                "vector_channel_config": SimpleNamespace(name=name),
            }

        found = [
            vector(0, 0, 0, "Virtual Channel 1"),  # the virtual device's serial on some drivers
            vector(1234, 0, 1, "VN1640A Channel 1"),
            vector(5678, 0, 2, "VN1640A Channel 1"),
        ]
        monkeypatch.setattr(actions.sys, "platform", "win32")
        monkeypatch.setattr(actions, "_SYS_CLASS_NET", tmp_path / "empty")
        monkeypatch.setattr(actions, "_slcan_adapters", list)
        mine = {"interface": "Vector", "channel": "0", "serial": 5678, "name": "chassis"}
        with patch(
            "can.detect_available_configs",
            side_effect=lambda interfaces: found if interfaces == ["vector"] else [],
        ):
            buses = actions.auto_config({"buses": [mine]})["config"]["buses"]

        assert [(b.get("name"), b.get("serial")) for b in buses] == [
            ("Virtual_Channel_1", 0),
            ("VN1640A_Channel_1_1234", 1234),
            ("chassis", 5678),  # the form's bus for that device, as the form has it
        ]
        assert {b["channel"] for b in buses} == {"0"}

    def test_intrepid_ixxat_and_systec_devices_are_told_apart(self, monkeypatch, tmp_path):
        """Two devices number their channels alike: each bus carries its device and is named
        after it. Intrepid devices are listed without their networks: HSCAN."""
        found = {
            "ixxat": [
                {"interface": "ixxat", "channel": 0, "unique_hardware_id": "HW441489"},
                {"interface": "ixxat", "channel": 0, "unique_hardware_id": "HW441490"},
            ],
            "neovi": [{"interface": "neovi", "serial": "CY1234"}],
            "systec": [{"interface": "systec", "channel": 1, "device_number": 3}],
            "etas": [{"interface": "etas", "channel": "ETAS://ETH/ES910:abcd/CAN:1"}],
            "nixnet": [{"interface": "nixnet", "channel": "CAN1", "supports_fd": True}],
        }
        monkeypatch.setattr(actions.sys, "platform", "win32")
        monkeypatch.setattr(actions, "_SYS_CLASS_NET", tmp_path / "empty")
        monkeypatch.setattr(actions, "_slcan_adapters", list)
        with (
            patch("zelos_can.bus.driver_library.check_driver_library"),
            patch(
                "can.detect_available_configs",
                side_effect=lambda interfaces: found.get(interfaces[0], []),
            ),
        ):
            buses = actions.auto_config()["config"]["buses"]

        assert [(b["interface"], b["channel"], b.get("name")) for b in buses] == [
            ("Intrepid (neoVI, ValueCAN)", "HSCAN", "neovi_CY1234_HSCAN"),
            ("IXXAT", 0, "ixxat_HW441489_0"),
            ("IXXAT", 0, "ixxat_HW441490_0"),
            ("ETAS", "ETAS://ETH/ES910:abcd/CAN:1", None),
            ("NI-XNET", "CAN1", None),
            ("SYS TEC", 1, "systec_3_1"),
        ]
        assert [b.get("unique_hardware_id") for b in buses[1:3]] == ["HW441489", "HW441490"]
        # What the button writes must pass the schema the form saves against.
        jsonschema = pytest.importorskip("jsonschema")
        schema = json.loads((Path(__file__).parents[1] / "config.schema.json").read_text())
        jsonschema.Draft7Validator(schema).validate({"buses": buses})

    def test_form_buses_that_name_no_device_or_another_intrepid_network_keep_their_settings(
        self, monkeypatch, tmp_path
    ):
        """An empty device field takes the first device found; an Intrepid device is found
        once, so every network the form opens on it stays."""
        found = {
            "ixxat": [
                {"interface": "ixxat", "channel": 0, "unique_hardware_id": "HW441489"},
                {"interface": "ixxat", "channel": 0, "unique_hardware_id": "HW441490"},
            ],
            "neovi": [{"interface": "neovi", "serial": "CY1234"}],
        }
        form = [
            {
                "name": "veh",
                "interface": "IXXAT",
                "channel": 0,
                "bitrate": 250000,
                "database_files": ["v.dbc"],
            },
            {
                "name": "body",
                "interface": "Intrepid (neoVI, ValueCAN)",
                "channel": "HSCAN2",
                "serial": "CY1234",
            },
            {"name": "pt", "interface": "Intrepid (neoVI, ValueCAN)", "channel": "HSCAN"},
        ]
        monkeypatch.setattr(actions.sys, "platform", "win32")
        monkeypatch.setattr(actions, "_SYS_CLASS_NET", tmp_path / "empty")
        monkeypatch.setattr(actions, "_slcan_adapters", list)
        with (
            patch("zelos_can.bus.driver_library.check_driver_library"),
            patch(
                "can.detect_available_configs",
                side_effect=lambda interfaces: found.get(interfaces[0], []),
            ),
        ):
            buses = actions.auto_config({"buses": form})["config"]["buses"]

        assert [b.get("name") for b in buses] == ["body", "pt", "veh", "ixxat_HW441490_0"]
        assert buses[2] == form[0]  # 250 kbit/s and its DBC, not a new 500 kbit/s bus
        # A running bus that names no device is on the first device found: not added again.
        assert actions._on_adapter(("ixxat", "0", "HW441489"), ("ixxat", "0", None))
        assert not actions._on_adapter(("neovi", "HSCAN", "CY1234"), ("neovi", "HSCAN2", "CY1234"))
        assert not actions._on_adapter(("vector", "0", 1234), ("vector", "0", None))  # unchanged

    def test_a_missing_driver_library_skips_detection(self, monkeypatch):
        from zelos_can.bus.driver_library import DriverLibraryError

        monkeypatch.setattr(actions.sys, "platform", "win32")
        missing = DriverLibraryError("absent")
        with (
            patch("zelos_can.bus.driver_library.check_driver_library", side_effect=missing),
            patch("can.detect_available_configs", return_value=[]) as detect,
        ):
            actions._vendor_adapters()

        assert [c.kwargs["interfaces"] for c in detect.call_args_list] == [
            ["pcan"],
            ["kvaser"],
            ["vector"],
        ]

    def test_a_pcan_channel_without_a_device_name_is_named_by_the_driver(self, monkeypatch):
        """python-can's macOS detection returns no device name; the driver still knows it."""
        monkeypatch.setattr(actions.sys, "platform", "darwin")
        monkeypatch.setattr(actions, "_pcan_hardware_name", lambda channel: "PCAN-USB Pro FD")
        pcan = [{"interface": "pcan", "channel": "PCAN_USBBUS1", "supports_fd": True}]
        with patch(
            "can.detect_available_configs",
            side_effect=lambda interfaces: pcan if interfaces == ["pcan"] else [],
        ):
            found = actions._vendor_adapters()

        assert [a["name"] for a in found] == ["PCAN-USB Pro FD"]

    @pytest.mark.parametrize(
        ("platform", "name", "note"),
        [
            ("darwin", "PCAN-USB Pro FD", " On macOS only the first channel of a PCAN-USB Pro FD"),
            ("darwin", "PCAN-USB X6", " On macOS only the first channel of a PCAN-USB X6"),
            ("darwin", "PCAN-USB FD", None),
            ("darwin", "PCAN-USB", None),
            ("darwin", "pcan", None),
            ("win32", "PCAN-USB Pro FD", None),
        ],
    )
    def test_macos_says_which_adapters_offer_only_their_first_channel(
        self, monkeypatch, platform, name, note
    ):
        """PCBUSB supports PCAN-USB and PCAN-USB FD; it opens one channel of any other."""
        monkeypatch.setattr(actions.sys, "platform", platform)
        monkeypatch.setattr(actions, "_local_can_interfaces", lambda: [])
        monkeypatch.setattr(actions, "_slcan_adapters", lambda: [])
        monkeypatch.setattr(
            actions,
            "_vendor_adapters",
            lambda: [{"interface": "pcan", "channel": "PCAN_USBBUS1", "name": name}],
        )
        message = actions.auto_config()["message"]
        assert message.startswith(f"Found {name} on PCAN_USBBUS1.")
        if note is None:
            assert "first channel" not in message
        else:
            assert message.endswith(f"{note} is available.")

    @pytest.mark.parametrize(
        ("reply", "name"),
        [
            (("PCAN_ERROR_OK", b"PCAN-USB Pro FD"), "PCAN-USB Pro FD"),
            (("PCAN_ERROR_OK", b"  "), None),
            (("PCAN_ERROR_ILLHW", b"PCAN-USB"), None),
        ],
    )
    def test_the_driver_names_the_hardware(self, monkeypatch, reply, name):
        from can.interfaces.pcan import basic

        code_name, raw = reply
        asked = []

        class FakeBasic:
            def GetValue(self, channel, parameter):  # noqa: N802 - PCAN-Basic's name
                asked.append((channel, parameter))
                return getattr(basic, code_name), raw

        monkeypatch.setattr(basic, "PCANBasic", FakeBasic)
        assert actions._pcan_hardware_name("PCAN_USBBUS2") == name
        assert asked == [(basic.PCAN_CHANNEL_NAMES["PCAN_USBBUS2"], basic.PCAN_HARDWARE_NAME)]

    def test_a_driver_that_fails_to_load_names_nothing(self, monkeypatch):
        from can.interfaces.pcan import basic

        def missing():
            raise OSError("libPCBUSB.dylib not found")

        monkeypatch.setattr(basic, "PCANBasic", missing)
        assert actions._pcan_hardware_name("PCAN_USBBUS1") is None

    def test_a_failing_vendor_library_hides_only_its_own_adapters(self, monkeypatch):
        def detect(interfaces):
            if interfaces == ["kvaser"]:
                raise OSError("canlib32.dll is broken")
            return _PCAN_PRO_FD if interfaces == ["pcan"] else []

        monkeypatch.setattr(actions.sys, "platform", "win32")
        with patch("can.detect_available_configs", side_effect=detect):
            found = actions._vendor_adapters()

        assert [a["channel"] for a in found] == ["PCAN_USBBUS1", "PCAN_USBBUS2"]

    def test_detection_mutes_only_missing_library_warnings(self, monkeypatch, caplog):
        """A live extension's bus keeps logging while Auto-configure runs in its process."""

        def detect(interfaces):
            logging.getLogger("can.kvaser").warning("Kvaser canlib is unavailable.")
            logging.getLogger("can.interfaces.vector.canlib").warning("Could not import vxlapi")
            logging.getLogger("can.pcan").warning("Bus error on the running bus")
            return []

        def no_library(interface):  # pcan, kvaser and vector only, whatever extras are installed
            raise driver_library.DriverLibraryError(interface)

        monkeypatch.setattr(actions.sys, "platform", "win32")
        monkeypatch.setattr(driver_library, "check_driver_library", no_library)
        levels = {n: logging.getLogger(n).level for n in actions._MISSING_LIBRARY_LOGGERS}
        with (
            caplog.at_level(logging.WARNING),
            patch("can.detect_available_configs", side_effect=detect),
        ):
            actions._vendor_adapters()

        messages = [r.getMessage() for r in caplog.records]
        assert messages.count("Bus error on the running bus") == 3
        assert not any("Kvaser" in m or "vxlapi" in m for m in messages)
        assert {n: logging.getLogger(n).level for n in levels} == levels

    def test_linux_leaves_vendor_adapters_to_socketcan(self, monkeypatch):
        monkeypatch.setattr(actions.sys, "platform", "linux")
        with patch("can.detect_available_configs") as detect:
            assert actions._vendor_adapters() == []
        detect.assert_not_called()

    def test_slcan_adapters_are_serial_ports_with_an_slcan_usb_id(self):
        ports = [
            _port("COM1", None, None, "Communications Port (COM1)"),
            _port("COM3", 0x16D0, 0x117E, "CANable"),
            _port("COM4", 0x0403, 0xFFA8, "CANUSB"),
            _port("COM5", 0x0403, 0x6001, "USB Serial Port"),
            _port("COM6", 0xAD50, 0x60C4, "CANable"),
        ]
        with patch("serial.tools.list_ports.comports", return_value=ports):
            found = actions._slcan_adapters()

        assert found == [
            {"interface": "slcan", "channel": "COM3", "name": "CANable"},
            {"interface": "slcan", "channel": "COM4", "name": "CANUSB"},
            {"interface": "slcan", "channel": "COM6", "name": "CANable"},
        ]
