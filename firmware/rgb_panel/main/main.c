/* rgb_panel: an RGB (DPI) panel on the ESP32-S3's LCD_CAM, driven by ESP-IDF's esp_lcd RGB
 * driver, a validation image of esp32tl (issues #379 and #390). The panel is RGB565 on a 16-bit
 * data bus, refreshed continuously from one of two frame buffers. Its size, pixel clock, VSYNC
 * timings and bounce buffers are Kconfig options (main/Kconfig.projbuild), whose defaults make
 * the rgb_panel image: 160 x 120 pixels at 2 MHz, frame buffers in internal RAM. rgb_panel_psram
 * has them in PSRAM (CONFIG_RGB_PANEL_FB_IN_PSRAM); rgb_panel_bounce is an 800 x 480 panel at
 * 16 MHz with its frame buffers in PSRAM and 10-line bounce buffers in internal RAM.
 *
 * Before the panel starts, the first frame buffer is filled with four quadrants: red (f800) at the
 * top left, green (07e0) at the top right, blue (001f) at the bottom left and white (ffff) at the
 * bottom right. It then prints
 *
 *   rgb_panel: 160x120 quadrants
 *
 * with ", frame buffers in PSRAM" and ", 10-line bounce buffers" after it when it has them, and
 * starts a console REPL, prompt "rgb_panel>", with two commands.
 *
 * `fill RGB565`, four hex digits, fills the frame buffer the panel does not show with that colour
 * and has the driver switch to it at the end of the frame under way, so that no frame shows half
 * of each; it waits for two VSYNCs, by which the panel shows the new buffer and the old one is
 * free for the next fill, then prints
 *
 *   rgb_panel: fill 001f: ESP_OK
 *
 * with esp_err_to_name of esp_lcd_panel_draw_bitmap.
 *
 * `vsync N` times N frames: from the next VSYNC to the Nth after it, by esp_timer_get_time taken
 * in the VSYNC interrupt, and prints the mean period beside the one the panel's timings give,
 *
 *   rgb_panel: vsync 20 frames, 11714 us a frame, expected 11700 us
 *
 * The pins are none of the devkit profile's routes, the strapping pins, the flash's, the octal
 * PSRAM's or the console's. */
#include <stdbool.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>

#include "esp_cache.h"
#include "esp_console.h"
#include "esp_err.h"
#include "esp_lcd_panel_ops.h"
#include "esp_lcd_panel_rgb.h"
#include "esp_timer.h"
#include "freertos/FreeRTOS.h"
#include "freertos/semphr.h"
#include "sdkconfig.h"

#define WIDTH CONFIG_RGB_PANEL_WIDTH
#define HEIGHT CONFIG_RGB_PANEL_HEIGHT
#define PCLK_HZ CONFIG_RGB_PANEL_PCLK_HZ
#define HSYNC_PULSE 4
#define HSYNC_PORCH 8
#define VSYNC_PULSE CONFIG_RGB_PANEL_VSYNC_PULSE
#define VSYNC_PORCH CONFIG_RGB_PANEL_VSYNC_PORCH
#define BOUNCE_LINES CONFIG_RGB_PANEL_BOUNCE_LINES
// The clocks of a line and the lines of a frame, blanking included, as the LCD_CAM counts them.
#define LINE_CLOCKS (HSYNC_PULSE + HSYNC_PORCH + WIDTH + HSYNC_PORCH)
#define FRAME_LINES (VSYNC_PULSE + VSYNC_PORCH + HEIGHT + VSYNC_PORCH)
// The frame's period the timings give, in microseconds, rounded to the nearest.
#define EXPECTED_US \
    ((uint32_t)(((uint64_t)LINE_CLOCKS * FRAME_LINES * 1000000 + PCLK_HZ / 2) / PCLK_HZ))

// ESP-IDF v5.3.6 wants the frame buffer to be an even number of bounce buffers, v5.5.5 any number.
#if BOUNCE_LINES > 0 && HEIGHT % (2 * BOUNCE_LINES) != 0
#error "CONFIG_RGB_PANEL_HEIGHT must be an even multiple of CONFIG_RGB_PANEL_BOUNCE_LINES"
#endif

static esp_lcd_panel_handle_t panel;
static uint16_t *buffers[2];
// The frame buffer the panel shows.
static int shown;
// Given at every VSYNC, the end of a frame.
static SemaphoreHandle_t vsync;
// The VSYNCs so far and esp_timer_get_time at the last, both set in the interrupt.
static uint32_t vsyncs;
static int64_t vsync_at;
static portMUX_TYPE vsync_lock = portMUX_INITIALIZER_UNLOCKED;

