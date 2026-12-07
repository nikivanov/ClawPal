#include "buddy_language.h"
#include "buddy_settings.h"
#include "buddy_network.h"
#include "buddy_telemetry_parse.h"
#include "buddy_app.h"
#include "buddy_usb_link.h"
#include "buddy_wifi.h"

#include "esp_app_desc.h"
#include "board.h"
#include "buddy_ui.h"
#include "buddy_weather.h"
#include "buddy_shortcuts.h"
#include "buddy_shortcuts_page.h"
#include "buddy_audio_page.h"
#include "buddy_lyrics_parse.h"
#include "buddy_pin_jpeg.h"
#include "buddy_pins_page.h"
#include "buddy_printer_camera.h"
#include "buddy_plugin_host.h"

#include <ctype.h>
#include <errno.h>
#include <limits.h>
#include <math.h>
#include <stdlib.h>
#include <string.h>
#include <stdio.h>
#include <sys/socket.h>
#include <unistd.h>

#include "cJSON.h"
#include "esp_check.h"
#include "esp_core_dump.h"
#include "esp_event.h"
#include "esp_heap_caps.h"
#include "esp_http_server.h"
#include "esp_log.h"
#include "esp_mac.h"
#include "esp_netif.h"
#include "esp_partition.h"
#include "esp_system.h"
#include "esp_timer.h"
#include "freertos/FreeRTOS.h"
#include "freertos/queue.h"
#include "freertos/semphr.h"
#include "freertos/task.h"
#include "lwip/inet.h"
#include "lvgl.h"

#define MONITOR_PORT 42171
#define MAX_MESSAGE 6144
#define PC_TIMEOUT_US (10LL * 1000 * 1000)
#define CONTROL_QUEUE_TIMEOUT_US (3LL * 1000 * 1000)
/* Album covers are square RGB565 images; the companion scales them to fit. */
#define ART_MIN_SIZE 16
#define ART_MAX_SIZE 160

typedef enum {
    MUSIC_PLAY_PAUSE = 1,
    MUSIC_NEXT = 2,
    MUSIC_PREVIOUS = 4,
    MUSIC_SHUFFLE = 8,
    MUSIC_REPEAT = 16,
    MUSIC_SEEK = 32,
    MUSIC_VOLUME = 64,
    MUSIC_MUTE = 128,
    /* Not media: asks the PC to bring a waiting Codex or Claude window forward. */
    MUSIC_FOCUS = 256,
    /* Not media: runs a Shortcuts tile; the value names the deck revision and slot. */
    MUSIC_SHORTCUT = 512,
    /* Not media: sets one Audio channel's level or mute; the value names the channel. */
    MUSIC_MIXER_VOLUME = 1024,
    MUSIC_MIXER_MUTE = 2048,
    /* Not media: the Pins app removes one pin (the value names it) or all of them. */
    MUSIC_PIN_REMOVE = 4096,
    MUSIC_PIN_CLEAR = 8192,
} music_action_t;

typedef struct {
    int fd;
    uint32_t id;
    uint32_t session_generation;
    int64_t queued_at_us;
    music_action_t action;
    uint32_t value;
} music_command_t;

static const char *TAG = "buddy_net";
static buddy_network_callbacks_t callbacks;
static SemaphoreHandle_t state_lock;
static httpd_handle_t monitor_server;
static char device_id[13];
static bool has_report;
static int companion_fd = -1;
static uint32_t companion_generation;
static unsigned music_capabilities;
static QueueHandle_t music_command_queue;
static music_command_t pending_music_command;
static bool music_command_pending;
static uint32_t next_music_control_id;
static int64_t last_frame_us;
static buddy_connection_state_t published_state = (buddy_connection_state_t)-1;
/* Marks a session that came in through the WebSocket handshake, not a plain GET. */
static const char websocket_session;

static void publish_state(buddy_connection_state_t state, const char *detail)
{
    published_state = state;
    if (callbacks.on_state) callbacks.on_state(state, "", "", detail ? detail : "");
}

static void keep_session_marker(void *context)
{
    /* The marker has static storage, so HTTPD must not free it. */
}

static esp_err_t websocket_handshake(httpd_req_t *request)
{
    request->sess_ctx = (void *)&websocket_session;
    request->free_ctx = keep_session_marker;
    return ESP_OK;
}

static void invalidate_companion_locked(void)
{
    ++companion_generation;
    music_capabilities = 0;
    music_command_pending = false;
}

static const char *music_action_name(music_action_t action)
{
    switch (action) {
    case MUSIC_PLAY_PAUSE: return "play_pause";
    case MUSIC_NEXT: return "next";
    case MUSIC_PREVIOUS: return "previous";
    case MUSIC_SHUFFLE: return "shuffle";
    case MUSIC_REPEAT: return "repeat";
    case MUSIC_SEEK: return "seek";
    case MUSIC_VOLUME: return "volume";
    case MUSIC_MUTE: return "mute";
    case MUSIC_FOCUS: return "focus";
    case MUSIC_SHORTCUT: return "shortcut";
    case MUSIC_MIXER_VOLUME: return "mixer_volume";
    case MUSIC_MIXER_MUTE: return "mixer_mute";
    case MUSIC_PIN_REMOVE: return "pin_remove";
    case MUSIC_PIN_CLEAR: return "pin_clear";
    default: return NULL;
    }
}

/* Seek carries seconds, volume a percentage, focus an app ID, shortcut a tile and the mixer
 * actions a channel; the rest are toggles. */
static bool music_action_valued(music_action_t action)
{
    return action == MUSIC_SEEK || action == MUSIC_VOLUME || action == MUSIC_FOCUS || action == MUSIC_SHORTCUT ||
        action == MUSIC_MIXER_VOLUME || action == MUSIC_MIXER_MUTE || action == MUSIC_PIN_REMOVE;
}

static bool activity_waiting(const buddy_codex_activity_t *activity)
{
    for (uint32_t i = 0; i < activity->item_count && i < 3; ++i)
        if (strcmp(activity->items[i].state, "waiting") == 0) return true;
    return false;
}

static void expire_music_command_locked(int64_t now)
{
    if (music_command_pending && now - pending_music_command.queued_at_us > CONTROL_QUEUE_TIMEOUT_US) {
        music_command_pending = false;
    }
}

/* Runs only on HTTPD's task, serially with telemetry ACKs and WS control frames.
 * The work argument is an ID, not allocated storage: even a dropped HTTPD
 * control datagram cannot leak a context or later reuse a stale command slot. */
static void send_music_command(void *argument)
{
    uint32_t id = (uint32_t)(uintptr_t)argument;
    music_command_t command;
    xSemaphoreTake(state_lock, portMAX_DELAY);
    int64_t now = esp_timer_get_time();
    expire_music_command_locked(now);
    bool valid = music_command_pending && pending_music_command.id == id &&
                 pending_music_command.session_generation == companion_generation &&
                 pending_music_command.fd == companion_fd && has_report &&
                 now - last_frame_us <= PC_TIMEOUT_US &&
                 (music_capabilities & pending_music_command.action) != 0;
    if (valid) command = pending_music_command;
    if (music_command_pending && pending_music_command.id == id) music_command_pending = false;
    xSemaphoreGive(state_lock);
    if (!valid || httpd_ws_get_fd_info(monitor_server, command.fd) != HTTPD_WS_CLIENT_WEBSOCKET) return;

    const char *action = music_action_name(command.action);
    if (!action) return;
    char payload[128];
    int length = music_action_valued(command.action) ?
        snprintf(payload, sizeof(payload), "{\"type\":\"buddy.control\",\"v\":1,\"id\":%lu,\"action\":\"%s\",\"value\":%lu}",
                 (unsigned long)command.id, action, (unsigned long)command.value) :
        snprintf(payload, sizeof(payload), "{\"type\":\"buddy.control\",\"v\":1,\"id\":%lu,\"action\":\"%s\"}",
                 (unsigned long)command.id, action);
    if (length <= 0 || length >= sizeof(payload)) return;
    httpd_ws_frame_t frame = {
        .type = HTTPD_WS_TYPE_TEXT, .payload = (uint8_t *)payload,
        .len = (size_t)length, .final = true,
    };
    if (httpd_ws_send_frame_async(monitor_server, command.fd, &frame) != ESP_OK) {
        httpd_sess_trigger_close(monitor_server, command.fd);
    }
}

