/* What else a firmware does while its SD card is slow (#431). It reads a scenario's name from the
 * console, runs it and prints what it saw as `SDPOLL ...` lines, all times from esp_timer:
 *
 *   tasks    a task of higher priority on this core and one on the other each wake every 5 ms, and an
 *            esp_timer calls back every 700 us, while ESP-IDF's sdspi driver reads slow blocks
 *   uart     a task echoes every byte of UART1 (UART_TX and UART_RX, 9600 baud) while the driver reads
 *   hci      a task sends the Bluetooth controller a command every 5 ms through VHCI while it reads
 *   busy     a task on the other core computes without a pause while the driver reads
 *   loop N   no driver: a loop polls the card once a turn and does N units of other work in between
 *
 * The blocks from SLOW on are the ones the test makes slow. The pins are those of ESP-IDF's sdspi
 * example on each chip. On the ESP32-C3 and the ESP32-C6, which have one core, `tasks` runs nothing on
 * another and there is no `busy`. */
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include "driver/sdspi_host.h"
#include "driver/spi_master.h"
#include "driver/uart.h"
#include "esp_attr.h"
#include "esp_bt.h"
#include "esp_check.h"
#include "esp_timer.h"
#include "freertos/FreeRTOS.h"
#include "freertos/semphr.h"
#include "freertos/task.h"
#include "nvs_flash.h"
#include "sdmmc_cmd.h"

#define SLOW 1000
#define READS 4
#define PERIOD_MS 5
#define CALLBACK_US 700

#if CONFIG_IDF_TARGET_ESP32
#define PIN_CLK 14
#define PIN_MOSI 15
#define PIN_MISO 2
#define PIN_CS 13
#define UART_TX 4
#define UART_RX 5
#elif CONFIG_IDF_TARGET_ESP32S3
#define PIN_CLK 2
#define PIN_MOSI 4
#define PIN_MISO 5
#define PIN_CS 8
#define UART_TX 17
#define UART_RX 18
#else /* the ESP32-C3 and the ESP32-C6 */
#define PIN_CLK 5
#define PIN_MOSI 4
#define PIN_MISO 6
#define PIN_CS 1
#define UART_TX 2
#define UART_RX 3
#endif
#define TWO_CORES (portNUM_PROCESSORS > 1)

#if CONFIG_IDF_TARGET_ESP32
#define BT_MODE ESP_BT_MODE_BTDM
#else
#define BT_MODE ESP_BT_MODE_BLE
#endif

static sdmmc_card_t card;
static sdspi_dev_handle_t slot;
static volatile bool reading;

/* How far a periodic event strays from its first one's grid, and how long it was away at most. */
typedef struct {
    int64_t first, last, late, early, gap;
    unsigned n;
} grid_t;

static void IRAM_ATTR grid_mark(grid_t *g, int64_t period) {
    int64_t now = esp_timer_get_time();
    if (g->n == 0) {
        g->first = now;
    } else {
        int64_t off = now - (g->first + g->n * period);
        if (off > g->late) g->late = off;
        if (-off > g->early) g->early = -off;
        if (now - g->last > g->gap) g->gap = now - g->last;
    }
    g->last = now;
    g->n++;
}

static void grid_print(const char *name, const grid_t *g) {
    printf("SDPOLL %s n=%u late=%lld early=%lld gap=%lld\n", name, g->n, g->late, g->early, g->gap);
}

/* The slow reads, by the driver; how long they took. */
static void read_slowly(void) {
    static DMA_ATTR uint8_t block[512];
    reading = true;
    int64_t start = esp_timer_get_time();
    for (int i = 0; i < READS; i++) {
        ESP_ERROR_CHECK(sdmmc_read_sectors(&card, block, SLOW + i, 1));
    }
    int64_t took = esp_timer_get_time() - start;
    reading = false;
    printf("SDPOLL read n=%d took=%lld\n", READS, took);
}

static void ticker(void *arg) {
    grid_t *g = arg;
    TickType_t wake = xTaskGetTickCount();
    for (;;) {
        vTaskDelayUntil(&wake, pdMS_TO_TICKS(PERIOD_MS));
        if (reading) grid_mark(g, PERIOD_MS * 1000);
    }
}

static void callback(void *arg) {
    if (reading) grid_mark(arg, CALLBACK_US);
}

