"""Free-floating CAN action functions registered under `<ACTION_PREFIX>/<name>`.

This is the standard pattern for multi-bus extensions: a single global namespace
keyed by a `codec` parameter, not per-bus action paths (`<prefix>/<bus>/<action>`).

- CLI/SDK consumers get one stable surface — `can.send_message` always exists,
  with the same shape, regardless of how many buses are configured.
- Bus discovery is explicit via `list_codecs`, not implicit via action-path
  scanning on the consumer side. With one bus configured, `codec` may be left unset.
- Dynamic `choices=` reflects the currently-registered codecs at form-render time.

Functions in this module read from the shared `CAN_CODECS` registry, which
`cli/app.py` populates at startup as it brings up each `CanCodec` instance.

Free functions (not class methods) are used deliberately so that
`@action.select("codec", choices=_available_codecs)` can reference a module-level
callable — class-method `choices=self.codecs` doesn't work because `self` is not
bound at decoration time.
"""

from __future__ import annotations

import functools
import inspect
import logging
import os
import subprocess
import sys
from collections import Counter
from pathlib import Path
from typing import TYPE_CHECKING, Any

import zelos_sdk
from zelos_can import gs_usb
from zelos_can import j1939 as zj
from zelos_can.converter import SUPPORTED_FORMATS
from zelos_can.params import NMT_COMMANDS, SDO_DATA_TYPES, parse_data_hex
from zelos_can.utils.file_utils import resolve_database_file
from zelos_sdk.actions import ActionsRegistry, action

from . import INTERFACES

if TYPE_CHECKING:
    from zelos_can.codec import CanCodec

logger = logging.getLogger(__name__)

# Shared codec registry — populated by `cli/app.py` (and any other entrypoint
# that brings up a CanCodec instance and wants its actions exposed).
CAN_CODECS: dict[str, CanCodec] = {}

_LOG_FORMATS = ", ".join(SUPPORTED_FORMATS)


def _available_codecs(*_args: Any) -> list[str]:
    """`choices=` provider for the `codec` select field. Called at form-render
    time, so it reflects the live set of registered codecs."""
    return sorted(CAN_CODECS.keys())


def _get_codec(name: str) -> CanCodec:
    codec = CAN_CODECS.get(name)
    if codec is None:
        raise ValueError(f"Unknown CAN codec '{name}'. Available: {sorted(CAN_CODECS.keys())}")
    return codec


def _codec_field(func: Any) -> Any:
    """The `codec` select. Unset, the action runs on the only configured bus."""

    @functools.wraps(func)
    def call(codec: str | None = None, *args: Any, **kwargs: Any) -> Any:
        if not codec:
            if len(CAN_CODECS) != 1:
                raise ValueError(f"Set codec. Available: {_available_codecs()}")
            codec = next(iter(CAN_CODECS))
        return func(codec, *args, **kwargs)

    return action.select("codec", title="CAN bus", choices=_available_codecs, required=False)(call)


def _clear_destination(destination: Path, overwrite: bool) -> None:
    """Make `destination` writable, or refuse.

    `TraceWriter` will not open a path that already exists, so replacing one
    means removing it first.
    """
    if not destination.exists():
        return
    if not overwrite:
        raise FileExistsError(f"Output exists: {destination} (enable Overwrite to replace it)")
    destination.unlink()


# ─── Discovery ──────────────────────────────────────────────────────────────


@action(
    "List Codecs",
    "Names of all CAN codecs (buses) currently registered on this extension. "
    "Consumers use this to discover what `codec` values the other actions accept.",
    read_only=True,
    hidden=True,
)
def list_codecs() -> dict[str, Any]:
    return {"codecs": _available_codecs()}


# ─── Per-bus state + DBC ────────────────────────────────────────────────────


@action(
    "Get TX State",
    "Stateless snapshot of one bus: its periodics, metrics, and health. `status` is "
    "active, warning (errors on the wire, error counters high, or frames lost on receive), "
    "error (error-passive, bus-off, adapter unreachable or down, or sends failing), stopped, "
    "or unknown; `health` says why.",
    read_only=True,
    hidden=True,
)
@_codec_field
def get_tx_state(codec: str) -> dict[str, Any]:
    return _get_codec(codec).get_tx_state()


@action(
    "List Messages",
    "DBC message summary list for a bus — identifiers only, no per-signal "
    "metadata. One entry per definition, keyed by `key` (the trace event name), "
    "which is what the transmit actions address. Use "
    "describe_message to fetch a specific message's full signal detail on "
    "demand.",
    read_only=True,
    hidden=True,
)
@_codec_field
def list_messages(codec: str) -> dict[str, Any]:
    return _get_codec(codec).list_messages()


@action(
    "Describe Message",
    "Full signal-level detail for a single DBC message (units, ranges, "
    "value tables, mux structure). "
    "`message` is a key from list_messages, or a name only one "
    "definition carries.",
    read_only=True,
    hidden=True,
)
@_codec_field
@action.text("message", title="DBC message key or name")
def describe_message(codec: str, message: str) -> dict[str, Any]:
    return _get_codec(codec).describe_message(message)


# ─── Send (raw) ─────────────────────────────────────────────────────────────


@action("Send Raw", "Send a one-shot raw CAN frame")
@_codec_field
@action.text("can_id", title="CAN ID (hex)", placeholder="0x100")
@action.text(
    "data", title="Data (hex bytes)", placeholder="01 02 03 04", required=False, default=""
)
@action.boolean(
    "is_extended", title="Extended ID (29-bit)", required=False, default=False, widget="toggle"
)
@action.boolean("is_fd", title="CAN FD", required=False, default=False, widget="toggle")
def send_raw(
    codec: str,
    can_id: str,
    data: str,
    is_extended: bool = False,
    is_fd: bool = False,
) -> dict[str, Any]:
    return _get_codec(codec).send_raw(can_id, data, is_extended, is_fd)


@action("Start Periodic Raw", "Start raw periodic transmission. Returns {task_id, replaced}.")
@_codec_field
@action.text("can_id", title="CAN ID (hex)", placeholder="0x100")
@action.text("data", title="Data (hex bytes)", placeholder="01 02 03 04")
@action.number(
    "period_ms", title="Period (ms)", minimum=1, maximum=60_000, required=False, default=100
)
@action.boolean("is_extended", title="Extended ID", required=False, default=False, widget="toggle")
@action.boolean("is_fd", title="CAN FD", required=False, default=False, widget="toggle")
def start_periodic_raw(
    codec: str,
    can_id: str,
    data: str,
    period_ms: int = 100,
    is_extended: bool = False,
    is_fd: bool = False,
) -> dict[str, Any]:
    return _get_codec(codec).start_periodic_raw(can_id, data, period_ms, is_extended, is_fd)


# ─── Send (DBC) ─────────────────────────────────────────────────────────────


@action(
    "Send Message",
    "Send a one-shot DBC-encoded message. "
    "`message` is a key from list_messages, or a name only one "
    "definition carries.",
)
@_codec_field
@action.text("message", title="DBC message key or name")
@action.text("signals_json", title="Signals (JSON object)", placeholder='{"Speed": 50}')
@action.text("mux", title="Multiplexer (optional)", required=False, default="")
def send_message(codec: str, message: str, signals_json: str, mux: str = "") -> dict[str, Any]:
    return _get_codec(codec).send_message(message, signals_json, mux)


