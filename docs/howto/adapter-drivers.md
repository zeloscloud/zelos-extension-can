# Intrepid, IXXAT, ETAS, NI-XNET and SYS TEC adapters

Each of these adapters opens through its vendor's driver on the machine running the agent.
Install the driver, pick the interface in the config form, set **Bitrate** to match your
bus, save, and start. If the driver is missing, the extension stops with one line naming
what to install.

**Auto-configure** adds a bus for each channel a driver finds, on Windows, and for Intrepid
devices on macOS too. An Intrepid device is added on HSCAN: add a bus for each other network
by hand.

| Interface | Needs | OS | CAN FD |
|---|---|---|---|
| Intrepid (neoVI, ValueCAN) | the `neovi` extra; on Windows, Intrepid's drivers | Windows, macOS, Linux | yes |
| IXXAT | HMS's IXXAT VCI driver | Windows | yes |
| ETAS | ETAS's driver package with BOA | Windows | yes |
| NI-XNET | NI-XNET and the `nixnet` extra | Windows, NI Linux Real-Time | yes |
| SYS TEC | SYS TEC's USB-CANmodul driver | Windows | no |

On Linux, use the [SocketCAN](socketcan.md) interface for IXXAT, ETAS and SYS TEC adapters:
the kernel drives ETAS's, and HMS and SYS TEC ship SocketCAN drivers for theirs.

To add an extra, use **Change what's installed…** on the installed extension in the Zelos
App, or from the CLI:

```bash
zelos extensions reinstall zeloscloud.zelos-extension-can --extras neovi
```

## Intrepid

The `neovi` extra installs `python-ics`. On Linux and macOS it includes Intrepid's library;
on Windows, install Intrepid's drivers, which provide `icsneo40.dll`.

- **Network**: the device's CAN network, by name (`HSCAN`, `HSCAN2`, `MSCAN`, ...) or number.
- **Serial Number**: the device to open, as Intrepid's tools show it. Empty:
  the first device found.

```bash
zelos extensions start zeloscloud.zelos-extension-can \
  --config '{"buses": [{"interface": "Intrepid (neoVI, ValueCAN)", "channel": "HSCAN", "bitrate": 500000}]}'
```

## IXXAT

Install the IXXAT VCI driver (VCI 4) from HMS. It provides `vcinpl.dll`.

- **Channel**: the CAN port on the device, `0` for its first.
- **Hardware ID**: the device to open, as the VCI tools show it (`HW441489`). Empty: the
  first device found.

## ETAS

Install ETAS's driver package for its bus interfaces, which includes BOA (`dll-csiBind.dll`).

- **Channel**: the channel's URI in BOA, for example `ETAS://ETH/ES910:abcd/CAN:1`.

## NI-XNET

Install the NI-XNET driver from NI, and the `nixnet` extra.

- **Interface**: the CAN interface's name in NI MAX: `CAN1`, `CAN2`, ...

## SYS TEC

Install SYS TEC's USB-CANmodul driver. It provides `usbcan64.dll`.

- **Channel**: the CAN port on the module, `0` or `1`.
- **Device Number**: the module to open, as USB-CANmodul Control sets it. Empty: the first
  module found.

The module's clock counts milliseconds, so frames take this computer's receive time
(**Timestamp Mode** `auto`).
