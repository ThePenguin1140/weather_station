# Weather Station Monorepo

A complete weather station system consisting of an Arduino-based sensor transmitter and a Raspberry Pi receiver that displays data in OpenHAB.

## Project Overview

This monorepo contains:
- **Client**: Arduino Nano with NRF24L01, BME280 sensor, AS5600 sensor, and wind speed sensor
- **Server**: Raspberry Pi Python receiver with OpenHAB integration

## Hardware Components

### Client (Arduino)
- **Microcontroller**: Arduino Nano
- **Wireless Module**: NRF24L01 (2.4GHz SPI)
- **Sensors**:
  - BME280 (Pressure, Temperature, Humidity via I2C)
  - AS5600 (Wind Direction via I2C)
  - Wind Speed Sensor (anemometer, Analog)
  - DS18B20 (Soil Temperature via 1-Wire)
  - Capacitive Soil Moisture Sensor (Analog)
  - ADS1115 4-channel ADC (Light/LDR, UV, solar battery voltage, load current via I2C)
- **Power**: 8V input with 3.3V buck converter regulation; solar battery (3.7V) in Solar Battery Case
- **Status LED**: Visual indication of operation

### Server (Raspberry Pi)
- **Hardware**: Raspberry Pi (any model with GPIO)
- **Wireless Module**: NRF24L01 (2.4GHz SPI)
- **Software**: Python receiver, OpenHAB for visualization

## Project Structure

```
weather_station/
├── client/                    # Arduino project
│   ├── main/                  # Main sketch, packet struct, I2C ADC driver
│   ├── diagnostics/           # Standalone sensor / I2C test sketches
│   ├── libraries/             # Library documentation
│   ├── reference/             # Original example sketches
│   └── README.md
├── server/                    # Raspberry Pi server
│   ├── src/
│   │   ├── receiver.py
│   │   └── config.json        # Local only, holds API tokens (not in git)
│   ├── config/
│   │   ├── openhab_config/    # Items, rules, sitemap, persistence, UI
│   │   └── grafana/           # Dashboards and provisioning
│   ├── deploy_openhab.py      # Deploys config and receiver to the Pi
│   ├── execute_command.py     # Runs a command on the Pi over SSH
│   ├── validate_pipeline.py   # Checks data is flowing end to end
│   ├── capture_serial.py      # Captures Arduino serial output
│   ├── backfill_influxdb.py   # Backfills InfluxDB history
│   ├── requirements.txt
│   └── README.md
└── README.md                  # This file
```

## Quick Start

### 1. Client Setup
See [client/README.md](client/README.md) for Arduino setup instructions.

### 2. Server Setup
See [server/README.md](server/README.md) for Raspberry Pi and OpenHAB setup instructions.

## Communication Protocol

- **Wireless Protocol**: NRF24L01 (2.4GHz)
- **Data Format**: Binary struct (packed, sent over NRF24L01 due to 32-byte payload limit)
- **Transmission Interval**: 5 seconds (configurable)
- **Channel**: 76 (configurable)

### Data Structure

The Arduino transmits a packed binary struct (`<iIHHiiHHHHhBB`, 32 bytes):
- `temperature` (int32, °C × 100) — BME280
- `pressure` (uint32, Pascals) — BME280
- `humidity` (uint16, %) — BME280
- `wind_direction` (uint16, degrees 0-359) — AS5600
- `wind_speed` (int32, km/h × 100) — anemometer
- `soil_temperature` (int32, °C × 100) — DS18B20 (1-Wire)
- `soil_moisture` (uint16, raw ADC 0-1023) — analog
- `light` (uint16, raw counts) — ADS1115 ch0
- `uv` (uint16, raw counts) — ADS1115 ch1
- `voltage` (uint16, mV) — solar battery via ADS1115 ch2
- `current` (int16, mA) — load current via ADS1115 ch2−ch3 / R8; negative means it flows the other way
- `status` (uint8) — which sensors were read OK (bits in `client/main/sensor_data.h`); the receiver skips the rest
- `sequence` (uint8) — packet counter, so the receiver can log lost packets

**Note**: JSON format is only used for serial debugging output. The actual wireless transmission uses a compact binary struct to stay within the NRF24L01 32-byte payload limit (all 32 bytes used). The Python receiver parses this binary format using `struct.unpack`, and still accepts the 30-byte packets sent by older firmware.

## Features

- Real-time sensor data transmission
- Automatic retry on transmission failure
- Error handling and logging
- OpenHAB integration for visualization
- Configurable transmission intervals
- Status LED indicators

## Documentation

- [Client Documentation](client/README.md) - Arduino setup and configuration
- [Server Documentation](server/README.md) - Raspberry Pi and OpenHAB setup
- [OpenHAB Configuration](server/config/openhab_config/README.md) - OpenHAB setup guide

## License

This project is open source. Feel free to modify and use as needed.

## Credits

- Circuit design: Norbert Wuertz
- Board revision: 3
- Date: 2025-11-21
