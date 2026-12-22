"""Packet parsing tests. Run from the repo root: python -m unittest discover server/tests"""
import logging
import struct
import sys
import types
import unittest
from pathlib import Path
from unittest import mock

# Stand-ins so the receiver imports without radio hardware or a log file.
radio = types.ModuleType("pyrf24")
radio.RF24 = mock.MagicMock()
radio.RF24_PA_MAX = radio.RF24_250KBPS = 0
sys.modules["pyrf24"] = radio
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
with mock.patch("logging.handlers.RotatingFileHandler", return_value=logging.NullHandler()):
    import receiver

BASE = "<iIHHiiHHHHh"
ALL_OK = 0x8F
BME = {"temp", "pressure", "humidity"}


def packet(status=ALL_OK, seq=1, temp=2090, pressure=100194, humidity=41, wdir=237, current=0):
    base = struct.pack(BASE, temp, pressure, humidity, wdir, 0, 2725, 398, 230, 5, 3700, current)
    return base + bytes([status, seq])


class PacketTests(unittest.TestCase):
    def setUp(self):
        self.r = receiver.WeatherStationReceiver({"wind_direction_offset": -230.0})
        logging.disable(logging.NOTSET)

    def process(self, data):
        parsed = self.r.parse_sensor_data(data)
        return self.r.process_sensor_data(parsed)

    def test_all_sensors_ok(self):
        d = self.process(packet())
        self.assertEqual((d["temp"], d["pressure"], d["humidity"]), (20.9, 1001.94, 41.0))
        self.assertEqual((d["wind_direction_deg"], d["soil_temp"], d["voltage"]), (7.0, 27.25, 3.7))

    def test_old_firmware_packet_padded_with_zeros(self):
        d = self.process(packet(status=0, seq=0))
        self.assertEqual((d["temp"], d["wind_direction_deg"], d["light"]), (20.9, 7.0, 230))

    def test_old_firmware_bme280_failure_is_skipped(self):
        d = self.process(packet(status=0, seq=0, temp=-999, pressure=0, humidity=0))
        self.assertFalse((BME | {"absolute_humidity"}) & d.keys())
        self.assertIn("soil_temp", d)

    def test_real_minus_9_99_is_kept(self):
        self.assertEqual(self.process(packet(temp=-999))["temp"], -9.99)

    def test_each_failed_sensor_is_left_out(self):
        cases = {
            0x01: BME | {"absolute_humidity"},
            0x02: {"wind_direction", "wind_direction_deg"},
            0x04: {"light", "uv", "voltage", "current", "power"},
            0x08: {"soil_temp"},
        }
        everything = self.process(packet()).keys()
        for bit, gone in cases.items():
            with self.subTest(bit=bit):
                self.assertEqual(everything - self.process(packet(status=ALL_OK & ~bit)).keys(), gone)

    def test_negative_current(self):
        d = self.process(packet(current=-120))
        self.assertEqual((d["current"], d["power"]), (-120, -0.444))

    def test_real_zeros_are_kept(self):
        d = self.process(packet(wdir=230))
        self.assertEqual((d["wind_direction_deg"], d["wind_speed"], d["current"]), (0.0, 0.0, 0))

    def test_lost_packets_are_logged(self):
        self.r.parse_sensor_data(packet(seq=254))
        with self.assertLogs(receiver.logger, "WARNING") as log:
            self.r.parse_sensor_data(packet(seq=2))
        self.assertIn("3 packet(s) lost", log.output[0])

    def test_wraparound_and_restart_are_not_losses(self):
        for before, after in ((255, 0), (7, 8), (40, 0), (9, 9)):
            self.r.parse_sensor_data(packet(seq=before))
            with self.subTest(before=before), self.assertNoLogs(receiver.logger, "WARNING"):
                self.r.last_sequence = before
                self.r.parse_sensor_data(packet(seq=after))

    def test_failed_values_are_not_sent_to_openhab(self):
        self.r._session = mock.MagicMock()
        self.r.send_to_openhab(self.process(packet(status=0x80, temp=-99900, humidity=0xFFFF)))
        sent = {c.args[0].split("WeatherStation_")[1].split("/")[0] for c in self.r._session.put.call_args_list}
        self.assertEqual(sent, {"WindSpeed", "SoilMoisture"})


if __name__ == "__main__":
    unittest.main()
