#pragma once
/* The Printer app's camera: the latest still from each printer's own camera, which the PC sends
 * every few seconds (POST /printer-camera, a baseline JPEG the screen's height). The page shows a
 * thumbnail in place of the pixel printer while it is fresh, and the whole still full screen when
 * that is tapped. Stills are decoded once, into PSRAM, and kept per printer; nothing goes to flash. */
#include <stdbool.h>
#include <stddef.h>
#include <stdint.h>
#include "lvgl.h"

#define BUDDY_PRINTER_CAMERA_MAX_W 800
#define BUDDY_PRINTER_CAMERA_MAX_H 480
#define BUDDY_PRINTER_CAMERA_MAX_BYTES 98304
/* The thumbnail on the wide screen's Printer page (14:9, like Bambu's 1680 x 1080). */
#define BUDDY_PRINTER_CAMERA_THUMB_W 296
#define BUDDY_PRINTER_CAMERA_THUMB_H 190
/* A still older than this isn't shown: the camera, the print or the PC has stopped. */
#define BUDDY_PRINTER_CAMERA_FRESH_MS 45000

typedef struct {
    lv_color_t *pixels, *thumb;
    uint16_t width, height;
} buddy_printer_still_t;

/* Decodes a baseline JPEG of at most BUDDY_PRINTER_CAMERA_MAX_W x _H into PSRAM, with its thumbnail.
 * Any task, no lock. */
bool buddy_printer_camera_decode(const uint8_t *jpeg, size_t length, buddy_printer_still_t *out);
/* Keeps a decoded still as printer `id`'s latest, freeing the one before. Takes the pixels. Needs the
 * LVGL lock. */
void buddy_printer_camera_store(uint8_t id, buddy_printer_still_t *still);
/* Printer `id`'s thumbnail, or its whole still, while it is fresh; NULL otherwise. Need the LVGL lock. */
const lv_img_dsc_t *buddy_printer_camera_still(uint8_t id);
const lv_img_dsc_t *buddy_printer_camera_full(uint8_t id);