@action(
    "Encode Preview",
    "Encode a DBC message without transmitting. Returns the bytes that "
    "send_message would emit. "
    "`message` is a key from list_messages, or a name only one "
    "definition carries.",
    read_only=True,
    hidden=True,
)
@_codec_field
@action.text("message", title="DBC message key or name")
@action.text("signals_json", title="Signals (JSON object)", placeholder='{"Speed": 50}')
@action.text("mux", title="Multiplexer (optional)", required=False, default="")
def encode_preview(codec: str, message: str, signals_json: str, mux: str = "") -> dict[str, Any]:
    return _get_codec(codec).encode_preview(message, signals_json, mux)


@action(
    "Start Periodic Message",
    "Start DBC-encoded periodic transmission. Returns {task_id, replaced}. "
    "`message` is a key from list_messages, or a name only one "
    "definition carries.",
)
@_codec_field
@action.text("message", title="DBC message key or name")
@action.text("signals_json", title="Signals (JSON object)", placeholder='{"Speed": 50}')
@action.number(
    "period_ms", title="Period (ms)", minimum=1, maximum=60_000, required=False, default=100
)
@action.text("mux", title="Multiplexer (optional)", required=False, default="")
def start_periodic_message(
    codec: str,
    message: str,
    signals_json: str,
    period_ms: int = 100,
    mux: str = "",
) -> dict[str, Any]:
    return _get_codec(codec).start_periodic_message(message, signals_json, period_ms, mux)


# ─── J1939 ──────────────────────────────────────────────────────────────────

_J1939_SENT = (
    "Returns the addressing and payload sent, plus {completed, error}: completed false "
    "with no error is a transfer still running after 5 s."
)


def _under(path: str):
    """Name the action `path`, folders included: `@action` registers a function
    by its `__name__`. Innermost, so every decorator above sees the name."""

    def rename(fn):
        fn.__name__ = path
        return fn

    return rename


def _j1939_addressed(fn):
    """The addressing every J1939 send takes; the source is the claimed address."""
    for decorate in (
        action.boolean(
            "fd",
            title="J1939-22 (CAN FD)",
            description="Needs CAN-FD Mode on the bus",
            required=False,
            default=False,
            widget="toggle",
        ),
        action.integer(
            "priority",
            title="Priority (0-7)",
            description="Default: the DBC's",
            minimum=0,
            maximum=7,
            required=False,
        ),
        action.integer(
            "destination_address",
            title="Destination address",
            description="PDU1 messages only; 255 is everyone. Default: the DBC's",
            minimum=0,
            maximum=255,
            required=False,
        ),
    ):
        fn = decorate(fn)
    return fn


@action(
    "Claim",
    "Start the bus's J1939 node: claim `address` for the 64-bit NAME (J1939-81). "
    "The address is usable 250 ms later unless a lower NAME contests it; NAME bit 63 "
    "(arbitrary address capable) lets the node move to a free address in 128..247 when it "
    "loses. get_tx_state shows the address held. Kept, and claimed again when the bus reopens.",
)
@_codec_field
@action.text("name", title="NAME (hex, 64-bit)", placeholder="0x8000000000001000")
@action.integer("address", title="Address (0-253)", minimum=0, maximum=253)
@_under("J1939/claim")
def j1939_claim(codec: str, name: str, address: int) -> dict[str, Any]:
    return _get_codec(codec).j1939_claim(name, address)


@action(
    "Send",
    "Send a DBC-encoded J1939 parameter group once from the claimed address. "
    "`message` is a key from list_messages, or a name only one definition carries. " + _J1939_SENT,
)
@_codec_field
@action.text("message", title="DBC message key or name")
@action.text("signals_json", title="Signals (JSON object)", placeholder='{"EngineSpeed": 1500}')
@_j1939_addressed
@action.text("mux", title="Multiplexer (optional)", required=False, default="")
@_under("J1939/send")
def j1939_send(
    codec: str,
    message: str,
    signals_json: str,
    destination_address: int | None = None,
    priority: int | None = None,
    fd: bool = False,
    mux: str = "",
) -> dict[str, Any]:
    return _get_codec(codec).j1939_send(
        message, signals_json, destination_address, priority, fd, mux
    )


@action(
    "Encode Preview",
    "Encode a J1939 parameter group without sending it: its PGN, addressing and bytes.",
    read_only=True,
    hidden=True,
)
@_codec_field
@action.text("message", title="DBC message key or name")
@action.text("signals_json", title="Signals (JSON object)", placeholder='{"EngineSpeed": 1500}')
@_j1939_addressed
@action.text("mux", title="Multiplexer (optional)", required=False, default="")
@_under("J1939/encode_preview")
def j1939_encode_preview(
    codec: str,
    message: str,
    signals_json: str,
    destination_address: int | None = None,
    priority: int | None = None,
    fd: bool = False,
    mux: str = "",
) -> dict[str, Any]:
    return _get_codec(codec).j1939_encode_preview(
        message, signals_json, destination_address, priority, fd, mux
    )


@action(
    "Start Periodic",
    "Send a DBC-encoded J1939 parameter group periodically from the claimed address, "
    "the first now. A period whose previous transfer is still running is skipped and "
    "counted (`skipped` in the periodic). Returns {task_id, replaced}; stop it with "
    "stop_periodic.",
)
@_codec_field
@action.text("message", title="DBC message key or name")
@action.text("signals_json", title="Signals (JSON object)", placeholder='{"EngineSpeed": 1500}')
@action.number(
    "period_ms", title="Period (ms)", minimum=1, maximum=60_000, required=False, default=100
)
@_j1939_addressed
@action.text("mux", title="Multiplexer (optional)", required=False, default="")
@_under("J1939/send_periodic")
def j1939_send_periodic(
    codec: str,
    message: str,
    signals_json: str,
    period_ms: int = 100,
    destination_address: int | None = None,
    priority: int | None = None,
    fd: bool = False,
    mux: str = "",
) -> dict[str, Any]:
    return _get_codec(codec).j1939_send_periodic(
        message, signals_json, period_ms, destination_address, priority, fd, mux
    )


@action(
    "Send Raw",
    "Send a parameter group's bytes once from the claimed address. " + _J1939_SENT,
)
@_codec_field
@action.text("pgn", title="PGN (hex)", placeholder="FECA")
@action.text(
    "data", title="Data (hex bytes)", placeholder="01 02 03 04", required=False, default=""
)
@action.integer(
    "destination_address",
    title="Destination address",
    description="PDU1 PGNs only; 255 or empty is everyone",
    minimum=0,
    maximum=255,
    required=False,
)
@action.integer("priority", title="Priority (0-7)", minimum=0, maximum=7, required=False, default=6)
@action.boolean(
    "fd",
    title="J1939-22 (CAN FD)",
    description="Needs CAN-FD Mode on the bus",
    required=False,
    default=False,
    widget="toggle",
)
@_under("J1939/send_raw")
def j1939_send_raw(
    codec: str,
    pgn: str,
    data: str = "",
    destination_address: int | None = None,
    priority: int = 6,
    fd: bool = False,
) -> dict[str, Any]:
    return _get_codec(codec).j1939_send_raw(pgn, data, destination_address, priority, fd)


@action(
    "Request",
    "Ask a node, or everyone, to send a parameter group (Request, PGN 0xEA00) from the "
    "claimed address. The answer decodes like any other frame, transport protocol included.",
)
@_codec_field
@action.text("pgn", title="PGN (hex)", placeholder="FECA")
@action.integer(
    "destination_address",
    title="Destination address",
    description="255 is everyone",
    minimum=0,
    maximum=255,
    required=False,
    default=255,
)
@action.integer("priority", title="Priority (0-7)", minimum=0, maximum=7, required=False, default=6)
@_under("J1939/request")
def j1939_request(
    codec: str, pgn: str, destination_address: int = 255, priority: int = 6
) -> dict[str, Any]:
    return _get_codec(codec).j1939_request(pgn, destination_address, priority)


