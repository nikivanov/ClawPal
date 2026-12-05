#pragma once

#include <stdbool.h>
#include <stddef.h>
#include <stdint.h>

/* The USB link's frames (network/buddy_usb_link.c; linux/clawpal_linux/frame.py is the PC side).
 * One frame is   type u8 | chan u8 | payload | crc u16 little-endian
 * where crc is CRC-16/CCITT-FALSE (poly 0x1021, init 0xFFFF) of everything before it. Each frame is
 * COBS-encoded and followed by a 0x00 delimiter, so a reader that starts mid-stream, or meets boot
 * text from the chip's ROM, skips to the next 0x00 and drops whatever fails the CRC. */

#define BUDDY_USB_MAX_PAYLOAD 1024
#define BUDDY_USB_MAX_RAW (2 + BUDDY_USB_MAX_PAYLOAD + 2)
/* COBS adds one byte per 254 and one at the start; the delimiter follows. */
#define BUDDY_USB_MAX_ENCODED (BUDDY_USB_MAX_RAW + BUDDY_USB_MAX_RAW / 254 + 2)

typedef enum {
    BUDDY_USB_RESET = 1,  /* both ways: the sender (re)started; close every channel */
    BUDDY_USB_OPEN = 2,   /* PC -> display: connect chan to TCP port (payload: port u16 LE) */
    BUDDY_USB_OPENED = 3, /* display -> PC: payload status u8, 0 = connected */
    BUDDY_USB_DATA = 4,   /* both ways: bytes on chan */
    BUDDY_USB_CLOSE = 5,  /* both ways: chan is closed */
    BUDDY_USB_DGRAM = 6,  /* both ways: one UDP datagram (payload: port u16 LE, then the bytes) */
    /* display -> PC: how many encoded bytes it has read from the USB port since its last CREDIT
     * (payload: u16 LE). The USB driver drops what arrives while its receive buffer is full, so the
     * PC keeps at most BUDDY_USB_WINDOW bytes unaccounted for. The first CREDIT also tells the PC
     * the display counts (one is sent after each RESET). */
    BUDDY_USB_CREDIT = 7,
} buddy_usb_type_t;

/* What the PC may have sent that the display hasn't counted yet; less than its receive buffer. */
#define BUDDY_USB_WINDOW 6144

typedef struct {
    uint8_t type;
    uint8_t chan;
    const uint8_t *payload; /* valid until the decoder is fed again */
    size_t length;
} buddy_usb_frame_t;

uint16_t buddy_usb_crc16(const uint8_t *data, size_t length);

/* Writes one encoded frame, delimiter included, and returns its length; 0 when the type is unknown,
 * the payload is too long or `out` is too small (BUDDY_USB_MAX_ENCODED always fits). */
size_t buddy_usb_encode(uint8_t type, uint8_t chan, const void *payload, size_t length, uint8_t *out, size_t out_size);

typedef struct {
    uint8_t encoded[BUDDY_USB_MAX_ENCODED];
    uint8_t raw[BUDDY_USB_MAX_RAW];
    size_t used;
    bool overflow; /* this frame is too long: skip to the next delimiter */
} buddy_usb_decoder_t;

void buddy_usb_decoder_init(buddy_usb_decoder_t *decoder);

/* Feeds one received byte. Returns true when it completed a valid frame, described in `out`. */
bool buddy_usb_decoder_feed(buddy_usb_decoder_t *decoder, uint8_t byte, buddy_usb_frame_t *out);
