/* A SoftAP for a station to join, as a device that starts one for provisioning does: ESP-IDF's
 * getting_started/softAP with its Kconfig defaults (`myssid`, `mypassword`, channel 1, at most 4
 * stations), but WPA2-PSK with protected management frames optional, as Arduino-ESP32's
 * WiFi.softAP configures it, where ESP-IDF's example asks for WPA3-SAE and requires them. It
 * prints one line for each station that joins, takes an address from its DHCP server, or leaves. */
#include <stdio.h>
#include <string.h>

#include "esp_event.h"
#include "esp_mac.h"
#include "esp_netif.h"
#include "esp_wifi.h"
#include "nvs_flash.h"

#define SSID "myssid"
#define PASSWORD "mypassword"
#define CHANNEL 1
#define MAX_STATIONS 4

static void on_event(void *arg, esp_event_base_t base, int32_t id, void *data) {
    if (base == WIFI_EVENT && id == WIFI_EVENT_AP_STACONNECTED) {
        wifi_event_ap_staconnected_t *event = data;
        printf("softap: station " MACSTR " joined, aid %d\n", MAC2STR(event->mac), event->aid);
    } else if (base == WIFI_EVENT && id == WIFI_EVENT_AP_STADISCONNECTED) {
        wifi_event_ap_stadisconnected_t *event = data;
        printf("softap: station " MACSTR " left, aid %d, reason %d\n", MAC2STR(event->mac),
               event->aid, event->reason);
    } else if (base == IP_EVENT && id == IP_EVENT_AP_STAIPASSIGNED) {
        ip_event_ap_staipassigned_t *event = data;
        printf("softap: station " MACSTR " leased " IPSTR "\n", MAC2STR(event->mac),
               IP2STR(&event->ip));
    }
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
    esp_netif_create_default_wifi_ap();
    wifi_init_config_t init = WIFI_INIT_CONFIG_DEFAULT();
    ESP_ERROR_CHECK(esp_wifi_init(&init));
    ESP_ERROR_CHECK(esp_event_handler_register(WIFI_EVENT, ESP_EVENT_ANY_ID, on_event, NULL));
    ESP_ERROR_CHECK(
        esp_event_handler_register(IP_EVENT, IP_EVENT_AP_STAIPASSIGNED, on_event, NULL));
    wifi_config_t config = {
        .ap = {
            .ssid = SSID,
            .ssid_len = strlen(SSID),
            .channel = CHANNEL,
            .password = PASSWORD,
            .max_connection = MAX_STATIONS,
            .authmode = WIFI_AUTH_WPA2_PSK,
            .pmf_cfg = {.required = false},
        },
    };
    ESP_ERROR_CHECK(esp_wifi_set_mode(WIFI_MODE_AP));
    ESP_ERROR_CHECK(esp_wifi_set_config(WIFI_IF_AP, &config));
    ESP_ERROR_CHECK(esp_wifi_start());
    printf("softap: access point %s on channel %d\n", SSID, CHANNEL);
}