static void run_tasks(void) {
    static grid_t same, other, timer;
    xTaskCreatePinnedToCore(ticker, "same", 3072, &same, 5, NULL, 0);
    if (TWO_CORES) xTaskCreatePinnedToCore(ticker, "other", 3072, &other, 5, NULL, 1);
    esp_timer_handle_t handle;
    esp_timer_create_args_t args = {.callback = callback, .arg = &timer, .name = "sd_poll"};
    ESP_ERROR_CHECK(esp_timer_create(&args, &handle));
    ESP_ERROR_CHECK(esp_timer_start_periodic(handle, CALLBACK_US));
    vTaskDelay(pdMS_TO_TICKS(20));
    read_slowly();
    esp_timer_stop(handle);
    grid_print("same_core", &same);
    if (TWO_CORES) grid_print("other_core", &other);
    grid_print("esp_timer", &timer);
}

static void echo(void *arg) {
    uint8_t byte;
    for (;;) {
        if (uart_read_bytes(UART_NUM_1, &byte, 1, portMAX_DELAY) == 1) {
            uart_write_bytes(UART_NUM_1, &byte, 1);
        }
    }
}

static void run_uart(void) {
    uart_config_t config = {
        .baud_rate = 9600,
        .data_bits = UART_DATA_8_BITS,
        .parity = UART_PARITY_DISABLE,
        .stop_bits = UART_STOP_BITS_1,
        .source_clk = UART_SCLK_DEFAULT,
    };
    ESP_ERROR_CHECK(uart_driver_install(UART_NUM_1, 256, 0, 0, NULL, 0));
    ESP_ERROR_CHECK(uart_param_config(UART_NUM_1, &config));
    ESP_ERROR_CHECK(uart_set_pin(UART_NUM_1, UART_TX, UART_RX, UART_PIN_NO_CHANGE, UART_PIN_NO_CHANGE));
    /* else the interrupt waits for a pause of 10 characters, longer than the test's */
    ESP_ERROR_CHECK(uart_set_rx_full_threshold(UART_NUM_1, 1));
    xTaskCreatePinnedToCore(echo, "echo", 3072, NULL, 5, NULL, 0);
    vTaskDelay(pdMS_TO_TICKS(20));
    printf("SDPOLL reading\n");
    read_slowly();
}

static SemaphoreHandle_t answered;
static int64_t answered_at;

static void hci_sendable(void) {}
static int hci_received(uint8_t *data, uint16_t len) {
    answered_at = esp_timer_get_time();
    xSemaphoreGive(answered);
    return 0;
}

static void hci(void *arg) {
    int64_t *trip = arg; /* number, shortest, longest, sum */
    /* in RAM: esp32sim's VHCI hooks refuse a packet in the flash */
    static uint8_t read_local_version[] = {0x01, 0x01, 0x10, 0x00};
    TickType_t wake = xTaskGetTickCount();
    for (;;) {
        vTaskDelayUntil(&wake, pdMS_TO_TICKS(PERIOD_MS));
        if (!reading) continue;
        while (!esp_vhci_host_check_send_available()) vTaskDelay(1);
        int64_t sent = esp_timer_get_time();
        esp_vhci_host_send_packet(read_local_version, sizeof(read_local_version));
        xSemaphoreTake(answered, portMAX_DELAY);
        int64_t took = answered_at - sent;
        if (trip[0] == 0 || took < trip[1]) trip[1] = took;
        if (took > trip[2]) trip[2] = took;
        trip[3] += took;
        trip[0]++;
    }
}

static void run_hci(void) {
    static const esp_vhci_host_callback_t callbacks = {hci_sendable, hci_received};
    static int64_t trip[4];
    ESP_ERROR_CHECK(nvs_flash_init());
    esp_bt_controller_config_t config = BT_CONTROLLER_INIT_CONFIG_DEFAULT();
    ESP_ERROR_CHECK(esp_bt_controller_init(&config));
    ESP_ERROR_CHECK(esp_bt_controller_enable(BT_MODE));
    answered = xSemaphoreCreateBinary();
    ESP_ERROR_CHECK(esp_vhci_host_register_callback(&callbacks));
    xTaskCreatePinnedToCore(hci, "hci", 3072, trip, 5, NULL, 0);
    vTaskDelay(pdMS_TO_TICKS(20));
    read_slowly();
    printf("SDPOLL hci n=%lld min=%lld max=%lld mean=%lld\n", trip[0], trip[1], trip[2],
           trip[0] ? trip[3] / trip[0] : 0);
}

static uint32_t work(uint32_t x, int units) {
    for (int i = 0; i < units * 16; i++) {
        x ^= x << 13;
        x ^= x >> 17;
        x ^= x << 5;
    }
    return x;
}

static volatile uint32_t sink;

static void busy(void *arg) {
    unsigned *done = arg;
    uint32_t x = 1;
    for (;;) {
        x = work(x, 1);
        sink = x;
        if (reading) ++*done;
    }
}

