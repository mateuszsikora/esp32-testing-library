/* A device that falls back to an access point of its own when its configured network is missing, in
 * WIFI_AP_STA, as one that keeps a way in for setup does. It joins `home`; when that fails it
 * starts the SoftAP `setup` (WPA2-PSK, channel 1) and goes on trying `home` every RETRY_MS, but
 * only while no client is on the SoftAP: a scan takes the radio off the SoftAP's channel, and
 * joining moves the SoftAP to the network's. The SoftAP stays up once `home` is joined. With an
 * address there it fetches http://fallback.test/ every RETRY_MS, through the network's DNS.
 * It prints one line for each change of state and each attempt it holds back. */
#include <stdatomic.h>
#include <stdio.h>
#include <string.h>

#include "esp_event.h"
#include "esp_http_client.h"
#include "esp_mac.h"
#include "esp_netif.h"
#include "esp_wifi.h"
#include "freertos/FreeRTOS.h"
#include "freertos/task.h"
#include "nvs_flash.h"

#define HOME_SSID "home"
#define HOME_PASSWORD "homepassword"
#define SETUP_SSID "setup"
#define SETUP_PASSWORD "setuppassword"
#define SETUP_CHANNEL 1
#define MAX_CLIENTS 4
#define RETRY_MS 2000
#define URL "http://fallback.test/"

/* Written by the event task, read by the main task. */
static atomic_int clients;
static atomic_bool connecting;
static atomic_bool has_address;
static atomic_bool failed;

static void on_event(void *arg, esp_event_base_t base, int32_t id, void *data) {
    if (base == WIFI_EVENT && id == WIFI_EVENT_STA_CONNECTED) {
        wifi_event_sta_connected_t *event = data;
        printf("fallback: joined %s on channel %d\n", HOME_SSID, event->channel);
    } else if (base == WIFI_EVENT && id == WIFI_EVENT_STA_DISCONNECTED) {
        wifi_event_sta_disconnected_t *event = data;
        printf("fallback: no %s, reason %d\n", HOME_SSID, event->reason);
        has_address = false;
        connecting = false;
        failed = true;
    } else if (base == WIFI_EVENT && id == WIFI_EVENT_AP_STACONNECTED) {
        wifi_event_ap_staconnected_t *event = data;
        clients++;
        printf("fallback: client " MACSTR " joined\n", MAC2STR(event->mac));
    } else if (base == WIFI_EVENT && id == WIFI_EVENT_AP_STADISCONNECTED) {
        wifi_event_ap_stadisconnected_t *event = data;
        clients--;
        printf("fallback: client " MACSTR " left, reason %d\n", MAC2STR(event->mac), event->reason);
    } else if (base == IP_EVENT && id == IP_EVENT_AP_STAIPASSIGNED) {
        ip_event_ap_staipassigned_t *event = data;
        printf("fallback: client " MACSTR " leased " IPSTR "\n", MAC2STR(event->mac),
               IP2STR(&event->ip));
    } else if (base == IP_EVENT && id == IP_EVENT_STA_GOT_IP) {
        ip_event_got_ip_t *event = data;
        printf("fallback: address " IPSTR " on %s\n", IP2STR(&event->ip_info.ip), HOME_SSID);
        connecting = false;
        has_address = true;
    }
}

static void join_home(void) {
    printf("fallback: trying %s\n", HOME_SSID);
    connecting = true;
    ESP_ERROR_CHECK(esp_wifi_connect());
}

static void start_setup(void) {
    wifi_config_t config = {
        .ap = {
            .ssid = SETUP_SSID,
            .ssid_len = strlen(SETUP_SSID),
            .channel = SETUP_CHANNEL,
            .password = SETUP_PASSWORD,
            .max_connection = MAX_CLIENTS,
            .authmode = WIFI_AUTH_WPA2_PSK,
            .pmf_cfg = {.required = false},
        },
    };
    ESP_ERROR_CHECK(esp_wifi_set_mode(WIFI_MODE_APSTA));
    ESP_ERROR_CHECK(esp_wifi_set_config(WIFI_IF_AP, &config));
    printf("fallback: access point %s up\n", SETUP_SSID);
}

static void fetch(void) {
    esp_http_client_config_t config = {.url = URL, .timeout_ms = 5000};
    esp_http_client_handle_t client = esp_http_client_init(&config);
    esp_err_t err = esp_http_client_perform(client);
    if (err == ESP_OK) {
        printf("fallback: GET %s: %d, %d clients\n", URL, esp_http_client_get_status_code(client),
               clients);
    } else {
        printf("fallback: GET %s: %s\n", URL, esp_err_to_name(err));
    }
    esp_http_client_cleanup(client);
}

void app_main(void) {
    esp_err_t err = nvs_flash_init();
    if (err == ESP_ERR_NVS_NO_FREE_PAGES || err == ESP_ERR_NVS_NEW_VERSION_FOUND) {
        ESP_ERROR_CHECK(nvs_flash_erase());
        err = nvs_flash_init();
    }
    ESP_ERROR_CHECK(err);
    ESP_ERROR_CHECK(esp_netif_init());
    ESP_ERROR_CHECK(esp_event_loop_create_default());
    esp_netif_create_default_wifi_sta();
    esp_netif_create_default_wifi_ap();
    wifi_init_config_t init = WIFI_INIT_CONFIG_DEFAULT();
    ESP_ERROR_CHECK(esp_wifi_init(&init));
    ESP_ERROR_CHECK(esp_event_handler_register(WIFI_EVENT, ESP_EVENT_ANY_ID, on_event, NULL));
    ESP_ERROR_CHECK(esp_event_handler_register(IP_EVENT, ESP_EVENT_ANY_ID, on_event, NULL));
    wifi_config_t config = {.sta = {.ssid = HOME_SSID, .password = HOME_PASSWORD}};
    ESP_ERROR_CHECK(esp_wifi_set_mode(WIFI_MODE_STA));
    ESP_ERROR_CHECK(esp_wifi_set_config(WIFI_IF_STA, &config));
    ESP_ERROR_CHECK(esp_wifi_start());
    join_home();
    bool setup = false;
    for (;;) {
        vTaskDelay(pdMS_TO_TICKS(RETRY_MS));
        if (failed && !setup) {
            start_setup();
            setup = true;
        } else if (has_address) {
            fetch();
        } else if (connecting) {
            continue;
        } else if (clients > 0) {
            printf("fallback: not trying %s, %d clients on %s\n", HOME_SSID, clients, SETUP_SSID);
        } else {
            join_home();
        }
    }
}
