"""Extension orchestration (`cli.app`) and `config.schema.json`.

The python-can runtime it drives is `zelos_can` and is tested there.
"""

import asyncio
import contextlib
import json
import logging
import time
from importlib.resources import files
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock, create_autospec, patch

import can.exceptions
import pytest
from zelos_can import ssh_socketcan
from zelos_can.codec import CanCodec
from zelos_sdk.extensions import load_config

from zelos_extension_can import INTERFACES
from zelos_extension_can.cli import app as app_mod
from zelos_extension_can.cli.app import (
    ADVANCED_DEFAULTS,
    _create_codecs,
    _prepare_bus_config,
    _run_codecs_async,
    _validate_name,
    resolve_advanced,
    run_app_mode,
)

TEST_DBC = Path(__file__).parent / "files" / "test.dbc"
SCHEMA_PATH = Path(__file__).parents[1] / "config.schema.json"


def _vbus(channel):
    """A python-can virtual bus, configured as the form allows: through Other."""
    return {
        "interface": "Other (python-can)",
        "config_json": json.dumps({"interface": "virtual", "channel": channel}),
    }


def _load_schema():
    return json.loads(SCHEMA_PATH.read_text())


def _ssh_branch(schema):
    branches = schema["properties"]["buses"]["items"]["dependencies"]["interface"]["oneOf"]
    ssh = [b for b in branches if b["properties"]["interface"]["enum"] == ["SocketCAN over SSH"]]
    assert len(ssh) == 1, "exactly one ssh-socketcan oneOf branch expected"
    return ssh[0]


# ── schema ───────────────────────────────────────────────────────────────────


def test_schema_interface_branches_match_zelos_can():
    """The per-interface branches are zelos-can's fragment, verbatim."""
    fragment = json.loads(files("zelos_can.bus").joinpath("interfaces.schema.json").read_text())
    branches = _load_schema()["properties"]["buses"]["items"]["dependencies"]["interface"]
    # Except the Demo branch's canopen_node, which this extension adds.
    owned = [b["properties"].pop("canopen_node", None) for b in branches["oneOf"]]
    assert sum(o is not None for o in owned) == 1
    assert branches["oneOf"] == fragment


def test_schema_is_valid_and_carries_the_per_bus_block():
    jsonschema = pytest.importorskip("jsonschema")
    schema = _load_schema()
    jsonschema.Draft7Validator.check_schema(schema)

    advanced = schema["properties"]["advanced"]
    assert advanced["additionalProperties"] is False
    assert advanced["default"] == {}
    assert {k: v.get("default") for k, v in advanced["properties"].items()} == ADVANCED_DEFAULTS
    # An emptied text field is saved as "" rather than dropped, so the prefix
    # can be cleared from the app.
    assert advanced["properties"]["prefix"]["ui:emptyValue"] == ""

    # The interface-independent per-bus block is hoisted out of the branches, so
    # it is declared exactly once.
    bus_props = schema["properties"]["buses"]["items"]["properties"]
    assert {"name", "database_files"} <= bus_props.keys()
    # The legacy singular is NOT declared: `prepare_bus_config` folds it, and the
    # bus object takes keys it does not declare, so an old config still validates
    # (below). Declared hidden instead, it put a bare "database_file" label under
    # the DBC list in the app's form.
    assert "database_file" not in bus_props
    branches = schema["properties"]["buses"]["items"]["dependencies"]["interface"]["oneOf"]
    assert not any(set(b["properties"]) - {"interface"} & bus_props.keys() for b in branches)

    validator = jsonschema.Draft7Validator(schema)
    # A pre-list, pre-advanced config still validates; a DBC list is optional.
    assert validator.is_valid(
        {
            "log_level": "INFO",
            "buses": [{"interface": "SocketCAN", "channel": "can0", "database_file": "a.dbc"}],
        }
    )
    assert validator.is_valid({"buses": [{"interface": "SocketCAN", "channel": "can0"}]})
    assert validator.is_valid({"buses": [{"interface": "Demo"}], "advanced": {"prefix": ""}})
    assert not validator.is_valid({"buses": [{"interface": "Demo"}], "advanced": {"nope": 1}})


