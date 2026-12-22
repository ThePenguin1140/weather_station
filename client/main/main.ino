/*
 * Weather Station Sensor Transmitter
 * Arduino Nano with NRF24L01, BME280, AS5600, DS18B20, I2C ADC (ADS1115 or PCF8591),
 * wind-speed anemometer and soil-moisture sensor
 *
 * Reads sensor data and transmits via NRF24L01 wireless module
 */

#include <SPI.h>
#include <nRF24L01.h>
#include <RF24.h>
#include <Wire.h>
#include <Adafruit_BME280.h>
#include <Adafruit_AS5600.h>
#include <OneWire.h>
#include <DallasTemperature.h>
#include <avr/wdt.h>
#include <avr/sleep.h>
#include "sensor_data.h"
#include "i2c_adc.h"

// NRF24L01 Pin Configuration
#define CE_PIN 9
#define CSN_PIN 8

// Status LED
#define LED_PIN 13

// Analog Sensor Pins (Arduino native ADC)
#define WIND_SPEED_PIN A2
// Soil moisture on native analog pin A3 (per Rev 3 schematic, Moisture Sensor
// net 13). A0/A1 were freed when the battery monitor and light sensor moved to
// the I2C ADC in the Solar Battery Case.
#define SOIL_MOISTURE_PIN A3

// DS18B20 soil temperature sensor on the 1-Wire bus (digital pin D2)
#define ONE_WIRE_BUS 2

// Switched sensor power rails (Rev 3 schematic).
// D6 → R11(1k) → base of Q2 (BC517) → JP2 rail (R12 10k base pull-down).
// D7 → R9(1k)  → base of Q1 (BC517) → JP1 rail (R10 10k base pull-down).
// HIGH on the MCU pin saturates the Darlington and powers the rail; LOW lets
// the pull-down hold the base at 0 V so the rail collapses for sleep.
#define POWER_SWITCH_JP1_PIN 7
#define POWER_SWITCH_JP2_PIN 6

// Settling time after powering the switched rails back up before talking to
// any sensor on them (ms). BME280 needs ~2 ms to boot; ADS1115 ~25 µs; the
// AS5600 power-on sequence is ~1 ms — 100 ms is a comfortable margin.
#define SENSOR_POWERUP_DELAY_MS 100

// BME280 I2C Address (usually 0x76 or 0x77)
#define BME280_ADDRESS 0x76

#define AS5600_ADDRESS 0x36

// 4-channel I2C ADC (Solar Battery Case) @ 0x48 — ADS1115 or PCF8591 clone.
// Rev 3 ties ADDR to GND. ch0 = light (LDR), ch1 = UV, ch2 = solar battery (+),
// ch3 = post-shunt node. Load current = (ch2 - ch3) / R8 (software delta on PCF8591).
// Current-sense shunt R8 in the Solar Battery Case (ohms).
// Ig = (V_ch2 - V_ch3) / R8  (see project current-draw calculation).
#define CURRENT_SHUNT_R8 11.0

// When ENABLE_POWER_SAVING is true, serial is disabled entirely.
#define ENABLE_POWER_SAVING false

#define DEBUG_BAUD 9600
// When ENABLE_POWER_SAVING is true, these macros expand to nothing (zero overhead)
// When false, they expand to Serial.print/println/begin calls
#if ENABLE_POWER_SAVING
  #define DEBUG_SERIAL_BEGIN(baud) ((void)0)
  #define DEBUG_PRINT(...) ((void)0)
  #define DEBUG_PRINTLN(...) ((void)0)
#else
  #define DEBUG_SERIAL_BEGIN(baud) Serial.begin(baud)
  #define DEBUG_PRINT(...) Serial.print(__VA_ARGS__)
  #define DEBUG_PRINTLN(...) Serial.println(__VA_ARGS__)
#endif

// Transmission Configuration
#define SLEEP_CYCLES 38  // 38 × 8s ≈ 304s (~5 min)
#define MAX_RETRIES 3
#define ONE_SECOND 1000  // milliseconds

