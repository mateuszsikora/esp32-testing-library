/* A Wi-Fi station that serves HTTP on port 80 with ESP-IDF's esp_http_server, for a test that
 * opens the connection: `GET /status` answers JSON with the requests served and the uptime,
 * `POST /echo` and `PUT /echo` parse a JSON body and answer it back, `DELETE /echo` answers
 * `204 No Content` with no body, or `401 Unauthorized` with a JSON body when the request has no
 * `Authorization` header, and `POST /refuse` answers 429 without reading the body and returns
 * ESP_FAIL, as a handler that refuses a request during a lockout does. `/ws` is a WebSocket
 * endpoint (CONFIG_HTTPD_WS_SUPPORT): it echoes each text or binary message, answers the text
 * `twice` with `twice` twice, `later` with `later` 2 s later, and `bye` with a close frame, code
 * 1000 and reason `bye`; esp_http_server itself answers a ping with a pong and a close with an
 * empty close, then closes the connection. It joins `myssid` with `mypassword`, the defaults of
 * ESP-IDF's examples, over WPA2, joins again whenever it loses the access point, and starts the
 * server once, at its first address. A request that asks for `Connection: close` gets it: the
 * server closes the connection after the response. */
#include <stdint.h>
#include <stdio.h>
#include <string.h>
#include <strings.h>

#include "cJSON.h"
#include "esp_event.h"
#include "esp_http_server.h"
#include "esp_netif.h"
#include "esp_timer.h"
#include "esp_wifi.h"
#include "nvs_flash.h"

#define SSID "myssid"
#define PASSWORD "mypassword"
#define MAX_BODY 2048
#define LATER_US 2000000

static httpd_handle_t server;
static int served;
static esp_timer_handle_t later_timer;
static int later_fd = -1;
/* The pending `later`: whether there is one, and when it is due on esp_timer's clock. Only the
 * server's task reads or writes them, the handler that arms it and the work that answers it, so a
 * timer callback of a replaced `later`, whenever it runs, cannot answer the newer one early. */
static bool later_pending;
static int64_t later_due;
/* Its address is the session context of the session that asked for `later`. */
static char later_owner;

/* Sends `json`, or no body when it is NULL, as application/json either way. */
static esp_err_t respond(httpd_req_t *req, const char *status, const char *json) {
    char connection[16] = "";
    bool close = httpd_req_get_hdr_value_str(req, "Connection", connection, sizeof connection) ==
                     ESP_OK &&
                 strcasecmp(connection, "close") == 0;
    served++;
    httpd_resp_set_status(req, status);
    httpd_resp_set_type(req, "application/json");
    if (close) httpd_resp_set_hdr(req, "Connection", "close");
    esp_err_t err = json != NULL ? httpd_resp_sendstr(req, json) : httpd_resp_send(req, NULL, 0);
    printf("http_server: %s %s -> %.3s\n", http_method_str(req->method), req->uri, status);
    if (close) httpd_sess_trigger_close(req->handle, httpd_req_to_sockfd(req));
    return err;
}

static esp_err_t status(httpd_req_t *req) {
    char json[96];
    snprintf(json, sizeof json, "{\"status\":\"ok\",\"requests\":%d,\"uptime_ms\":%lld}",
             served + 1, (long long)(esp_timer_get_time() / 1000));
    return respond(req, "200 OK", json);
}

static esp_err_t echo(httpd_req_t *req) {
    if (req->content_len > MAX_BODY) {
        return respond(req, "413 Content Too Large", "{\"error\":\"body over 2048 bytes\"}");
    }
    static char body[MAX_BODY + 1];
    size_t length = 0;
    while (length < req->content_len) {
        int got = httpd_req_recv(req, body + length, req->content_len - length);
        if (got == HTTPD_SOCK_ERR_TIMEOUT) continue;
        if (got <= 0) return ESP_FAIL;
        length += got;
    }
    body[length] = '\0';
    cJSON *parsed = cJSON_ParseWithLength(body, length);
    if (parsed == NULL) return respond(req, "400 Bad Request", "{\"error\":\"invalid JSON\"}");
    cJSON *answer = cJSON_CreateObject();
    cJSON_AddItemToObject(answer, "echo", parsed);
    cJSON_AddNumberToObject(answer, "bytes", (double)length);
    char *json = cJSON_PrintUnformatted(answer);
    esp_err_t err = respond(req, "200 OK", json);
    cJSON_free(json);
    cJSON_Delete(answer);
    return err;
}