static void music_control_task(void *argument)
{
    uint32_t id;
    while (true) {
        if (xQueueReceive(music_command_queue, &id, portMAX_DELAY) != pdTRUE) continue;
        xSemaphoreTake(state_lock, portMAX_DELAY);
        expire_music_command_locked(esp_timer_get_time());
        bool pending = music_command_pending && pending_music_command.id == id;
        xSemaphoreGive(state_lock);
        if (!pending) continue;
        /* httpd_queue_work may block in some IDF configurations. Keep that
         * operation off the UI/LVGL task; the UI only enqueues an integer. */
        if (httpd_queue_work(monitor_server, send_music_command, (void *)(uintptr_t)id) != ESP_OK) {
            xSemaphoreTake(state_lock, portMAX_DELAY);
            if (music_command_pending && pending_music_command.id == id) music_command_pending = false;
            xSemaphoreGive(state_lock);
        }
    }
}

bool buddy_network_music_control(const char *action, uint32_t value)
{
    if (!action || !state_lock || !music_command_queue || !monitor_server) return false;
    music_action_t selected;
    if (strcmp(action, "play_pause") == 0) selected = MUSIC_PLAY_PAUSE;
    else if (strcmp(action, "next") == 0) selected = MUSIC_NEXT;
    else if (strcmp(action, "previous") == 0) selected = MUSIC_PREVIOUS;
    else if (strcmp(action, "shuffle") == 0) selected = MUSIC_SHUFFLE;
    else if (strcmp(action, "repeat") == 0) selected = MUSIC_REPEAT;
    else if (strcmp(action, "seek") == 0) selected = MUSIC_SEEK;
    else if (strcmp(action, "volume") == 0) selected = MUSIC_VOLUME;
    else if (strcmp(action, "mute") == 0) selected = MUSIC_MUTE;
    else if (strcmp(action, "focus") == 0) selected = MUSIC_FOCUS;
    else if (strcmp(action, "shortcut") == 0) selected = MUSIC_SHORTCUT;
    else if (strcmp(action, "mixer_volume") == 0) selected = MUSIC_MIXER_VOLUME;
    else if (strcmp(action, "mixer_mute") == 0) selected = MUSIC_MIXER_MUTE;
    else if (strcmp(action, "pin_remove") == 0) selected = MUSIC_PIN_REMOVE;
    else if (strcmp(action, "pin_clear") == 0) selected = MUSIC_PIN_CLEAR;
    else return false;
    if ((selected == MUSIC_SEEK && value > BUDDY_MUSIC_MAX_SECONDS) || (selected == MUSIC_VOLUME && value > 100) ||
        (selected == MUSIC_FOCUS && value != BUDDY_APP_CODEX && value != BUDDY_APP_CLAUDE) ||
        (selected == MUSIC_SHORTCUT && ((value & 31U) >= BUDDY_SHORTCUT_SLOTS || (value >> 5) < 1 || (value >> 5) > BUDDY_SHORTCUT_MAX_REV)) ||
        (selected == MUSIC_MIXER_VOLUME && ((value & 127U) > 100 || (value >> 7) > BUDDY_MIXER_MAX_ID)) ||
        (selected == MUSIC_MIXER_MUTE && (value >> 1) > BUDDY_MIXER_MAX_ID) ||
        (selected == MUSIC_PIN_REMOVE && (value < 1 || value > 255))) return false;
    if (!music_action_valued(selected)) value = 0;
    if (xSemaphoreTake(state_lock, 0) != pdTRUE) return false;
    int64_t now = esp_timer_get_time();
    expire_music_command_locked(now);
    if (companion_fd < 0 || !has_report || now - last_frame_us > PC_TIMEOUT_US ||
        music_command_pending || (music_capabilities & selected) == 0) {
        xSemaphoreGive(state_lock);
        return false;
    }
    next_music_control_id = next_music_control_id >= INT_MAX ? 1 : next_music_control_id + 1;
    pending_music_command = (music_command_t) {
        .fd = companion_fd, .id = next_music_control_id,
        .session_generation = companion_generation, .queued_at_us = now, .action = selected, .value = value,
    };
    music_command_pending = true;
    bool accepted = xQueueSend(music_command_queue, &next_music_control_id, 0) == pdTRUE;
    if (!accepted) music_command_pending = false;
    xSemaphoreGive(state_lock);
    return accepted;
}

/* The PC's only way in is the USB link, which reaches this server over loopback. With the display
 * on Wi-Fi for the internet, a connection from anywhere else is turned away before it is read. */
static esp_err_t loopback_only(httpd_handle_t server, int fd)
{
    (void)server;
    struct sockaddr_storage peer;
    socklen_t size = sizeof(peer);
    if (getpeername(fd, (struct sockaddr *)&peer, &size) != 0) return ESP_FAIL;
    if (peer.ss_family == AF_INET)
        return ((const struct sockaddr_in *)&peer)->sin_addr.s_addr == htonl(INADDR_LOOPBACK) ? ESP_OK : ESP_FAIL;
#if CONFIG_LWIP_IPV6
    if (peer.ss_family == AF_INET6) {
        /* The server listens on IPv6, so the link's IPv4 connections arrive as ::ffff:127.0.0.1. */
        const uint8_t *a = ((const struct sockaddr_in6 *)&peer)->sin6_addr.s6_addr;
        static const uint8_t mapped[16] = {0,0,0,0,0,0,0,0,0,0,0xff,0xff,127,0,0,1}, local[16] = {[15] = 1};
        return memcmp(a, mapped, 16) == 0 || memcmp(a, local, 16) == 0 ? ESP_OK : ESP_FAIL;
    }
#endif
    return ESP_FAIL;
}

static void close_session(httpd_handle_t server, int fd)
{
    xSemaphoreTake(state_lock, portMAX_DELAY);
    if (fd == companion_fd) {
        companion_fd = -1;
        has_report = false;
        invalidate_companion_locked();
    }
    xSemaphoreGive(state_lock);
    close(fd);
}

