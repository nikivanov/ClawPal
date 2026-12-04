/* The display's own Wi-Fi in USB-link builds; see buddy_wifi.h. */
#include "buddy_wifi.h"

#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include "esp_check.h"
#include "esp_err.h"
#include "esp_event.h"
#include "esp_log.h"
#include "esp_netif.h"
#include "esp_timer.h"
#include "esp_wifi.h"
#include "freertos/FreeRTOS.h"
#include "freertos/semphr.h"
#include "freertos/task.h"
#include "nvs.h"

#ifndef CLAWPAL_USB_LINK
#define CLAWPAL_USB_LINK 0
#endif

static const char *TAG = "buddy_wifi";
/* A join that has no address by then has failed. */
#define JOIN_TIMEOUT_US (25LL * 1000 * 1000)
/* Two misses in a row before "not found": one scan can miss a network that is there. */
#define JOIN_NOT_FOUND_TRIES 2
#define SCAN_RECORDS 40
/* Seconds between attempts to rejoin the saved network, then every minute. */
static const uint8_t retry_s[] = {2, 5, 10, 30, 60};

static struct {
    SemaphoreHandle_t lock;
    esp_timer_handle_t retry_timer, join_timer;
    unsigned retries;
    char ssid[33], password[65];            /* the saved network */
    char join_password[65];                 /* a join in progress, until it ends */
    bool joining;
    unsigned join_misses;
    buddy_wifi_status_t status;
    buddy_wifi_network_t networks[BUDDY_WIFI_MAX_NETWORKS];
    unsigned network_count;
} wf;

static void lock(void) { xSemaphoreTake(wf.lock, portMAX_DELAY); }
static void unlock(void) { xSemaphoreGive(wf.lock); }

bool buddy_wifi_supported(void) { return CLAWPAL_USB_LINK; }

bool buddy_wifi_password_valid(const char *password)
{
    size_t length = password ? strlen(password) : 0;
    if (!password || length == 0) return password != NULL;
    if (length == 64) {
        for (const char *p = password; *p; ++p) if (!strchr("0123456789abcdefABCDEF", *p)) return false;
        return true;
    }
    if (length < 8 || length > 63) return false;
    for (const char *p = password; *p; ++p) if (*p < 0x20 || *p > 0x7e) return false;
    return true;
}

static esp_err_t apply_config(const char *ssid, const char *password)
{
    wifi_config_t station = {0};
    strlcpy((char *)station.sta.ssid, ssid, sizeof(station.sta.ssid));
    memcpy(station.sta.password, password, strnlen(password, sizeof(station.sta.password)));
    /* An explicit WPA2 floor keeps a passworded network from being joined as an open look-alike. */
    station.sta.threshold.authmode = password[0] ? WIFI_AUTH_WPA2_PSK : WIFI_AUTH_OPEN;
    station.sta.pmf_cfg.capable = true;
    station.sta.pmf_cfg.required = false;
    station.sta.sae_pwe_h2e = WPA3_SAE_PWE_BOTH;
    esp_err_t result = esp_wifi_set_config(WIFI_IF_STA, &station);
    memset(&station, 0, sizeof(station));
    return result;
}

static void schedule_retry(void)
{
    unsigned step = wf.retries < sizeof(retry_s) ? wf.retries : sizeof(retry_s) - 1;
    ++wf.retries;
    esp_timer_stop(wf.retry_timer);
    esp_timer_start_once(wf.retry_timer, (uint64_t)retry_s[step] * 1000000ULL);
}

static void retry_fired(void *argument)
{
    (void)argument;
    lock();
    bool go = wf.ssid[0] && !wf.joining && !wf.status.scanning && wf.status.link != BUDDY_WIFI_LINK_UP;
    unlock();
    if (go && esp_wifi_connect() != ESP_OK) { lock(); schedule_retry(); unlock(); }
}

