#!/usr/bin/env python3
"""
Weather Station Receiver
Raspberry Pi receiver for NRF24L01 weather station data
Forwards sensor data to OpenHAB via REST API
"""

import math
import time
import json
import logging
import sys
import struct
from logging.handlers import RotatingFileHandler
from typing import Optional, Dict, Any
import requests

# Use pyRF24 library (https://github.com/nRF24/pyRF24)
from pyrf24 import RF24, RF24_PA_MAX, RF24_250KBPS  # type: ignore

# Configure logging
logging.basicConfig(
    level=logging.INFO,
    format='%(asctime)s - %(name)s - %(levelname)s - %(message)s',
    handlers=[
        RotatingFileHandler('weather_station.log', maxBytes=10_000_000, backupCount=5),
        logging.StreamHandler(sys.stdout)
    ]
)
logger = logging.getLogger(__name__)


class WeatherStationReceiver:
    """Receiver for weather station sensor data via NRF24L01"""
    
    def __init__(self, config: Dict[str, Any]):
        """
        Initialize the receiver
        
        Args:
            config: Configuration dictionary with:
                - radio_ce_pin: CE pin for NRF24L01 (default: 22)
                - radio_csn_pin: CSN pin for NRF24L01 (default: 0)
                - radio_channel: Radio channel (default: 76)
                - openhab_url: OpenHAB REST API URL (default: http://localhost:8080)
                - openhab_items: Dictionary mapping sensor names to OpenHAB item names
                - wind_direction_offset: Offset in degrees to apply to wind direction (default: 0)
        """
        self.config = config
        self.radio = RF24(config.get('radio_ce_pin', 22), config.get('radio_csn_pin', 0))
        self.openhab_url = config.get('openhab_url', 'http://localhost:8080')
        self.openhab_items = config.get('openhab_items', {
            'temp': 'WeatherStation_Temperature',
            'pressure': 'WeatherStation_Pressure',
            'humidity': 'WeatherStation_Humidity',
            'absolute_humidity': 'WeatherStation_AbsoluteHumidity',
            'wind_direction_deg': 'WeatherStation_WindDirection',
            'wind_speed': 'WeatherStation_WindSpeed',
            'soil_temp': 'WeatherStation_SoilTemperature',
            'soil_moisture': 'WeatherStation_SoilMoisture',
            'light': 'WeatherStation_Light',
            'uv': 'WeatherStation_UV',
            'voltage': 'WeatherStation_Voltage',
            'current': 'WeatherStation_Current',
            'power': 'WeatherStation_Power',
        })

        # Wind direction offset in degrees (for calibration)
        self.wind_direction_offset = config.get('wind_direction_offset', 0)

        self.last_sequence: Optional[int] = None

        # OpenHAB API token for Bearer authentication
        self.openhab_api_token = config.get('openhab_api_token', '')
        # Persistent HTTP session for connection pooling to OpenHAB
        self._session = requests.Session()
        if self.openhab_api_token:
            self._session.headers['Authorization'] = f'Bearer {self.openhab_api_token}'

        # Initialize radio
        if not self.radio.begin():
            raise RuntimeError("NRF24L01 hardware not responding!")
        
        # Configure radio
        self.radio.setChannel(config.get('radio_channel', 76))
        self.radio.setDataRate(RF24_250KBPS)
        self.radio.setPALevel(RF24_PA_MAX)
        
        # Set pipe address (must match transmitter)
        address = b"00001"
        self.radio.openReadingPipe(1, address)
        self.radio.startListening()
        
        logger.info("NRF24L01 initialized successfully")
        logger.info(f"Listening on channel {config.get('radio_channel', 76)}")
    
    def receive_data(self, timeout: float = 1.0) -> Optional[bytes]:
        """
        Receive data from NRF24L01
        
        Args:
            timeout: Timeout in seconds
            
        Returns:
            Raw payload bytes or None if timeout
        """
        if self.radio.available():
            # Read payload
            payload_size = self.radio.getDynamicPayloadSize()
            if payload_size > 0:
                buffer = bytearray(payload_size)
                try:
                    self.radio.read(buffer, payload_size)
                except TypeError as e:
                    # Try alternative API: read(length) -> bytearray
                    result = self.radio.read(payload_size)
                    buffer = result
                data_bytes = bytes(buffer)
                logger.debug(f"Received {payload_size} bytes from RF24")
                return data_bytes
        return None
    
    # Status byte (byte 30) and packet counter (byte 31), see
    # client/main/sensor_data.h. Older firmware sends neither: both bytes are 0.
    STATUS_PRESENT = 0x80
    STATUS_SENSORS = {
        0x01: ("BME280", ("temp", "pressure", "humidity")),
        0x02: ("AS5600", ("wind_direction",)),
        0x04: ("I2C ADC", ("light", "uv", "voltage", "current")),
        0x08: ("DS18B20", ("soil_temp",)),
    }

    def _has_status(self, data_bytes: bytes, base_size: int) -> bool:
        return len(data_bytes) >= base_size + 2 and bool(data_bytes[base_size] & self.STATUS_PRESENT)

    def _failed_sensors(self, data_bytes: bytes, base_size: int, pressure_pa: int) -> set:
        """Return the data keys whose sensor failed, and log lost packets."""
        failed = set()
        if self._has_status(data_bytes, base_size):
            status, sequence = data_bytes[base_size], data_bytes[base_size + 1]
            for bit, (name, keys) in self.STATUS_SENSORS.items():
                if not status & bit:
                    logger.warning(f"{name} failed on the transmitter, skipping {', '.join(keys)}")
                    failed.update(keys)
            if self.last_sequence is not None and sequence != 0:
                lost = (sequence - self.last_sequence - 1) % 256
                if lost and sequence != self.last_sequence:
                    logger.warning(f"{lost} packet(s) lost before sequence {sequence}")
            self.last_sequence = sequence
        elif pressure_pa == 0:
            # Older firmware sends pressure 0 and -9.99 °C when the BME280 fails.
            logger.warning("BME280 failed on the transmitter, skipping temp, pressure, humidity")
            failed.update(("temp", "pressure", "humidity"))
        return failed

    def parse_sensor_data(self, data_bytes: bytes) -> Optional[Dict[str, Any]]:
        """
        Parse compact binary sensor data struct from NRF24L01
        
        Args:
            data_bytes: Raw bytes from transmitter
            
        Returns:
            Parsed sensor data dictionary or None if parsing fails
        """
        try:
            SENSOR_DATA_FORMAT = "<iIHHiiHHHHh"
            expected_size = struct.calcsize(SENSOR_DATA_FORMAT)
            has_status = self._has_status(data_bytes, expected_size)
            if len(data_bytes) != expected_size and not has_status:
                # Check if payload is padded with zeros (common with NRF24L01 fixed 32-byte payload)
                is_padded = (len(data_bytes) > expected_size and 
                            len(data_bytes) <= 32 and 
                            all(b == 0 for b in data_bytes[expected_size:]))
                
                if is_padded:
                    # NRF24L01 is padding to 32 bytes - this is normal behavior
                    logger.debug(
                        f"Received padded payload: {len(data_bytes)} bytes "
                        f"(expected {expected_size} bytes, padded with zeros). "
                        f"Using first {expected_size} bytes."
                    )
                else:
                    # Actual size mismatch - could be a real problem
                    logger.error(
                        f"Received payload size mismatch: "
                        f"{len(data_bytes)} bytes (expected exactly {expected_size} bytes). "
                        f"This may indicate struct padding mismatch or transmission error. "
                        f"Payload hex: {data_bytes.hex()}"
                    )
                    # Still try to parse if we have enough bytes, but log the error
                    if len(data_bytes) < expected_size:
                        return None

            (temperature, pressure_pa, humidity, wind_direction_deg, wind_speed,
             soil_temperature, soil_moisture, light, uv, voltage_mv, current_ma) = struct.unpack(
                SENSOR_DATA_FORMAT, data_bytes[:expected_size]
            )
            temperature = temperature / 100.0
            wind_speed = wind_speed / 100.0
            soil_temperature = soil_temperature / 100.0

            failed = self._failed_sensors(data_bytes, expected_size, pressure_pa)

            # Apply wind direction offset and wrap around 360 degrees
            wind_direction_deg = (wind_direction_deg + self.wind_direction_offset) % 360

            # Validate parsed values are reasonable
            # Humidity should be 0-100%
            if "humidity" not in failed and (humidity < 0.0 or humidity > 100.0):
                logger.error(
                    f"Invalid humidity value: {humidity}% (expected 0-100%). "
                    f"Payload hex: {data_bytes[:expected_size].hex()}"
                )
                # Set to error value to skip sending
                humidity = -999.0
            
            # Temperature should be reasonable (-50 to 60°C for weather station)
            if "temp" not in failed and (temperature < -50.0 or temperature > 60.0):
                logger.warning(
                    f"Unusual temperature value: {temperature}°C (expected -50 to 60°C)"
                )
            
            # Pressure should be reasonable (800-1100 hPa = 80000-110000 Pa)
            if "pressure" not in failed and (pressure_pa < 80000.0 or pressure_pa > 110000.0):
                logger.warning(
                    f"Unusual pressure value: {pressure_pa}Pa (expected 80000-110000 Pa)"
                )

            # Soil temperature: -999.0 is the Arduino error sentinel (skipped
            # downstream by send_to_openhab). Warn on out-of-range real values.
            if soil_temperature != -999.0 and (soil_temperature < -40.0 or soil_temperature > 80.0):
                logger.warning(
                    f"Unusual soil temperature value: {soil_temperature}°C (expected -40 to 80°C)"
                )

            data: Dict[str, Any] = {
                "temp": float(temperature),
                "pressure": float(pressure_pa),
                "humidity": float(humidity),
                "wind_direction": int(wind_direction_deg),  # Already in degrees (0-360) from Arduino
                "wind_speed": float(wind_speed),
                "soil_temp": float(soil_temperature),       # °C (-999.0 = sensor error)
                "soil_moisture": int(soil_moisture),        # Raw ADC 0-1023
                "light": int(light),                        # Raw ADS1115 counts (ch0)
                "uv": int(uv),                              # Raw ADS1115 counts (ch1)
                "voltage": round(voltage_mv / 1000.0, 3),   # Solar battery, mV → V (ch2)
                "current": int(current_ma),                 # Load current, mA (ch2-ch3 / R8), signed
            }

            # Leave failed sensors out so nothing downstream records them.
            for key in failed:
                data.pop(key, None)

            return data
        except struct.error as e:
            logger.error(f"Failed to unpack binary sensor data: {e}")
            return None
    
    def calculate_pressure_hpa(self, pressure_pa: float) -> float:
        """Convert pressure from Pascals to hectopascals (hPa)"""
        return pressure_pa / 100.0

    def process_sensor_data(self, raw_data: Dict[str, Any]) -> Dict[str, Any]:
        """
        Process raw sensor data to calculate derived values
        
        Args:
            raw_data: Dictionary with raw sensor values (temp, pressure, humidity, 
                     wind_direction, wind_speed)
            
        Returns:
            Dictionary with both raw and calculated values
        """
        processed_data = raw_data.copy()
        
        # BME280 reports pressure in Pascals, but the OpenHAB item
        # (Number:Pressure "[%.1f hPa]") and the Grafana "Pressure" panels
        # expect hectopascals. Convert in place so the value sent to OpenHAB
        # (and persisted to InfluxDB) is in hPa, not raw Pa (~101325).
        if 'pressure' in raw_data and raw_data['pressure'] != -999.0:
            processed_data['pressure'] = self.calculate_pressure_hpa(raw_data['pressure'])
        
        # Wind direction is already in degrees (0-360) from Arduino, no conversion needed
        # Just add it as wind_direction_deg for OpenHAB compatibility
        if 'wind_direction' in raw_data:
            processed_data['wind_direction_deg'] = float(raw_data['wind_direction'])
        
        # Wind speed is already calculated on Arduino side
        # No additional processing needed

        # Absolute humidity via August-Roche-Magnus approximation [g/m³]
        if 'temp' in raw_data and 'humidity' in raw_data and raw_data['humidity'] != -999.0:
            t = raw_data['temp']
            rh = raw_data['humidity']
            es = 6.1078 * math.exp(17.27 * t / (t + 237.3))
            processed_data['absolute_humidity'] = round(216.7 * (rh / 100.0 * es) / (273.15 + t), 2)

        # Power draw [W] from solar battery voltage (V) and load current (mA)
        if 'voltage' in raw_data and 'current' in raw_data:
            processed_data['power'] = round(raw_data['voltage'] * raw_data['current'] / 1000.0, 3)

        logger.debug(f"Processed data: {processed_data}")
        return processed_data
    
    def send_to_openhab(self, sensor_data: Dict[str, Any]) -> bool:
        """
        Send sensor data to OpenHAB via REST API
        
        Args:
            sensor_data: Dictionary containing sensor readings
            
        Returns:
            True if successful, False otherwise
        """
        success = True
        
        # Send each sensor value to its corresponding OpenHAB item
        for sensor_key, item_name in self.openhab_items.items():
            if sensor_key in sensor_data:
                value = sensor_data[sensor_key]
                
                # Skip error values
                if isinstance(value, float) and value == -999.0:
                    logger.warning(f"Skipping invalid {sensor_key} value")
                    continue
                
                # Humidity is already in percentage (0-100) range from BME280 sensor
                # OpenHAB item Number:Dimensionless with {unit="%"} expects 0-100 range, not 0-1 ratio
                # No conversion needed - send humidity value as-is
                
                # Send to OpenHAB REST API
                url = f"{self.openhab_url}/rest/items/{item_name}/state"
                try:
                    value_str = str(value)
                    response = self._session.put(
                        url,
                        data=value_str,
                        headers={'Content-Type': 'text/plain'},
                        timeout=5
                    )
                    if response.ok:  # Accepts any 2xx status code (200, 202, etc.)
                        logger.debug(f"Sent {sensor_key}={value} to {item_name}")
                    else:
                        logger.warning(
                            f"Failed to send {sensor_key} to OpenHAB: "
                            f"HTTP {response.status_code}"
                        )
                        success = False
                except requests.exceptions.RequestException as e:
                    logger.error(f"Error sending {sensor_key} to OpenHAB: {e}")
                    success = False
        
        return success
    
    def run(self):
        """Main receiver loop"""
        logger.info("Starting receiver loop...")
        
        try:
            while True:
                # Try to receive data
                payload = self.receive_data(timeout=0.1)
                
                if payload:
                    # Parse sensor data
                    sensor_data = self.parse_sensor_data(payload)
                    
                    if sensor_data:
                        logger.info(f"Received raw sensor data: {sensor_data}")
                        
                        # Process raw data to calculate derived values
                        processed_data = self.process_sensor_data(sensor_data)
                        logger.info(f"Processed sensor data: {processed_data}")
                        
                        # Send processed data to OpenHAB
                        if self.send_to_openhab(processed_data):
                            logger.info("Data successfully sent to OpenHAB")
                        else:
                            logger.warning("Failed to send some data to OpenHAB")
                
                # Small delay to prevent CPU spinning
                time.sleep(0.01)
                
        except KeyboardInterrupt:
            logger.info("Receiver stopped by user")
        except Exception as e:
            logger.error(f"Unexpected error: {e}", exc_info=True)
        finally:
            self.radio.powerDown()
            logger.info("Radio powered down")
            self._session.close()
            logger.info("HTTP session closed")


def load_config(config_path: str = 'config.json') -> Dict[str, Any]:
    """
    Load configuration from JSON file
    
    Args:
        config_path: Path to configuration file
        
    Returns:
        Configuration dictionary
    """
    try:
        with open(config_path, 'r') as f:
            return json.load(f)
    except FileNotFoundError:
        logger.warning(f"Config file {config_path} not found, using defaults")
        return {}
    except json.JSONDecodeError as e:
        logger.error(f"Invalid JSON in config file: {e}")
        raise


def main():
    """Main entry point"""
    import argparse
    
    parser = argparse.ArgumentParser(description='Weather Station Receiver')
    parser.add_argument(
        '--config',
        default='config.json',
        help='Path to configuration file (default: config.json)'
    )
    args = parser.parse_args()
    
    # Load configuration
    config = load_config(args.config)
    
    # Create and run receiver
    try:
        receiver = WeatherStationReceiver(config)
        receiver.run()
    except Exception as e:
        logger.error(f"Failed to start receiver: {e}", exc_info=True)
        sys.exit(1)


if __name__ == '__main__':
    main()