static esp_err_t websocket_handler(httpd_req_t *request)
{
    int fd = httpd_req_to_sockfd(request);
    if (request->method == HTTP_GET) {
        /* An ordinary HTTP GET does not run the WebSocket pre-handshake callback. */
        if (request->sess_ctx != &websocket_session) {
            httpd_resp_send_err(request, HTTPD_400_BAD_REQUEST, BT(BT_AUTHENTICATED_WEBSOCKET_UPGRADE_REQUIRED));
            return ESP_FAIL;
        }
        xSemaphoreTake(state_lock, portMAX_DELAY);
        int previous_fd = companion_fd;
        invalidate_companion_locked();
        companion_fd = fd;
        has_report = false;
        last_frame_us = esp_timer_get_time();
        xSemaphoreGive(state_lock);
        if (previous_fd >= 0 && previous_fd != fd) {
            httpd_sess_trigger_close(monitor_server, previous_fd);
        }
        ESP_LOGI(TAG, "PC connected over USB");
        return ESP_OK;
    }
    xSemaphoreTake(state_lock, portMAX_DELAY);
    bool current_session = (fd == companion_fd);
    xSemaphoreGive(state_lock);
    if (!current_session) return ESP_FAIL;

    httpd_ws_frame_t frame = {0};
    esp_err_t result = httpd_ws_recv_frame(request, &frame, 0);
    if (result != ESP_OK) return result;
    if (frame.type == HTTPD_WS_TYPE_PING || frame.type == HTTPD_WS_TYPE_PONG ||
        frame.type == HTTPD_WS_TYPE_CLOSE) {
        /* RFC 6455 control frames are final, at most 125 bytes, and a Close
         * payload is either empty or starts with a two-byte status code. */
        if (!frame.final || frame.len > 125 ||
            (frame.type == HTTPD_WS_TYPE_CLOSE && frame.len == 1)) return ESP_FAIL;
        uint8_t control_payload[125];
        if (frame.len > 0) {
            frame.payload = control_payload;
            result = httpd_ws_recv_frame(request, &frame, frame.len);
            if (result != ESP_OK) return result;
        }
        /* An empty control frame was fully consumed by the first receive.
         * Receiving it again would read the next frame as a length byte. */
        if (frame.type == HTTPD_WS_TYPE_PONG) return ESP_OK;
        if (frame.type == HTTPD_WS_TYPE_PING) frame.type = HTTPD_WS_TYPE_PONG;
        /* Echo Ping data in Pong, or acknowledge Close. HTTPD already marks
         * incoming Close sessions for disposal after this handler returns. */
        return httpd_ws_send_frame(request, &frame);
    }
    if (frame.type != HTTPD_WS_TYPE_TEXT || frame.len == 0 || frame.len > MAX_MESSAGE || !frame.final) {
        return ESP_FAIL;
    }
    uint8_t *payload = calloc(1, frame.len + 1);
    if (!payload) return ESP_ERR_NO_MEM;
    frame.payload = payload;
    result = httpd_ws_recv_frame(request, &frame, frame.len);
    /* Several kilobytes: kept off the httpd task's stack. Only that one task runs this handler. */
    static buddy_stats_t stats;
    if (result == ESP_OK && !buddy_telemetry_parse((const char *)payload, frame.len, &stats)) result = ESP_ERR_INVALID_ARG;
    free(payload);
    if (result != ESP_OK) return result;
    xSemaphoreTake(state_lock, portMAX_DELAY);
    last_frame_us = esp_timer_get_time();
    has_report = true;
    music_capabilities = 0;
    if (stats.music.running && stats.music.available) {
        if (stats.music.can_play_pause) music_capabilities |= MUSIC_PLAY_PAUSE;
        if (stats.music.can_next) music_capabilities |= MUSIC_NEXT;
        if (stats.music.can_previous) music_capabilities |= MUSIC_PREVIOUS;
        if (stats.music.can_shuffle) music_capabilities |= MUSIC_SHUFFLE;
        if (stats.music.can_repeat) music_capabilities |= MUSIC_REPEAT;
        if (stats.music.can_seek) music_capabilities |= MUSIC_SEEK;
        if (stats.music.can_volume) music_capabilities |= MUSIC_VOLUME | MUSIC_MUTE;
    }
    if (activity_waiting(&stats.codex.activity) || activity_waiting(&stats.claude.activity)) music_capabilities |= MUSIC_FOCUS;
    if (stats.shortcuts.present) music_capabilities |= MUSIC_SHORTCUT;
    if (stats.mixer.present) music_capabilities |= MUSIC_MIXER_VOLUME | MUSIC_MIXER_MUTE;
    if (stats.pins.present) music_capabilities |= MUSIC_PIN_REMOVE | MUSIC_PIN_CLEAR;
    xSemaphoreGive(state_lock);
    if (callbacks.on_stats) callbacks.on_stats(&stats);
    char acknowledgement[96];
    int acknowledgement_length = snprintf(acknowledgement, sizeof(acknowledgement),
        "{\"type\":\"buddy.ack\",\"v\":1,\"seq\":%llu}", (unsigned long long)stats.sequence);
    httpd_ws_frame_t reply = {
        .type = HTTPD_WS_TYPE_TEXT,
        .payload = (uint8_t *)acknowledgement,
        .len = (size_t)acknowledgement_length,
        .final = true,
    };
    return httpd_ws_send_frame(request, &reply);
}

static const char *reset_reason_name(esp_reset_reason_t reason)
{
    switch (reason) {
    case ESP_RST_POWERON: return "power_on";
    case ESP_RST_EXT: return "external";
    case ESP_RST_SW: return "software";
    case ESP_RST_PANIC: return "panic";
    case ESP_RST_INT_WDT: return "interrupt_watchdog";
    case ESP_RST_TASK_WDT: return "task_watchdog";
    case ESP_RST_WDT: return "watchdog";
    case ESP_RST_DEEPSLEEP: return "deep_sleep";
    case ESP_RST_BROWNOUT: return "brownout";
    case ESP_RST_SDIO: return "sdio";
    case ESP_RST_USB: return "usb";
    case ESP_RST_JTAG: return "jtag";
    case ESP_RST_EFUSE: return "efuse";
    case ESP_RST_PWR_GLITCH: return "power_glitch";
    case ESP_RST_CPU_LOCKUP: return "cpu_lockup";
    default: return "unknown";
    }
}

/* Displays installed before the core dump partition existed report "no_partition"
 * until a USB install writes the current partition table. */
static const char *core_dump_state(void)
{
    if (!esp_partition_find_first(ESP_PARTITION_TYPE_DATA, ESP_PARTITION_SUBTYPE_DATA_COREDUMP, NULL)) return "no_partition";
    size_t address, size;
    if (esp_core_dump_image_get(&address, &size) != ESP_OK || size == 0) return "none";
    return esp_core_dump_image_check() == ESP_OK ? "present" : "invalid";
}

/* Reset cause, uptime, memory low-water marks and the last crash, for diagnosing
 * reboots in the field. Task names are ASCII but are filtered before quoting. */
static void system_health(char *out, size_t size)
{
    char crash[96] = "null";
    const char *dump = core_dump_state();
    esp_core_dump_summary_t *summary = strcmp(dump, "present") == 0 ? calloc(1, sizeof(*summary)) : NULL;
    if (summary && esp_core_dump_get_summary(summary) == ESP_OK) {
        char task[sizeof(summary->exc_task) + 1] = "";
        for (size_t i = 0; i < sizeof(summary->exc_task) && summary->exc_task[i]; ++i)
            task[i] = isalnum((unsigned char)summary->exc_task[i]) || summary->exc_task[i] == '_' ? summary->exc_task[i] : '_';
        snprintf(crash, sizeof(crash), "{\"task\":\"%s\",\"pc\":\"0x%08lx\"}", task, (unsigned long)summary->exc_pc);
    }
    free(summary);
    TaskHandle_t main_task = xTaskGetHandle("main");
    snprintf(out, size,
        "{\"reset_reason\":\"%s\",\"uptime_s\":%llu,"
        "\"internal_free\":%u,\"internal_min_free\":%u,\"internal_largest_block\":%u,"
        "\"psram_free\":%u,\"psram_min_free\":%u,\"main_stack_min_free\":%u,\"httpd_stack_min_free\":%u,"
        "\"core_dump\":\"%s\",\"crash\":%s}",
        reset_reason_name(esp_reset_reason()), (unsigned long long)(esp_timer_get_time() / 1000000),
        (unsigned)heap_caps_get_free_size(MALLOC_CAP_INTERNAL), (unsigned)heap_caps_get_minimum_free_size(MALLOC_CAP_INTERNAL),
        (unsigned)heap_caps_get_largest_free_block(MALLOC_CAP_INTERNAL),
        (unsigned)heap_caps_get_free_size(MALLOC_CAP_SPIRAM), (unsigned)heap_caps_get_minimum_free_size(MALLOC_CAP_SPIRAM),
        main_task ? (unsigned)uxTaskGetStackHighWaterMark(main_task) : 0U, (unsigned)uxTaskGetStackHighWaterMark(NULL),
        dump, crash);
}