static esp_err_t save_network(const char *ssid, const char *password)
{
    nvs_handle_t nvs;
    esp_err_t result = nvs_open("buddy", NVS_READWRITE, &nvs);
    if (result != ESP_OK) return result;
    if (ssid) {
        result = nvs_set_str(nvs, "ssid", ssid);
        if (result == ESP_OK) result = nvs_set_str(nvs, "password", password);
    } else {
        result = nvs_erase_key(nvs, "ssid");
        if (result == ESP_ERR_NVS_NOT_FOUND) result = ESP_OK;
        esp_err_t second = nvs_erase_key(nvs, "password");
        if (result == ESP_OK && second != ESP_ERR_NVS_NOT_FOUND) result = second;
    }
    if (result == ESP_OK) result = nvs_commit(nvs);
    nvs_close(nvs);
    return result;
}

/* Ends a join that didn't work and goes back to the saved network. Call without the lock. */
static void fail_join(buddy_wifi_join_t result)
{
    lock();
    if (!wf.joining) { unlock(); return; }
    wf.joining = false;
    wf.status.join = result;
    memset(wf.join_password, 0, sizeof(wf.join_password));
    char ssid[33], password[65];
    strlcpy(ssid, wf.ssid, sizeof(ssid));
    strlcpy(password, wf.password, sizeof(password));
    wf.status.link = ssid[0] ? BUDDY_WIFI_LINK_CONNECTING : BUDDY_WIFI_LINK_NONE;
    wf.retries = 0;
    unlock();
    esp_timer_stop(wf.join_timer);
    ESP_LOGI(TAG, "Join of \"%s\" ended (%d); back to %s", wf.status.join_ssid, (int)result, ssid[0] ? ssid : "no network");
    esp_wifi_disconnect();
    apply_config(ssid, password);
    memset(password, 0, sizeof(password));
    if (ssid[0] && esp_wifi_connect() != ESP_OK) { lock(); schedule_retry(); unlock(); }
}

static void join_timed_out(void *argument) { (void)argument; fail_join(BUDDY_WIFI_JOIN_FAILED); }

static bool wrong_password(uint8_t reason)
{
    return reason == WIFI_REASON_AUTH_FAIL || reason == WIFI_REASON_4WAY_HANDSHAKE_TIMEOUT ||
           reason == WIFI_REASON_HANDSHAKE_TIMEOUT || reason == WIFI_REASON_AUTH_EXPIRE ||
           reason == WIFI_REASON_MIC_FAILURE || reason == WIFI_REASON_802_1X_AUTH_FAILED;
}

static bool not_found(uint8_t reason)
{
    return reason == WIFI_REASON_NO_AP_FOUND || reason == WIFI_REASON_NO_AP_FOUND_W_COMPATIBLE_SECURITY ||
           reason == WIFI_REASON_NO_AP_FOUND_IN_AUTHMODE_THRESHOLD || reason == WIFI_REASON_NO_AP_FOUND_IN_RSSI_THRESHOLD;
}

/* Networks the display can join with a password or none: personal WPA2/WPA3 and open ones. */
static bool joinable(wifi_auth_mode_t mode, bool *secured)
{
    *secured = mode != WIFI_AUTH_OPEN;
    return mode == WIFI_AUTH_OPEN || mode == WIFI_AUTH_WPA2_PSK || mode == WIFI_AUTH_WPA_WPA2_PSK ||
           mode == WIFI_AUTH_WPA3_PSK || mode == WIFI_AUTH_WPA2_WPA3_PSK || mode == WIFI_AUTH_WPA3_EXT_PSK ||
           mode == WIFI_AUTH_WPA3_EXT_PSK_MIXED_MODE;
}