def test_settings_saved_by_earlier_releases_pass_the_settings_check(tmp_path):
    saved = {
        "buses": [
            {
                "interface": "SocketCAN",
                "channel": "can0",
                "fd_mode": True,
                "data_bitrate": 2000000,
                "config_json": json.dumps({"receive_own_messages": True}),
            }
        ],
        "advanced": {"message_id_in_name": True},
    }
    config_path = tmp_path / "config.json"
    config_path.write_text(json.dumps(saved))
    config = load_config(config_path=config_path, schema_path=SCHEMA_PATH)
    assert config["buses"][0]["data_bitrate"] == 2000000
    assert resolve_advanced(config)["message_id_in_name"] is True


def test_every_interface_label_resolves():
    schema = _load_schema()
    enum = schema["properties"]["buses"]["items"]["properties"]["interface"]["enum"]
    assert set(enum) == set(INTERFACES)


def test_schema_ssh_branch_structure():
    """Structural check (always runs, no jsonschema dep needed)."""
    branch = _ssh_branch(_load_schema())
    assert branch["required"] == ["interface", "remote_host"]
    props = branch["properties"]
    for field in (
        "remote_host",
        "remote_channel",
        "ssh_user",
        "ssh_port",
        "ssh_key_path",
        "ssh_host_key_policy",
        "ssh_extra_opts",
        "ssh_hw_timestamps",
        "fd_mode",
    ):
        assert field in props, f"ssh branch missing property {field!r}"
    assert props["remote_channel"]["default"] == "can0"
    assert props["ssh_port"]["default"] == 22
    assert props["ssh_key_path"]["ui:widget"] == "file-picker"
    # Default "auto": a reimaged edge reconnects with no manual host-key step.
    assert props["ssh_host_key_policy"]["enum"] == ["auto", "strict"]
    assert props["ssh_host_key_policy"]["default"] == "auto"
    # Edge kernel time by default: the adapter's clock free-runs.
    assert props["ssh_hw_timestamps"]["default"] is False
    # The remote kernel loopback always echoes TX; there is no receive_own_messages.
    assert "receive_own_messages" not in props


def test_schema_validates_good_ssh_config_and_rejects_missing_host():
    jsonschema = pytest.importorskip("jsonschema")
    validator = jsonschema.Draft7Validator(_load_schema())

    good = {
        "buses": [
            {
                "interface": "SocketCAN over SSH",
                "remote_host": "edge",
                "database_files": [str(TEST_DBC)],
            }
        ]
    }
    assert validator.is_valid(good)

    full = {
        "buses": [
            {
                "interface": "SocketCAN over SSH",
                "remote_host": "edge",
                "remote_channel": "vcan0",
                "ssh_user": "zelos",
                "ssh_port": 2222,
                "ssh_key_path": "/home/z/id_ed25519",
                "ssh_host_key_policy": "strict",
                "ssh_extra_opts": "-J bastion",
                "database_files": [str(TEST_DBC)],
                "name": "edge-bus",
                "fd_mode": False,
            }
        ]
    }
    assert validator.is_valid(full)

    missing_host = {
        "buses": [{"interface": "SocketCAN over SSH", "database_files": [str(TEST_DBC)]}]
    }
    assert not validator.is_valid(missing_host)


# ── advanced settings and names ──────────────────────────────────────────────


def test_resolve_advanced_honors_a_legacy_top_level_log_level():
    assert resolve_advanced({"log_level": "DEBUG"})["log_level"] == "DEBUG"
    assert resolve_advanced({})["log_level"] == ADVANCED_DEFAULTS["log_level"]
    # An explicit advanced value wins over the legacy one.
    assert (
        resolve_advanced({"log_level": "DEBUG", "advanced": {"log_level": "ERROR"}})["log_level"]
        == "ERROR"
    )


def test_resolve_advanced_distinguishes_a_cleared_prefix_from_an_absent_one():
    assert resolve_advanced({})["prefix"] == "CAN"
    assert resolve_advanced({"advanced": {"prefix": ""}})["prefix"] == ""