static esp_err_t health_handler(httpd_req_t *request)
{
    if (!board_lvgl_lock(1000)) {
        return httpd_resp_send_err(request, HTTPD_500_INTERNAL_SERVER_ERROR, BT(BT_DISPLAY_BUSY));
    }
    buddy_ui_state_t ui_state = buddy_ui_get_state();
    board_lvgl_unlock();
    /* Each app's stable key, as settings and the PC app name it. */
    const buddy_app_def_t *open_app = buddy_apps_find(ui_state.active_app);
    const char *app_name = open_app ? open_app->key : "unknown";
    buddy_weather_t weather = buddy_weather_get();
    char fps[24];
    if (isfinite(ui_state.game_fps)) snprintf(fps, sizeof(fps), "%.1f", ui_state.game_fps);
    else strlcpy(fps, "null", sizeof(fps));
    char system[512];
    system_health(system, sizeof(system));
    char *response = malloc(2304);
    if (!response) return httpd_resp_send_err(request, HTTPD_500_INTERNAL_SERVER_ERROR, "No memory");
    int length = snprintf(response, 2304,
        "{\"type\":\"buddy.health\",\"v\":1,\"id\":\"%s\",\"state\":%d,\"version\":\"%s\",\"system\":%s,"
        "\"ui\":{\"app\":\"%s\",\"automatic\":%s,\"menu_open\":%s,"
        "\"dimmed\":%s,\"screen_off\":%s,\"night_hours\":%s,\"display_idle_ms\":%lu,"
        "\"transition\":%s,\"has_stats\":%s,\"auto_open_apps\":%s,\"away\":%s,\"needs_you\":%s,\"last_stats_age_ms\":%lu,"
        "\"music\":{\"running\":%s,\"available\":%s,\"automatic\":%s},"
        "\"codex\":{\"running\":%s,\"available\":%s,\"stale\":%s,\"automatic\":%s,"
        "\"tasks_available\":%s,\"tasks_stale\":%s,\"working_count\":%lu,\"task_count\":%lu},"
        "\"claude\":{\"running\":%s,\"available\":%s,\"stale\":%s,\"automatic\":%s,"
        "\"tasks_available\":%s,\"tasks_stale\":%s,\"working_count\":%lu,\"task_count\":%lu},"
        "\"timer\":{\"remaining_s\":%lu,\"running\":%s,\"duration_s\":%lu,\"completed\":%s},"
        "\"game\":{\"active\":%s,\"fps\":%s}},"
        "\"weather\":{\"available\":%s,\"stale\":%s,\"failed\":%s,\"age_s\":%lu,"
        "\"hourly_count\":%u,\"daily_count\":%u,\"temperature_c\":%.1f,\"code\":%d,\"is_day\":%s,"
        "\"fetch_state\":\"%s\",\"http_status\":%d,\"response_bytes\":%d,\"fetch_error\":%d,\"tls_error\":%d,\"tls_flags\":%d}}",
        device_id, (int)published_state,
        esp_app_get_description()->version, system,
        app_name,
        (ui_state.offline_automatic || ui_state.music_automatic || ui_state.codex_automatic || ui_state.claude_automatic) ? "true" : "false",
        ui_state.menu_open ? "true" : "false",
        ui_state.screen_dimmed ? "true" : "false",
        ui_state.screen_off ? "true" : "false",
        ui_state.night_hours ? "true" : "false",
        (unsigned long)ui_state.display_idle_ms,
        ui_state.transition_active ? "true" : "false",
        ui_state.has_stats ? "true" : "false",
        ui_state.auto_open_apps ? "true" : "false",
        ui_state.pc_away ? "true" : "false",
        ui_state.needs_you ? "true" : "false",
        (unsigned long)ui_state.last_stats_age_ms,
        ui_state.music_running ? "true" : "false",
        ui_state.music_available ? "true" : "false",
        ui_state.music_automatic ? "true" : "false",
        ui_state.codex_running ? "true" : "false",
        ui_state.codex_available ? "true" : "false",
        ui_state.codex_stale ? "true" : "false",
        ui_state.codex_automatic ? "true" : "false",
        ui_state.codex_tasks_available ? "true" : "false",
        ui_state.codex_tasks_stale ? "true" : "false",
        (unsigned long)ui_state.codex_working_count,
        (unsigned long)ui_state.codex_task_count,
        ui_state.claude_running ? "true" : "false",
        ui_state.claude_available ? "true" : "false",
        ui_state.claude_stale ? "true" : "false",
        ui_state.claude_automatic ? "true" : "false",
        ui_state.claude_tasks_available ? "true" : "false",
        ui_state.claude_tasks_stale ? "true" : "false",
        (unsigned long)ui_state.claude_working_count,
        (unsigned long)ui_state.claude_task_count,
        (unsigned long)ui_state.timer_remaining_s,
        ui_state.timer_running ? "true" : "false",
        (unsigned long)ui_state.timer_duration_s,
        ui_state.timer_completed ? "true" : "false",
        ui_state.game_active ? "true" : "false", fps,
        weather.available ? "true" : "false",
        weather.stale ? "true" : "false",
        weather.failed ? "true" : "false",
        (unsigned long)weather.age_s,
        (unsigned)weather.hourly_count, (unsigned)weather.daily_count, (double)weather.temperature_c, weather.code,
        weather.is_day ? "true" : "false",
        weather.fetch_state ? weather.fetch_state : "waiting", weather.http_status, weather.response_bytes, (int)weather.fetch_error, weather.tls_error, weather.tls_flags);
    /* A truncated object would be invalid JSON; report it rather than send it. */
    if (length <= 0 || length >= 2304) {
        free(response);
        return httpd_resp_send_err(request, HTTPD_500_INTERNAL_SERVER_ERROR, "Health report too large");
    }
    httpd_resp_set_type(request, "application/json");
    httpd_resp_set_hdr(request, "Cache-Control", "no-store");
    esp_err_t result = httpd_resp_sendstr(request, response);
    free(response);
    return result;
}

/* The raw ELF core dump from the last crash, for `idf.py coredump-info`. */
static esp_err_t core_dump_handler(httpd_req_t *request)
{
    const esp_partition_t *partition = esp_partition_find_first(ESP_PARTITION_TYPE_DATA, ESP_PARTITION_SUBTYPE_DATA_COREDUMP, NULL);
    size_t address, size;
    if (!partition || strcmp(core_dump_state(), "present") != 0 || esp_core_dump_image_get(&address, &size) != ESP_OK ||
        address < partition->address || size > partition->size || address - partition->address > partition->size - size)
        return httpd_resp_send_err(request, HTTPD_404_NOT_FOUND, "No core dump");
    httpd_resp_set_type(request, "application/octet-stream");
    httpd_resp_set_hdr(request, "Cache-Control", "no-store");
    char chunk[1024];
    for (size_t offset = 0; offset < size; offset += sizeof(chunk)) {
        size_t length = size - offset < sizeof(chunk) ? size - offset : sizeof(chunk);
        if (esp_partition_read(partition, address - partition->address + offset, chunk, length) != ESP_OK ||
            httpd_resp_send_chunk(request, chunk, length) != ESP_OK) return ESP_FAIL;
    }
    return httpd_resp_send_chunk(request, NULL, 0);
}

static bool header_number(httpd_req_t *request, const char *name, unsigned long minimum, unsigned long maximum, unsigned long *out)
{
    char value[12];
    if (httpd_req_get_hdr_value_str(request, name, value, sizeof(value)) != ESP_OK || !value[0]) return false;
    for (const char *p = value; *p; ++p) if (!isdigit((unsigned char)*p)) return false;
    errno = 0;
    *out = strtoul(value, NULL, 10);
    return errno == 0 && *out >= minimum && *out <= maximum;
}

