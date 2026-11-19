/*
 * ble_baseline.ino - power baseline: the same ESP32-C6 sending the same
 * information with its OWN Bluetooth radio, the normal way.
 *
 * Purpose: compare the board's power draw against the backscatter tag
 * (tag/esp32/esp32.ino). The tag keeps its radios off and only flips a pin;
 * this sketch turns the Bluetooth radio on and advertises like any ordinary
 * BLE sensor.
 *
 * Kept deliberately "normal", not optimised:
 *   - Arduino BLE library with its default settings
 *   - default transmit power (not lowered)
 *   - advertises on all three advertising channels (37, 38, 39), as usual
 *   - no light sleep, no modem sleep, CPU at the default clock
 *   - Wi-Fi off (the tag also has it off, so Wi-Fi is not part of the comparison)
 *
 * Matched to the tag so the comparison is fair:
 *   - same content: name + temperature as Environmental Sensing service data
 *     (UUID 0x181A, int16 in hundredths of a degree C, little endian)
 *   - same rate: one advertising event every 100 ms
 *   - temperature read once a second, as in the tag
 *
 * Name is "CS439-BLE" so it is never confused with the backscatter tag.
 *
 * Measuring: power the board through the meter (USB power meter in line with
 * the USB-C cable, or a PPK2). Use the same port and cable for both sketches.
 * Opening the serial monitor is fine but not needed; it prints once a second.
 */

#include <Arduino.h>
#include <WiFi.h>
#include <BLEDevice.h>
#include <BLEAdvertising.h>

#define DEVICE_NAME      "CS439-BLE"
#define ADV_INTERVAL_MS  100          /* same as the tag */
#define TEMP_PERIOD_MS   1000         /* same as the tag */

static BLEAdvertising *adv = nullptr;
static int16_t centi_now = INT16_MIN;
static uint32_t updates = 0;

/* Build the advertising data: flags, name, and the temperature service data. */
static void set_payload(int16_t centi) {
  BLEAdvertisementData data;
  data.setFlags(0x06);                         /* general discoverable, BLE only */
  data.setName(DEVICE_NAME);
  uint8_t t[2] = {(uint8_t)(centi & 0xff), (uint8_t)((uint16_t)centi >> 8)};
  data.setServiceData(BLEUUID((uint16_t)0x181A), String(t, 2));
  bool ok = adv->setAdvertisementData(data);
  if (!ok) Serial.println("setAdvertisementData FAILED");
}

void setup() {
  Serial.begin(115200);
  delay(2000);

  WiFi.mode(WIFI_OFF);                         /* only Bluetooth is under test */

  BLEDevice::init(DEVICE_NAME);
  delay(500);                                  /* let the BLE host finish starting */
  adv = BLEDevice::getAdvertising();

  /* interval unit is 0.625 ms: 100 ms = 160 */
  uint16_t units = (uint16_t)(ADV_INTERVAL_MS / 0.625);
  adv->setMinInterval(units);
  adv->setMaxInterval(units);

  float temp = temperatureRead();
  centi_now = (int16_t)lroundf(temp * 100.0f);
  set_payload(centi_now);
  bool started = adv->start();
  Serial.printf("  advertising start: %s, address %s\n", started ? "ok" : "FAILED",
                BLEDevice::getAddress().toString().c_str());

  Serial.println("BLE baseline: advertising with the ESP32's own radio");
  Serial.printf("  name %s, interval %d ms, default TX power, channels 37/38/39\n",
                DEVICE_NAME, ADV_INTERVAL_MS);
  Serial.printf("  temperature %.2f C\n", temp);
}

void loop() {
  static uint32_t next_temp_ms = 0;
  uint32_t now = millis();
  if ((int32_t)(now - next_temp_ms) >= 0) {
    next_temp_ms = now + TEMP_PERIOD_MS;
    float temp = temperatureRead();
    int16_t centi = (int16_t)lroundf(temp * 100.0f);
    if (centi != centi_now) {                 /* update only when it changes, like the tag */
      centi_now = centi;
      set_payload(centi);
      ++updates;
    }
    Serial.printf("temp %.2f C, payload updates %lu\n", temp, (unsigned long)updates);
  }
  delay(10);                                  /* plain delay, no sleep modes */
}