# Diagnostics (J1939-73), under the J1939 folder. Each sends from the claimed
# address; the answer decodes like any other frame.

_J1939_DIAGNOSTICS = {
    "DM1 active faults": 1,
    "DM2 previously active faults": 2,
    "DM4 freeze frames": 4,
    "DM5 readiness": 5,
    "DM6 pending emission faults": 6,
    "DM12 active emission faults": 12,
    "DM19 calibration information": 19,
    "DM20 monitor ratios": 20,
    "DM21 readiness, distance and time": 21,
    "DM23 previously active emission faults": 23,
    "DM24 supported SPNs": 24,
    "DM25 freeze frames": 25,
    "DM26 readiness this trip": 26,
    "DM27 all pending faults": 27,
    "DM28 permanent faults": 28,
    "DM29 fault counts": 29,
    "DM31 fault lamps": 31,
    "DM33 AECD active time": 33,
    "DM34 NTE status": 34,
    "DM56 model year and engine family": 56,
}
_J1939_CLEARS = {"Active faults (DM11)": 11, "Previously active faults (DM3)": 3}


def _hex(text: str, what: str) -> int:
    try:
        return int(text.strip(), 16)
    except ValueError:
        raise ValueError(f"{what} {text!r} is not hex") from None


def _j1939_node_address(fn):
    return action.integer(
        "destination_address", title="Destination address", minimum=0, maximum=253
    )(fn)


def _j1939_spn_fmi(fn):
    for decorate in (
        action.integer("fmi", title="FMI (0-31)", minimum=0, maximum=31),
        action.integer("spn", title="SPN", minimum=0, maximum=0x7FFFF),
    ):
        fn = decorate(fn)
    return fn


@action(
    "Request Diagnostic",
    "Ask a node, or everyone, for a J1939-73 diagnostic message. The answer lands in "
    "its own table (DM1_<sa>, DM1_DTC_<sa>, ...) with the J1939 mode on.",
)
@_codec_field
@action.select("message", title="Diagnostic message", choices=list(_J1939_DIAGNOSTICS))
@action.integer(
    "destination_address",
    title="Destination address",
    description="255 is everyone",
    minimum=0,
    maximum=255,
    required=False,
    default=255,
)
@_under("J1939/request_diagnostic")
def j1939_request_diagnostic(
    codec: str, message: str, destination_address: int = 255
) -> dict[str, Any]:
    pgn = zj.DM_PGN[_J1939_DIAGNOSTICS[message]]
    return _get_codec(codec).j1939_request(f"{pgn:X}", destination_address, 6)


@action(
    "Clear Faults",
    "Ask a node, or everyone, to clear its active (DM11) or previously active (DM3) "
    "faults. A node asked by address answers with an Acknowledgment. A fault whose "
    "cause remains sets again.",
)
@_codec_field
@action.select("faults", title="Faults", choices=list(_J1939_CLEARS))
@action.integer(
    "destination_address",
    title="Destination address",
    description="One node, or 255 for every node on the bus",
    minimum=0,
    maximum=255,
)
@_under("J1939/clear_faults")
def j1939_clear_faults(codec: str, faults: str, destination_address: int) -> dict[str, Any]:
    pgn = zj.DM_PGN[_J1939_CLEARS[faults]]
    return _get_codec(codec).j1939_request(f"{pgn:X}", destination_address, 6)


@action(
    "Clear Fault",
    "Ask one node to clear a single fault by SPN and FMI (DM22). The node answers with "
    "DM22: acknowledged, or refused with a reason.",
)
@_codec_field
@_j1939_spn_fmi
@action.boolean(
    "active",
    title="Active fault",
    description="Off: a previously active fault",
    required=False,
    default=True,
    widget="toggle",
)
@_j1939_node_address
@_under("J1939/clear_fault")
def j1939_clear_fault(
    codec: str, spn: int, fmi: int, destination_address: int, active: bool = True
) -> dict[str, Any]:
    data = zj.dm22(spn, fmi, active)
    return _get_codec(codec).j1939_send_raw(
        f"{zj.PGN_DM22:X}", data.hex(), destination_address, 6, False
    )


@action(
    "Command Test",
    "Ask one node to run a test on an SPN (DM7). The node answers with DM30, its scaled "
    "test results.",
)
@_codec_field
@action.integer(
    "test_id", title="Test identifier", minimum=0, maximum=255, required=False, default=247
)
@_j1939_spn_fmi
@_j1939_node_address
@_under("J1939/command_test")
def j1939_command_test(
    codec: str, spn: int, fmi: int, destination_address: int, test_id: int = 247
) -> dict[str, Any]:
    data = zj.dm7(test_id, spn, fmi)
    return _get_codec(codec).j1939_send_raw(
        f"{zj.PGN_DM7:X}", data.hex(), destination_address, 6, False
    )


@action(
    "Broadcast",
    "Ask a node, or every node, to stop or start its normal broadcasts on the primary "
    "J1939 network (DM13). Stop to address 255 silences every node that honours it: "
    "use it on a bus you control. Sent once, with no answer; a node may resume by itself "
    "within seconds unless Stop is sent again, and one that does not support it ignores it.",
)
@_codec_field
@action.select("command", title="Command", choices=["Stop", "Start"])
@action.integer(
    "destination_address",
    title="Destination address",
    description="One node, or 255 for every node on the bus",
    minimum=0,
    maximum=255,
)
@_under("J1939/broadcast")
def j1939_broadcast(codec: str, command: str, destination_address: int) -> dict[str, Any]:
    data = zj.dm13(start=command == "Start")
    return _get_codec(codec).j1939_send_raw(
        f"{zj.PGN_DM13:X}", data.hex(), destination_address, 6, False
    )


_J1939_MEMORY = {
    "Read": "read",
    "Write": "write",
    "Operation completed": "operation_completed",
}


@action(
    "Memory Request",
    "Send one memory access request to a node (DM14). The node answers with DM15: "
    "proceed, with a seed when it wants a key; busy; completed; or failed with an error. "
    "After a proceed for a read the node sends the bytes in DM16; for a write, send them "
    "with Memory Data. Close with Operation completed. This sends exactly what is "
    "entered: what the length, pointer type and pointer extension mean, and how a key "
    "follows from a seed, is the node's.",
)
@_codec_field
@action.select("command", title="Command", choices=list(_J1939_MEMORY))
@action.integer("length", title="Length", minimum=0, maximum=0x7FF)
@action.text("pointer", title="Pointer (hex, 24 bits)", placeholder="000000")
@action.integer(
    "pointer_extension",
    title="Pointer extension",
    minimum=0,
    maximum=255,
    default=0,
    required=False,
)
@action.text(
    "key",
    title="Key or user level (hex, 16 bits)",
    description="FFFF: no key",
    required=False,
    default="FFFF",
)
@action.integer(
    "pointer_type", title="Pointer type (0 or 1)", minimum=0, maximum=1, default=0, required=False
)
@_j1939_node_address
@_under("J1939/memory_request")
def j1939_memory_request(
    codec: str,
    command: str,
    length: int,
    pointer: str,
    destination_address: int,
    pointer_extension: int = 0,
    key: str = "FFFF",
    pointer_type: int = 0,
) -> dict[str, Any]:
    data = zj.dm14(
        zj.DM14_COMMANDS[_J1939_MEMORY[command]],
        length,
        _hex(pointer, "pointer"),
        pointer_extension,
        _hex(key, "key"),
        pointer_type,
    )
    return _get_codec(codec).j1939_send_raw(
        f"{zj.PGN_DM14:X}", data.hex(), destination_address, 6, False
    )