/* POST /art: a square RGB565 little-endian cover, X-ClawPal-Art-Size pixels wide.
 * Telemetry names the cover by X-ClawPal-Art-Id; the music page shows it while they match. */
static esp_err_t art_handler(httpd_req_t *request)
{
    unsigned long id, size;
    if (!header_number(request, "X-ClawPal-Art-Id", 1, INT_MAX, &id) ||
        !header_number(request, "X-ClawPal-Art-Size", ART_MIN_SIZE, ART_MAX_SIZE, &size) ||
        request->content_len != size * size * 2)
        return httpd_resp_send_err(request, HTTPD_400_BAD_REQUEST, "Invalid cover");
    uint8_t *pixels = heap_caps_malloc(request->content_len, MALLOC_CAP_SPIRAM | MALLOC_CAP_8BIT);
    if (!pixels) return httpd_resp_send_err(request, HTTPD_500_INTERNAL_SERVER_ERROR, "No memory");
    size_t received = 0;
    while (received < request->content_len) {
        int n = httpd_req_recv(request, (char *)pixels + received, request->content_len - received);
        if (n <= 0) { ESP_LOGW(TAG, "/art body stopped at %u of %u bytes (%d)", (unsigned)received, (unsigned)request->content_len, n); free(pixels); return ESP_FAIL; }
        received += (size_t)n;
    }
    if (!board_lvgl_lock(1000)) {
        free(pixels);
        return httpd_resp_send_err(request, HTTPD_500_INTERNAL_SERVER_ERROR, BT(BT_DISPLAY_BUSY));
    }
    buddy_ui_set_album_art((uint32_t)id, (uint16_t)size, pixels);
    board_lvgl_unlock();
    httpd_resp_set_type(request, "application/json");
    return httpd_resp_sendstr(request, "{\"saved\":true}");
}

/* Reads a body whose length the caller has already bounded; NULL when it doesn't all arrive. */
static uint8_t *read_body(httpd_req_t *request, size_t extra)
{
    uint8_t *body = heap_caps_malloc(request->content_len + extra, MALLOC_CAP_SPIRAM | MALLOC_CAP_8BIT);
    if (!body) { ESP_LOGW(TAG, "%s: no memory for a %u-byte body", request->uri, (unsigned)request->content_len); return NULL; }
    size_t received = 0;
    while (received < request->content_len) {
        int n = httpd_req_recv(request, (char *)body + received, request->content_len - received);
        if (n <= 0) { ESP_LOGW(TAG, "%s body stopped at %u of %u bytes (%d)", request->uri, (unsigned)received, (unsigned)request->content_len, n); free(body); return NULL; }
        received += (size_t)n;
    }
    return body;
}

/* POST /shortcuts: the deck's look (labels, icons, colours). What each tile does stays on the PC. */
static esp_err_t shortcuts_handler(httpd_req_t *request)
{
    if (request->content_len <= 0 || request->content_len > BUDDY_SHORTCUT_BODY_MAX)
        return httpd_resp_send_err(request, HTTPD_400_BAD_REQUEST, "Invalid shortcuts");
    uint8_t *body = read_body(request, 1);
    if (!body) return httpd_resp_send_err(request, HTTPD_400_BAD_REQUEST, "Body not received");
    body[request->content_len] = 0;
    cJSON *json = cJSON_ParseWithLength((const char *)body, request->content_len + 1);
    free(body);
    buddy_shortcut_deck_t *deck = heap_caps_malloc(sizeof(*deck), MALLOC_CAP_SPIRAM | MALLOC_CAP_8BIT);
    bool valid = deck && buddy_shortcuts_parse(json, deck);
    cJSON_Delete(json);
    if (!valid) {
        free(deck);
        return httpd_resp_send_err(request, HTTPD_400_BAD_REQUEST, "Invalid shortcuts");
    }
    if (!board_lvgl_lock(1000)) {
        free(deck);
        return httpd_resp_send_err(request, HTTPD_500_INTERNAL_SERVER_ERROR, BT(BT_DISPLAY_BUSY));
    }
    buddy_shortcuts_page_set_deck(deck);
    board_lvgl_unlock();
    free(deck);
    httpd_resp_set_type(request, "application/json");
    return httpd_resp_sendstr(request, "{\"saved\":true}");
}

/* POST /lyrics: one song's lyrics, sent once per song. Telemetry names them by id and carries
 * only the timing, so the lines never have to cross Wi-Fi in time with the music. */
static esp_err_t lyrics_handler(httpd_req_t *request)
{
    if (request->content_len <= 0 || request->content_len > BUDDY_LYRICS_BODY_MAX)
        return httpd_resp_send_err(request, HTTPD_400_BAD_REQUEST, "Invalid lyrics");
    uint8_t *body = read_body(request, 1);
    if (!body) return httpd_resp_send_err(request, HTTPD_400_BAD_REQUEST, "Body not received");
    body[request->content_len] = 0;
    buddy_lyrics_t *lyrics = heap_caps_malloc(sizeof(*lyrics), MALLOC_CAP_SPIRAM | MALLOC_CAP_8BIT);
    bool valid = lyrics && buddy_lyrics_parse((const char *)body, request->content_len, lyrics);
    free(body);
    if (!valid) {
        free(lyrics);
        return httpd_resp_send_err(request, HTTPD_400_BAD_REQUEST, "Invalid lyrics");
    }
    if (!board_lvgl_lock(1000)) {
        free(lyrics);
        return httpd_resp_send_err(request, HTTPD_500_INTERNAL_SERVER_ERROR, BT(BT_DISPLAY_BUSY));
    }
    buddy_ui_set_lyrics(lyrics);
    board_lvgl_unlock();
    httpd_resp_set_type(request, "application/json");
    return httpd_resp_sendstr(request, "{\"saved\":true}");
}

/* ---- Plugins (docs/PLUGINS.md) ---- */
static bool query_number(httpd_req_t *request, const char *key, unsigned long maximum, unsigned long *out)
{
    char query[96], value[16], *end = NULL;
    if (httpd_req_get_url_query_str(request, query, sizeof(query)) != ESP_OK ||
        httpd_query_key_value(query, key, value, sizeof(value)) != ESP_OK || !value[0] || !isdigit((unsigned char)value[0])) return false;
    errno = 0;
    unsigned long number = strtoul(value, &end, 10);
    if (errno || *end || number > maximum) return false;
    *out = number;
    return true;
}

static esp_err_t plugin_error(httpd_req_t *request, buddy_plugin_error_t error)
{
    char body[64];
    snprintf(body, sizeof(body), "{\"error\":\"%s\"}", buddy_plugin_error_name(error));
    httpd_resp_set_status(request, error == BUDDY_PLUGIN_ERR_STORAGE ? HTTPD_500 : "409 Conflict");
    httpd_resp_set_type(request, "application/json");
    return httpd_resp_sendstr(request, body);
}

/* GET /plugins: what is installed. */
static esp_err_t plugins_get_handler(httpd_req_t *request)
{
    /* Six plugins with every name, icon line and setting their manifests allow fit in 64 KB. */
    enum { DESCRIBE_MAX = 65536 };
    char *body = heap_caps_malloc(DESCRIBE_MAX, MALLOC_CAP_SPIRAM | MALLOC_CAP_8BIT);
    if (!body || !buddy_plugins_describe(body, DESCRIBE_MAX)) { free(body); return httpd_resp_send_err(request, HTTPD_500_INTERNAL_SERVER_ERROR, "Plugins"); }
    httpd_resp_set_type(request, "application/json");
    esp_err_t result = httpd_resp_sendstr(request, body);
    free(body);
    return result;
}

