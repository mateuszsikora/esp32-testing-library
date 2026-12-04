/* rgb_panel: an RGB (DPI) panel on the ESP32-S3's LCD_CAM, driven by ESP-IDF's esp_lcd RGB
 * driver, a validation image of esp32tl (issue #379). The panel is 160 x 120 pixels, RGB565 on a
 * 16-bit data bus, refreshed continuously from one of two frame buffers, in internal RAM, or in
 * PSRAM with CONFIG_RGB_PANEL_FB_IN_PSRAM (the rgb_panel_psram image).
 *
 * Before the panel starts, the first frame buffer is filled with four quadrants: red (f800) at the
 * top left, green (07e0) at the top right, blue (001f) at the bottom left and white (ffff) at the
 * bottom right. It then prints
 *
 *   rgb_panel: 160x120 quadrants
 *
 * and starts a console REPL, prompt "rgb_panel>", with one command: `fill RGB565`, four hex
 * digits, fills the frame buffer the panel does not show with that colour and has the driver
 * switch to it at the end of the frame under way, so that no frame shows half of each; it waits
 * for two VSYNCs, by which the panel shows the new buffer and the old one is free for the next
 * fill, then prints
 *
 *   rgb_panel: fill 001f: ESP_OK
 *
 * with esp_err_to_name of esp_lcd_panel_draw_bitmap. The pins are none of the devkit profile's
 * routes, the strapping pins, the flash's, the octal PSRAM's or the console's. */
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>

#include "esp_cache.h"
#include "esp_console.h"
#include "esp_err.h"
#include "esp_lcd_panel_ops.h"
#include "esp_lcd_panel_rgb.h"
#include "freertos/FreeRTOS.h"
#include "freertos/semphr.h"
#include "sdkconfig.h"

#define WIDTH 160
#define HEIGHT 120

static esp_lcd_panel_handle_t panel;
static uint16_t *buffers[2];
// The frame buffer the panel shows.
static int shown;
// Given at every VSYNC, the end of a frame.
static SemaphoreHandle_t vsync;

static bool on_vsync(esp_lcd_panel_handle_t handle, const esp_lcd_rgb_panel_event_data_t *edata,
                     void *user_ctx) {
    BaseType_t woken = pdFALSE;
    xSemaphoreGiveFromISR(vsync, &woken);
    return woken == pdTRUE;
}

static void fill(uint16_t *buffer, uint16_t colour) {
    for (int i = 0; i < WIDTH * HEIGHT; i++) {
        buffer[i] = colour;
    }
}

static void quadrants(uint16_t *buffer) {
    static const uint16_t colours[2][2] = {{0xf800, 0x07e0}, {0x001f, 0xffff}};
    for (int y = 0; y < HEIGHT; y++) {
        for (int x = 0; x < WIDTH; x++) {
            buffer[y * WIDTH + x] = colours[y >= HEIGHT / 2][x >= WIDTH / 2];
        }
    }
}

static int fill_command(int argc, char **argv) {
    char *end = NULL;
    unsigned long colour = argc == 2 ? strtoul(argv[1], &end, 16) : 0x10000;
    // end == argv[1]: no digit at all, as in `fill ""`
    if (end == NULL || end == argv[1] || *end != '\0' || colour > 0xffff) {
        printf("rgb_panel: fill takes an RGB565 colour, four hex digits\n");
        return 1;
    }
    int back = !shown;
    fill(buffers[back], (uint16_t)colour);
    // A frame buffer of the panel's own: the driver links it in after the frame under way.
    esp_err_t err = esp_lcd_panel_draw_bitmap(panel, 0, 0, WIDTH, HEIGHT, buffers[back]);
    if (err == ESP_OK) {
        shown = back;
        // The end of the frame under way switches the buffer; the end of the next one leaves the
        // old buffer to no DMA prefetch, so the next fill may write it.
        xSemaphoreTake(vsync, 0);
        for (int i = 0; i < 2; i++) {
            if (xSemaphoreTake(vsync, pdMS_TO_TICKS(100)) != pdTRUE) {
                err = ESP_ERR_TIMEOUT;
            }
        }
    }
    printf("rgb_panel: fill %04lx: %s\n", colour, esp_err_to_name(err));
    fflush(stdout);
    return 0;
}

void app_main(void) {
    const esp_lcd_rgb_panel_config_t config = {
        .clk_src = LCD_CLK_SRC_DEFAULT,
        .timings =
            {
                .pclk_hz = 2 * 1000 * 1000,
                .h_res = WIDTH,
                .v_res = HEIGHT,
                .hsync_pulse_width = 4,
                .hsync_back_porch = 8,
                .hsync_front_porch = 8,
                .vsync_pulse_width = 2,
                .vsync_back_porch = 4,
                .vsync_front_porch = 4,
            },
        .data_width = 16,
        .bits_per_pixel = 16,
        .num_fbs = 2,
        .hsync_gpio_num = 47,
        .vsync_gpio_num = 48,
        .de_gpio_num = -1,
        .pclk_gpio_num = 21,
        .disp_gpio_num = -1,
        .data_gpio_nums = {1, 2, 10, 11, 12, 13, 14, 15, 16, 17, 18, 38, 39, 40, 41, 42},
#ifdef CONFIG_RGB_PANEL_FB_IN_PSRAM
        .flags.fb_in_psram = 1,
#endif
    };
    ESP_ERROR_CHECK(esp_lcd_new_rgb_panel(&config, &panel));
    void *first, *second;
    ESP_ERROR_CHECK(esp_lcd_rgb_panel_get_frame_buffer(panel, 2, &first, &second));
    buffers[0] = first;
    buffers[1] = second;
    // the first frame the panel takes already holds them
    quadrants(buffers[0]);
#ifdef CONFIG_RGB_PANEL_FB_IN_PSRAM
    // the GDMA reads PSRAM, not the data cache the CPU wrote through
    ESP_ERROR_CHECK(esp_cache_msync(buffers[0], WIDTH * HEIGHT * 2,
                                    ESP_CACHE_MSYNC_FLAG_DIR_C2M | ESP_CACHE_MSYNC_FLAG_UNALIGNED));
#endif
    vsync = xSemaphoreCreateBinary();
    const esp_lcd_rgb_panel_event_callbacks_t callbacks = {.on_vsync = on_vsync};
    ESP_ERROR_CHECK(esp_lcd_rgb_panel_register_event_callbacks(panel, &callbacks, NULL));
    ESP_ERROR_CHECK(esp_lcd_panel_reset(panel));
    ESP_ERROR_CHECK(esp_lcd_panel_init(panel));
    printf("rgb_panel: %dx%d quadrants%s\n", WIDTH, HEIGHT,
#ifdef CONFIG_RGB_PANEL_FB_IN_PSRAM
           ", frame buffers in PSRAM"
#else
           ""
#endif
    );
    fflush(stdout);

    esp_console_repl_t *repl = NULL;
    esp_console_repl_config_t repl_config = ESP_CONSOLE_REPL_CONFIG_DEFAULT();
    esp_console_dev_uart_config_t uart = ESP_CONSOLE_DEV_UART_CONFIG_DEFAULT();
    repl_config.prompt = "rgb_panel>";
    ESP_ERROR_CHECK(esp_console_new_repl_uart(&uart, &repl_config, &repl));
    const esp_console_cmd_t command = {
        .command = "fill",
        .help = "fill the screen with an RGB565 colour, four hex digits",
        .func = fill_command,
    };
    ESP_ERROR_CHECK(esp_console_cmd_register(&command));
    ESP_ERROR_CHECK(esp_console_start_repl(repl));
}