@action(
    "Memory Data",
    "Send up to 7 bytes of a memory write to a node (DM16), after its DM15 allowed the "
    "write. The node answers with DM15: completed or failed.",
)
@_codec_field
@action.text("data", title="Data (hex bytes, 1-7)", placeholder="01 02 03 04")
@_j1939_node_address
@_under("J1939/memory_data")
def j1939_memory_data(codec: str, data: str, destination_address: int) -> dict[str, Any]:
    payload = zj.dm16(parse_data_hex(data))
    return _get_codec(codec).j1939_send_raw(
        f"{zj.PGN_DM16:X}", payload.hex(), destination_address, 6, False
    )


# ─── CANopen ────────────────────────────────────────────────────────────────
#
# Over a bus's Rust codec, which runs the SDO client and the NMT master. The
# extension never answers as a node.


def _canopen_sdo(fn):
    """The object address and timeout every SDO transfer takes."""
    for decorate in (
        action.number(
            "timeout",
            title="Timeout per answer (s)",
            minimum=0.1,
            maximum=10,
            required=False,
            default=1.0,
        ),
        action.integer(
            "subindex", title="Subindex", minimum=0, maximum=255, required=False, default=0
        ),
        action.text("index", title="Index (hex)", placeholder="1008"),
        action.integer("node_id", title="Node ID (1-127)", minimum=1, maximum=127),
    ):
        fn = decorate(fn)
    return fn


@action(
    "Nodes",
    "The CANopen nodes a bus has configured or seen: NMT state, heartbeat, EMCY and "
    "SDO counts. `warnings` are the decoder's.",
    read_only=True,
    hidden=True,
)
@_codec_field
@_under("CANopen/nodes")
def canopen_nodes(codec: str) -> dict[str, Any]:
    return _get_codec(codec).canopen_nodes_status()


@action(
    "Describe",
    "A configured node's object dictionary entry at `index`, from its EDS/DCF; "
    "without an index, its PDOs and communication objects.",
    read_only=True,
    hidden=True,
)
@_codec_field
@action.integer("node_id", title="Node ID (1-127)", minimum=1, maximum=127)
@action.text("index", title="Index (hex, optional)", placeholder="1018", required=False, default="")
@_under("CANopen/describe")
def canopen_describe(codec: str, node_id: int, index: str = "") -> dict[str, Any]:
    return _get_codec(codec).canopen_describe(node_id, index)


@action(
    "SDO Read",
    "Read one object from a node (SDO upload). Transmits on the bus. An abort, or no "
    "answer in time, is an error.",
    read_only=True,
)
@_codec_field
@_canopen_sdo
@_under("CANopen/sdo_read")
def canopen_sdo_read(
    codec: str, node_id: int, index: str, subindex: int = 0, timeout: float = 1.0
) -> dict[str, Any]:
    return _get_codec(codec).canopen_sdo_read(node_id, index, subindex, timeout)


@action(
    "SDO Write",
    "Write one object on a node (SDO download). Transmits on the bus and changes the "
    "device's state; no confirmation. The type is the node's dictionary entry when its "
    "EDS/DCF is configured (a chosen data type must agree), else the chosen data type: "
    "integers decimal or 0x hex, REAL decimal, BOOLEAN 0/1, VISIBLE_STRING text, bytes "
    "hex. An abort, or no answer in time, is an error.",
)
@_codec_field
@_canopen_sdo
@action.text("value", title="Value", placeholder="1500, 0x5dc, or 01 02 as bytes")
@action.select(
    "data_type",
    title="Data type (required without an EDS/DCF entry)",
    choices=list(SDO_DATA_TYPES),
    required=False,
)
@_under("CANopen/sdo_write")
def canopen_sdo_write(
    codec: str,
    node_id: int,
    index: str,
    value: str,
    subindex: int = 0,
    timeout: float = 1.0,
    data_type: str = "",
) -> dict[str, Any]:
    return _get_codec(codec).canopen_sdo_write(
        node_id, index, subindex, value, data_type or "", timeout
    )


@action(
    "NMT",
    "Send an NMT command. Transmits on the bus and changes the state of the addressed "
    "node, or of every node on the bus with node 0; no confirmation.",
)
@_codec_field
@action.select("command", title="Command", choices=list(NMT_COMMANDS))
@action.integer("node_id", title="Node ID (1-127, or 0 for all nodes)", minimum=0, maximum=127)
@_under("CANopen/nmt")
def canopen_nmt(codec: str, command: str, node_id: int) -> dict[str, Any]:
    return _get_codec(codec).canopen_nmt(command, node_id)


@action("Stop Periodic", "Stop a periodic task by its stable task_id (from start_periodic_*)")
@_codec_field
@action.text("task_id", title="Task ID")
def stop_periodic(codec: str, task_id: str) -> dict[str, Any]:
    return _get_codec(codec).stop_periodic(task_id)


# ─── Bus-agnostic file utilities ────────────────────────────────────────────


@action("Export Trace to Log", "Export raw CAN frames from TRZ to candump log format")
@action.text(
    "input_path",
    title="Input TRZ File",
    description="Path to Zelos trace file (.trz) with raw CAN frames",
    widget="file-picker",
)
@action.text(
    "output_path",
    required=False,
    default="",
    title="Output Log File",
    description="Output .log file path (optional, defaults to input name with .log)",
    placeholder="e.g., /path/to/output.log",
)
@action.boolean(
    "overwrite", required=False, default=False, title="Overwrite if exists", widget="toggle"
)
def export_trace_to_log(
    input_path: str,
    output_path: str = "",
    overwrite: bool = False,
) -> dict[str, Any]:
    from .cli.export import export_to_candump

    try:
        input_file = Path(input_path).expanduser().resolve()
        if not input_file.exists():
            raise FileNotFoundError(f"Input file not found: {input_file}")
        if input_file.suffix.lower() != ".trz":
            raise ValueError(f"Input file must be a .trz file: {input_file}")

        if not output_path:
            output_path = str(input_file.with_suffix(".log"))
        output_file = Path(output_path).expanduser().resolve()
        if output_file.suffix.lower() != ".log":
            output_file = output_file.with_suffix(".log")

        if output_file == input_file:
            raise ValueError(f"Output file cannot be the same as input file: {input_file}")

        _clear_destination(output_file, overwrite)

        logger.info("Exporting %s -> %s", input_file, output_file)
        stats = export_to_candump(input_file, output_file)
        if stats["frame_count"] == 0:
            # Raised, not returned: no file was written, and a return reads as success.
            raise ValueError(
                "No raw CAN frames found in trace "
                f"(sources found: {stats['sources_found']}). "
                "Either every bus was quiet, or 'Log Raw CAN Frames' was off when recording."
            )
        return {
            "status": "success",
            "input_file": str(input_file),
            "output_file": str(output_file),
            "frame_count": stats["frame_count"],
            "sources_exported": stats["sources_exported"],
        }
    except (FileNotFoundError, FileExistsError, ValueError):
        # Already self-describing — propagate verbatim.
        raise
    except Exception as e:
        logger.exception("Export failed")
        raise RuntimeError(f"Export failed: {e}") from e


