# Use a GVRET device

GVRET is the binary protocol of boards running GVRET, M2RET or ESP32RET firmware (ESP32
CAN boards, Macchina M2 and A0, CANDue). The extension talks to the board over its USB
serial port, or over WiFi where the firmware offers it. No driver is needed.

## Use it

1. Open the extension's config form and add a bus with **Interface** `GVRET`.
2. **Port**: the board's serial port (`/dev/ttyACM0`, `/dev/tty.usbmodem...`, `COM3`), or
   `socket://<address>` for a board on WiFi (`socket://192.168.4.1`; TCP port 23).
3. **Device Bus**: which of the board's CAN buses, from 0. For a board with two buses,
   add a second bus on the same Port with Device Bus 1.
4. **Bitrate**: the bus's rate (default 500 kbit/s). The extension enables the board's bus 0
   or 1 at this rate when it starts, writing it only where the board runs at another. Buses 2
   and up run at the rate set on the board.
5. Save and start.

From the CLI:

```bash
zelos extensions start zeloscloud.zelos-extension-can \
  --config '{"buses": [{"interface": "GVRET", "channel": "/dev/ttyACM0", "bitrate": 500000}]}'
```

## Notes

- Frames carry the board's clock, set to this machine's clock at the first frame.
- The board does not echo frames it sends; the extension traces them as it sends them.
- A board behind a USB serial bridge talks at 1 Mbit/s, the ESP32RET rate. For another rate,
  set `{"serial_baudrate": 115200}` in **Advanced Configuration (JSON)**.