/* POST /plugin?offset=N&total=T: one chunk of a package, in order; the last one installs. */
static esp_err_t plugin_upload_handler(httpd_req_t *request)
{
    unsigned long offset, total;
    if (!query_number(request, "offset", BUDDY_PLUGIN_PACKAGE_MAX, &offset) || !query_number(request, "total", BUDDY_PLUGIN_PACKAGE_MAX, &total) ||
        request->content_len <= 0 || request->content_len > BUDDY_PLUGIN_CHUNK_MAX)
        return plugin_error(request, BUDDY_PLUGIN_ERR_UPLOAD);
    uint8_t *chunk = read_body(request, 0);
    if (!chunk) return httpd_resp_send_err(request, HTTPD_400_BAD_REQUEST, "Body not received");
    char result[256];
    buddy_plugin_error_t error = buddy_plugins_upload((uint32_t)offset, chunk, (uint32_t)request->content_len, (uint32_t)total, result, sizeof(result));
    free(chunk);
    if (error != BUDDY_PLUGIN_OK) return plugin_error(request, error);
    httpd_resp_set_type(request, "application/json");
    return httpd_resp_sendstr(request, result);
}

/* POST /plugin-remove and /plugin-open: {"id":"..."}. Opening never trusts: an unverified plugin
 * still waits for a Trust tap on the display. */
static esp_err_t plugin_id_handler(httpd_req_t *request)
{
    if (request->content_len <= 0 || request->content_len > 128) return httpd_resp_send_err(request, HTTPD_400_BAD_REQUEST, "Invalid plugin");
    uint8_t *body = read_body(request, 1);
    if (!body) return httpd_resp_send_err(request, HTTPD_400_BAD_REQUEST, "Body not received");
    body[request->content_len] = 0;
    cJSON *root = cJSON_ParseWithLength((const char *)body, request->content_len);
    free(body);
    const char *id = cJSON_GetStringValue(cJSON_GetObjectItemCaseSensitive(root, "id"));
    bool remove = strcmp(request->uri, "/plugin-remove") == 0;
    bool found = id && strlen(id) <= BUDDY_PLUGIN_ID_MAX && (remove ? buddy_plugins_remove_id(id) : buddy_plugins_open_id(id));
    cJSON_Delete(root);
    if (!found) return httpd_resp_send_err(request, HTTPD_404_NOT_FOUND, "No such plugin");
    httpd_resp_set_type(request, "application/json");
    return httpd_resp_sendstr(request, remove ? "{\"removed\":true}" : "{\"opened\":true}");
}

/* POST /plugin-settings: {"id":"...","values":{"key":value,...}}. Each value is checked against
 * the plugin's manifest and kept in the plugin's own storage. */
static esp_err_t plugin_settings_handler(httpd_req_t *request)
{
    if (request->content_len <= 0 || request->content_len > 2048) return httpd_resp_send_err(request, HTTPD_400_BAD_REQUEST, "Invalid settings");
    uint8_t *body = read_body(request, 1);
    if (!body) return httpd_resp_send_err(request, HTTPD_400_BAD_REQUEST, "Body not received");
    body[request->content_len] = 0;
    cJSON *root = cJSON_ParseWithLength((const char *)body, request->content_len);
    free(body);
    const char *id = cJSON_GetStringValue(cJSON_GetObjectItemCaseSensitive(root, "id"));
    const cJSON *values = cJSON_GetObjectItemCaseSensitive(root, "values");
    char *text = id && strlen(id) <= BUDDY_PLUGIN_ID_MAX && cJSON_IsObject(values) ? cJSON_PrintUnformatted(values) : NULL;
    bool found = false;
    buddy_plugin_error_t error = text ? buddy_plugins_set_settings(id, text, strlen(text), &found) : BUDDY_PLUGIN_ERR_SETTINGS;
    cJSON_free(text);
    cJSON_Delete(root);
    if (text && !found) return httpd_resp_send_err(request, HTTPD_404_NOT_FOUND, "No such plugin");
    if (error != BUDDY_PLUGIN_OK) return plugin_error(request, error);
    httpd_resp_set_type(request, "application/json");
    return httpd_resp_sendstr(request, "{\"saved\":true}");
}

/* POST /pin: one pin's picture, a baseline JPEG. Telemetry names the pin; the display keeps
 * every pin's JPEG in PSRAM and decodes only the one on screen. */
static esp_err_t pin_handler(httpd_req_t *request)
{
    unsigned long id;
    if (!header_number(request, "X-ClawPal-Pin-Id", 1, 255, &id) ||
        request->content_len <= 0 || request->content_len > BUDDY_PIN_BODY_MAX)
        return httpd_resp_send_err(request, HTTPD_400_BAD_REQUEST, "Invalid pin");
    uint8_t *jpeg = read_body(request, 0);
    if (!jpeg) return httpd_resp_send_err(request, HTTPD_400_BAD_REQUEST, "Body not received");
    uint16_t width, height;
    if (!buddy_pin_jpeg_info(jpeg, request->content_len, &width, &height) ||
        !buddy_pin_size_fits(width, height, BOARD_DISPLAY_WIDTH, BOARD_DISPLAY_HEIGHT)) {
        free(jpeg);
        return httpd_resp_send_err(request, HTTPD_400_BAD_REQUEST, "Invalid pin picture");
    }
    if (!board_lvgl_lock(1000)) {
        free(jpeg);
        return httpd_resp_send_err(request, HTTPD_500_INTERNAL_SERVER_ERROR, BT(BT_DISPLAY_BUSY));
    }
    /* The page owns the JPEG from here, kept or freed. */
    bool kept = buddy_pins_page_put((uint8_t)id, jpeg, request->content_len);
    board_lvgl_unlock();
    httpd_resp_set_type(request, "application/json");
    return httpd_resp_sendstr(request, kept ? "{\"saved\":true}" : "{\"saved\":false}");
}

/* POST /printer-camera: the latest still from one printer's camera, a baseline JPEG the PC takes
 * every few seconds. Decoded before the UI is locked, shown at once. */
static esp_err_t printer_camera_handler(httpd_req_t *request)
{
    unsigned long id;
    if (!header_number(request, "X-ClawPal-Printer-Id", 1, 255, &id) ||
        request->content_len <= 0 || request->content_len > BUDDY_PRINTER_CAMERA_MAX_BYTES)
        return httpd_resp_send_err(request, HTTPD_400_BAD_REQUEST, "Invalid camera still");
    uint8_t *jpeg = read_body(request, 0);
    if (!jpeg) return httpd_resp_send_err(request, HTTPD_400_BAD_REQUEST, "Body not received");
    buddy_printer_still_t still;
    bool decoded = buddy_printer_camera_decode(jpeg, request->content_len, &still);
    free(jpeg);
    if (!decoded) return httpd_resp_send_err(request, HTTPD_400_BAD_REQUEST, "Invalid camera still");
    if (!board_lvgl_lock(1000)) {
        free(still.pixels);
        free(still.thumb);
        return httpd_resp_send_err(request, HTTPD_500_INTERNAL_SERVER_ERROR, BT(BT_DISPLAY_BUSY));
    }
    buddy_printer_camera_store((uint8_t)id, &still);
    board_lvgl_unlock();
    httpd_resp_set_type(request, "application/json");
    return httpd_resp_sendstr(request, "{\"saved\":true}");
}

/* GET /clock: the display's millisecond clock, the one lyrics reference points are given in.
 * The PC times a few of these to learn how this clock relates to its own. */
static esp_err_t clock_handler(httpd_req_t *request)
{
    char body[32];
    snprintf(body, sizeof(body), "{\"ms\":%lu}", (unsigned long)lv_tick_get());
    httpd_resp_set_type(request, "application/json");
    httpd_resp_set_hdr(request, "Cache-Control", "no-store");
    return httpd_resp_sendstr(request, body);
}