static esp_err_t forget(httpd_req_t *req) {
    if (httpd_req_get_hdr_value_len(req, "Authorization") == 0) {
        httpd_resp_set_hdr(req, "WWW-Authenticate", "Bearer");
        return respond(req, "401 Unauthorized", "{\"error\":\"unauthorized\"}");
    }
    return respond(req, "204 No Content", NULL);
}

/* Refuses the request before reading its body, and returns ESP_FAIL: esp_http_server then closes
 * the socket without httpd_req_delete, which would have read and discarded the rest of the body.
 * The server reads the request's head in blocks of 128 bytes (PARSER_BLOCK_SIZE), so what lwIP
 * still holds is what the request has past its first 128 bytes, or past the block that ended its
 * head. When that is not nothing, lwIP's close sends a RST and drops the part of the response
 * still queued: the client gets the first send, the status line and the first header fields, and
 * the RST. A request without a body, or short enough that its body came in the same block as its
 * head, has nothing left in lwIP, and the close is a FIN after the whole response. */
static esp_err_t refuse(httpd_req_t *req) {
    served++;
    httpd_resp_set_status(req, "429 Too Many Requests");
    httpd_resp_set_type(req, "application/json");
    httpd_resp_set_hdr(req, "Retry-After", "30");
    httpd_resp_set_hdr(req, "Connection", "close");
    httpd_resp_sendstr(req, "{\"error\":\"locked\"}");
    printf("http_server: POST %s -> 429, %d body bytes, none read by the handler\n", req->uri,
           (int)req->content_len);
    return ESP_FAIL;
}

static void later_sent(esp_err_t err, int fd) {
    printf("http_server: ws later to socket %d -> %s\n", fd, esp_err_to_name(err));
}

/* The session context is `later_owner`, static: nothing to free. */
static void keep_context(void *ctx) {}

/* On the server's task, queued by the timer. Work that finds no `later` pending, or the pending
 * one not due yet, was queued by the timer of a `later` that a newer one replaced: it sends
 * nothing, and the newer one's own timer answers it, once. When the client has reset the
 * connection meanwhile, its session is gone and the send fails; when a new session has taken the
 * socket's number since, the answer is not that session's, and is not sent. */
static void later_work(void *arg) {
    if (!later_pending || esp_timer_get_time() < later_due) {
        printf("http_server: ws later -> replaced by a newer later, not sent\n");
        return;
    }
    later_pending = false;
    if (httpd_ws_get_fd_info(server, later_fd) != HTTPD_WS_CLIENT_INVALID &&
        httpd_sess_get_ctx(server, later_fd) != &later_owner) {
        printf("http_server: ws later to socket %d -> another session, not sent\n", later_fd);
        return;
    }
    httpd_ws_frame_t frame = {.type = HTTPD_WS_TYPE_TEXT, .payload = (uint8_t *)"later", .len = 5};
    later_sent(httpd_ws_send_frame_async(server, later_fd, &frame), later_fd);
}

/* From the timer: the send goes on the server's task, as esp_http_server's sends must. It reads
 * nothing the handler writes. */
static void send_later(void *arg) {
    esp_err_t err = httpd_queue_work(server, later_work, NULL);
    if (err != ESP_OK) printf("http_server: ws later not queued -> %s\n", esp_err_to_name(err));
}

/* Whether the text frame holds exactly `command`: its whole payload, an embedded NUL included. */
static bool is(const httpd_ws_frame_t *frame, const char *command) {
    return frame->len == strlen(command) && memcmp(frame->payload, command, frame->len) == 0;
}

