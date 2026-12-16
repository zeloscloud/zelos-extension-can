# Zelos extension for CAN (Controller Area Network)

## Features

- 📊 **Visualizing CAN frames** - Real-time decoding of CAN messages
- 📤 **Sending CAN frames** - Send CAN messages directly from the Zelos App
- ⚙️ **Supports any CAN HW/SW stack** - Support for SocketCAN, PCAN, Kvaser, Vector, RP1210, and virtual interfaces
- 📄 **DBC and AUTOSAR ARXML** - Container, multiplexed and secured PDUs, E2E status, CanTp
- 📡 **All CAN Protocols** - CANopen, J1939, CAN FD, CAN2.0 A/B
- 📁 **Trace file conversion** - Convert CAN logs to Zelos format for offline analysis
- 🚗 **Demo mode** - Built-in EV simulation for testing without hardware
- 🖥️ **Bus Monitor panel** - One live row per CAN id or decoded message, in any Zelos layout

## Quick Start

[![Install the CAN extension, auto-configure can0, start it and view frames](assets/howto/quickstart/quickstart.avif)](assets/howto/quickstart/quickstart.mp4)

From the CLI, on the agent that has the CAN interface:

```bash
zelos extensions install zeloscloud/zelos-extension-can
zelos extensions start zeloscloud.zelos-extension-can \
  --config '{"buses": [{"interface": "SocketCAN", "channel": "can0"}]}'
```

In the app:

1. **Install** the extension from the Zelos App
2. **Configure** your CAN connection and add your database files (.dbc or .arxml)
3. **Start** the extension to begin streaming data
4. **View** real-time data in your Zelos App

### Extras

Optional dependencies, installed only when you choose them:

| Extra | Adds | For |
|---|---|---|
| `gs_usb` | `gs-usb`, `libusb-package` | the gs_usb (USB) interface |
| `neovi` | `python-ics` | the Intrepid (neoVI, ValueCAN) interface |
| `nixnet` | `nixnet` | the NI-XNET interface |

In the Zelos App (26.0.10 or later), the arrow on **Install** offers **Choose what to install…**, where you tick the extras you need. On an installed extension, **Change what's installed…** adds or removes them. From the CLI:

```bash
zelos extensions install zeloscloud/zelos-extension-can --extras gs_usb
zelos extensions reinstall zeloscloud.zelos-extension-can --extras gs_usb   # add to an install
zelos extensions reinstall zeloscloud.zelos-extension-can --no-extras       # remove them
```

Stop the extension before `zelos extensions reinstall`: the agent refuses to reinstall a running extension. With Zelos 26.0.10 or later, a reinstall or update keeps the extras you installed.

## How-to

| Guide | Covers |
|---|---|
| [Install the PCAN driver](docs/howto/pcan-driver.md) | PEAK PCAN adapters on Windows (PCAN-Basic) and macOS (PCBUSB): install, check, Gatekeeper "Allow Anyway", uninstall |
| [Install the Kvaser driver](docs/howto/kvaser-driver.md) | Kvaser adapters on Windows (CANlib): install, check, virtual channels |
| [Install the Vector driver](docs/howto/vector-driver.md) | Vector adapters on Windows (XL Driver Library): install, check, channels by serial number, virtual channels |
| [Use an RP1210 adapter](docs/howto/rp1210-driver.md) | Heavy-duty diagnostic adapters on Windows: the vendor's driver, picking the adapter, a 32-bit driver, errors and fixes |
| [Bring up SocketCAN](docs/howto/socketcan.md) | Linux `can0`: bitrate, `restart-ms`, `txqueuelen`, CAN FD, persist across reboots, `vcan` |

## Bus Monitor panel

The extension adds a panel to the Zelos App: the **CAN Bus Monitor** (Zelos 26.0.10 or later).

Drag a CAN frame table (`zelos.can.frame.*`) from the sidebar onto a layout, and a Bus Monitor opens with it bound. Decoded message tables (`zelos.can.message.*`) dragged with it, or dropped on it later, ride on the same panel. Any other event dropped on the panel becomes a row too.