// Give up on an I2C transfer after this long and reset the bus (µs). Without
// it, Wire waits forever if a sensor holds the bus.
#define I2C_TIMEOUT_US 25000UL

volatile uint8_t wdt_count = 0;

ISR(WDT_vect) {
  wdt_count++;
}

// Hardware Calibration Constants
#define WIND_DIRECTION_OFFSET 0        // Raw angle offset for magnet alignment (0-4095 range)
#define WIND_SPEED_RAW_OFFSET 0        // Analog reading offset for sensor zero point (0-1023 range)

// Wind Speed Hardware Constants (Rev 3 schematic: R3/R4 divider on Gen output)
#define WIND_SPEED_R1 10020.0          // R3: 10.02k resistor in voltage divider
#define WIND_SPEED_R2 62000.0          // R4: 62.0k resistor in voltage divider
#define WIND_SPEED_KOR 80.0            // Calibration factor for km/h
#define WIND_SPEED_VIN_REF 5.0         // Reference voltage (5V for Arduino Nano)

// Battery voltage and load current are read via the I2C ADC in the Solar
// Battery Case (see i2c_adc.h), not a native ADC divider.

// Radio Configuration
const byte address[6] = "00001";  // Pipe address for communication

// Initialize objects
RF24 radio(CE_PIN, CSN_PIN);
Adafruit_BME280 bme;
Adafruit_AS5600 as5600;
OneWire oneWire(ONE_WIRE_BUS);
DallasTemperature soilTempSensor(&oneWire);

// Sensor initialization status (tracks whether begin() succeeded in setup)
bool bmeInitialized = false;
bool as5600Initialized = false;
bool adcInitialized = false;
bool soilTempInitialized = false;

uint8_t packetSequence = 0;

void setup() {
  // A watchdog reset leaves the watchdog running, so turn it off first.
  MCUSR = 0;
  wdt_disable();

  // Run at full 16 MHz — a CLKPR prescaler breaks OneWire timing (every
  // delayMicroseconds() in OneWire is calibrated against compile-time F_CPU,
  // so a /4 prescaler makes every reset/read/write slot 4× too long and
  // violates the DS18B20 protocol). Power saving comes from PWR_DOWN sleep
  // between transmissions, not from running slow while awake.
  DEBUG_SERIAL_BEGIN(DEBUG_BAUD);

#if !ENABLE_POWER_SAVING
  DEBUG_PRINTLN(F("Debug mode: watchdog sleep disabled, serial enabled"));
#endif

  // Initialize Status LED
  pinMode(LED_PIN, OUTPUT);
  digitalWrite(LED_PIN, LOW);

  // Initialize switched sensor power rails (start ON so the I2C / 1-Wire /
  // analog sensors are powered for the begin() calls below).
  pinMode(POWER_SWITCH_JP1_PIN, OUTPUT);
  pinMode(POWER_SWITCH_JP2_PIN, OUTPUT);
  sensorPowerOn();

  // Initialize NRF24L01
  if (!radio.begin()) {
    DEBUG_PRINTLN(F("NRF24L01 initialization failed!"));
    blinkLED(10);  // Fast blink indicates error
    wdt_enable(WDTO_8S);
    while (1) {}  // Watchdog resets the board in 8 s and setup() tries again
  }

  radio.openWritingPipe(address);   // Set the address for transmission
  radio.setPALevel(RF24_PA_LOW);    // Set power amplifier level (LOW for better reliability)
  radio.setDataRate(RF24_250KBPS);  // Set data rate (slower = more reliable)
  radio.setChannel(76);             // Set RF channel (must match receiver!)
  radio.setRetries(30, 5);          // Retry up to 5 times with 7.5ms (30×250µs) between attempts
  radio.stopListening();            // Set as transmitter

  DEBUG_PRINTLN(F("NRF24L01 initialized successfully"));
  DEBUG_PRINT(F("Data Rate: "));
  DEBUG_PRINTLN(radio.getDataRate());
  DEBUG_PRINT(F("PA Level: "));
  DEBUG_PRINTLN(radio.getPALevel());
  DEBUG_PRINT(F("Channel: "));
  DEBUG_PRINTLN(radio.getChannel());

  // From here until sleep, a hang of more than 8 s resets the board.
  // NOTE: needs a bootloader that handles watchdog resets (Optiboot, 115200
  // baud). The old 57600-baud Nano bootloader gets stuck in a reset loop.
  wdt_enable(WDTO_8S);

  // begin() allocates on every call and never frees, so call it only once.
  // It sets up the driver even if the sensor doesn't answer yet.
  Wire.begin();
  Wire.setWireTimeout(I2C_TIMEOUT_US, true);
  as5600.begin(AS5600_ADDRESS);

  initSensors();
  if (!bmeInitialized || !as5600Initialized || !adcInitialized || !soilTempInitialized) {
    blinkLED(5);  // Medium blink indicates sensor error
  }
  if (as5600Initialized && !as5600.isMagnetDetected()) {
    DEBUG_PRINTLN(F("Warning: AS5600 magnet not detected!"));
  }
  wdt_reset();

  // Initialize Wind Speed analog pin
  pinMode(WIND_SPEED_PIN, INPUT);

  DEBUG_PRINTLN(F("Setup complete. Starting transmission loop..."));
  blinkLED(3);  // Success indicator
}