# ─── Config-form hooks (standalone: the form calls these before a first start) ─

#: Where Linux publishes its network interfaces. A CAN interface is a netdev
#: like any other, told apart by its ARPHRD type.
_SYS_CLASS_NET = Path("/sys/class/net")
_ARPHRD_CAN = "280"


def _read_sysfs(path: Path) -> str:
    """One sysfs attribute, or "" when it is absent or unreadable."""
    try:
        return path.read_text().strip()
    except OSError:  # raced away mid-scan, or not readable — just unknown
        return ""


def _is_virtual(name: str) -> bool:
    """A kernel vcan interface: usable, but with no CAN hardware behind it."""
    return name.startswith("vcan")


def _interface_rank(iface: dict[str, str]) -> tuple[int, str]:
    """Real CAN devices first, virtual ones after; names break ties."""
    return (1 if _is_virtual(iface["name"]) else 0, iface["name"])


def _interface_choice(iface: dict[str, str]) -> dict[str, str]:
    """One `choices` entry: the name, and what a person needs to pick it.

    The app's picker renders `detail` as dim right-aligned text beside the
    value, so `detail` carries the notes alone: `up, gs_usb` / `virtual`.

    `unknown` is left out: vcan reports it and is perfectly usable, so it says
    nothing. `down` is kept — that bus needs `ip link set <if> up` first.
    """
    notes = [iface["state"]] if iface["state"] in ("up", "down") else []
    kind = iface["driver"] or ("virtual" if _is_virtual(iface["name"]) else "")
    if kind:
        notes.append(kind)
    return {"value": iface["name"], "detail": ", ".join(notes)}


def _local_can_interfaces() -> list[dict[str, str]]:
    """This machine's SocketCAN interfaces: name, operstate, driver.

    SocketCAN is Linux-only, so macOS/Windows answer with an honest empty list
    rather than an error — there is nothing to enumerate there.
    """
    if sys.platform != "linux" or not _SYS_CLASS_NET.is_dir():
        return []
    found = []
    for entry in _SYS_CLASS_NET.iterdir():
        if _read_sysfs(entry / "type") != _ARPHRD_CAN:
            continue
        # A symlink into the driver owning the device (gs_usb, peak_usb, ...),
        # absent for a virtual interface, which has no device behind it.
        driver = entry / "device" / "driver"
        found.append(
            {
                "name": entry.name,
                "state": _read_sysfs(entry / "operstate") or "unknown",
                "driver": driver.resolve().name if driver.exists() else "",
            }
        )
    return sorted(found, key=_interface_rank)


#: Vendor backends that list their own adapters, named as the Interface enum names them.
#: Linux is left out: there the kernel presents most adapters as SocketCAN, and the other
#: drivers are Windows only.
_VENDOR_INTERFACES = ("pcan", "kvaser", "vector", "neovi", "ixxat", "etas", "nixnet", "systec")

#: Backends asked for their adapters only once their driver library loads: absent, the
#: usual case, python-can would log its failure to load it.
_LIBRARY_FIRST = ("neovi", "ixxat", "etas", "nixnet", "systec")

#: What tells apart two devices that number their channels alike, by interface.
_DEVICE_ID = {
    "vector": "serial",
    "neovi": "serial",
    "ixxat": "unique_hardware_id",
    "systec": "device_number",
}

#: Interfaces whose Channel is a number on the form.
_NUMBERED_CHANNELS = ("ixxat", "systec")

#: Interfaces whose device field may be left empty, for the first device found.
_FIRST_DEVICE = ("neovi", "ixxat", "systec")

#: USB IDs of serial adapters that speak slcan: the CANable 2.0 and CANable (canable.io)
#: slcan firmwares and the LAWICEL CANUSB.
_SLCAN_USB_IDS = frozenset({(0x16D0, 0x117E), (0xAD50, 0x60C4), (0x0403, 0xFFA8)})

#: python-can's loggers that warn when a vendor library is absent, which is the usual case.
#: Only these: in a live extension the running bus logs through its own logger meanwhile.
_MISSING_LIBRARY_LOGGERS = ("can.kvaser", "can.interfaces.vector.canlib", "can.systec")

#: What a found adapter's bus starts at. The bus's real bitrate cannot be read off the adapter.
_ADAPTER_BITRATE = 500_000
# The PEAK adapters PCBUSB, the only macOS PCAN driver, supports. It opens only
# the first channel of others, such as a PCAN-USB Pro FD.
_PCBUSB_SUPPORTED = {"PCAN-USB", "PCAN-USB FD"}


def _vendor_adapters() -> list[dict[str, Any]]:
    """Vendor adapter channels whose driver library is installed and finds them."""
    if sys.platform == "linux":
        return []
    import can  # deferred: the Linux path and the demo never need it
    from zelos_can.bus.driver_library import DriverLibraryError, check_driver_library

    quiet = [logging.getLogger(name) for name in _MISSING_LIBRARY_LOGGERS]
    levels = [quiet_logger.level for quiet_logger in quiet]
    for quiet_logger in quiet:
        quiet_logger.setLevel(logging.ERROR)
    found = []
    try:
        for interface in _VENDOR_INTERFACES:
            try:
                if interface in _LIBRARY_FIRST:
                    check_driver_library(interface)
                configs = can.detect_available_configs(interfaces=[interface])
                # A Vector channel is its device's serial plus the channel on it (hw_channel):
                # the global index python-can also reports shifts as devices come and go.
                found += [_found_adapter(interface, config) for config in configs]
            except DriverLibraryError:
                continue
            except Exception:  # a broken vendor driver hides its adapters, not the others
                logger.debug("Adapter detection failed for %s", interface, exc_info=True)
                continue
    finally:
        for quiet_logger, level in zip(quiet, levels, strict=True):
            quiet_logger.setLevel(level)
    return found


def _found_adapter(interface: str, config: dict[str, Any]) -> dict[str, Any]:
    """A detected channel as a bus needs it. python-can lists an Intrepid device without
    its networks: its bus takes the form's default, HSCAN."""
    found = {
        "interface": interface,
        "channel": _channel(interface, config.get("channel", "HSCAN")),
        "name": _adapter_name(interface, config),
    }
    if (device := _device_id(interface, config)) is not None:
        found[_DEVICE_ID[interface]] = device
    return found


def _channel(interface: str, channel: Any) -> int | str:
    """A channel as the form types it."""
    return int(channel) if interface in _NUMBERED_CHANNELS else str(channel)


def _adapter_name(interface: str, config: dict[str, Any]) -> str:
    """The adapter's product name, falling back to its interface."""
    name = config.get("device_name")
    if not name and interface == "pcan":
        name = _pcan_hardware_name(str(config["channel"]))
    if not name and interface == "vector" and config.get("vector_channel_config"):
        name = config["vector_channel_config"].name  # e.g. "VN1640A Channel 1"
    return str(name or interface)


def _device_id(interface: str, bus: dict[str, Any]) -> int | str | None:
    """A bus's device, by its interface's `_DEVICE_ID` field, interface named or labelled.
    0 is a real Vector serial (the virtual device's, on some drivers)."""
    value = bus.get(_DEVICE_ID.get(INTERFACES.get(interface, interface), ""))
    return (
        value
        if isinstance(value, int | str) and not isinstance(value, bool) and value != ""
        else None
    )