static bool on_vsync(esp_lcd_panel_handle_t handle, const esp_lcd_rgb_panel_event_data_t *edata,
                     void *user_ctx) {
    int64_t now = esp_timer_get_time();
    portENTER_CRITICAL_ISR(&vsync_lock);
    vsyncs++;
    vsync_at = now;
    portEXIT_CRITICAL_ISR(&vsync_lock);
    BaseType_t woken = pdFALSE;
    xSemaphoreGiveFromISR(vsync, &woken);
    return woken == pdTRUE;
}

// How long a task waits for one VSYNC: ten frames of the panel's timings, at least 100 ms.
static TickType_t frame_timeout(void) {
    uint32_t ms = EXPECTED_US / 100;
    return pdMS_TO_TICKS(ms < 100 ? 100 : ms);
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
            if (xSemaphoreTake(vsync, frame_timeout()) != pdTRUE) {
                err = ESP_ERR_TIMEOUT;
            }
        }
    }
    printf("rgb_panel: fill %04lx: %s\n", colour, esp_err_to_name(err));
    fflush(stdout);
    return 0;
}

static void last_vsync(uint32_t *count, int64_t *at) {
    taskENTER_CRITICAL(&vsync_lock);
    *count = vsyncs;
    *at = vsync_at;
    taskEXIT_CRITICAL(&vsync_lock);
}

static int vsync_command(int argc, char **argv) {
    char *end = NULL;
    unsigned long n = argc == 2 ? strtoul(argv[1], &end, 10) : 0;
    if (end == NULL || end == argv[1] || *end != '\0' || n == 0 || n > 1000) {
        printf("rgb_panel: vsync takes a number of frames, 1 to 1000\n");
        return 1;
    }
    uint32_t first = 0, last = 0;
    int64_t from = 0, to = 0;
    // The next VSYNC starts the measure, the Nth after it ends it. The interrupt's count, not the
    // semaphore's gives, says how many came: the task may sleep through one.
    xSemaphoreTake(vsync, 0);
    for (bool started = false; !started || last - first < n; started = true) {
        if (xSemaphoreTake(vsync, frame_timeout()) != pdTRUE) {
            printf("rgb_panel: vsync: no VSYNC in %lu ms\n",
                   (unsigned long)pdTICKS_TO_MS(frame_timeout()));
            return 1;
        }
        last_vsync(&last, &to);
        if (!started) {
            first = last;
            from = to;
        }
    }
    uint32_t frames = last - first;
    printf("rgb_panel: vsync %lu frames, %lld us a frame, expected %lu us\n",
           (unsigned long)frames, (long long)((to - from + frames / 2) / frames),
           (unsigned long)EXPECTED_US);
    fflush(stdout);
    return 0;
}

void app_main(void) {
    const esp_lcd_rgb_panel_config_t config = {
        .clk_src = LCD_CLK_SRC_DEFAULT,
        .timings =
            {
                .pclk_hz = PCLK_HZ,
                .h_res = WIDTH,
                .v_res = HEIGHT,
                .hsync_pulse_width = HSYNC_PULSE,
                .hsync_back_porch = HSYNC_PORCH,
                .hsync_front_porch = HSYNC_PORCH,
                .vsync_pulse_width = VSYNC_PULSE,
                .vsync_back_porch = VSYNC_PORCH,
                .vsync_front_porch = VSYNC_PORCH,
            },
        .data_width = 16,
        .bits_per_pixel = 16,
        .num_fbs = 2,
        .bounce_buffer_size_px = BOUNCE_LINES * WIDTH,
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
    printf("rgb_panel: %dx%d quadrants%s", WIDTH, HEIGHT,
#ifdef CONFIG_RGB_PANEL_FB_IN_PSRAM
           ", frame buffers in PSRAM"
#else
           ""
#endif
    );
    if (BOUNCE_LINES > 0) {
        printf(", %d-line bounce buffers", BOUNCE_LINES);
    }
    printf("\n");
    fflush(stdout);

    esp_console_repl_t *repl = NULL;
    esp_console_repl_config_t repl_config = ESP_CONSOLE_REPL_CONFIG_DEFAULT();
    esp_console_dev_uart_config_t uart = ESP_CONSOLE_DEV_UART_CONFIG_DEFAULT();
    repl_config.prompt = "rgb_panel>";
    ESP_ERROR_CHECK(esp_console_new_repl_uart(&uart, &repl_config, &repl));
    const esp_console_cmd_t commands[] = {
        {
            .command = "fill",
            .help = "fill the screen with an RGB565 colour, four hex digits",
            .func = fill_command,
        },
        {
            .command = "vsync",
            .help = "time N frames by their VSYNCs and print the mean period",
            .func = vsync_command,
        },
    };
    for (size_t i = 0; i < sizeof commands / sizeof commands[0]; i++) {
        ESP_ERROR_CHECK(esp_console_cmd_register(&commands[i]));
    }
    ESP_ERROR_CHECK(esp_console_start_repl(repl));
}