void sensorPowerOn() {
  digitalWrite(POWER_SWITCH_JP1_PIN, HIGH);
  digitalWrite(POWER_SWITCH_JP2_PIN, HIGH);
  delay(SENSOR_POWERUP_DELAY_MS);
}

void sensorPowerOff() {
  digitalWrite(POWER_SWITCH_JP1_PIN, LOW);
  digitalWrite(POWER_SWITCH_JP2_PIN, LOW);
}

static bool i2cResponds(uint8_t addr) {
  Wire.beginTransmission(addr);
  return Wire.endTransmission() == 0;
}

// Runs at boot and after every wake. The sensors lose their config when the
// switched rails drop, and checking all of them each time means one that was
// unplugged at boot is picked up again as soon as it answers.
void initSensors() {
  Wire.begin();
  Wire.setWireTimeout(I2C_TIMEOUT_US, true);

  bmeInitialized = bme.begin(BME280_ADDRESS);
  if (bmeInitialized) {
    // MODE_FORCED: one measurement per takeForcedMeasurement(), then sleep.
    bme.setSampling(Adafruit_BME280::MODE_FORCED,
                    Adafruit_BME280::SAMPLING_X2,      // Temperature
                    Adafruit_BME280::SAMPLING_X16,     // Pressure
                    Adafruit_BME280::SAMPLING_X1,      // Humidity
                    Adafruit_BME280::FILTER_X16,
                    Adafruit_BME280::STANDBY_MS_500);  // Unused in forced mode
  } else {
    DEBUG_PRINTLN(F("BME280 not responding"));
  }
  wdt_reset();

  as5600Initialized = i2cResponds(AS5600_ADDRESS);
  if (as5600Initialized) {
    // LPM3: 100 ms polling, 1.5 mA vs 6.5 mA in normal mode.
    as5600.setPowerMode(AS5600_POWER_MODE_LPM3);
  } else {
    DEBUG_PRINTLN(F("AS5600 not responding"));
  }

  // Keep a chip type once known: an ADS1115 is only recognisable by its
  // power-up register value, so probing it again later could misidentify it.
  adcInitialized = adcChipType() != ADC_NONE || adcBegin(ADC_I2C_ADDRESS);
  if (!adcInitialized) {
    DEBUG_PRINTLN(F("I2C ADC not responding"));
  }
  wdt_reset();

  soilTempSensor.begin();
  soilTempSensor.setWaitForConversion(true);
  soilTempInitialized = soilTempSensor.getDeviceCount() > 0;
  if (!soilTempInitialized) {
    DEBUG_PRINTLN(F("DS18B20 not found on 1-Wire bus"));
  }
  wdt_reset();
}

