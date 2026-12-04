#pragma once

#include <stdint.h>
#include "esp_err.h"

/* The PC's link over the USB port (USB-Serial-JTAG), for `build-firmware.py --usb-link` builds. It
 * is only a transport: each channel the PC opens becomes a loopback TCP connection to this display's
 * own HTTP server on `tcp_port`, and each datagram goes to `udp_port` (discovery), so the protocol,
 * its signed requests and every handler stay exactly as they are over Wi-Fi. Frames: buddy_usb_frame.h.
 * The console must not use the USB port in these builds (firmware/usb-link.defaults moves it to UART0). */
esp_err_t buddy_usb_link_start(uint16_t tcp_port, uint16_t udp_port);