static void scan_finished(bool ok)
{
    buddy_wifi_network_t found[BUDDY_WIFI_MAX_NETWORKS];
    unsigned count = 0;
    uint16_t records = SCAN_RECORDS;
    wifi_ap_record_t *list = ok ? calloc(records, sizeof(*list)) : NULL;
    if (list && esp_wifi_scan_get_ap_records(&records, list) == ESP_OK) {
        for (unsigned i = 0; i < records; ++i) {
            const char *name = (const char *)list[i].ssid;
            bool secured;
            if (!name[0] || !joinable(list[i].authmode, &secured)) continue;
            unsigned at = 0;
            while (at < count && strcmp(found[at].ssid, name) != 0) ++at;
            if (at < count) {  /* the same network from another access point: keep the strongest */
                if (list[i].rssi > found[at].rssi) found[at].rssi = list[i].rssi;
                continue;
            }
            if (count == BUDDY_WIFI_MAX_NETWORKS) continue;
            strlcpy(found[count].ssid, name, sizeof(found[count].ssid));
            found[count].rssi = list[i].rssi;
            found[count].secured = secured;
            ++count;
        }
    } else {
        esp_wifi_clear_ap_list();
        ok = false;
    }
    free(list);
    for (unsigned i = 1; i < count; ++i)  /* strongest first */
        for (unsigned j = i; j > 0 && found[j].rssi > found[j - 1].rssi; --j) {
            buddy_wifi_network_t t = found[j]; found[j] = found[j - 1]; found[j - 1] = t;
        }
    lock();
    memcpy(wf.networks, found, sizeof(found));
    wf.network_count = count;
    wf.status.scanning = false;
    wf.status.scan_failed = !ok;
    ++wf.status.scan_generation;
    bool rejoin = wf.ssid[0] && !wf.joining && wf.status.link != BUDDY_WIFI_LINK_UP;
    if (rejoin) wf.retries = 0;
    unlock();
    if (rejoin && esp_wifi_connect() != ESP_OK) { lock(); schedule_retry(); unlock(); }
}

static void on_event(void *argument, esp_event_base_t base, int32_t id, void *data)
{
    (void)argument;
    if (base == WIFI_EVENT && id == WIFI_EVENT_STA_START) {
        lock(); bool go = wf.ssid[0]; unlock();
        if (go) esp_wifi_connect();
    } else if (base == WIFI_EVENT && id == WIFI_EVENT_STA_DISCONNECTED) {
        uint8_t reason = ((const wifi_event_sta_disconnected_t *)data)->reason;
        lock();
        wf.status.ip[0] = '\0';
        if (wf.joining) {
            /* Our own disconnect, as the join began, says nothing about the new network. */
            buddy_wifi_join_t result = reason == WIFI_REASON_ASSOC_LEAVE ? BUDDY_WIFI_JOIN_TRYING :
                wrong_password(reason) ? BUDDY_WIFI_JOIN_WRONG_PASSWORD :
                not_found(reason) && ++wf.join_misses >= JOIN_NOT_FOUND_TRIES ? BUDDY_WIFI_JOIN_NOT_FOUND : BUDDY_WIFI_JOIN_TRYING;
            bool again = result == BUDDY_WIFI_JOIN_TRYING && reason != WIFI_REASON_ASSOC_LEAVE;
            unlock();
            ESP_LOGI(TAG, "Join attempt disconnected, reason %u", reason);
            if (result != BUDDY_WIFI_JOIN_TRYING) fail_join(result);
            else if (again) esp_wifi_connect();
            return;
        }
        wf.status.link = wf.ssid[0] ? BUDDY_WIFI_LINK_CONNECTING : BUDDY_WIFI_LINK_NONE;
        bool retry = wf.ssid[0] && !wf.status.scanning;
        if (retry) schedule_retry();
        unlock();
        ESP_LOGI(TAG, "Disconnected, reason %u", reason);
    } else if (base == WIFI_EVENT && id == WIFI_EVENT_SCAN_DONE) {
        scan_finished(((const wifi_event_sta_scan_done_t *)data)->status == 0);
    } else if (base == IP_EVENT && id == IP_EVENT_STA_GOT_IP) {
        const ip_event_got_ip_t *event = data;
        char ssid[33] = "", password[65] = "";
        lock();
        snprintf(wf.status.ip, sizeof(wf.status.ip), IPSTR, IP2STR(&event->ip_info.ip));
        wf.status.link = BUDDY_WIFI_LINK_UP;
        wf.retries = 0;
        bool joined = wf.joining;
        if (joined) {
            strlcpy(ssid, wf.status.join_ssid, sizeof(ssid));
            strlcpy(password, wf.join_password, sizeof(password));
        }
        unlock();
        if (joined) {
            esp_timer_stop(wf.join_timer);
            esp_err_t saved = save_network(ssid, password);
            lock();
            wf.joining = false;
            memset(wf.join_password, 0, sizeof(wf.join_password));
            if (saved == ESP_OK) {
                strlcpy(wf.ssid, ssid, sizeof(wf.ssid));
                strlcpy(wf.password, password, sizeof(wf.password));
                strlcpy(wf.status.ssid, ssid, sizeof(wf.status.ssid));
            }
            wf.status.join = saved == ESP_OK ? BUDDY_WIFI_JOIN_JOINED : BUDDY_WIFI_JOIN_FAILED;
            unlock();
            memset(password, 0, sizeof(password));
            ESP_LOGI(TAG, "Joined \"%s\"%s", ssid, saved == ESP_OK ? " and saved it" : ", but couldn't save it");
        }
        ESP_LOGI(TAG, "Connected, address " IPSTR, IP2STR(&event->ip_info.ip));
    } else if (base == IP_EVENT && id == IP_EVENT_STA_LOST_IP) {
        lock(); wf.status.ip[0] = '\0'; unlock();
    }
}