void sleepWatchdog(uint8_t cycles) {
  // Configure WDT: interrupt mode only, 8-second timeout
  // Interrupts off: the second write must follow the first within 4 cycles.
  cli();
  wdt_reset();
  MCUSR &= ~(1 << WDRF);
  WDTCSR |= (1 << WDCE) | (1 << WDE);
  WDTCSR = (1 << WDIE) | (1 << WDP3) | (1 << WDP0);  // 8s, interrupt only (no reset)
  sei();

  set_sleep_mode(SLEEP_MODE_PWR_DOWN);
  sleep_enable();

  wdt_count = 0;
  while (wdt_count < cycles) {
    sei();
    sleep_cpu();  // Wakes on WDT interrupt, loops back to sleep
  }

  sleep_disable();
  wdt_disable();
}

void loop() {
  wdt_enable(WDTO_8S);  // Reset the board if anything below hangs
  sensorPowerOn();
  initSensors();
  SensorData data = readSensors();
  transmitData(data);
  sensorPowerOff();
  sleepWatchdog(SLEEP_CYCLES);
}

// The library's getRawAngle() can't report a failed read, so read the register
// directly (0x0C/0x0D, 12 bits).
static bool readRawAngle(uint16_t& raw) {
  Wire.beginTransmission(AS5600_ADDRESS);
  Wire.write(0x0C);
  if (Wire.endTransmission(false) != 0) return false;
  if (Wire.requestFrom((uint8_t)AS5600_ADDRESS, (uint8_t)2) != 2) return false;
  uint8_t hi = Wire.read();
  uint8_t lo = Wire.read();
  raw = (((uint16_t)hi << 8) | lo) & 0x0FFF;
  return true;
}

SensorData readSensors() {
  SensorData data;
  data.status = STATUS_PRESENT;
  data.sequence = packetSequence++;

  // Read BME280 sensor. A failed read comes back as NaN.
  float temperature = NAN, pressure = NAN, humidity = NAN;
  if (bmeInitialized && bme.takeForcedMeasurement()) {
    temperature = bme.readTemperature();
    pressure = bme.readPressure();
    humidity = bme.readHumidity();
  }
  if (!isnan(temperature) && !isnan(pressure) && !isnan(humidity) && i2cResponds(BME280_ADDRESS)) {
    data.temperature = (int32_t)round(temperature * 100);
    data.pressure = (uint32_t)constrain(pressure, 0, 200000);
    data.humidity = (uint16_t)constrain(humidity, 0, 100);
    data.status |= STATUS_BME280;
  } else {
    data.temperature = ERROR_TEMPERATURE;
    data.pressure = 0;
    data.humidity = ERROR_HUMIDITY;
    DEBUG_PRINTLN(F("Warning: BME280 read failed"));
  }
  wdt_reset();

  // Read AS5600 (Wind Direction)
  uint16_t rawAngle = 0;
  if (as5600Initialized && readRawAngle(rawAngle)) {
    int calibratedRaw = (((int)rawAngle + WIND_DIRECTION_OFFSET) % 4096 + 4096) % 4096;
    // Convert to degrees (0-360) and round to nearest whole degree
    float degrees = (calibratedRaw / 4096.0) * 360.0;
    data.windDirection = (uint16_t)round(degrees) % 360;  // Wind direction in degrees, 0-359
    data.status |= STATUS_AS5600;
  } else {
    data.windDirection = 0;
    DEBUG_PRINTLN(F("Warning: AS5600 read failed"));
  }

  // Read DS18B20 (Soil Temperature, 1-Wire)
  data.soilTemperature = ERROR_TEMPERATURE;
  if (soilTempInitialized) {
    soilTempSensor.requestTemperatures();  // Trigger + wait for conversion
    float soilTempC = soilTempSensor.getTempCByIndex(0);
    if (soilTempC != DEVICE_DISCONNECTED_C) {
      data.soilTemperature = (int32_t)round(soilTempC * 100);
      data.status |= STATUS_DS18B20;
    }
  }
  if (!(data.status & STATUS_DS18B20)) {
    DEBUG_PRINTLN(F("Warning: DS18B20 read failed"));
  }
  wdt_reset();

  // Read Soil Moisture (native analog pin) - raw ADC value (0-1023)
  data.soilMoisture = (uint16_t)analogRead(SOIL_MOISTURE_PIN);

  // Read I2C ADC channels (light, UV, solar battery voltage, current shunt)
  uint16_t light = 0, uv = 0, voltage = 0;
  int16_t current = 0;
  if (adcInitialized && adcReadSensors(light, uv, voltage, current, CURRENT_SHUNT_R8)) {
    data.status |= STATUS_ADC;
  } else {
    light = uv = voltage = 0;
    current = 0;
    DEBUG_PRINTLN(F("Warning: I2C ADC read failed"));
  }
  data.light = light;
  data.uv = uv;
  data.voltage = voltage;
  data.current = current;

  // Read Wind Speed (analog sensor)
  // Apply calibration offset to raw analog reading
  int rawReading = analogRead(WIND_SPEED_PIN);
  // NOTE: A negative WIND_SPEED_RAW_OFFSET will be clipped to 0 for low-wind readings
  // due to the constrain() below — inherent limit of offset-before-clamp ordering.
  int calibratedRaw = rawReading + WIND_SPEED_RAW_OFFSET;
  // Constrain to valid analog range
  calibratedRaw = constrain(calibratedRaw, 0, 1023);

  // Calculate wind speed using voltage divider formula with hardware constants
  float vout = (calibratedRaw * WIND_SPEED_VIN_REF) / 1024.0;
  float vin = vout / (WIND_SPEED_R2 / (WIND_SPEED_R1 + WIND_SPEED_R2));
  data.windSpeed = (int32_t)(constrain(vin * WIND_SPEED_KOR, 0, 1000.0f) * 100);

  return data;
}

