#pragma once
#include <stdint.h>

// Sensor data structure (packed to match Python struct.unpack format)
// Python struct format: <iIHHiiHHHHhBB  (little-endian, no alignment) = 32 bytes
//
// Layout (this fills the NRF24L01 32-byte payload limit exactly):
//   temperature      int32   BME280            (°C × 100)
//   pressure         uint32  BME280            (Pa)
//   humidity         uint16  BME280            (%)
//   windDirection    uint16  AS5600            (degrees 0-359)
//   windSpeed        int32   anemometer (A2)   (km/h × 100)
//   soilTemperature  int32   DS18B20 (1-Wire)  (°C × 100)
//   soilMoisture     uint16  analog (A3)       (raw ADC 0-1023)
//   light            uint16  I2C ADC ch0       (raw counts; 0-255 PCF8591, 0-32767 ADS1115)
//   uv               uint16  I2C ADC ch1       (raw counts)
//   voltage          uint16  I2C ADC ch2       (solar battery, mV)
//   current          int16   I2C ADC ch2-ch3   (mA; negative = opposite direction)
//   status           uint8   STATUS_* bits     (which sensors were read OK)
//   sequence         uint8   packet counter    (wraps at 255; gaps = lost packets)
//
// Older firmware sent only the first 30 bytes; the radio pads the rest with
// zeros. STATUS_PRESENT is always set here, so the receiver can tell them apart.
#define STATUS_BME280   0x01
#define STATUS_AS5600   0x02
#define STATUS_ADC      0x04
#define STATUS_DS18B20  0x08
#define STATUS_PRESENT  0x80

// Values sent for a failed sensor. The receiver goes by the status byte; these
// are chosen so that a receiver without status support also skips them.
#define ERROR_TEMPERATURE (-99900L)  // -999.00 °C
#define ERROR_HUMIDITY    0xFFFF

struct __attribute__((packed)) SensorData {
  int32_t temperature;      // BME280 temperature in Celsius * 100
  uint32_t pressure;        // BME280 pressure in Pascals
  uint16_t humidity;        // BME280 humidity in %
  uint16_t windDirection;   // Wind direction in degrees (0-359)
  int32_t windSpeed;        // Anemometer wind speed in km/h * 100
  int32_t soilTemperature;  // DS18B20 soil temperature in Celsius * 100
  uint16_t soilMoisture;    // Soil moisture, raw ADC (0-1023)
  uint16_t light;           // Light level, raw I2C ADC counts (ch0)
  uint16_t uv;              // UV level, raw I2C ADC counts (ch1)
  uint16_t voltage;         // Solar battery voltage in millivolts (ch2)
  int16_t current;          // Load current in milliamps (ch2-ch3 / R8), signed
  uint8_t status;           // STATUS_* bits
  uint8_t sequence;         // Packet counter
};
static_assert(sizeof(SensorData) == 32, "SensorData must fill the 32-byte radio payload");
