/* The Printer app's camera stills; see buddy_printer_camera.h. */
#include "buddy_printer_camera.h"
#include "buddy_printer_page.h"
#include "buddy_model.h"
#include "esp_heap_caps.h"
#include "extra/libs/sjpg/tjpgd.h"
#include <stdlib.h>
#include <string.h>

typedef struct {
    uint8_t id;
    buddy_printer_still_t still;
    uint32_t arrived;
    /* Stay at one address; the page's images point at them. */
    lv_img_dsc_t dsc, full;
} slot_t;

static slot_t slots[BUDDY_PRINTERS];

typedef struct {
    const uint8_t *data;
    size_t size, position;
    lv_color_t *out;
    uint16_t width;
} jpeg_io_t;

static size_t jpeg_input(JDEC *decoder, uint8_t *buffer, size_t count)
{
    jpeg_io_t *io = decoder->device;
    size_t left = io->size - io->position;
    if (count > left) count = left;
    if (buffer) memcpy(buffer, io->data + io->position, count);
    io->position += count;
    return count;
}

static int jpeg_output(JDEC *decoder, void *bitmap, JRECT *rect)
{
    jpeg_io_t *io = decoder->device;
    const uint8_t *rgb = bitmap;
    for (unsigned y = rect->top; y <= rect->bottom; ++y) {
        lv_color_t *row = io->out + (size_t)y * io->width + rect->left;
        for (unsigned x = rect->left; x <= rect->right; ++x, rgb += 3) *row++ = lv_color_make(rgb[0], rgb[1], rgb[2]);
    }
    return 1;
}

/* Averages each block of the still into one thumbnail pixel (a box filter, as the Pins page does). */
static lv_color_t *shrink(const lv_color_t *source, unsigned w, unsigned h, unsigned fw, unsigned fh)
{
    lv_color_t *out = heap_caps_malloc((size_t)fw * fh * sizeof(lv_color_t), MALLOC_CAP_SPIRAM | MALLOC_CAP_8BIT);
    if (!out) return NULL;
    for (unsigned dy = 0; dy < fh; ++dy) {
        unsigned y0 = dy * h / fh, y1 = (dy + 1) * h / fh;
        if (y1 <= y0) y1 = y0 + 1;
        for (unsigned dx = 0; dx < fw; ++dx) {
            unsigned x0 = dx * w / fw, x1 = (dx + 1) * w / fw;
            if (x1 <= x0) x1 = x0 + 1;
            uint32_t r = 0, g = 0, b = 0, n = 0;
            for (unsigned y = y0; y < y1; ++y) {
                const lv_color_t *p = source + (size_t)y * w + x0;
                for (unsigned x = x0; x < x1; ++x, ++p, ++n) {
                    uint32_t color = lv_color_to32(*p);
                    r += (color >> 16) & 0xFF; g += (color >> 8) & 0xFF; b += color & 0xFF;
                }
            }
            out[(size_t)dy * fw + dx] = lv_color_make((uint8_t)(r / n), (uint8_t)(g / n), (uint8_t)(b / n));
        }
    }
    return out;
}

static void describe(lv_img_dsc_t *dsc, const lv_color_t *pixels, unsigned w, unsigned h)
{
    memset(dsc, 0, sizeof(*dsc));
    dsc->header.cf = LV_IMG_CF_TRUE_COLOR;
    dsc->header.w = w;
    dsc->header.h = h;
    dsc->data_size = (uint32_t)w * h * sizeof(lv_color_t);
    dsc->data = (const uint8_t *)pixels;
    lv_img_cache_invalidate_src(dsc);
}

bool buddy_printer_camera_decode(const uint8_t *jpeg, size_t length, buddy_printer_still_t *out)
{
    memset(out, 0, sizeof(*out));
    if (!jpeg || length < 4 || length > BUDDY_PRINTER_CAMERA_MAX_BYTES) return false;
    void *pool = malloc(4096);
    if (!pool) return false;
    JDEC decoder;
    jpeg_io_t io = {.data = jpeg, .size = length};
    bool ok = jd_prepare(&decoder, jpeg_input, pool, 4096, &io) == JDR_OK && decoder.width && decoder.height &&
              decoder.width <= BUDDY_PRINTER_CAMERA_MAX_W && decoder.height <= BUDDY_PRINTER_CAMERA_MAX_H;
    lv_color_t *pixels = NULL;
    if (ok) {
        io.width = decoder.width;
        pixels = io.out = heap_caps_malloc((size_t)decoder.width * decoder.height * sizeof(lv_color_t),
                                           MALLOC_CAP_SPIRAM | MALLOC_CAP_8BIT);
        ok = pixels && jd_decomp(&decoder, jpeg_output, 0) == JDR_OK;
    }
    free(pool);
    lv_color_t *thumb = ok ? shrink(pixels, decoder.width, decoder.height, BUDDY_PRINTER_CAMERA_THUMB_W, BUDDY_PRINTER_CAMERA_THUMB_H) : NULL;
    if (!thumb) {
        free(pixels);
        return false;
    }
    *out = (buddy_printer_still_t){.pixels = pixels, .thumb = thumb, .width = decoder.width, .height = decoder.height};
    return true;
}

void buddy_printer_camera_store(uint8_t id, buddy_printer_still_t *still)
{
    slot_t *slot = NULL;
    for (unsigned i = 0; i < BUDDY_PRINTERS && !slot; ++i) if (slots[i].still.pixels && slots[i].id == id) slot = &slots[i];
    /* A printer's first still takes a free slot, or the oldest one. */
    for (unsigned i = 0; i < BUDDY_PRINTERS && !slot; ++i) if (!slots[i].still.pixels) slot = &slots[i];
    if (!slot) {
        slot = &slots[0];
        for (unsigned i = 1; i < BUDDY_PRINTERS; ++i)
            if (lv_tick_elaps(slots[i].arrived) > lv_tick_elaps(slot->arrived)) slot = &slots[i];
    }
    buddy_printer_still_t old = slot->still;
    slot->id = id;
    slot->still = *still;
    slot->arrived = lv_tick_get();
    describe(&slot->dsc, still->thumb, BUDDY_PRINTER_CAMERA_THUMB_W, BUDDY_PRINTER_CAMERA_THUMB_H);
    describe(&slot->full, still->pixels, still->width, still->height);
    still->pixels = still->thumb = NULL;
    /* The page points its images at the new pixels before the old ones go; both happen under the
     * LVGL lock, so nothing is drawn in between. */
    buddy_printer_page_camera_changed(id);
    free(old.pixels);
    free(old.thumb);
}

static slot_t *fresh(uint8_t id)
{
    for (unsigned i = 0; i < BUDDY_PRINTERS; ++i)
        if (slots[i].still.pixels && slots[i].id == id && lv_tick_elaps(slots[i].arrived) <= BUDDY_PRINTER_CAMERA_FRESH_MS)
            return &slots[i];
    return NULL;
}

const lv_img_dsc_t *buddy_printer_camera_still(uint8_t id) { slot_t *slot = fresh(id); return slot ? &slot->dsc : NULL; }
const lv_img_dsc_t *buddy_printer_camera_full(uint8_t id) { slot_t *slot = fresh(id); return slot ? &slot->full : NULL; }