def _device_key(interface: str, bus: dict[str, Any]) -> tuple[str, str, int | str | None]:
    """Which device channel a bus or found adapter is: interface, channel and device."""
    return (interface, str(bus["channel"]), _device_id(interface, bus))


def _on_adapter(
    adapter: tuple[str, str, int | str | None],
    bus: tuple[str, str, int | str | None],
    *,
    any_network: bool = False,
) -> bool:
    """Whether a bus, by `_device_key`, is on a found adapter channel. A bus naming no
    device takes the first one found. `any_network`: python-can lists an Intrepid device
    once, so every network a form bus opens on it is on it."""
    if adapter == bus:
        return True
    interface = INTERFACES.get(adapter[0], adapter[0])
    if interface not in _FIRST_DEVICE or adapter[0] != bus[0] or bus[2] not in (None, adapter[2]):
        return False
    return adapter[1] == bus[1] or (any_network and interface == "neovi")


def _pcan_hardware_name(channel: str) -> str | None:
    """The adapter's product name, which python-can's macOS detection leaves out."""
    try:
        from can.interfaces.pcan.basic import (
            PCAN_CHANNEL_NAMES,
            PCAN_ERROR_OK,
            PCAN_HARDWARE_NAME,
            PCANBasic,
        )

        status, name = PCANBasic().GetValue(PCAN_CHANNEL_NAMES[channel], PCAN_HARDWARE_NAME)
    except Exception:
        return None
    if status != PCAN_ERROR_OK:
        return None
    return name.decode(errors="replace").strip() or None


_LABELS = {name: label for label, name in INTERFACES.items()}


def _running_adapter_bitrates() -> dict[tuple[str, str, int | str | None], int]:
    """The adapter buses this extension is running, by `_device_key`, with their bitrate.

    Empty in a standalone run, where the extension is stopped and holds no channel.
    """
    running = {}
    for codec in CAN_CODECS.values():
        interface = codec.config.get("interface")
        if interface in (*_VENDOR_INTERFACES, "slcan") and "bitrate" in codec.config:
            running[_device_key(interface, codec.config)] = int(codec.config["bitrate"])
    return running


def _slcan_adapters() -> list[dict[str, str]]:
    """Serial ports whose USB ID belongs to an slcan adapter."""
    from serial.tools import list_ports

    return [
        {"interface": "slcan", "channel": port.device, "name": port.description or "slcan adapter"}
        for port in list_ports.comports()
        if (port.vid, port.pid) in _SLCAN_USB_IDS
    ]


@action(
    "List CAN Interfaces",
    "SocketCAN interfaces on the machine running the agent, as choices for a "
    "bus's Channel field, which also accepts a name typed by hand. Empty on "
    "macOS/Windows, which have no SocketCAN; Auto-configure finds vendor and "
    "slcan adapters there.",
    # Reading sysfs opens no socket and needs no privileges, and the config form
    # wants the list before the extension has ever run.
    standalone=True,
    read_only=True,
    hidden=True,
)
def list_interfaces() -> dict[str, Any]:
    """The app's `action-choices` contract: `choices` in the order to show."""
    return {
        "status": "success",
        "choices": [_interface_choice(iface) for iface in _local_can_interfaces()],
    }


@action(
    "List RP1210 Adapters",
    "The devices of every RP1210 driver installed on the machine running the "
    "agent, as choices for an RP1210 bus's Adapter field, which also accepts one "
    "typed by hand. A driver lists its devices whether or not one is plugged in. "
    "Empty off Windows.",
    # Reading the drivers' INI files loads no driver and opens no adapter.
    standalone=True,
    read_only=True,
    hidden=True,
)
def list_rp1210_adapters() -> dict[str, Any]:
    """The app's `action-choices` contract: `<driver>:<device>`, beside what the driver calls it."""
    from zelos_can import rp1210  # deferred: only this picker needs it

    return {"status": "success", "choices": rp1210.adapter_choices()}


@action(
    "List J2534 Devices",
    "The J2534 pass-thru drivers installed on the machine running the agent, as "
    "choices for a J2534 bus's Device field, which also accepts one typed by hand. "
    "A driver is listed whether or not its device is plugged in. Empty off Windows.",
    # Reading the registry loads no driver and opens no device.
    standalone=True,
    read_only=True,
    hidden=True,
)
def list_j2534_devices() -> dict[str, Any]:
    """The app's `action-choices` contract: a driver's registry name, beside its vendor."""
    from zelos_can import j2534  # deferred: only this picker needs it

    return {"status": "success", "choices": j2534.adapter_choices()}


def _form_key(bus: Any) -> tuple[str, str, int | str | None] | None:
    """A form bus's `_device_key` by interface label, or None when it names no device to match."""
    if not isinstance(bus, dict) or not isinstance(bus.get("interface"), str):
        return None
    channel = bus.get("channel")
    if bus["interface"] == _LABELS[gs_usb.INTERFACE]:
        if bus.get("usb_bus") is not None or bus.get("usb_address") is not None:
            return None
        channel = 0 if channel is None else channel
    if not isinstance(channel, str | int) or isinstance(channel, bool):
        return None
    return _device_key(bus["interface"], {**bus, "channel": channel})


def _form_buses(config: Any) -> dict[tuple[str, str, int | str | None], dict[str, Any]]:
    """The form's buses by device; anything malformed is ignored. The first of a device wins."""
    buses = config.get("buses") if isinstance(config, dict) else None
    found: dict[tuple[str, str, int | str | None], dict[str, Any]] = {}
    for bus in buses if isinstance(buses, list) else []:
        key = _form_key(bus)
        if key is not None:
            found.setdefault(key, bus)
    return found


def _apply_form(
    buses: list[dict[str, Any]],
    form: dict[tuple[str, str, int | str | None], dict[str, Any]],
    held: dict[int, list[str]],
) -> list[dict[str, Any]]:
    """Each detected bus the form already has, as the form has it.

    A gs_usb adapter the Linux kernel holds is found as its SocketCAN interface;
    where the form opens it as gs_usb (by index), that bus is kept instead.
    """
    gs_label = _LABELS[gs_usb.INTERFACE]
    swap = {
        netdevs[0]: form[(gs_label, str(index), None)]
        for index, netdevs in held.items()
        if len(netdevs) == 1 and (gs_label, str(index), None) in form
    }
    out, taken = [], set()
    for bus in buses:
        if bus["interface"] == "SocketCAN" and bus["channel"] in swap:
            out.append(dict(swap[bus["channel"]]))
            continue
        key = _device_key(bus["interface"], bus)
        if key in taken:
            continue  # an Intrepid network its device's form buses already brought
        on = [k for k in form if k not in taken and _on_adapter(key, k, any_network=True)]
        # The exact match alone, else the first device-less one; an Intrepid device
        # takes all its networks.
        if INTERFACES.get(key[0], key[0]) != "neovi":
            on = [key] if key in on else on[:1]
        out += [dict(form[k]) for k in on] or [dict(bus)]
        taken.update(on)
    return out