def test_validate_name_rejects_a_catalog_separator():
    with pytest.raises(SystemExit):
        _validate_name("CAN/x", "Prefix")


def test_prepare_bus_config_missing_host_exits():
    with pytest.raises(SystemExit):
        _prepare_bus_config(
            {"interface": "zelos-ssh-socketcan", "database_files": [str(TEST_DBC)]},
            Path("/nonexistent/demo.dbc"),
        )


# ── _create_codecs ───────────────────────────────────────────────────────────


def test_single_bus_no_name_derives_from_channel():
    """An unnamed bus is always named after its channel, no 'can_codec'
    special case for the single-bus setup."""
    config = {"buses": [{**_vbus("vcan0"), "database_files": [str(TEST_DBC)]}]}

    with patch("zelos_sdk.TraceSource"):
        codecs = _create_codecs(config, TEST_DBC)

    assert len(codecs) == 1
    codec, action_name = codecs[0]
    assert action_name == "vcan0"
    assert codec.bus_name == "vcan0"


def test_multi_bus_defaults_name_to_channel():
    config = {
        "buses": [
            {**_vbus("vcan0"), "database_files": [str(TEST_DBC)]},
            {**_vbus("vcan1"), "database_files": [str(TEST_DBC)]},
        ]
    }

    with patch("zelos_sdk.TraceSource"):
        codecs = _create_codecs(config, TEST_DBC)

    assert len(codecs) == 2
    assert codecs[0][0].bus_name == "vcan0"
    assert codecs[0][1] == "vcan0"
    assert codecs[1][0].bus_name == "vcan1"
    assert codecs[1][1] == "vcan1"


def test_multi_bus_rejects_duplicate_names():
    """Explicit or defaulted duplicate names exit."""
    dbc = [str(TEST_DBC)]
    config_dupes = {
        "buses": [
            {"name": "bus", **_vbus("vcan0"), "database_files": dbc},
            {"name": "bus", **_vbus("vcan1"), "database_files": dbc},
        ]
    }
    with patch("zelos_sdk.TraceSource"), pytest.raises(SystemExit):
        _create_codecs(config_dupes, TEST_DBC)

    # Same channel = same default name = collision
    config_same_channel = {
        "buses": [
            {**_vbus("vcan0"), "database_files": dbc},
            {**_vbus("vcan0"), "database_files": dbc},
        ]
    }
    with patch("zelos_sdk.TraceSource"), pytest.raises(SystemExit):
        _create_codecs(config_same_channel, TEST_DBC)


@pytest.mark.parametrize("name", ["can.0", "can_log"])  # separator, log-source name
def test_create_codecs_rejects_an_illegal_bus_name(name):
    config = {"buses": [{"name": name, **_vbus("vcan0")}]}
    with pytest.raises(SystemExit), patch("zelos_sdk.TraceSource"):
        _create_codecs(config, TEST_DBC, resolve_advanced({}))


def test_create_codecs_names_an_ssh_bus_after_its_remote_channel():
    bus = {"interface": "SocketCAN over SSH", "remote_host": "host", "ssh_user": "user"}
    config = {"buses": [bus, {**bus, "remote_channel": "vcan.1"}]}
    with patch("zelos_sdk.TraceSource"):
        pairs = _create_codecs(config, TEST_DBC, resolve_advanced({}))
    assert [name for _, name in pairs] == ["can0", "vcan_1"]


def test_create_codecs_names_gvret_buses_after_their_port_and_device_bus():
    bus = {"interface": "GVRET", "channel": "/dev/ttyACM0"}
    config = {"buses": [bus, {**bus, "device_bus": 1}]}
    with patch("zelos_sdk.TraceSource"):
        pairs = _create_codecs(config, TEST_DBC, resolve_advanced({}))
    assert [name for _, name in pairs] == ["ttyACM0_bus0", "ttyACM0_bus1"]


def test_create_codecs_names_a_bus_after_a_numbered_channel():
    config = {"buses": [{"interface": "IXXAT", "channel": 0, "unique_hardware_id": "HW441489"}]}
    with patch("zelos_sdk.TraceSource"):
        pairs = _create_codecs(config, TEST_DBC, resolve_advanced({}))
    assert [name for _, name in pairs] == ["0"]


