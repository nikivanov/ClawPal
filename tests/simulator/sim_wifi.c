/* A stand-in for the display's Wi-Fi (firmware/main/network/buddy_wifi.h) with fictional networks.
 * It starts joined to "Home Wi-Fi", as a set-up display would be. A scan takes 1.5 s; a join takes
 * 2 s and works with the password "correct horse battery" (or none on an open network), is refused
 * with any other, and finds no hidden network but "Studio Back Room". */
#include "buddy_wifi.h"
#include "lvgl.h"
#include <string.h>

static const buddy_wifi_network_t nearby[] = {
    {"Home Wi-Fi", -48, true}, {"Attic 5G", -61, true}, {"Corner Cafe Guest", -70, false}, {"Neighbours", -83, true},
};
#define NEARBY (sizeof(nearby) / sizeof(nearby[0]))

static buddy_wifi_status_t st = {.link = BUDDY_WIFI_LINK_UP, .ssid = "Home Wi-Fi", .ip = "192.168.1.52", .rssi = -48};
static uint32_t scan_started, join_started;
static bool have_results, join_ok;

static void advance(void)
{
    if (st.scanning && lv_tick_elaps(scan_started) >= 1500) { st.scanning = false; have_results = true; ++st.scan_generation; }
    if (st.join == BUDDY_WIFI_JOIN_TRYING && lv_tick_elaps(join_started) >= 2000) {
        bool known = strcmp(st.join_ssid, "Studio Back Room") == 0;
        for (unsigned i = 0; i < NEARBY; ++i) known |= strcmp(st.join_ssid, nearby[i].ssid) == 0;
        if (!known) st.join = BUDDY_WIFI_JOIN_NOT_FOUND;
        else if (!join_ok) st.join = BUDDY_WIFI_JOIN_WRONG_PASSWORD;
        else {
            st.join = BUDDY_WIFI_JOIN_JOINED;
            strcpy(st.ssid, st.join_ssid);
            strcpy(st.ip, "192.168.1.77");
            st.rssi = -61;
        }
        st.link = st.ssid[0] ? BUDDY_WIFI_LINK_UP : BUDDY_WIFI_LINK_NONE;
    }
}

bool buddy_wifi_supported(void) { return true; }
int buddy_wifi_start(void) { return 0; }
void buddy_wifi_status(buddy_wifi_status_t *out) { advance(); *out = st; }
bool buddy_wifi_connected(void) { advance(); return st.link == BUDDY_WIFI_LINK_UP; }

bool buddy_wifi_scan(void)
{
    if (!st.scanning) { st.scanning = true; scan_started = lv_tick_get(); }
    return true;
}

unsigned buddy_wifi_networks(buddy_wifi_network_t *out, unsigned max)
{
    unsigned count = have_results ? (NEARBY < max ? NEARBY : max) : 0;
    memcpy(out, nearby, count * sizeof(*out));
    return count;
}

bool buddy_wifi_password_valid(const char *password)
{
    size_t length = password ? strlen(password) : 0;
    return password && (length == 0 || (length >= 8 && length <= 64));
}

bool buddy_wifi_join(const char *ssid, const char *password)
{
    if (st.join == BUDDY_WIFI_JOIN_TRYING || st.scanning) return false;
    bool open = false;
    for (unsigned i = 0; i < NEARBY; ++i) if (strcmp(ssid, nearby[i].ssid) == 0) open = !nearby[i].secured;
    join_ok = open ? !password[0] : strcmp(password, "correct horse battery") == 0;
    strncpy(st.join_ssid, ssid, sizeof(st.join_ssid) - 1);
    st.join = BUDDY_WIFI_JOIN_TRYING;
    st.link = BUDDY_WIFI_LINK_CONNECTING;
    join_started = lv_tick_get();
    return true;
}

void buddy_wifi_join_seen(void) { if (st.join != BUDDY_WIFI_JOIN_TRYING) st.join = BUDDY_WIFI_JOIN_IDLE; }

bool buddy_wifi_forget(void)
{
    st.ssid[0] = st.ip[0] = '\0';
    st.link = BUDDY_WIFI_LINK_NONE;
    return true;
}