/* POST /shortcut-icon: one tile's own app icon, for the deck revision it was made for. */
static esp_err_t shortcut_icon_handler(httpd_req_t *request)
{
    unsigned long rev, slot;
    if (!header_number(request, "X-ClawPal-Shortcut-Rev", 1, BUDDY_SHORTCUT_MAX_REV, &rev) ||
        !header_number(request, "X-ClawPal-Shortcut-Slot", 0, BUDDY_SHORTCUT_SLOTS - 1, &slot) ||
        request->content_len != BUDDY_SHORTCUT_ICON_BYTES)
        return httpd_resp_send_err(request, HTTPD_400_BAD_REQUEST, "Invalid icon");
    uint8_t *pixels = read_body(request, 0);
    if (!pixels) return httpd_resp_send_err(request, HTTPD_400_BAD_REQUEST, "Body not received");
    if (!board_lvgl_lock(1000)) {
        free(pixels);
        return httpd_resp_send_err(request, HTTPD_500_INTERNAL_SERVER_ERROR, BT(BT_DISPLAY_BUSY));
    }
    /* The page owns the pixels from here, or frees them when the deck has moved on. */
    bool kept = buddy_shortcuts_page_set_icon((uint32_t)rev, (unsigned)slot, pixels);
    board_lvgl_unlock();
    httpd_resp_set_type(request, "application/json");
    return httpd_resp_sendstr(request, kept ? "{\"saved\":true}" : "{\"saved\":false}");
}

/* An Audio channel's app icon, sent once per channel per connection. */
static esp_err_t mixer_icon_handler(httpd_req_t *request)
{
    unsigned long id;
    if (!header_number(request, "X-ClawPal-Mixer-Id", 0, BUDDY_MIXER_MAX_ID, &id) ||
        request->content_len != BUDDY_SHORTCUT_ICON_BYTES)
        return httpd_resp_send_err(request, HTTPD_400_BAD_REQUEST, "Invalid icon");
    uint8_t *pixels = read_body(request, 0);
    if (!pixels) return httpd_resp_send_err(request, HTTPD_400_BAD_REQUEST, "Body not received");
    if (!board_lvgl_lock(1000)) {
        free(pixels);
        return httpd_resp_send_err(request, HTTPD_500_INTERNAL_SERVER_ERROR, BT(BT_DISPLAY_BUSY));
    }
    bool kept = buddy_audio_page_set_icon((unsigned)id, pixels);
    board_lvgl_unlock();
    httpd_resp_set_type(request, "application/json");
    return httpd_resp_sendstr(request, kept ? "{\"saved\":true}" : "{\"saved\":false}");
}

static esp_err_t snapshot_handler(httpd_req_t *request)
{
    if (!board_lvgl_lock(2000)) {
        return httpd_resp_send_err(request, HTTPD_500_INTERNAL_SERVER_ERROR, BT(BT_DISPLAY_BUSY));
    }
    lv_img_dsc_t *snapshot = lv_snapshot_take(lv_scr_act(), LV_IMG_CF_TRUE_COLOR);
    board_lvgl_unlock();
    if (!snapshot) {
        return httpd_resp_send_err(request, HTTPD_500_INTERNAL_SERVER_ERROR, BT(BT_SNAPSHOT_UNAVAILABLE));
    }
    char width[12], height[12];
    snprintf(width, sizeof(width), "%u", (unsigned)snapshot->header.w);
    snprintf(height, sizeof(height), "%u", (unsigned)snapshot->header.h);
    httpd_resp_set_type(request, "application/octet-stream");
    httpd_resp_set_hdr(request, "X-Width", width);
    httpd_resp_set_hdr(request, "X-Height", height);
    httpd_resp_set_hdr(request, "X-Format", "RGB565-LE");
    httpd_resp_set_hdr(request, "Cache-Control", "no-store");
    esp_err_t result = httpd_resp_send(request, (const char *)snapshot->data, snapshot->data_size);
    lv_snapshot_free(snapshot);
    return result;
}

static cJSON *read_settings_json(httpd_req_t *request)
{
    if (request->content_len <= 0 || request->content_len > 1535) return NULL;
    char body[1536]; int received = 0;
    while (received < request->content_len) {
        int n = httpd_req_recv(request, body + received, request->content_len - received);
        if (n <= 0) return NULL;
        received += n;
    }
    body[received] = 0;
    return cJSON_ParseWithLength(body, received + 1);
}

static esp_err_t settings_get_handler(httpd_req_t *request)
{
    buddy_settings_t settings = buddy_settings_get();
    cJSON *json = buddy_settings_json(&settings);
    if (!json) return ESP_ERR_NO_MEM;
    cJSON_AddStringToObject(json, "version", esp_app_get_description()->version);
    buddy_wifi_status_t wifi;
    buddy_wifi_status(&wifi);
    cJSON_AddStringToObject(json, "wifi_ssid", wifi.ssid);
    cJSON_AddStringToObject(json, "model", CLAWPAL_BOARD_NAME);
    char *response = cJSON_PrintUnformatted(json); cJSON_Delete(json);
    if (!response) return ESP_ERR_NO_MEM;
    httpd_resp_set_type(request, "application/json");
    httpd_resp_set_hdr(request, "Cache-Control", "no-store");
    esp_err_t result = httpd_resp_sendstr(request, response); free(response); return result;
}

static esp_err_t settings_handler(httpd_req_t *request)
{
    cJSON *json = read_settings_json(request); buddy_settings_t settings;
    const cJSON *schema = cJSON_GetObjectItemCaseSensitive(json,"schema");
    bool valid = cJSON_IsNumber(schema) && schema->valuedouble == BUDDY_SETTINGS_SCHEMA && buddy_settings_parse(json, &settings); cJSON_Delete(json);
    if (!valid) return httpd_resp_send_err(request, HTTPD_400_BAD_REQUEST, BT(BT_INVALID_DISPLAY_SETTINGS));
    /* A new look is applied by the main loop's restart, a few seconds after this reply. */
    bool restarting = buddy_settings_restart_needed(&settings);
    if (buddy_settings_save(&settings) != ESP_OK)
        return httpd_resp_send_err(request, HTTPD_500_INTERNAL_SERVER_ERROR, BT(BT_COULD_NOT_SAVE_SETTINGS));
    char reply[64];
    snprintf(reply, sizeof(reply), "{\"saved\":true,\"restarting\":%s,\"schema\":%d}", restarting ? "true" : "false", BUDDY_SETTINGS_SCHEMA);
    httpd_resp_set_type(request, "application/json");
    return httpd_resp_sendstr(request, reply);
}