def test_advanced_j1939_and_canopen_reach_each_bus_and_a_bus_value_wins():
    config = {"buses": [_vbus("vcan0"), {**_vbus("vcan1"), "j1939": False, "canopen": False}]}
    advanced = resolve_advanced({"advanced": {"j1939": True, "canopen": True}})
    with patch("zelos_sdk.TraceSource"):
        pairs = _create_codecs(config, TEST_DBC, advanced)
    assert [codec.j1939 for codec, _ in pairs] == [True, False]
    assert [codec.canopen for codec, _ in pairs] == [True, False]


def test_advanced_bus_settings_reach_each_bus():
    advanced = resolve_advanced(
        {"advanced": {"receive_own_messages": False, "timestamp_mode": "ignore"}}
    )
    with patch("zelos_sdk.TraceSource"):
        ((codec, _),) = _create_codecs({"buses": [_vbus("vcan0")]}, TEST_DBC, advanced)
    assert (codec.config["receive_own_messages"], codec.config["timestamp_mode"]) == (
        False,
        "ignore",
    )


def test_advanced_message_id_in_name_reaches_each_bus():
    advanced = resolve_advanced({"advanced": {"message_id_in_name": True}})
    with patch("zelos_sdk.TraceSource"):
        ((codec, _),) = _create_codecs({"buses": [_vbus("vcan0")]}, TEST_DBC, advanced)
    assert codec.message_id_in_name is True


def test_advanced_j1939_node_reaches_every_bus():
    advanced = resolve_advanced({"advanced": {"j1939_node": "NoSuchNode"}})
    with patch("zelos_sdk.TraceSource"), pytest.raises(ValueError, match="no DBC node"):
        _create_codecs({"buses": [_vbus("vcan0")]}, TEST_DBC, advanced)


def test_advanced_j1939_identity_claims_on_every_bus_without_a_dbc_node():
    name = 0x0000F50000012345
    config = {"buses": [{**_vbus("vcan0"), "database_files": [str(TEST_DBC)]}, _vbus("vcan1")]}
    advanced = resolve_advanced({"advanced": {"j1939_name": hex(name), "j1939_address": 0xF5}})
    pairs = _create_codecs(config, TEST_DBC, advanced)
    try:
        for codec, _ in pairs:
            codec.start()
        deadline = time.monotonic() + 3  # the claim settles after 250 ms
        for codec, _ in pairs:
            while (j1939 := codec.get_tx_state()["bus"]["j1939"])["address"] is None:
                assert time.monotonic() < deadline
                time.sleep(0.02)
            assert (int(j1939["name"], 16), j1939["address"]) == (name, 0xF5)
    finally:
        for codec, _ in pairs:
            codec.stop()


def test_create_codecs_shares_one_source_across_buses():
    config = {
        "buses": [
            {**_vbus("vcan0"), "database_files": [str(TEST_DBC)]},
            {**_vbus("vcan1"), "database_files": [str(TEST_DBC)]},
        ]
    }
    shared = MagicMock()
    with patch("zelos_sdk.TraceSource") as mock_source:
        pairs = _create_codecs(config, TEST_DBC, resolve_advanced({}), shared)

    mock_source.assert_not_called()
    assert [name for _, name in pairs] == ["vcan0", "vcan1"]
    assert all(codec.source is shared for codec, _ in pairs)
    assert [codec.raw_event_name for codec, _ in pairs] == ["vcan0/Frame", "vcan1/Frame"]


# ── startup failure ──────────────────────────────────────────────────────────


