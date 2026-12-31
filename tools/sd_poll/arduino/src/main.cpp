// A file written to and read from an SD card through Arduino-ESP32's SD library, which polls the card
// a byte at a time (#437). It says when it does what, in microseconds of its own clock.
#include <Arduino.h>
#include <SD.h>
#include <SPI.h>

#if CONFIG_IDF_TARGET_ESP32
static const int SCLK_PIN = 14, MISO_PIN = 2, MOSI_PIN = 15, CS_PIN = 13;
#else // the ESP32-C3
static const int SCLK_PIN = 5, MISO_PIN = 6, MOSI_PIN = 4, CS_PIN = 1;
#endif

static uint8_t data[4096];

static void step(const char *name, int64_t &since) {
  int64_t now = esp_timer_get_time();
  Serial.printf("SDPOLL %s took=%lld\n", name, now - since);
  since = esp_timer_get_time();
}

void setup() {
  Serial.begin(115200);
  SPI.begin(SCLK_PIN, MISO_PIN, MOSI_PIN, CS_PIN);
  int64_t since = esp_timer_get_time();
  if (!SD.begin(CS_PIN, SPI, 20000000)) {
    Serial.println("SDPOLL no card");
    return;
  }
  step("mount", since);
  for (size_t i = 0; i < sizeof(data); i++) data[i] = i * 7 + i / 256;
  File file = SD.open("/data.bin", FILE_WRITE);
  size_t written = file.write(data, sizeof(data));
  file.close();
  step("write", since);
  memset(data, 0, sizeof(data));
  file = SD.open("/data.bin");
  size_t got = file.read(data, sizeof(data));
  file.close();
  step("read", since);
  unsigned wrong = 0;
  for (size_t i = 0; i < sizeof(data); i++) wrong += data[i] != (uint8_t)(i * 7 + i / 256);
  Serial.printf("SDPOLL file written=%u got=%u wrong=%u mhz=%u\n", (unsigned)written, (unsigned)got,
                wrong, (unsigned)getCpuFrequencyMhz());
  Serial.println("SDPOLL done");
}

void loop() { delay(1000); }
