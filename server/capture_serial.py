"""Capture Arduino serial output for a fixed duration.

Usage: python capture_serial.py [--port COM3] [--duration 35]
The port is auto-detected when only one USB serial adapter is connected.
"""
import argparse
import sys
import time

try:
    import serial
    from serial.tools import list_ports
except ImportError:
    print("pyserial not installed", file=sys.stderr)
    sys.exit(1)

BAUD = 9600  # matches DEBUG_BAUD in client/main/main.ino


def find_port():
    ports = [p for p in list_ports.comports() if p.vid is not None]
    if len(ports) == 1:
        return ports[0].device
    found = ", ".join(f"{p.device} ({p.description})" for p in ports) or "none"
    sys.exit(f"Could not pick a serial port (USB ports found: {found}). Use --port.")


def main():
    parser = argparse.ArgumentParser(description="Capture Arduino serial output")
    parser.add_argument("--port", help="serial port, e.g. COM3 (default: auto-detect)")
    parser.add_argument("--duration", type=float, default=35, help="seconds (default: 35)")
    args = parser.parse_args()

    port = args.port or find_port()
    print(f"Capturing {port} for {args.duration:g}s", file=sys.stderr)

    count = 0
    with serial.Serial(port, BAUD, timeout=1) as ser:
        time.sleep(2)  # allow reset after port open
        deadline = time.time() + args.duration
        while time.time() < deadline:
            raw = ser.readline()
            if raw:
                line = raw.decode("utf-8", errors="replace").rstrip()
                count += 1
                print(line.encode("ascii", errors="replace").decode("ascii"), flush=True)

    print("\n--- captured", count, "lines ---", file=sys.stderr)


if __name__ == "__main__":
    main()