static esp_err_t start_monitor_server(void)
{
    httpd_config_t config = HTTPD_DEFAULT_CONFIG();
    config.server_port = MONITOR_PORT;
    config.ctrl_port = MONITOR_PORT + 1;
    config.stack_size = 8192;
    /* The telemetry socket and the PC's uploads (cover, Shortcuts, icons, lyrics, the clock, pins)
     * at once. With fewer, the least recently used purge could close the telemetry socket and
     * set the PC reconnecting in a loop. 7 + the server's own 3 stay well inside lwIP's 16. */
    config.max_open_sockets = 7;
    config.max_uri_handlers = 24;
    config.lru_purge_enable = true;
    config.close_fn = close_session;
    config.open_fn = loopback_only;
    config.recv_wait_timeout = 3;
    config.send_wait_timeout = 3;
    ESP_RETURN_ON_ERROR(httpd_start(&monitor_server, &config), TAG, "Monitor HTTP server");
    const httpd_uri_t websocket = {
        .uri = "/monitor", .method = HTTP_GET, .handler = websocket_handler,
        .is_websocket = true, .ws_pre_handshake_cb = websocket_handshake,
        .handle_ws_control_frames = true,
    };
    const httpd_uri_t settings_read = {.uri = "/settings", .method = HTTP_GET, .handler = settings_get_handler};
    ESP_RETURN_ON_ERROR(httpd_register_uri_handler(monitor_server, &settings_read), TAG, "Read settings URI");
    const httpd_uri_t settings = {.uri = "/settings", .method = HTTP_POST, .handler = settings_handler};
    ESP_RETURN_ON_ERROR(httpd_register_uri_handler(monitor_server, &settings), TAG, "Settings URI");
    const httpd_uri_t health = {.uri = "/health", .method = HTTP_GET, .handler = health_handler};
    const httpd_uri_t snapshot = {.uri = "/snapshot", .method = HTTP_GET, .handler = snapshot_handler};
    const httpd_uri_t core_dump = {.uri = "/coredump", .method = HTTP_GET, .handler = core_dump_handler};
    const httpd_uri_t art = {.uri = "/art", .method = HTTP_POST, .handler = art_handler};
    ESP_RETURN_ON_ERROR(httpd_register_uri_handler(monitor_server, &websocket), TAG, "WebSocket URI");
    ESP_RETURN_ON_ERROR(httpd_register_uri_handler(monitor_server, &health), TAG, "Health URI");
    ESP_RETURN_ON_ERROR(httpd_register_uri_handler(monitor_server, &core_dump), TAG, "Core dump URI");
    ESP_RETURN_ON_ERROR(httpd_register_uri_handler(monitor_server, &art), TAG, "Cover URI");
    const httpd_uri_t shortcuts = {.uri = "/shortcuts", .method = HTTP_POST, .handler = shortcuts_handler};
    const httpd_uri_t shortcut_icon = {.uri = "/shortcut-icon", .method = HTTP_POST, .handler = shortcut_icon_handler};
    ESP_RETURN_ON_ERROR(httpd_register_uri_handler(monitor_server, &shortcuts), TAG, "Shortcuts URI");
    ESP_RETURN_ON_ERROR(httpd_register_uri_handler(monitor_server, &shortcut_icon), TAG, "Shortcut icon URI");
    const httpd_uri_t mixer_icon = {.uri = "/mixer-icon", .method = HTTP_POST, .handler = mixer_icon_handler};
    ESP_RETURN_ON_ERROR(httpd_register_uri_handler(monitor_server, &mixer_icon), TAG, "Mixer icon URI");
    const httpd_uri_t lyrics = {.uri = "/lyrics", .method = HTTP_POST, .handler = lyrics_handler};
    const httpd_uri_t clock_uri = {.uri = "/clock", .method = HTTP_GET, .handler = clock_handler};
    ESP_RETURN_ON_ERROR(httpd_register_uri_handler(monitor_server, &lyrics), TAG, "Lyrics URI");
    ESP_RETURN_ON_ERROR(httpd_register_uri_handler(monitor_server, &clock_uri), TAG, "Clock URI");
    const httpd_uri_t pin = {.uri = "/pin", .method = HTTP_POST, .handler = pin_handler};
    ESP_RETURN_ON_ERROR(httpd_register_uri_handler(monitor_server, &pin), TAG, "Pin URI");
    const httpd_uri_t printer_camera = {.uri = "/printer-camera", .method = HTTP_POST, .handler = printer_camera_handler};
    ESP_RETURN_ON_ERROR(httpd_register_uri_handler(monitor_server, &printer_camera), TAG, "Printer camera URI");
    const httpd_uri_t plugins_read = {.uri = "/plugins", .method = HTTP_GET, .handler = plugins_get_handler};
    const httpd_uri_t plugin_upload = {.uri = "/plugin", .method = HTTP_POST, .handler = plugin_upload_handler};
    const httpd_uri_t plugin_remove = {.uri = "/plugin-remove", .method = HTTP_POST, .handler = plugin_id_handler};
    const httpd_uri_t plugin_open = {.uri = "/plugin-open", .method = HTTP_POST, .handler = plugin_id_handler};
    const httpd_uri_t plugin_settings = {.uri = "/plugin-settings", .method = HTTP_POST, .handler = plugin_settings_handler};
    ESP_RETURN_ON_ERROR(httpd_register_uri_handler(monitor_server, &plugins_read), TAG, "Plugins URI");
    ESP_RETURN_ON_ERROR(httpd_register_uri_handler(monitor_server, &plugin_upload), TAG, "Plugin upload URI");
    ESP_RETURN_ON_ERROR(httpd_register_uri_handler(monitor_server, &plugin_remove), TAG, "Plugin remove URI");
    ESP_RETURN_ON_ERROR(httpd_register_uri_handler(monitor_server, &plugin_open), TAG, "Plugin open URI");
    ESP_RETURN_ON_ERROR(httpd_register_uri_handler(monitor_server, &plugin_settings), TAG, "Plugin settings URI");
    return httpd_register_uri_handler(monitor_server, &snapshot);
}


/* Whether the PC is live: a WebSocket that has sent a report within PC_TIMEOUT_US. A silent one is
 * closed, so the PC reconnects. */
static void connection_task(void *argument)
{
    bool started = false;
    while (true) {
        int64_t now = esp_timer_get_time();
        xSemaphoreTake(state_lock, portMAX_DELAY);
        expire_music_command_locked(now);
        bool online = has_report && companion_fd >= 0 && now - last_frame_us <= PC_TIMEOUT_US;
        int stale_fd = (companion_fd >= 0 && now - last_frame_us > PC_TIMEOUT_US) ? companion_fd : -1;
        if (stale_fd >= 0) {
            companion_fd = -1;
            has_report = false;
            invalidate_companion_locked();
        }
        xSemaphoreGive(state_lock);
        if (stale_fd >= 0) httpd_sess_trigger_close(monitor_server, stale_fd);
        buddy_connection_state_t state = online ? BUDDY_PC_CONNECTED : BUDDY_PC_OFFLINE;
        if (!started || published_state != state) {
            publish_state(state, online ? BT(BT_LIVE_OVER_USB) : BT(BT_WAITING_FOR_YOUR_PC));
            started = true;
        }
        vTaskDelay(pdMS_TO_TICKS(500));
    }
}

esp_err_t buddy_network_start(const buddy_network_callbacks_t *requested_callbacks)
{
    if (state_lock) return ESP_ERR_INVALID_STATE;
    if (requested_callbacks) callbacks = *requested_callbacks;
    uint8_t mac[6];
    ESP_RETURN_ON_ERROR(esp_read_mac(mac, ESP_MAC_WIFI_STA), TAG, "Device identifier");
    snprintf(device_id, sizeof(device_id), "%02x%02x%02x%02x%02x%02x",
             mac[0], mac[1], mac[2], mac[3], mac[4], mac[5]);
    state_lock = xSemaphoreCreateMutex();
    music_command_queue = xQueueCreate(1, sizeof(uint32_t));
    if (!state_lock || !music_command_queue) return ESP_ERR_NO_MEM;
    ESP_RETURN_ON_ERROR(esp_netif_init(), TAG, "Network stack");
    esp_err_t result = esp_event_loop_create_default();
    if (result != ESP_OK && result != ESP_ERR_INVALID_STATE) return result;
    /* The PC reaches this server only through the USB port (buddy_usb_link.h). */
    ESP_RETURN_ON_ERROR(start_monitor_server(), TAG, "Monitor service");
    ESP_RETURN_ON_ERROR(buddy_usb_link_start(MONITOR_PORT), TAG, "USB link");
    /* Wi-Fi only for the display's own internet (weather, time); the Wi-Fi app sets it up. */
    esp_err_t wifi_result = buddy_wifi_start();
    if (wifi_result != ESP_OK) ESP_LOGW(TAG, "Wi-Fi unavailable: %s", esp_err_to_name(wifi_result));
    if (xTaskCreate(connection_task, "buddy_connection", 5120, NULL, 3, NULL) != pdPASS ||
        xTaskCreate(music_control_task, "buddy_music_tx", 3072, NULL, 3, NULL) != pdPASS) {
        return ESP_ERR_NO_MEM;
    }
    ESP_LOGI(TAG, "USB monitor ready");
    return ESP_OK;
}