def test_run_codecs_async_propagates_can_error_and_cleans_up(monkeypatch):
    """A CanError from codec.start() propagates out of _run_codecs_async (so
    run_app_mode's except can catch it), and the try/finally still tears down any
    bus that had already started before the failing one."""

    def boom(bus, channel, **kwargs):
        raise can.exceptions.CanInitializationError("cannot reach edge:22 (ssh: timed out)")

    monkeypatch.setattr(ssh_socketcan, "SshTransport", boom)
    codec = CanCodec(
        {
            "interface": "zelos-ssh-socketcan",
            "channel": "zelos@edge:vcan0",
            "database_files": [str(TEST_DBC)],
        },
        bus_name="ssh_app_test",
    )

    try:
        with pytest.raises(can.exceptions.CanError):
            asyncio.run(_run_codecs_async([codec]))
    finally:
        with contextlib.suppress(Exception):
            codec.stop()


def test_run_codecs_async_retries_a_transient_start_failure_when_enabled(monkeypatch, caplog):
    """retry_unreachable: a bus that cannot start is retried until it does, then run."""
    monkeypatch.setattr(app_mod, "_RETRY_START_INTERVAL", 0.01)
    # Autospec: the retry's start() call must match the real codec's signature.
    codec = create_autospec(CanCodec, instance=True, bus_name="edge")
    down = can.exceptions.CanInitializationError("cannot reach edge:22")
    codec.start.side_effect = [down, down, None]

    asyncio.run(_run_codecs_async([codec], retry_unreachable=True))

    assert codec.start.call_count == 3
    codec._run_async.assert_awaited_once()
    codec.stop.assert_called_once()
    assert "[edge] Cannot start: cannot reach edge:22; retrying in" in caplog.text


def test_run_codecs_async_retry_still_stops_on_a_permanent_failure(monkeypatch):
    """retry_unreachable does not retry what an operator must fix, and a bus
    another retry was about to start is not left running."""
    monkeypatch.setattr(app_mod, "_RETRY_START_INTERVAL", 0.05)
    down = can.exceptions.CanInitializationError("cannot reach edge:22")
    auth = ssh_socketcan.SshPermanentError("ssh authentication to edge failed")

    def edge_start(**kwargs):
        if edge.start.call_count < 3:
            raise down
        time.sleep(0.3)  # the other bus's timer expires meanwhile
        raise auth

    def other_start(**kwargs):
        if other.start.call_count < 3:
            time.sleep(0.02)
            raise down

    edge = MagicMock(bus_name="edge")
    edge.start.side_effect = edge_start
    other = MagicMock(bus_name="other")
    other.start.side_effect = other_start
    other._run_async = AsyncMock(side_effect=lambda: asyncio.sleep(3600))

    with pytest.raises(ssh_socketcan.SshPermanentError):
        asyncio.run(_run_codecs_async([edge, other], retry_unreachable=True))
    assert edge.start.call_count == 3
    # Either never started, or started and stopped.
    assert other.stop.call_count == (1 if other.start.call_count == 3 else 0)


def test_run_codecs_async_retry_leaves_a_missing_socketcan_interface_fatal():
    """The Rust codec reports a missing interface as a RuntimeError: not retried."""
    codec = MagicMock(bus_name="can9")
    codec.start.side_effect = RuntimeError("Failed to find interface 'can9'")

    with pytest.raises(RuntimeError):
        asyncio.run(_run_codecs_async([codec], retry_unreachable=True))
    codec.start.assert_called_once()


@pytest.mark.parametrize(
    ("advanced", "reason"),
    [
        (
            {"log_level": "VERBOSE"},
            "advanced.log_level: 'VERBOSE' is not one of "
            "['DEBUG', 'INFO', 'WARNING', 'ERROR', 'CRITICAL']",
        ),
        (
            {"timestamp_mode": "local", "j1939_address": 254},
            "advanced.timestamp_mode: 'local' is not one of ['auto', 'absolute', 'ignore']; "
            "advanced.j1939_address: 254 is greater than the maximum of 253",
        ),
    ],
    ids=["one error", "two errors"],
)
def test_saved_settings_off_the_schema_exit(advanced, reason, tmp_path, monkeypatch, caplog):
    """Started with saved settings that fail the schema: one ERROR line, then exit 1."""
    saved = tmp_path / "config.json"
    saved.write_text(json.dumps({"buses": [{"interface": "Demo"}], "advanced": advanced}))
    monkeypatch.setenv("ZELOS_CONFIG_PATH", str(saved))
    monkeypatch.chdir(SCHEMA_PATH.parent)
    with pytest.raises(SystemExit) as exc:
        run_app_mode(demo=False, file=None, demo_dbc_path=TEST_DBC)
    assert exc.value.code == 1
    errors = [r.getMessage() for r in caplog.records if r.levelno >= logging.ERROR]
    assert errors == [f"Invalid configuration: {reason}"]