- **One row per id.** A frame table becomes one row per arbitration id; a decoded message is one row with one line per signal, units included. Each row updates in place as its id recurs, and an id that fired once stays.
- **Follows the cursor.** Live, the panel shows the newest frames. Paused or in a trace, it shows the bus as of the cursor; move the cursor back and the panel clears and rebuilds from there.
- **Columns.** Timestamp, Message (hover it for the table the row came from), DLC, Data, and an optional Source column. Sort by Message or Timestamp. Sorted by Message, decoded messages stay above raw frames in either direction. The search box filters rows, with `*` and `?` wildcards.
- **Right-click a cell** to copy its value, a frame's bytes, or the whole row as JSON.
- **Options**, in the panel's Edit sheet: *Flash changes* (briefly highlight a byte or value that changed), *Show Source*, and *Font size*.

## Configuration

### Filling in the form

Both hooks read the machine running the agent, need no privileges, and work
before the extension has ever started.

| Hook | What it does |
|---|---|
| **Auto-configure** (button above the form) | One bus per CAN adapter on that machine. On Linux, one SocketCAN bus per SocketCAN interface, hardware before `vcan`, a down interface included as it is. On macOS/Windows, one PCAN, Kvaser, Vector, Intrepid, IXXAT, ETAS, NI-XNET or SYS TEC bus per channel whose vendor driver finds it (Kvaser, Vector, IXXAT, ETAS, NI-XNET and SYS TEC on Windows only); a Vector bus is set by its device's Serial Number and the channel on that device, and named after that channel (`VN1640A_Channel_1`); an Intrepid, IXXAT or SYS TEC bus by its device and named after both (`ixxat_HW441489_0`), an Intrepid one on HSCAN. On any OS, one slcan bus per CANable or CANUSB serial port. With the `gs_usb` extra, one gs_usb bus per candleLight or CANable gs_usb adapter, by Device Index; on Linux only those the kernel `gs_usb` driver does not hold (it lists those as SocketCAN). A found adapter the form already has keeps its bus as the form has it, interface included; form buses not found are dropped. Adapter buses start at 500 kbit/s, so set Bitrate to match your bus. With no adapter, one Demo bus. Review it, save, then start. Advanced settings are left as they are. |
| **Choose** (beside a bus's Channel) | Lists that machine's CAN interfaces, each name beside its detail (`can0` / `up, gs_usb`, `vcan0` / `virtual`), for a SocketCAN bus. You can still type a name. |
| **Choose** (beside a bus's Adapter) | Lists the devices of every RP1210 driver installed on that machine, as `driver:device` beside the driver's description, for an RP1210 bus. |

### Required Settings
- **Interface**: the CAN adapter. The config stores the label; the extension opens its python-can interface.

  | Interface | python-can | What |
  |---|---|---|
  | SocketCAN | `zelos-socketcan` | Local SocketCAN on zelos-can's Rust bus, Linux. The recommended local option |
  | SocketCAN over SSH | `zelos-ssh-socketcan` | A remote device's SocketCAN over SSH, any OS; see [Remote CAN over SSH](#remote-can-over-ssh) |
  | PCAN, Kvaser, Vector | `pcan`, `kvaser`, `vector` | Vendor adapters |
  | Intrepid (neoVI, ValueCAN), IXXAT, ETAS, NI-XNET, SYS TEC | `neovi`, `ixxat`, `etas`, `nixnet`, `systec` | Vendor adapters, through their vendor's driver; see [Intrepid, IXXAT, ETAS, NI-XNET and SYS TEC adapters](docs/howto/adapter-drivers.md) |
  | RP1210 | `zelos-rp1210` | The diagnostic adapters of heavy-duty vehicles, through their vendor's RP1210 driver; Windows, classic CAN; see [Use an RP1210 adapter](docs/howto/rp1210-driver.md) |
  | J2534 | `zelos-j2534` | SAE J2534 pass-thru devices, through their vendor's Windows driver; classic CAN; see [Use a J2534 pass-thru device](docs/howto/j2534-driver.md) |
  | slcan (serial) | `slcan` | CANable, CANUSB and other LAWICEL serial adapters |
  | gs_usb (USB) | `gs_usb` | candleLight and CANable (gs_usb firmware) over libusb; classic CAN; needs the `gs_usb` extra |
  | Damiao USB2CAN (serial) | `zelos-damiao` | Damiao's USB serial adapter; receive only; its CAN bitrate is set on the adapter with Damiao's DMTool |
  | GVRET | `zelos-gvret` | Boards running GVRET, M2RET or ESP32RET firmware, over USB serial or WiFi; see [Use a GVRET device](docs/howto/gvret.md) |
  | Other (python-can) | from Advanced Configuration (JSON) | Any python-can interface. `{"interface": "zelos-virtual", "channel": ...}` is zelos-can's in-memory bus; it decodes the frames it sends only with **Receive Own Messages** |
  | Demo | | Built-in EV simulator |

- **Channel**: Specify the CAN channel/device name. For slcan (serial) (CANable, CANUSB and other LAWICEL serial adapters), this is the serial port: `/dev/ttyACM0`, `/dev/tty.usbmodem...`, `COM3`.
- **gs_usb (USB)**: pick the adapter by **Device Index** (scan order, empty = first) or by **USB Bus** and **USB Address**, not both. The `gs_usb` extra (`gs-usb`, `libusb-package`) bundles libusb for Windows, macOS and Linux x86_64/aarch64.
  - Linux: the kernel `gs_usb` driver claims the adapter as a SocketCAN interface; use SocketCAN. This interface needs that driver unbound and USB access (root or a udev rule).
  - Windows: candleLight firmware binds WinUSB on its own; older or clone firmware may need [Zadig](https://zadig.akeo.ie/).
  - macOS: works with the bundled libusb.

### Per-Bus Settings
| Setting | What it does |
|---|---|
| **Database Files (.dbc, .arxml)** | Ordered list of CAN databases. Order is precedence: a later file wins a message an earlier one defines differently. Leave empty for a raw-frames-only bus. |
| **ARXML CAN Cluster** | The CAN cluster the bus's ARXML files decode, by short-name. Required when they describe several; the start error lists them. See [AUTOSAR ARXML](#autosar-arxml). |
| **Name** | Trace segment for this bus. Letters, digits, space, `_`, `-` only. Defaults to the sanitized channel. |
| **Bitrate** | CAN bus bitrate (default 500000). |
| **FD Mode** | Enable CAN-FD support. |
| **CANopen nodes** | CANopen devices on the bus: node ID, EDS/DCF, name. See [CANopen](#canopen). |

Two databases that define one message id:

| Case | What happens |
|---|---|
| **Overlap** — same id, **different** names | Both definitions survive: a frame decodes under each, into its own table (`Batt_Status` *and* `Batt_Debug`). Logged at INFO, reported as `dbc_overlaps`. |
| **Conflict** — same id, **same** name, different layout | The later file's definition wins, the other is dropped with a warning, and the pair is listed under `dbc_conflicts` on `get_tx_state`. |

One message name at two ids (a moved message) is neither: the bus refuses to
start unless **Message ID in Event Names** is on, and then both definitions
survive and both are listed. Address each by its `key` — a transmit by the bare
name refuses and names the keys.

### J1939

On every bus, and in `convert`, the messages the DBC marks J1939 (`VFrameFormat` =
`J1939PG` per message, or `ProtocolType` = `J1939` on the database, which SAE, CSS
and Vector J1939 DBCs do) are J1939 parameter groups. **Advanced > J1939** (off by default)
makes every 29-bit message one, for a DBC without that attribute. `convert`
and `trace` have `--j1939` for the same.

| What | Behavior |
|---|---|
| **Matching** | By PGN, whatever the priority. A message the DBC defines at source address `0xFE` decodes from any sender. |
| **Tables** | One per sender, named for its source address: `EEC1_00`, `EEC1_01`. |
| **One message, several definitions** | A sender decodes under its own definition, whatever the destination. A sender the DBC does not name decodes under the first definition when they all share one layout, and is left undecoded when layouts differ. |
| **Messages over 8 bytes** | Transport protocol transfers (BAM, RTS/CTS) are rebuilt and decoded, stamped with their last packet. |
| **Not available, error** | A raw value J1939 reserves for these (above `0xFA` at 8 bits, `0xFAFF` at 16, and so on) decodes to empty. It stays a value when the DBC's range for the signal takes it in, or a `VAL_` labels it. |
| **Address claim** | Off until **Advanced > J1939 Node** names a DBC node, or J1939 NAME and Address are set (see [J1939 node identity](#j1939-node-identity)), or the `J1939/Claim` action runs. The node defends its address against a higher NAME and yields to a lower one; NAME bit 63 (arbitrary address capable) lets it move to a free address in 128..247. Claimed again when the bus reopens. `get_tx_state` shows `j1939.address` (empty while claiming, or lost). |
| **Transmit** | From the claimed address only. Up to 8 bytes is one frame; longer goes by the transport protocol, BAM to everyone or RTS/CTS to one node. A send waits up to 5 s and returns `completed` / `error`. |
| **J1939-22 (CAN FD)** | `fd` on a send, with CAN-FD Mode on: a Multi-PG frame up to 60 bytes, FD.TP beyond, every frame with BRS. The claim stays on classic frames. |
| **Periodic** | A period whose previous transfer is still running, or whose claim is still settling, is skipped and counted (`skipped` on the periodic). A send that fails, busy or aborted included, counts in `failed` / `last_error` on the periodic and in `tx_errors`. |
| **Diagnostics** | With the J1939 mode on, the J1939-73 diagnostic messages decode into their own tables per sender: fault lists (`DM1_<sa>` lamps, `DM1_DTC_<sa>` one fault per row with SPN and FMI labels; DM2, DM6, DM12, DM23, DM27, DM28 likewise), readiness and counts (DM5, DM21, DM26, DM29), calibration, ratios, supported SPNs, freeze frames, test results and memory access messages. Most are sent only when asked: the actions under **J1939** send the request (`Request Diagnostic`), clear faults (`Clear Faults`, `Clear Fault`), command a test (`Command Test`), stop or start a node's broadcasts (`Broadcast`) and step through a memory access (`Memory Request`, `Memory Data`) from the claimed address. |
| **Counters** | `j1939_tx_completed`, `j1939_tx_aborted`, `j1939_claim_lost`, and `fdtp_*`, `j1939_22_*` on receive. |

### J1939 node identity

**Advanced > J1939 Node** names the DBC node (`BU_`) every bus acts as. Each bus
claims it when it starts and again when it reopens. The node's identity comes from
its J1939 node attributes, as other J1939 tools read them:

| Attribute | Identity |
|---|---|
| `NmStationAddress` | Address claimed, 0..253. The default 254 (no address) refuses. |
| `NmJ1939AAC`, `NmJ1939IndustryGroup`, `NmJ1939System`, `NmJ1939SystemInstance`, `NmJ1939Function`, `NmJ1939FunctionInstance`, `NmJ1939ECUInstance`, `NmJ1939ManufacturerCode`, `NmJ1939IdentityNumber` | The 64-bit NAME. Unset ones take the DBC's default. |

The node must be in each bus's DBCs. Without a DBC node, set **J1939 NAME** (64-bit,
hex) and **J1939 Address** (0..253) instead: every bus claims that identity, whatever
its DBCs. Set one form, not both. A bad identity (unknown node, no address, a field
out of range) fails the start with the reason. Empty (the default): no claim until the
`J1939/Claim` action, and J1939 sends refuse. The J1939 address registry reserves source
address 249 for Function 129 (off-board diagnostic-service tool) in Industry Group 0,
instances 0.

### CANopen

A bus's **CANopen nodes** decode as CANopen (CiA 301). **Advanced > CANopen**
(off by default) decodes the protocol messages of every node-id, for a bus that
lists none. The CLI `trace` and `convert` have `--canopen` and a repeatable
`--canopen-node ID[:FILE[:NAME]]` (`--canopen-node 0x20:pdu.eds:pdu`,
`--canopen-node 5::left`); the in-app Convert actions have only the **CANopen**
toggle, every node-id without files.

| What | Behavior |
|---|---|
| **Decoded** | NMT, heartbeat and node guarding, EMCY, SYNC, TIME, LSS and SDO transfers, by the predefined connection set. With an EDS or DCF, the node's PDOs too, under its object names. |
| **Node** | **Node ID** 1-127, empty for a DCF that sets `NodeID`. **EDS or DCF file** optional. **Name** names the node's events (default `node<id hex>`); same characters as a bus name. A DBC message on a configured node's COB-ID or PDO is an error, except on its SYNC or TIME COB-ID: there the DBC wins, with a warning. |
| **Status** | `CANopen/Nodes`: per node, `configured`, NMT `state`, `last_heartbeat_ns`, `heartbeat_period_ms`, `heartbeat_lost`, `emcy_count`, `last_emcy_code`, `sdo_count`. `Get TX State` carries the `canopen_*` counters: frames, SDO completed / aborted / resync / CRC error, short frames, heartbeat late / lost, unknown nodes, PDO short / remapped / reverted / unlearned, client SDO / timeout / stale. |
| **Transmit** | `CANopen/SDO Read` / `SDO Write` / `NMT` [actions](#actions), on a running bus with CANopen decode on (nodes listed or the Advanced toggle): the SDO client matches answers through the decoder. The extension is the SDO client and NMT master, never a node. SDO Write and NMT change device state with no confirmation, like `Send Raw`. |
| **Demo** | **Simulated CANopen node** on a Demo bus adds node `0x20`, a power distribution unit described by the bundled `pdu.eds`. |

### AUTOSAR ARXML

`.arxml` files decode natively on every interface and in `convert`. A bus's ARXML
files load as one system; a system with several CAN clusters needs **ARXML CAN
Cluster** (`--cluster` in the CLI). On small machines prefer an ECU extract to a
whole-vehicle file.

| What | Behavior |
|---|---|
| **Naming** | A table per frame, `<frame>` (`<id>_<frame>` with **Message ID in Event Names**), as for DBC messages. The PDUs a frame carries (contained, multiplexed dynamic parts, CanTp I-PDUs) nest under it by name. |
| **PDUs** | Signal, container (short and long headers), multiplexed, secured (the authentic PDU decodes; `secoc` reads `unverified`, the MAC is not checked) and CanTp (ISO 15765-2). |
| **E2E** | Profiles 1, 2, 4, 5, 6, 7, 11 and 22: each protected PDU gets an `e2e_status` column, `ok`, `wrong_crc`, `wrong_sequence`, `repeated` or `not_checked`. |
| **Counters** | `pdu_unknown_contained`, `pdu_unknown_selector`, `cantp_completed`, `cantp_dropped`. |
| **Limits** | Raw only, with a warning: static-layout containers, several PDUs per frame, signals over 64 bits. Transmit encodes per frame and does not fill in E2E or SecOC fields. |

### Advanced Settings

One value each, applied to every bus.

| Setting | What it does |
|---|---|
| **Prefix** | Leading trace source every bus publishes under (default `CAN`). |
| **Message ID in Event Names** | Name decoded events after their frame ID too, `0064_DUT_Status` instead of `DUT_Status` (default off). J1939 and OBD events end in the sender either way. `convert` and `trace` have `--message-id-in-name`, the convert actions a toggle. |
| **Log Raw CAN Frames** | Log undecoded frames alongside the decoded signals (default on). |
| **Receive Own Messages** | Receive frames this host transmits. |
| **Emit Schemas On Init** | Register every message schema at startup instead of lazily. |
| **Timestamp Mode** | How to interpret the interface's timestamp (auto, absolute, ignore). |
| **Send Timeout (s)** | SocketCAN / SocketCAN over SSH: how long a send waits for room in the host's transmit queue before failing (default 1 s; 0 tries once). |
| **Retry Unreachable at Start** | A bus that cannot start is retried with backoff while the other buses run, instead of stopping the extension (default off). An ssh bus retries whatever the cause; a SocketCAN interface that does not exist still stops it. |
| **J1939** | Every 29-bit message is a J1939 parameter group, not only those the DBC marks (default off). See [J1939](#j1939). |
| **J1939 Node** | The DBC node every bus claims and sends as on J1939 (default empty: none). See [J1939 node identity](#j1939-node-identity). |
| **J1939 NAME**, **J1939 Address** | Instead of J1939 Node: the NAME (hex) and address every bus claims, no DBC node needed (default empty: none). |
| **CANopen** | Decode CANopen for every node-id on a bus with no CANopen nodes listed (default off). See [CANopen](#canopen). |
| **Log Level** | Logging verbosity for all buses. |

### Trace layout

With the default prefix, one source carries every bus. Every interface names
events the same way, and so does a conversion: events nest under the recorded
bus (`can0`, `CAN1`), or the bus `--bus` names.

| What | Prefix `CAN` | Prefix cleared |
|---|---|---|
| Decoded signals | `CAN/can0/DUT_Status` | `can0/DUT_Status` |
| Undecoded frames | `CAN/can0/Frame` | `can0/Frame` |
| Extension logs | `CAN/log` | `can_log/log` |

Clear **Prefix** in Advanced settings to keep the previous layout: one source
per bus with events unprefixed.

## Remote CAN over SSH

Trace a remote edge device's SocketCAN bus over an SSH connection, using the
edge's **own** `can-utils`. Nothing is installed on the edge, no local `vcan` is
needed, and it runs from macOS, Linux, or Windows. Decode, tracing, metrics, and
periodic transmit all run in the same high-throughput Rust pipeline as the local
SocketCAN interface. Sent frames are echoed back by the edge's kernel
loopback, so every transmit is traced exactly once.

### Prerequisites on the edge
- An SSH server reachable from the machine running Zelos.
- `can-utils` installed (`candump` and `cansend` on `PATH`).
- A SocketCAN interface that is up (e.g. `can0`).

### Prerequisites on this machine
- An `ssh` client on `PATH`.
- **Key-based SSH auth** to the edge. The extension connects non-interactively
  (`BatchMode`), so password prompts are not possible — set up a key
  (`ssh-copy-id user@host`) or point **SSH Key Path** at your private key.
- **Nothing to do about host keys** on the default **SSH Host Key Policy**
  (`auto`) — including after a reimage, which gives the device a new one.

### Settings
- **Remote Host** (required): edge hostname or IP (or an `~/.ssh/config` alias).
- **Remote Channel**: SocketCAN interface on the edge (default `can0`).
- **SSH User**: login user on the edge (optional if set in `~/.ssh/config`).
- **SSH Port**: default `22`.
- **SSH Key Path**: private key to authenticate with (optional).
- **SSH Host Key Policy**: `auto` (default) trusts whatever host key the edge
  presents and records nothing, so a reimaged device reconnects with no manual
  step; `strict` uses your `~/.ssh/known_hosts`, where an unknown or changed key
  stops the bus with the command that fixes it.
- **SSH Extra Options**: extra `ssh` flags, e.g. a `-J bastion` jump host.
  Placed before the options above; `ssh` honors the first `-o` it sees, so
  these win over the settings above.
- **Hardware timestamps** (default off): off, frames carry the edge kernel's
  receive time, which follows the edge's system clock. On, they carry the
  adapter's hardware clock where the edge's `candump` supports `-H`: frame
  spacing is tighter, but that clock runs free of the system clock and drifts
  from wall time over a long capture. An interface without one (`vcan`, some
  `slcan`) falls back to this machine's wall clock.
- Plus the shared **Database Files** setting and the global **Advanced** ones.

### Notes
- A session that fails before it is up (authentication, host key under
  `strict`, missing `can-utils`, a **Remote Channel** the edge does not have,
  an unreachable edge) fails the bus's start, and the log carries ssh's exit
  code, stderr and command. That stops the extension unless **Advanced > Retry
  Unreachable at Start** is on, which retries the bus while the others run.
- A link that drops after it was up reconnects with backoff; decoded state and
  armed periodic transmissions are preserved.
- Timestamps in `auto`/`absolute` mode come from the **edge's** clock (its
  adapter's, with **Hardware timestamps** on) — keep the edge's time in sync
  (NTP) if absolute timestamps matter.

## Actions

The extension provides several actions accessible from the Zelos App. The per-bus actions take the bus as `codec`, which may be left unset when one bus is configured. The J1939 and CANopen actions sit in their own folders (`CAN/J1939/...`, `CAN/CANopen/...`):

- **List Codecs**: Names of every configured bus
- **Get TX State**: One bus's periodics, DBC list, metrics, and health. `status` is `active`, `warning` (errors on the wire, error counters high, or frames lost on receive), `error` (error-passive, bus-off, adapter unreachable or down, or sends failing), `stopped`, or `unknown`; `health` gives the controller's state, why, and its error counters where the adapter reports them
- **List Messages** / **Describe Message**: Browse the merged DBC message set — one entry per definition, each with a `key`, the name of its trace event (`DUT_Status`, or `0064_DUT_Status` with **Message ID in Event Names**). The transmit actions take a key, or a name only one definition carries.
- **Send Raw** / **Send Message** / **Encode Preview**: Transmit or preview one frame
- **Start Periodic Raw** / **Start Periodic Message** / **Stop Periodic**: Armed periodic transmit
- **J1939/Claim**: Claim an address for a NAME on a bus; the J1939 sends go from it
- **J1939/Send** / **Encode Preview** / **Start Periodic**: A DBC-encoded parameter group; destination (PDU1) and priority default to the DBC's, `fd` sends J1939-22
- **J1939/Send Raw**: A PGN and its bytes, any length
- **J1939/Request**: Ask a node, or everyone, for a PGN (Request, `0xEA00`); the answer decodes like any other frame
- **CANopen/Nodes** / **Describe**: A bus's CANopen nodes and their state; a configured node's object dictionary entry, or its PDOs, from its EDS/DCF
- **CANopen/SDO Read** / **SDO Write**: Read or write one object on a node (index in hex, subindex). A write is typed by the node's EDS/DCF entry (a chosen data type must agree); without one the data type is required, `bytes` for raw hex. An abort or no answer is an error
- **CANopen/NMT**: start, stop, pre_operational, reset_node or reset_communication, to one node or all (node 0, entered explicitly)
- **Convert CAN Log**: Convert a CAN log to a Zelos trace (`.trz`). Databases in precedence order; empty uses the first bus's. Runs with the extension stopped too
- **Export Trace to Log**: Export raw frames from a `.trz` back to candump format

A **Send Raw** or **Send Message** while the adapter is being reopened is refused
("bus is reconnecting"). One the adapter accepts and then refuses shows on **Get TX
State** (`tx_errors`, `health.detail`), not as an action error. On adapters that
cannot echo their own frames (PCAN on macOS and Linux, slcan, GVRET, IXXAT, SYS TEC), a sent frame is traced
as handed to the adapter, and `tx_errors` counts the ones the adapter refused.

## What is CAN?
[See this tutorial](https://www.csselectronics.com/pages/can-bus-simple-intro-tutorial)

## Development

Want to contribute or modify this extension? See [CONTRIBUTING.md](https://github.com/zeloscloud/zelos-extension-can/blob/main/CONTRIBUTING.md) for the complete developer guide.

The extension has two halves: the Python agent at the root, and the Bus Monitor panel, a Vite + React project under `web/` that builds into `dist/panels/`. `just check`, `just test` and `just package` cover both.

## Links

- **Repository**: [github.com/zeloscloud/zelos-extension-can](https://github.com/zeloscloud/zelos-extension-can)
- **Issues**: [Report bugs or request features](https://github.com/zeloscloud/zelos-extension-can/issues)

## CLI Usage

The extension includes a command-line interface for advanced use cases. No installation required - just use `uv run`:

### CAN Bus Tracing

`trace` takes a python-can interface name, not a form label: `zelos-socketcan` is the Rust bus, and `socketcan` is python-can's bus.

```bash
# Launch trace process (pass several DBCs to layer them, later files win)
uv run main.py trace zelos-socketcan can0 /path/to/file.dbc

# Name the trace source after the bus instead of the prefix
uv run main.py trace zelos-socketcan can0 /path/to/file.dbc --prefix ''

# Launch trace process and record to .trz file
uv run main.py trace zelos-socketcan can0 /path/to/file.dbc --file capture.trz

# Convert a CAN log to Zelos trace format (.asc, .blf, .trc, candump .log/.candump, .csv, .mf4/.mdf/.dat; MDF needs no asammdf)
# A .csv needs python-can's header: timestamp,arbitration_id,extended,remote,error,dlc,data
uv run main.py convert capture.log vehicle.dbc

# Convert against several DBCs, or none at all (raw frames only)
uv run main.py convert capture.log base.dbc overlay.dbc
uv run main.py convert capture.log

# An MDF signal recording (no CAN bus logging) writes one event per channel group, physical values
uv run main.py convert recording.mf4

# Name the bus segment of a single-bus file (default: the recorded CAN1 / can0, else the file name)
uv run main.py convert capture.asc vehicle.dbc --bus vehicle

# Name the trace source after the bus instead of the prefix
uv run main.py convert capture.log vehicle.dbc --prefix ''

# Every 29-bit message is a J1939 parameter group, for a DBC that does not mark them
uv run main.py convert capture.log vehicle.dbc --j1939

# CANopen node 0x20 with its EDS, and node 5 without one, named left
uv run main.py convert capture.log --canopen-node 0x20:pdu.eds --canopen-node 5::left

# AUTOSAR ARXML: pick the CAN cluster when the system has several
uv run main.py convert capture.blf system.arxml --cluster Powertrain
```

## Support

For help and support:
- 📖 [Zelos Documentation](https://docs.zeloscloud.io)
- 🐛 [GitHub Issues](https://github.com/zeloscloud/zelos-extension-can/issues)
- 📧 help@zeloscloud.io

## License

MIT License - see [LICENSE](LICENSE) for details.

---

**Built with [Zelos](https://zeloscloud.io)**
