/* i2c_devices: talks to four I2C addresses on one bus with ESP-IDF's i2c_master driver, a
 * validation image of esp32tl (issue #378). The bus's pins come from sdkconfig (Kconfig menu
 * "i2c_devices"); the defaults are the [i2c.main] bus of the chip's devkit profile. At each boot it
 * prints, in order,
 *
 *   i2c_devices: SDA GPIO21 SCL GPIO22
 *   expander 0x20: write 5a: ESP_OK                   one byte to a device without a register
 *   eeprom 0x50: read 0x0100: 01 02 03 04: ESP_OK     a 16-bit register address, then 4 bytes
 *   regs 0x68: write 0x10: aa bb: ESP_OK              two bytes at an 8-bit register
 *   nobody 0x33: read: ESP_ERR_INVALID_STATE          a read of an address nothing answers
 *   regs 0x68: 0x00 = 00                              register 0x00 of regs, then at each change
 *
 * with the bytes it read and esp_err_to_name of each transfer. It then reads register 0x00 of regs
 * every 20 ms; when it reads a value it has not printed, it prints it, and writes the value plus
 * one into register 0x01, as a part's command register and its acknowledgement. */
#include <stdio.h>

#include "driver/i2c_master.h"
#include "esp_err.h"
#include "freertos/FreeRTOS.h"
#include "freertos/task.h"
#include "sdkconfig.h"

#define SDA CONFIG_I2C_DEVICES_SDA_PIN
#define SCL CONFIG_I2C_DEVICES_SCL_PIN
#define TIMEOUT_MS 50

static i2c_master_dev_handle_t add(i2c_master_bus_handle_t bus, uint16_t address) {
    const i2c_device_config_t config = {
        .dev_addr_length = I2C_ADDR_BIT_LEN_7,
        .device_address = address,
        .scl_speed_hz = 100000,
    };
    i2c_master_dev_handle_t device;
    ESP_ERROR_CHECK(i2c_master_bus_add_device(bus, &config, &device));
    return device;
}

static void print_bytes(const uint8_t *bytes, size_t n) {
    for (size_t i = 0; i < n; i++) {
        printf("%s%02x", i ? " " : "", bytes[i]);
    }
}

void app_main(void) {
    const i2c_master_bus_config_t config = {
        .i2c_port = -1,
        .sda_io_num = SDA,
        .scl_io_num = SCL,
        .clk_source = I2C_CLK_SRC_DEFAULT,
        .glitch_ignore_cnt = 7,
        .flags.enable_internal_pullup = true,
    };
    i2c_master_bus_handle_t bus;
    ESP_ERROR_CHECK(i2c_new_master_bus(&config, &bus));
    printf("i2c_devices: SDA GPIO%d SCL GPIO%d\n", SDA, SCL);
    i2c_master_dev_handle_t expander = add(bus, 0x20);
    i2c_master_dev_handle_t eeprom = add(bus, 0x50);
    i2c_master_dev_handle_t regs = add(bus, 0x68);
    i2c_master_dev_handle_t nobody = add(bus, 0x33);

    const uint8_t port = 0x5a;
    esp_err_t err = i2c_master_transmit(expander, &port, 1, TIMEOUT_MS);
    printf("expander 0x20: write %02x: %s\n", port, esp_err_to_name(err));

    const uint8_t at[2] = {0x01, 0x00};
    uint8_t got[4] = {0};
    err = i2c_master_transmit_receive(eeprom, at, sizeof at, got, sizeof got, TIMEOUT_MS);
    printf("eeprom 0x50: read 0x0100: ");
    print_bytes(got, sizeof got);
    printf(": %s\n", esp_err_to_name(err));

    const uint8_t write[3] = {0x10, 0xaa, 0xbb};
    err = i2c_master_transmit(regs, write, sizeof write, TIMEOUT_MS);
    printf("regs 0x68: write 0x10: ");
    print_bytes(write + 1, 2);
    printf(": %s\n", esp_err_to_name(err));

    uint8_t none = 0;
    err = i2c_master_receive(nobody, &none, 1, TIMEOUT_MS);
    printf("nobody 0x33: read: %s\n", esp_err_to_name(err));
    fflush(stdout);

    int printed = -1;
    for (;;) {
        const uint8_t command = 0x00;
        uint8_t value = 0;
        err = i2c_master_transmit_receive(regs, &command, 1, &value, 1, TIMEOUT_MS);
        if (err != ESP_OK) {
            printf("regs 0x68: read 0x00: %s\n", esp_err_to_name(err));
        } else if (value != printed) {
            printf("regs 0x68: 0x00 = %02x\n", value);
            const uint8_t ack[2] = {0x01, (uint8_t)(value + 1)};
            ESP_ERROR_CHECK(i2c_master_transmit(regs, ack, sizeof ack, TIMEOUT_MS));
            printed = value;
        }
        fflush(stdout);
        vTaskDelay(pdMS_TO_TICKS(20));
    }
}