int buddy_wifi_start(void)
{
    if (!CLAWPAL_USB_LINK) return ESP_ERR_NOT_SUPPORTED;
    if (wf.lock) return ESP_ERR_INVALID_STATE;
    wf.lock = xSemaphoreCreateMutex();
    if (!wf.lock) return ESP_ERR_NO_MEM;
    nvs_handle_t nvs;
    if (nvs_open("buddy", NVS_READONLY, &nvs) == ESP_OK) {
        size_t size = sizeof(wf.ssid);
        if (nvs_get_str(nvs, "ssid", wf.ssid, &size) != ESP_OK) wf.ssid[0] = '\0';
        size = sizeof(wf.password);
        if (nvs_get_str(nvs, "password", wf.password, &size) != ESP_OK) wf.password[0] = '\0';
        nvs_close(nvs);
    }
    strlcpy(wf.status.ssid, wf.ssid, sizeof(wf.status.ssid));
    wf.status.link = wf.ssid[0] ? BUDDY_WIFI_LINK_CONNECTING : BUDDY_WIFI_LINK_NONE;

    const esp_timer_create_args_t retry = {.callback = retry_fired, .name = "wifi_retry"};
    const esp_timer_create_args_t join = {.callback = join_timed_out, .name = "wifi_join"};
    ESP_RETURN_ON_ERROR(esp_timer_create(&retry, &wf.retry_timer), TAG, "Retry timer");
    ESP_RETURN_ON_ERROR(esp_timer_create(&join, &wf.join_timer), TAG, "Join timer");
    esp_netif_t *station = esp_netif_create_default_wifi_sta();
    if (!station) return ESP_ERR_NO_MEM;
    ESP_RETURN_ON_ERROR(esp_netif_set_hostname(station, "clawpal"), TAG, "Hostname");
    wifi_init_config_t init = WIFI_INIT_CONFIG_DEFAULT();
    ESP_RETURN_ON_ERROR(esp_wifi_init(&init), TAG, "Wi-Fi driver");
    ESP_RETURN_ON_ERROR(esp_event_handler_register(WIFI_EVENT, ESP_EVENT_ANY_ID, on_event, NULL), TAG, "Wi-Fi events");
    ESP_RETURN_ON_ERROR(esp_event_handler_register(IP_EVENT, IP_EVENT_STA_GOT_IP, on_event, NULL), TAG, "IP events");
    ESP_RETURN_ON_ERROR(esp_event_handler_register(IP_EVENT, IP_EVENT_STA_LOST_IP, on_event, NULL), TAG, "IP events");
    ESP_RETURN_ON_ERROR(esp_wifi_set_storage(WIFI_STORAGE_RAM), TAG, "Wi-Fi runtime storage");
    ESP_RETURN_ON_ERROR(esp_wifi_set_mode(WIFI_MODE_STA), TAG, "Station mode");
    if (wf.ssid[0]) ESP_RETURN_ON_ERROR(apply_config(wf.ssid, wf.password), TAG, "Station config");
    ESP_RETURN_ON_ERROR(esp_wifi_start(), TAG, "Wi-Fi start");
    ESP_LOGI(TAG, "Wi-Fi for internet only; %s", wf.ssid[0] ? "joining the saved network" : "no network saved");
    return ESP_OK;
}