void transmitData(SensorData data) {
  const size_t data_size = sizeof(data);
  bool success = false;
  // NOTE: Send compact binary struct instead of JSON string to stay under 32-byte NRF24 payload limit
  success = radio.write(&data, data_size);

  if (success) {
    DEBUG_PRINT(F("✓ Transmitted "));
    DEBUG_PRINT(data_size);
    DEBUG_PRINTLN(F(" bytes successfully"));
    DEBUG_PRINT(F("  temp="));       DEBUG_PRINT(data.temperature);
    DEBUG_PRINT(F(" pres="));        DEBUG_PRINT(data.pressure);
    DEBUG_PRINT(F(" hum="));         DEBUG_PRINT(data.humidity);
    DEBUG_PRINT(F(" wdir="));        DEBUG_PRINT(data.windDirection);
    DEBUG_PRINT(F(" wspd="));        DEBUG_PRINT(data.windSpeed);
    DEBUG_PRINT(F(" soilT="));       DEBUG_PRINT(data.soilTemperature);
    DEBUG_PRINT(F(" soilM="));       DEBUG_PRINT(data.soilMoisture);
    DEBUG_PRINT(F(" light="));       DEBUG_PRINT(data.light);
    DEBUG_PRINT(F(" uv="));          DEBUG_PRINT(data.uv);
    DEBUG_PRINT(F(" vcc="));         DEBUG_PRINT(data.voltage);
    DEBUG_PRINT(F(" curr="));        DEBUG_PRINT(data.current);
    DEBUG_PRINT(F(" status=0x"));    DEBUG_PRINT(data.status, HEX);
    DEBUG_PRINT(F(" seq="));         DEBUG_PRINTLN(data.sequence);
    blinkLED(1);
  } else {
    DEBUG_PRINTLN(F("✗ Transmission failed"));
    blinkLED(2);  // Error indicator
  }
}

void blinkLED(int times) {
  for (int i = 0; i < times; i++) {
    digitalWrite(LED_PIN, HIGH);
    delay(100);
    digitalWrite(LED_PIN, LOW);
    delay(100);
  }
}
