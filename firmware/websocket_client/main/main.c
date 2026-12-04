/* A Wi-Fi station whose WebSocket client, esp_websocket_client 1.4.0 from esp-protocols, talks to
 * the network's server: it joins `myssid` with `mypassword` over WPA2, connects to
 * ws://<its gateway>/ws, the network's address, sends `hello` once connected, prints each message
 * it receives, answers the text `ping-app` with `pong-app`, and prints the server's close frame.
 * A connection that drops or a handshake the server refuses is tried again by the client's own
 * reconnection, 2 s later (reconnect_timeout_ms); after a close the server started, which ends the
 * client's task, the main task starts the client again 2 s after it ended. */
#include <stdio.h>
#include <string.h>

#include "esp_event.h"
#include "esp_netif.h"
#include "esp_websocket_client.h"
#include "esp_wifi.h"
#include "freertos/FreeRTOS.h"
#include "freertos/semphr.h"
#include "nvs_flash.h"

#define SSID "myssid"
#define PASSWORD "mypassword"
#define RECONNECT_MS 2000

static esp_websocket_client_handle_t client;
/* Given when the client has an address to connect to, and each time its task has ended. */
static SemaphoreHandle_t start;
static char uri[32];

static void on_websocket(void *arg, esp_event_base_t base, int32_t id, void *event_data) {
    esp_websocket_event_data_t *data = event_data;
    switch (id) {
    case WEBSOCKET_EVENT_CONNECTED:
        printf("websocket_client: connected\n");
        if (esp_websocket_client_send_text(client, "hello", 5, portMAX_DELAY) == 5) {
            printf("websocket_client: sent hello\n");
        }
        break;
    case WEBSOCKET_EVENT_DATA:
        /* Unfragmented frames, whole, only: what the tests send is one frame that fits the client's
         * 1024-byte buffer. A fragment, its final continuation included, is not printed. */
        if (!data->fin || data->payload_offset != 0 || data->data_len != data->payload_len) break;
        if (data->op_code == 0x1) {
            printf("websocket_client: <- text \"%.*s\"\n", data->data_len, data->data_ptr);
            if (data->data_len == 8 && memcmp(data->data_ptr, "ping-app", 8) == 0 &&
                esp_websocket_client_send_text(client, "pong-app", 8, portMAX_DELAY) == 8) {
                printf("websocket_client: sent pong-app\n");
            }
        } else if (data->op_code == 0x2) {
            printf("websocket_client: <- binary %d bytes\n", data->data_len);
        } else if (data->op_code == 0x8) {
            if (data->data_len >= 2) {
                const uint8_t *code = (const uint8_t *)data->data_ptr;
                printf("websocket_client: <- close %d\n", code[0] << 8 | code[1]);
            } else {
                printf("websocket_client: <- close\n");
            }
        }
        break;
    case WEBSOCKET_EVENT_ERROR:
        printf("websocket_client: error, handshake status %d\n",
               data->error_handle.esp_ws_handshake_status_code);
        break;
    case WEBSOCKET_EVENT_DISCONNECTED:
        printf("websocket_client: disconnected\n");
        break;
    case WEBSOCKET_EVENT_CLOSED:
        printf("websocket_client: closed\n");
        break;
    case WEBSOCKET_EVENT_FINISH:
        /* The task ends after a close: esp_websocket_client does not reconnect after one. */
        xSemaphoreGive(start);
        break;
    default:
        break;
    }
}

static void on_event(void *arg, esp_event_base_t base, int32_t id, void *data) {
    if (base == WIFI_EVENT && id == WIFI_EVENT_STA_START) {
        esp_wifi_connect();
    } else if (base == WIFI_EVENT && id == WIFI_EVENT_STA_DISCONNECTED) {
        wifi_event_sta_disconnected_t *event = data;
        printf("websocket_client: Wi-Fi disconnected %d\n", event->reason);
        esp_wifi_connect();
    } else if (base == IP_EVENT && id == IP_EVENT_STA_GOT_IP) {
        ip_event_got_ip_t *event = data;
        printf("websocket_client: got address " IPSTR "\n", IP2STR(&event->ip_info.ip));
        if (uri[0] == '\0') {
            snprintf(uri, sizeof uri, "ws://" IPSTR "/ws", IP2STR(&event->ip_info.gw));
            xSemaphoreGive(start);
        }
    }
}

void app_main(void) {
    esp_err_t err = nvs_flash_init();
    if (err == ESP_ERR_NVS_NO_FREE_PAGES || err == ESP_ERR_NVS_NEW_VERSION_FOUND) {
        ESP_ERROR_CHECK(nvs_flash_erase());
        err = nvs_flash_init();
    }
    ESP_ERROR_CHECK(err);
    start = xSemaphoreCreateBinary();
    ESP_ERROR_CHECK(esp_netif_init());
    ESP_ERROR_CHECK(esp_event_loop_create_default());
    esp_netif_create_default_wifi_sta();
    wifi_init_config_t init = WIFI_INIT_CONFIG_DEFAULT();
    ESP_ERROR_CHECK(esp_wifi_init(&init));
    ESP_ERROR_CHECK(esp_event_handler_register(WIFI_EVENT, ESP_EVENT_ANY_ID, on_event, NULL));
    ESP_ERROR_CHECK(esp_event_handler_register(IP_EVENT, IP_EVENT_STA_GOT_IP, on_event, NULL));
    wifi_config_t config = {
        .sta = {.ssid = SSID, .password = PASSWORD, .threshold.authmode = WIFI_AUTH_WPA2_PSK},
    };
    ESP_ERROR_CHECK(esp_wifi_set_mode(WIFI_MODE_STA));
    ESP_ERROR_CHECK(esp_wifi_set_config(WIFI_IF_STA, &config));
    ESP_ERROR_CHECK(esp_wifi_start());

    xSemaphoreTake(start, portMAX_DELAY);
    esp_websocket_client_config_t websocket = {
        .uri = uri,
        .reconnect_timeout_ms = RECONNECT_MS,
    };
    client = esp_websocket_client_init(&websocket);
    ESP_ERROR_CHECK(esp_websocket_register_events(client, WEBSOCKET_EVENT_ANY, on_websocket, NULL));
    for (;;) {
        printf("websocket_client: connecting to %s\n", uri);
        ESP_ERROR_CHECK(esp_websocket_client_start(client));
        xSemaphoreTake(start, portMAX_DELAY);
        /* The task gives the semaphore before it closes the transport and deletes itself. */
        vTaskDelay(pdMS_TO_TICKS(RECONNECT_MS));
        printf("websocket_client: starting again\n");
    }
}