void buddy_wifi_status(buddy_wifi_status_t *out)
{
    memset(out, 0, sizeof(*out));
    if (!wf.lock) return;
    lock();
    *out = wf.status;
    unlock();
    wifi_ap_record_t ap;
    if (out->link == BUDDY_WIFI_LINK_UP && esp_wifi_sta_get_ap_info(&ap) == ESP_OK) out->rssi = ap.rssi;
}

bool buddy_wifi_connected(void)
{
    if (!wf.lock) return false;
    lock();
    bool connected = wf.status.link == BUDDY_WIFI_LINK_UP;
    unlock();
    return connected;
}

bool buddy_wifi_scan(void)
{
    if (!wf.lock) return false;
    lock();
    if (wf.status.scanning) { unlock(); return true; }
    if (wf.joining) { unlock(); return false; }
    wf.status.scanning = true;
    bool idle_attempt = wf.ssid[0] && wf.status.link != BUDDY_WIFI_LINK_UP;
    unlock();
    /* A scan can't run while the station is trying to join; pause the attempts until it ends. */
    if (idle_attempt) {
        esp_timer_stop(wf.retry_timer);
        esp_wifi_disconnect();
    }
    esp_err_t result = esp_wifi_scan_start(NULL, false);
    if (result == ESP_ERR_WIFI_STATE) {
        vTaskDelay(pdMS_TO_TICKS(150));
        result = esp_wifi_scan_start(NULL, false);
    }
    if (result != ESP_OK) {
        ESP_LOGW(TAG, "Scan didn't start: %s", esp_err_to_name(result));
        scan_finished(false);
        return false;
    }
    return true;
}

unsigned buddy_wifi_networks(buddy_wifi_network_t *out, unsigned max)
{
    if (!wf.lock) return 0;
    lock();
    unsigned count = wf.network_count < max ? wf.network_count : max;
    memcpy(out, wf.networks, count * sizeof(*out));
    unlock();
    return count;
}

bool buddy_wifi_join(const char *ssid, const char *password)
{
    size_t length = ssid ? strlen(ssid) : 0;
    if (!wf.lock || length == 0 || length > 32 || !buddy_wifi_password_valid(password)) return false;
    lock();
    if (wf.joining || wf.status.scanning) { unlock(); return false; }
    wf.joining = true;
    wf.join_misses = 0;
    wf.status.join = BUDDY_WIFI_JOIN_TRYING;
    strlcpy(wf.status.join_ssid, ssid, sizeof(wf.status.join_ssid));
    strlcpy(wf.join_password, password, sizeof(wf.join_password));
    wf.status.link = BUDDY_WIFI_LINK_CONNECTING;
    unlock();
    esp_timer_stop(wf.retry_timer);
    esp_wifi_disconnect();
    if (apply_config(ssid, password) != ESP_OK || esp_wifi_connect() != ESP_OK) {
        fail_join(BUDDY_WIFI_JOIN_FAILED);
        return false;
    }
    esp_timer_stop(wf.join_timer);
    esp_timer_start_once(wf.join_timer, JOIN_TIMEOUT_US);
    ESP_LOGI(TAG, "Trying \"%s\"", ssid);
    return true;
}

void buddy_wifi_join_seen(void)
{
    if (!wf.lock) return;
    lock();
    if (wf.status.join != BUDDY_WIFI_JOIN_TRYING) wf.status.join = BUDDY_WIFI_JOIN_IDLE;
    unlock();
}

bool buddy_wifi_forget(void)
{
    if (!wf.lock) return false;
    lock();
    bool joining = wf.joining;
    wf.joining = false;
    memset(wf.join_password, 0, sizeof(wf.join_password));
    memset(wf.password, 0, sizeof(wf.password));
    wf.ssid[0] = wf.status.ssid[0] = wf.status.ip[0] = '\0';
    wf.status.link = BUDDY_WIFI_LINK_NONE;
    if (joining) wf.status.join = BUDDY_WIFI_JOIN_IDLE;
    unlock();
    esp_timer_stop(wf.retry_timer);
    esp_timer_stop(wf.join_timer);
    esp_wifi_disconnect();
    apply_config("", "");
    esp_err_t result = save_network(NULL, NULL);
    ESP_LOGI(TAG, "Saved network forgotten");
    return result == ESP_OK;
}