static esp_err_t ws(httpd_req_t *req) {
    int fd = httpd_req_to_sockfd(req);
    if (req->method == HTTP_GET) {
        /* The handshake is done: esp_http_server sent the 101. */
        printf("http_server: ws open on socket %d\n", fd);
        return ESP_OK;
    }
    static uint8_t payload[MAX_BODY];
    httpd_ws_frame_t frame = {0};
    esp_err_t err = httpd_ws_recv_frame(req, &frame, 0);
    if (err != ESP_OK) return err;
    if (frame.len > MAX_BODY) {
        printf("http_server: ws message of %d bytes, over %d\n", (int)frame.len, MAX_BODY);
        return ESP_FAIL;
    }
    frame.payload = payload;
    /* A second call with a length of 0 would read the next frame's header. */
    if (frame.len > 0 && (err = httpd_ws_recv_frame(req, &frame, frame.len)) != ESP_OK) return err;
    if (frame.type != HTTPD_WS_TYPE_TEXT) {
        printf("http_server: ws <- binary %d bytes\n", (int)frame.len);
        return httpd_ws_send_frame(req, &frame);
    }
    printf("http_server: ws <- text \"%.*s\"\n", (int)frame.len, (char *)payload);
    if (is(&frame, "twice")) {
        err = httpd_ws_send_frame(req, &frame);
        return err == ESP_OK ? httpd_ws_send_frame(req, &frame) : err;
    }
    if (is(&frame, "later")) {
        later_fd = fd;
        later_pending = true;
        later_due = esp_timer_get_time() + LATER_US;
        req->sess_ctx = &later_owner;
        req->free_ctx = keep_context;
        esp_timer_stop(later_timer);
        return esp_timer_start_once(later_timer, LATER_US);
    }
    if (is(&frame, "bye")) {
        /* The client's close frame in answer gets esp_http_server's empty one, and the close. */
        static uint8_t bye[] = {0x03, 0xe8, 'b', 'y', 'e'};
        httpd_ws_frame_t close = {.type = HTTPD_WS_TYPE_CLOSE, .payload = bye, .len = sizeof bye};
        return httpd_ws_send_frame(req, &close);
    }
    return httpd_ws_send_frame(req, &frame);
}

static void start_server(void) {
    httpd_config_t config = HTTPD_DEFAULT_CONFIG();
    ESP_ERROR_CHECK(httpd_start(&server, &config));
    httpd_uri_t get = {.uri = "/status", .method = HTTP_GET, .handler = status};
    httpd_uri_t post = {.uri = "/echo", .method = HTTP_POST, .handler = echo};
    httpd_uri_t put = {.uri = "/echo", .method = HTTP_PUT, .handler = echo};
    httpd_uri_t delete = {.uri = "/echo", .method = HTTP_DELETE, .handler = forget};
    httpd_uri_t locked = {.uri = "/refuse", .method = HTTP_POST, .handler = refuse};
    httpd_uri_t websocket = {.uri = "/ws", .method = HTTP_GET, .handler = ws, .is_websocket = true};
    esp_timer_create_args_t later = {.callback = send_later, .name = "later"};
    ESP_ERROR_CHECK(esp_timer_create(&later, &later_timer));
    ESP_ERROR_CHECK(httpd_register_uri_handler(server, &get));
    ESP_ERROR_CHECK(httpd_register_uri_handler(server, &post));
    ESP_ERROR_CHECK(httpd_register_uri_handler(server, &put));
    ESP_ERROR_CHECK(httpd_register_uri_handler(server, &delete));
    ESP_ERROR_CHECK(httpd_register_uri_handler(server, &locked));
    ESP_ERROR_CHECK(httpd_register_uri_handler(server, &websocket));
    printf("http_server: listening on port %d\n", config.server_port);
}

static void on_event(void *arg, esp_event_base_t base, int32_t id, void *data) {
    if (base == WIFI_EVENT && id == WIFI_EVENT_STA_START) {
        esp_wifi_connect();
    } else if (base == WIFI_EVENT && id == WIFI_EVENT_STA_DISCONNECTED) {
        wifi_event_sta_disconnected_t *event = data;
        printf("http_server: Wi-Fi disconnected %d\n", event->reason);
        esp_wifi_connect();
    } else if (base == IP_EVENT && id == IP_EVENT_STA_GOT_IP) {
        ip_event_got_ip_t *event = data;
        printf("http_server: got address " IPSTR "\n", IP2STR(&event->ip_info.ip));
        if (server == NULL) start_server();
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
}