@action(
    "Auto-configure",
    "One bus per CAN adapter on the machine running the agent: SocketCAN "
    "interfaces on Linux, PCAN and Intrepid adapters on macOS and Windows, Kvaser, "
    "Vector, IXXAT, ETAS, NI-XNET and SYS TEC adapters on Windows, slcan adapters on any OS, and "
    "gs_usb adapters the kernel does not hold when the gs_usb extra is installed. "
    "A demo bus where there is none. A bus the form already has for a found "
    "adapter keeps its settings. For the config form's Auto-configure button. "
    "Review it, then save and start.",
    standalone=True,
    # Detection enumerates adapters and sends nothing: python-can's IXXAT detection
    # opens each channel in shared mode to count them, and gs_usb's reads a product
    # string. The config it returns is a proposal the form applies only when saved.
    read_only=True,
    hidden=True,
)
@action.object(
    "config",
    properties={},
    title="Config",
    description="The config form's current (possibly unsaved) data, matched against what is found",
    required=False,
)
def auto_config(config: dict[str, Any] | None = None) -> dict[str, Any]:
    """The app's auto-configure contract: the keys of `config` replace the form's.

    Only `buses` is returned, so whatever is set under Advanced survives. Never
    a SocketCAN over SSH bus: there is no remote host to guess. No adapter at all
    yields one demo bus. `message` is shown in the form's confirmation toast
    (older apps ignore it). `config`, sent by apps that know the param, is only
    matched against: form buses not found are dropped, as without it.
    """
    interfaces = _local_can_interfaces()
    # An slcan adapter slcand already attached is a SocketCAN interface, and slcand holds its port.
    attached = any(iface["name"].startswith("slcan") for iface in interfaces)
    adapters = _vendor_adapters() + ([] if attached else _slcan_adapters())
    gs_found, gs_held, gs_note = gs_usb.discover()
    adapters += [
        {"interface": gs_usb.INTERFACE, "channel": a["index"], "name": a["name"]} for a in gs_found
    ]
    # A channel this extension holds can drop out of detection (PCAN on macOS lists free
    # channels only), and a running bus keeps the bitrate it runs at.
    running = _running_adapter_bitrates()
    detected = {_device_key(a["interface"], a) for a in adapters}
    adapters += [
        {
            "interface": interface,
            "channel": _channel(interface, channel),
            "name": _adapter_name(interface, {"channel": channel}),
            **({_DEVICE_ID[interface]: device} if device is not None else {}),
        }
        for interface, channel, device in running
        if not any(_on_adapter(found, (interface, channel, device)) for found in detected)
    ]
    if not interfaces and not adapters:
        message = (
            "No CAN adapter found on this machine, so a demo bus was added. Plug in "
            "the adapter and install its driver, or set its interface by hand, such as "
            "RP1210 or J2534, or SocketCAN over SSH for a remote device."
        )
        return {
            "status": "success",
            "config": {"buses": [{"name": "demo", "interface": "Demo"}]},
            "message": f"{message} {gs_note}" if gs_note else message,
        }
    # The Rust bus, not python-can's: the native local path. Buses carry the
    # interface label the form shows.
    # No `name`, so each bus is named after its channel. A down interface is
    # configured as it is, with no note: the button surfaces only an error
    # message, and the Channel picker already labels it `down`.
    buses: list[dict[str, Any]] = [
        {"interface": "SocketCAN", "channel": iface["name"], "database_files": []}
        for iface in interfaces
    ]
    # Two Vector devices both have a channel 0, so a Vector bus is named after its
    # device channel ("VN1640A_Channel_1"), with the serial where that repeats.
    repeated = Counter(a["name"] for a in adapters if a["interface"] == "vector")
    buses += [
        {
            "interface": _LABELS[adapter["interface"]],
            "channel": adapter["channel"],
            "bitrate": next(
                (
                    rate
                    for key, rate in running.items()
                    if _on_adapter(_device_key(adapter["interface"], adapter), key)
                ),
                _ADAPTER_BITRATE,
            ),
            "database_files": [],
            **_vector_bus_fields(adapter, repeated),
            **_device_bus_fields(adapter),
        }
        for adapter in adapters
    ]
    form = _form_buses(config)
    if form:
        buses = _apply_form(buses, form, gs_held)
    result: dict[str, Any] = {"status": "success", "config": {"buses": buses}}
    if adapters:
        found = ", ".join(f"{a['name']} on {_where(a)}" for a in adapters)
        rate = f"{_ADAPTER_BITRATE // 1000} kbit/s"
        kept = []
        if any(
            _on_adapter(_device_key(_LABELS[a["interface"]], a), key, any_network=True)
            for a in adapters
            for key in form
        ):
            kept.append("buses already in the form keep their settings")
        if running:
            kept.append("running buses keep their bitrate")
        setting = (
            f"{'; '.join(kept).capitalize()}; new ones are set to {rate}."
            if kept
            else f"Each is set to {rate}."
        )
        result["message"] = f"Found {found}. {setting} Change Bitrate to match your bus."
        limited = sorted(
            {
                a["name"]
                for a in adapters
                if a["interface"] == "pcan" and a["name"] not in {*_PCBUSB_SUPPORTED, "pcan"}
            }
        )
        if sys.platform == "darwin" and limited:
            result["message"] += (
                f" On macOS only the first channel of a {' or '.join(limited)} is available."
            )
    if gs_note:
        result["message"] = f"{result.get('message', '')} {gs_note}".strip()
    return result


def _vector_bus_fields(adapter: dict[str, Any], repeated: Counter[str]) -> dict[str, Any]:
    """A found Vector channel's serial and bus name; nothing for another adapter."""
    if adapter["interface"] != "vector":
        return {}
    serial = adapter.get("serial")  # None: a running bus opened without one
    name = adapter["name"].replace(" ", "_")
    if repeated[adapter["name"]] > 1:
        name = f"{name}_{serial}"
    # A Name is used as given, so it must already be a legal trace name.
    name = zelos_sdk.sanitize_name(name, kind="source")
    return {"name": name, **({"serial": serial} if serial is not None else {})}


def _device_bus_fields(adapter: dict[str, Any]) -> dict[str, Any]:
    """An Intrepid, IXXAT or SYS TEC channel's device, and a bus name that tells two
    devices' channels apart: `ixxat_HW441489_0`. Nothing for another adapter."""
    interface = adapter["interface"]
    if interface not in _DEVICE_ID or interface == "vector":
        return {}
    device = adapter.get(_DEVICE_ID[interface])
    if device is None:
        return {}
    name = zelos_sdk.sanitize_name(f"{interface}_{device}_{adapter['channel']}", kind="source")
    return {"name": name, _DEVICE_ID[interface]: device}


def _where(adapter: dict[str, Any]) -> str:
    """Where a found adapter is, for the message."""
    if adapter["interface"] == gs_usb.INTERFACE:
        return f"gs_usb index {adapter['channel']}"
    field = _DEVICE_ID.get(adapter["interface"])
    if field and adapter.get(field) is not None:
        return f"{field.replace('_', ' ')} {adapter[field]} channel {adapter['channel']}"
    return str(adapter["channel"])


# ─── Standalone (runs with the extension stopped) ───────────────────────────


def _configured_databases() -> tuple[list[str], str | None]:
    """The first configured bus's database list, if any, and its ARXML cluster.

    Config is at-rest state — it is written on Start and persists across stop —
    so this resolves whether or not the extension is running. It is applied in
    the action body rather than as a schema default because the inventory is
    dumped at package time, before any config exists.
    """
    from zelos_can.dbc import bus_database_files  # deferred: pulls in can

    try:
        from zelos_sdk.extensions.config import load_config

        buses = (load_config() or {}).get("buses") or []
    except Exception:  # no config yet, or schema mismatch — not an error here
        return [], None
    for bus in buses:
        if isinstance(bus, dict) and (files := bus_database_files(bus)):
            return files, bus.get("cluster") or None
    return [], None


