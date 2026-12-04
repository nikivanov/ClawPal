#pragma once
/* The display's own Wi-Fi in USB-link builds: internet only (weather, time), never the PC's way in.
 *
 * Station mode only, no setup hotspot. The saved network ("ssid"/"password" in the "buddy" NVS
 * namespace, the same keys the setup page wrote) is joined at start and rejoined with backoff
 * whenever it drops. The Wi-Fi app scans and joins from the screen: a new network is tried first
 * and saved only once it gives the display an address, so a typo never replaces a working one.
 *
 * Every function returns at once and may be called from the UI task; results arrive in
 * buddy_wifi_status(), which the app polls. In other builds Wi-Fi belongs to buddy_network.c
 * (with its setup hotspot) and buddy_wifi_supported() is false. */
#include <stdbool.h>
#include <stdint.h>

#define BUDDY_WIFI_MAX_NETWORKS 20

typedef enum {
    BUDDY_WIFI_LINK_NONE,  /* nothing saved */
    BUDDY_WIFI_LINK_CONNECTING,  /* joining the saved network, or waiting to try again */
    BUDDY_WIFI_LINK_UP,   /* joined, with an address */
} buddy_wifi_link_t;

typedef enum {
    BUDDY_WIFI_JOIN_IDLE,
    BUDDY_WIFI_JOIN_TRYING,
    BUDDY_WIFI_JOIN_JOINED,         /* connected and saved */
    BUDDY_WIFI_JOIN_WRONG_PASSWORD,
    BUDDY_WIFI_JOIN_NOT_FOUND,      /* no such network in range */
    BUDDY_WIFI_JOIN_FAILED,         /* no address in time, or the driver refused */
} buddy_wifi_join_t;

typedef struct {
    char ssid[33];
    int8_t rssi;  /* dBm */
    bool secured;
} buddy_wifi_network_t;

typedef struct {
    buddy_wifi_link_t link;
    char ssid[33];             /* the saved network, "" when none */
    char ip[16];               /* while connected */
    int8_t rssi;               /* while connected */
    bool scanning;
    bool scan_failed;          /* the last scan could not run */
    uint32_t scan_generation;  /* grows each time new results land */
    buddy_wifi_join_t join;
    char join_ssid[33];        /* the network the last join was for */
} buddy_wifi_status_t;

bool buddy_wifi_supported(void);
/* Starts the driver and joins the saved network (USB-link builds; buddy_network_start calls it). */
int buddy_wifi_start(void);
void buddy_wifi_status(buddy_wifi_status_t *out);
bool buddy_wifi_connected(void);
/* Looks for networks; false when a scan could not start (one is already running counts as true). */
bool buddy_wifi_scan(void);
/* The last scan's networks, strongest first, one entry per name; hidden networks are left out. */
unsigned buddy_wifi_networks(buddy_wifi_network_t *out, unsigned max);
/* Whether a password suits WPA2/WPA3: none (an open network), 8 to 63 characters, or 64 hex digits. */
bool buddy_wifi_password_valid(const char *password);
/* Tries a network and saves it if it works; false when the details are invalid or the driver refused. */
bool buddy_wifi_join(const char *ssid, const char *password);
/* The app has shown the join's result: back to IDLE. */
void buddy_wifi_join_seen(void);
/* Disconnects and erases the saved network. */
bool buddy_wifi_forget(void);