def _buses_run_app_mode_opens(monkeypatch, demo):
    """Drive run_app_mode with the SDK stubbed; return the buses it hands to the codecs."""
    buses = []

    def capture_create(config, *args):
        buses.extend(config["buses"])
        return []

    async def stopped(*_):
        return False

    monkeypatch.setattr(app_mod, "_create_codecs", capture_create)
    monkeypatch.setattr(app_mod, "_run_codecs_async", stopped)
    monkeypatch.setattr(app_mod.can_actions, "register_actions", lambda *a, **k: None)
    monkeypatch.setattr(app_mod, "setup_shutdown_handler", lambda *a, **k: None)
    monkeypatch.setattr(app_mod.zelos_sdk, "init", lambda *a, **k: None)
    monkeypatch.setattr(app_mod.zelos_sdk, "init_global_source", app_mod.zelos_sdk.TraceSource)
    monkeypatch.setattr(app_mod, "TraceLoggingHandler", lambda *a, **k: logging.NullHandler())
    run_app_mode(demo=demo, file=None, demo_dbc_path=TEST_DBC)
    return buses


@pytest.mark.parametrize(
    ("saved", "interfaces"),
    [(None, ["Demo"]), ({"buses": [_vbus("vcan0")]}, ["Other (python-can)", "Demo"])],
    ids=["no saved config", "a saved bus"],
)
def test_demo_flag_adds_the_demo_bus_before_the_settings_check(
    saved, interfaces, tmp_path, monkeypatch
):
    config_file = tmp_path / "config.json"
    if saved is not None:
        config_file.write_text(json.dumps(saved))
    monkeypatch.setenv("ZELOS_CONFIG_PATH", str(config_file))
    monkeypatch.chdir(SCHEMA_PATH.parent)
    buses = _buses_run_app_mode_opens(monkeypatch, demo=True)
    assert [bus["interface"] for bus in buses] == interfaces
    assert buses[-1]["name"] == "demo"


def test_the_demo_simulator_logs_only_its_warnings(tmp_path, monkeypatch):
    monkeypatch.setenv("ZELOS_CONFIG_PATH", str(tmp_path / "config.json"))
    monkeypatch.chdir(SCHEMA_PATH.parent)
    simulator = logging.getLogger("zelos_can.demo.demo")
    try:
        _buses_run_app_mode_opens(monkeypatch, demo=True)
        assert not simulator.isEnabledFor(logging.INFO)
        assert simulator.isEnabledFor(logging.WARNING)
        assert app_mod.logger.isEnabledFor(logging.INFO)
    finally:
        simulator.setLevel(logging.NOTSET)


@pytest.mark.parametrize(
    ("demo", "saved", "reason"),
    [
        (False, None, "buses: [] should be non-empty"),
        (
            True,
            {"advanced": {"log_level": "VERBOSE"}},
            "advanced.log_level: 'VERBOSE' is not one of "
            "['DEBUG', 'INFO', 'WARNING', 'ERROR', 'CRITICAL']",
        ),
    ],
    ids=["no demo, no saved config", "demo, saved settings off the schema"],
)
def test_settings_check_still_applies_around_the_demo_bus(
    demo, saved, reason, tmp_path, monkeypatch, caplog
):
    config_file = tmp_path / "config.json"
    if saved is not None:
        config_file.write_text(json.dumps(saved))
    monkeypatch.setenv("ZELOS_CONFIG_PATH", str(config_file))
    monkeypatch.chdir(SCHEMA_PATH.parent)
    with pytest.raises(SystemExit) as exc:
        _buses_run_app_mode_opens(monkeypatch, demo=demo)
    assert exc.value.code == 1
    errors = [r.getMessage() for r in caplog.records if r.levelno >= logging.ERROR]
    assert errors == [f"Invalid configuration: {reason}"]