def _open_in_app(path: Path) -> None:
    """Hand a finished .trz to the desktop app via the OS file association.

    There is no agent RPC for "open this trace", so the route is the platform
    opener plus the app's own `.trz` association.

    On Windows that is `os.startfile` (ShellExecuteW): the path is one argument
    to one API call with no shell in the way. `cmd /c start` would re-parse the
    command line, and `list2cmdline` quotes only for whitespace and quotes — so
    a space-free caller-supplied path containing `&` or `%VAR%` would select a
    command. ShellExecuteW also does not give us a child process, so the two
    POSIX details below do not apply to it.

    On POSIX two details are load-bearing when this runs at rest:

    - **Own session.** A standalone action runs in a `setsid`-detached one-shot
      whose *process group* the supervisor kills on any abnormal exit. A child
      in that group would be killed with it, so the opener gets its own session.
    - **Detached stdio.** The supervisor drains the run's stdout/stderr pipes and
      waits for them to close. A child inheriting them holds them open after the
      action returns, which stalls the run and then trips the "pipes open but the
      child is gone" terminate path. Redirect to devnull so the run ends cleanly.

    Raises whatever the opener raises; the caller decides that a conversion which
    produced a file is not a failure just because the GUI did not come up.
    """
    if sys.platform == "win32":
        os.startfile(path)  # ShellExecuteW: one path argument, no shell to re-parse it
        return

    argv = ["open", str(path)] if sys.platform == "darwin" else ["xdg-open", str(path)]
    subprocess.Popen(
        argv,
        stdin=subprocess.DEVNULL,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        start_new_session=True,
    )


@action(
    "Convert CAN Log",
    "Convert a CAN log file to a Zelos trace (.trz), whether or not the extension "
    "is running. Without databases given, uses the first configured bus's.",
    # A ceiling for multi-GB logs; the action returns as soon as the file is written.
    timeout=1800.0,
    standalone=True,
)
@action.text(
    "input_file",
    title="CAN log",
    description=f"Source {_LOG_FORMATS}",
    widget="file_path_picker",
)
@action.array(
    "database_files",
    # A blank row is skipped, not an error.
    item={
        "type": "text",
        "title": "Database",
        "widget": "file_path_picker",
        "required": False,
        "default": "",
    },
    title="Databases (.dbc, .arxml)",
    description=(
        "In precedence order: a later file wins a message an earlier one defines "
        "differently. Empty: the databases configured for this extension's first "
        "bus; with none, only raw frames are written."
    ),
    required=False,
    default=[],
)
@action.text(
    "cluster",
    title="ARXML CAN Cluster",
    description="Required when the ARXML describes several CAN clusters. Empty: the first bus's",
    required=False,
    default="",
)
@action.text(
    "bus",
    required=False,
    default="",
    title="Bus Name",
    description=(
        "Bus name the events nest under, for a file recording one bus. "
        "Empty: each recorded bus's own (CAN1, can0), else the input file's name"
    ),
)
@action.text(
    "output_file",
    title="Output (.trz)",
    description="Defaults to the input file with a .trz suffix",
    required=False,
    default="",
    widget="file_path_picker",
)
@action.boolean(
    "force", title="Overwrite existing output", required=False, default=False, widget="toggle"
)
@action.boolean(
    "emit_all_schemas",
    required=False,
    default=True,
    title="Emit all schemas",
    description=(
        "Emit all schemas before processing. Disable for faster startup with large databases."
    ),
    widget="toggle",
)
@action.boolean(
    "open_on_complete",
    title="Open trace when finished",
    description="Open the converted .trz in the Zelos app once the conversion succeeds",
    required=False,
    default=False,
    widget="toggle",
)
@action.boolean(
    "j1939",
    required=False,
    default=False,
    title="J1939",
    description="Every 29-bit message is a J1939 parameter group, not only those the DBC marks",
    widget="toggle",
)
@action.boolean(
    "canopen",
    required=False,
    default=False,
    title="CANopen",
    description="Decode CANopen (NMT, heartbeat, EMCY, SDO) for every node-id",
    widget="toggle",
)
@action.boolean(
    "message_id_in_name",
    required=False,
    default=False,
    title="Message ID in Event Names",
    description="Name decoded events after their frame ID too: '0064_DUT_Status', not 'DUT_Status'",
    widget="toggle",
)
def convert(
    input_file: str,
    database_files: list[str] | None = None,
    output_file: str = "",
    force: bool = False,
    emit_all_schemas: bool = True,
    open_on_complete: bool = False,
    j1939: bool = False,
    canopen: bool = False,
    cluster: str = "",
    message_id_in_name: bool = False,
    bus: str = "",
) -> dict[str, Any]:
    """Convert a CAN log to .trz. Shares `convert_can_trace` with the `convert`
    CLI command, so the two surfaces cannot diverge."""
    from zelos_can.converter import convert_can_trace

    source = Path(input_file).expanduser()
    if not source.is_file():
        raise FileNotFoundError(f"Input file not found: {source}")
    if source.suffix.lower() not in SUPPORTED_FORMATS:
        raise ValueError(f"Unsupported format: {source.suffix}. Supported: {_LOG_FORMATS}")

    supplied = [Path(p) for p in database_files or [] if p]
    configured, configured_cluster = ([], None) if supplied else _configured_databases()
    database_paths = [resolve_database_file(p) for p in supplied or configured]
    cluster = cluster.strip() or configured_cluster

    # Resolved: a path starting with `-` would reach the platform opener as a flag.
    destination = (
        Path(output_file).expanduser().resolve() if output_file else source.with_suffix(".trz")
    )
    if destination.resolve() == source.resolve():
        raise ValueError(f"Output file cannot be the same as input file: {source}")
    _clear_destination(destination, force)

    stats = convert_can_trace(
        source,
        database_paths,
        destination,
        emit_schemas_on_init=emit_all_schemas,
        j1939=j1939,
        canopen="on" if canopen else "auto",
        cluster=cluster,
        message_id_in_name=message_id_in_name,
        bus=bus.strip() or None,
    )

    # The conversion succeeded, so a failure to open the trace is reported in-band, not raised.
    opened = False
    open_error: str | None = None
    if open_on_complete:
        try:
            _open_in_app(destination)
            opened = True
        except Exception as e:  # noqa: BLE001 — any spawn failure is non-fatal here
            open_error = str(e)
            logger.warning("Converted %s but could not open it: %s", destination, e)

    result = {
        "status": "success",
        "input_file": str(source),
        "database_file": str(database_paths[0]) if database_paths else None,
        "database_files": [str(p) for p in database_paths],
        "output_file": str(destination),
        "opened": opened,
        **stats.to_dict(),
    }
    if open_error is not None:
        result["open_error"] = open_error
    return result


# ─── Registration helper ────────────────────────────────────────────────────


def register_actions(registry: ActionsRegistry) -> list[str]:
    """Register every @action-decorated free function in this module by its
    `__name__`: the function's own, or the path `_under` gave it. The leading
    `CAN/` segment that consumers see comes
    from `zelos_sdk.init(name=ACTION_PREFIX, actions=True)` — the service-name
    prefix is concatenated at serve time, so registering the raw `__name__`
    here produces the desired `CAN/<func_name>` wire paths.

    Returns the list of registered names (without the service prefix)."""
    module = sys.modules[__name__]
    registered: list[str] = []
    for name, obj in inspect.getmembers(module):
        if name.startswith("_"):
            continue
        if inspect.isfunction(obj) and hasattr(obj, "_action"):
            registry.register(obj, name=obj.__name__)
            registered.append(obj.__name__)
    logger.info("Registered %d CAN actions", len(registered))
    return registered
