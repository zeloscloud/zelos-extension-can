# Use a J2534 pass-thru device on Windows

A J2534 pass-thru device is a vehicle diagnostic interface whose vendor supplies a
**J2534 driver** for Windows. The extension opens the device's CAN channel through that
driver. Install the vendor's driver on the machine running the agent.

## Install

1. Install the device vendor's J2534 driver, as Administrator.
2. Plug in the device.

The driver registers itself under `HKEY_LOCAL_MACHINE\SOFTWARE\PassThruSupport.04.04`, or
`PassThruSupport.05.00` for the newer J2534 API: a 64-bit driver in the registry's 64-bit
view, a 32-bit one under `WOW6432Node`. Both APIs work.

## Use it

1. Open the extension's config form and add a bus with **Interface** `J2534`.
2. Press **Choose** beside **Device**. It lists every installed J2534 driver that offers
   CAN, beside its vendor and the builds installed (`04.04 64-bit`, `05.00 32-bit`, ...).
   Where a device has both, the bus loads this computer's build, and of those the 04.04 one.
3. Set **Bitrate** to match your bus.
4. Give the bus a **Name**, save and start.

From the CLI:

```bash
zelos extensions start zeloscloud.zelos-extension-can \
  --config '{"buses": [{"name": "vehicle", "interface": "J2534", "channel": "Kvaser CAN", "bitrate": 500000}]}'
```

Which of the device's CAN ports the bus opens is set in the vendor's configuration tool.

## What the bus carries

Classic CAN data frames with 11- and 29-bit ids, timestamped by this computer as it reads
them. With **Receive Own Messages** on, the bus traces its own sends from the device's
loopback.

## A 32-bit driver

J2534 drivers are often 32-bit only. A 64-bit build loads directly when the vendor ships one.
For a driver registered as 32-bit only:

1. Install a 32-bit Python 3 from python.org (the "Windows installer (32-bit)").
2. Set **32-bit Python** on the bus to its `python.exe`.

The driver then runs in a helper process under that Python.

## Errors and fixes

Every refusal is logged with the driver's own text and error code.

| The log says | Fix |
|---|---|
| `registered for another architecture` or `is not a 64-bit library` | Install the vendor's 64-bit driver, or set **32-bit Python** |
| `no J2534 driver named ... is registered for CAN` | Press **Choose** to see the drivers that are installed |
| `PassThruConnect failed: ...` | Plug in the device and check it in the vendor's configuration tool |