def test_run_app_mode_exits_cleanly_on_startup_failure(monkeypatch, caplog):
    """End to end: a doomed ssh bus makes run_app_mode exit(1) with a logged
    reason rather than propagating a raw CanInitializationError traceback."""

    def boom(bus, channel, **kwargs):
        raise can.exceptions.CanInitializationError(
            "ssh host key for edge is not trusted (ssh: Host key verification failed.)"
        )

    monkeypatch.setattr(ssh_socketcan, "SshTransport", boom)

    # Stub the SDK ceremony run_app_mode performs so the test drives only the
    # start/run path; capture the real codecs it builds so we can stop them.
    created: list[CanCodec] = []

    def capture_create(config, dbc, advanced=None, source=None):
        pairs = _create_codecs(config, dbc, advanced, source)
        created.extend(c for c, _ in pairs)
        return pairs

    monkeypatch.setattr(
        app_mod,
        "load_config",
        lambda: {
            "log_level": "INFO",
            "buses": [
                {
                    "interface": "SocketCAN over SSH",
                    "remote_host": "edge",
                    "database_files": [str(TEST_DBC)],
                }
            ],
        },
    )
    monkeypatch.setattr(app_mod, "_create_codecs", capture_create)
    monkeypatch.setattr(app_mod.can_actions, "register_actions", lambda *a, **k: None)
    monkeypatch.setattr(app_mod, "setup_shutdown_handler", lambda *a, **k: None)
    monkeypatch.setattr(app_mod.zelos_sdk, "init", lambda *a, **k: None)
    monkeypatch.setattr(app_mod.zelos_sdk, "init_global_source", app_mod.zelos_sdk.TraceSource)
    monkeypatch.setattr(app_mod, "TraceLoggingHandler", lambda *a, **k: logging.NullHandler())

    try:
        with pytest.raises(SystemExit) as ei:
            app_mod.run_app_mode(demo=False, file=None, demo_dbc_path=Path("/nonexistent/demo.dbc"))
        assert ei.value.code == 1
        errors = [r.getMessage() for r in caplog.records if r.levelno >= logging.ERROR]
        assert len(errors) == 1 and "ssh host key for edge is not trusted" in errors[0]
    finally:
        for c in created:
            with contextlib.suppress(Exception):
                c.stop()


@pytest.mark.parametrize(
    ("run", "code"),
    [(None, 1), (SystemExit(0), 0)],
    ids=["every bus ended on its own", "stop requested"],
)
def test_run_app_mode_exit_code_when_the_buses_end(run, code, monkeypatch, caplog):
    """A live run that ends on its own exits 1; a stop (the SIGTERM/SIGINT
    handler's SystemExit(0)) still exits 0. Every bus is stopped either way."""
    codec = create_autospec(CanCodec, instance=True, bus_name="vcan0")
    codec._run_async.side_effect = run
    monkeypatch.setattr(app_mod, "load_config", lambda: {"buses": []})
    monkeypatch.setattr(app_mod, "_create_codecs", lambda *a: [(codec, "vcan0")])
    monkeypatch.setattr(app_mod.can_actions, "register_actions", lambda *a, **k: None)
    monkeypatch.setattr(app_mod, "setup_shutdown_handler", lambda *a, **k: None)
    monkeypatch.setattr(app_mod.zelos_sdk, "init", lambda *a, **k: None)
    monkeypatch.setattr(app_mod.zelos_sdk, "init_global_source", app_mod.zelos_sdk.TraceSource)
    monkeypatch.setattr(app_mod, "TraceLoggingHandler", lambda *a, **k: logging.NullHandler())

    with pytest.raises(SystemExit) as exc:
        run_app_mode(demo=False, file=None, demo_dbc_path=TEST_DBC)
    assert exc.value.code == code
    codec.stop.assert_called_once()
    errors = [r.getMessage() for r in caplog.records if r.levelno >= logging.ERROR]
    assert errors == (["Every CAN bus stopped unexpectedly; see errors above"] if code else [])
