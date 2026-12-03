#pragma once

#include "esp_err.h"
#include "buddy_network.h"

/* Stands in for the PC while the USB link is built (`build-firmware.py --demo-feed`): reports the
 * PC as connected and sends a made-up pc.stats frame (buddy_demo_frame.h) through the real parser
 * once a second, through the same callbacks buddy_network_start() would use. */
esp_err_t buddy_demo_feed_start(const buddy_network_callbacks_t *callbacks);