static void run_busy(void) {
    static unsigned done;
    /* above the idle task, which would sleep in its share of the core; the run is shorter than the
     * watchdog's 5 s */
    xTaskCreatePinnedToCore(busy, "busy", 3072, &done, 1, NULL, 1);
    vTaskDelay(pdMS_TO_TICKS(20));
    read_slowly();
    printf("SDPOLL busy units=%u\n", done);
}

static uint8_t crc7(const uint8_t *data, int len) {
    uint8_t crc = 0;
    for (int i = 0; i < len; i++) {
        crc ^= data[i];
        for (int bit = 0; bit < 8; bit++) crc = crc & 0x80 ? (crc << 1) ^ (0x09 << 1) : crc << 1;
    }
    return crc | 1;
}

/* A driver that never blocks: CMD17, then one look at the card per turn of the loop. */
static void run_loop(int units) {
    ESP_ERROR_CHECK(sdspi_host_remove_device(slot));
    spi_device_interface_config_t config = {
        .clock_speed_hz = 20 * 1000 * 1000,
        .spics_io_num = PIN_CS,
        .queue_size = 1,
    };
    spi_device_handle_t dev;
    ESP_ERROR_CHECK(spi_bus_add_device(SPI2_HOST, &config, &dev));
    ESP_ERROR_CHECK(spi_device_acquire_bus(dev, portMAX_DELAY));
    static DMA_ATTR uint8_t tx[16], rx[16];
    uint32_t x = 1;
    int64_t start = esp_timer_get_time();
    x = work(x, 1000);
    int64_t unit_ns = esp_timer_get_time() - start; /* of 1000 units, in us: ns each */
    memset(tx, 0xff, sizeof(tx));
    uint8_t command[6] = {0x40 | 17, 0, 0, SLOW >> 8, SLOW & 0xff};
    command[5] = crc7(command, 5); /* the driver has turned the card's CRC check on */
    memcpy(tx, command, sizeof(command));
    spi_transaction_t t = {
        .flags = SPI_TRANS_CS_KEEP_ACTIVE, .length = 9 * 8, .tx_buffer = tx, .rx_buffer = rx};
    ESP_ERROR_CHECK(spi_device_polling_transmit(dev, &t));
    memset(tx, 0xff, sizeof(tx));
    t.length = t.rxlength = 8 * 8; /* the driver has set rxlength to the first one's */
    unsigned turns = 0;
    int64_t longest = 0, last = esp_timer_get_time();
    start = last;
    bool found = false;
    while (!found) {
        ESP_ERROR_CHECK(spi_device_polling_transmit(dev, &t));
        for (int i = 0; i < 8; i++) found |= rx[i] == 0xfe;
        x = work(x, units);
        turns++;
        int64_t now = esp_timer_get_time();
        if (now - last > longest) longest = now - last;
        last = now;
    }
    sink = x;
    printf("SDPOLL loop units=%d unit_ns=%lld turns=%u took=%lld longest=%lld\n", units, unit_ns,
           turns, last - start, longest);
}

void app_main(void) {
    spi_bus_config_t bus = {
        .mosi_io_num = PIN_MOSI,
        .miso_io_num = PIN_MISO,
        .sclk_io_num = PIN_CLK,
        .quadwp_io_num = -1,
        .quadhd_io_num = -1,
        .max_transfer_sz = 4000,
    };
    ESP_ERROR_CHECK(spi_bus_initialize(SPI2_HOST, &bus, SDSPI_DEFAULT_DMA));
    ESP_ERROR_CHECK(sdspi_host_init());
    sdspi_device_config_t device = SDSPI_DEVICE_CONFIG_DEFAULT();
    device.gpio_cs = PIN_CS;
    device.host_id = SPI2_HOST;
    ESP_ERROR_CHECK(sdspi_host_init_device(&device, &slot));
    sdmmc_host_t host = SDSPI_HOST_DEFAULT();
    host.slot = slot;
    ESP_ERROR_CHECK(sdmmc_card_init(&host, &card));

    char line[32];
    size_t len = 0;
    printf("SDPOLL ready\n");
    while (len < sizeof(line) - 1) {
        int c = getchar();
        if (c == EOF) {
            vTaskDelay(1);
        } else if (c == '\n' || c == '\r') {
            break;
        } else {
            line[len++] = c;
        }
    }
    line[len] = 0;
    if (strcmp(line, "tasks") == 0) run_tasks();
    else if (strcmp(line, "uart") == 0) run_uart();
    else if (strcmp(line, "hci") == 0) run_hci();
    else if (TWO_CORES && strcmp(line, "busy") == 0) run_busy();
    else if (strncmp(line, "loop ", 5) == 0) run_loop(atoi(line + 5));
    else printf("SDPOLL what is %s?\n", line);
    printf("SDPOLL done\n");
    fflush(stdout);
    for (;;) vTaskDelay(portMAX_DELAY);
}
