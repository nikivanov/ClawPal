/* The USB link's framing (firmware/main/network/buddy_usb_frame.c). The byte vectors below are
 * shared with linux/tests/test_frame.py, so both ends agree on the wire. Included by test_parsers.c. */
#include "buddy_usb_frame.h"

static const uint8_t usb_reset_vector[] = {0x02, 0x01, 0x03, 0x3e, 0x2e, 0x00};
static const uint8_t usb_open_vector[] = {0x07, 0x02, 0x03, 0xbb, 0xa4, 0x61, 0x07, 0x00};
static const uint8_t usb_data_vector[] = {0x03, 0x04, 0x01, 0x02, 0x61, 0x03, 0xa5, 0xd6, 0x00};

static bool usb_encodes_to(uint8_t type, uint8_t chan, const void *payload, size_t length, const uint8_t *expected, size_t expected_length)
{
    uint8_t out[BUDDY_USB_MAX_ENCODED];
    size_t written = buddy_usb_encode(type, chan, payload, length, out, sizeof(out));
    return written == expected_length && memcmp(out, expected, written) == 0;
}

/* Feeds `bytes` and returns how many frames completed; the last one lands in `last`. */
static unsigned usb_feed(buddy_usb_decoder_t *decoder, const uint8_t *bytes, size_t length, buddy_usb_frame_t *last)
{
    unsigned frames = 0;
    for (size_t i = 0; i < length; ++i) if (buddy_usb_decoder_feed(decoder, bytes[i], last)) ++frames;
    return frames;
}

static void usb_frame_checks(void)
{
    static buddy_usb_decoder_t decoder;
    static uint8_t encoded[BUDDY_USB_MAX_ENCODED], payload[BUDDY_USB_MAX_PAYLOAD + 1];
    buddy_usb_frame_t frame;
    check(buddy_usb_crc16((const uint8_t *)"123456789", 9) == 0x29B1, "usb frame: CRC-16/CCITT-FALSE check value");
    const uint8_t port[] = {0xbb, 0xa4}, zeros[] = {0x00, 'a', 0x00};
    check(usb_encodes_to(BUDDY_USB_RESET, 0, NULL, 0, usb_reset_vector, sizeof(usb_reset_vector)), "usb frame: RESET matches the shared vector");
    check(usb_encodes_to(BUDDY_USB_OPEN, 3, port, 2, usb_open_vector, sizeof(usb_open_vector)), "usb frame: OPEN matches the shared vector");
    check(usb_encodes_to(BUDDY_USB_DATA, 1, zeros, 3, usb_data_vector, sizeof(usb_data_vector)), "usb frame: zero bytes are stuffed as in the shared vector");

    buddy_usb_decoder_init(&decoder);
    check(usb_feed(&decoder, usb_data_vector, sizeof(usb_data_vector), &frame) == 1 && frame.type == BUDDY_USB_DATA &&
          frame.chan == 1 && frame.length == 3 && memcmp(frame.payload, zeros, 3) == 0, "usb frame: the shared DATA vector decodes");

    /* Every length up to the maximum, with zeros and 0xFF runs that cross COBS's 254-byte blocks. */
    bool round_trips = true;
    for (size_t length = 0; length <= BUDDY_USB_MAX_PAYLOAD; ++length) {
        for (size_t i = 0; i < length; ++i) payload[i] = (uint8_t)((i * 7 + length) % 5 == 0 ? 0 : (i % 3 ? 0xFF : i));
        size_t written = buddy_usb_encode(BUDDY_USB_DATA, (uint8_t)length, payload, length, encoded, sizeof(encoded));
        bool clean = written > 0 && memchr(encoded, 0, written - 1) == NULL && encoded[written - 1] == 0;
        if (!clean || usb_feed(&decoder, encoded, written, &frame) != 1 || frame.chan != (uint8_t)length ||
            frame.length != length || (length && memcmp(frame.payload, payload, length) != 0)) round_trips = false;
    }
    check(round_trips, "usb frame: every payload length round-trips without a stray zero");

    size_t written = buddy_usb_encode(BUDDY_USB_DATA, 2, "hello", 5, encoded, sizeof(encoded));
    static const uint8_t boot_text[] = "ESP-ROM:esp32s3-20210327\r\nrst:0x15 (USB_UART_CHIP_RESET)\r\n";
    buddy_usb_decoder_init(&decoder);
    unsigned garbage_frames = usb_feed(&decoder, boot_text, sizeof(boot_text), &frame);
    check(garbage_frames == 0 && usb_feed(&decoder, encoded, written, &frame) == 1 && frame.length == 5,
          "usb frame: boot text is skipped and the next frame still decodes");

    encoded[2] ^= 0x10;
    check(usb_feed(&decoder, encoded, written, &frame) == 0, "usb frame: a corrupted frame fails its CRC");
    encoded[2] ^= 0x10;
    check(usb_feed(&decoder, encoded + 3, written - 3, &frame) == 0 && usb_feed(&decoder, encoded, written, &frame) == 1,
          "usb frame: a partial frame is dropped at its delimiter and the next one decodes");

    {
        const uint8_t credit[2] = {0x00, 0x04};
        written = buddy_usb_encode(BUDDY_USB_CREDIT, 0, credit, sizeof(credit), encoded, sizeof(encoded));
        buddy_usb_decoder_init(&decoder);
        check(written > 0 && usb_feed(&decoder, encoded, written, &frame) == 1 && frame.type == BUDDY_USB_CREDIT &&
              frame.length == 2 && frame.payload[1] == 0x04 && buddy_usb_encode(8, 0, NULL, 0, encoded, sizeof(encoded)) == 0,
              "usb frame: CREDIT counts bytes back; the next type is still refused");
    }
    memset(payload, 0x41, sizeof(payload));
    check(buddy_usb_encode(6, 0, NULL, 0, encoded, sizeof(encoded)) == 0, "usb frame: the retired DGRAM type is refused");
    check(buddy_usb_encode(BUDDY_USB_DATA, 0, payload, BUDDY_USB_MAX_PAYLOAD + 1, encoded, sizeof(encoded)) == 0 &&
          buddy_usb_encode(9, 0, NULL, 0, encoded, sizeof(encoded)) == 0 &&
          buddy_usb_encode(BUDDY_USB_DATA, 0, payload, 10, encoded, 8) == 0,
          "usb frame: oversized payloads, unknown types and small buffers are refused");
    for (size_t i = 0; i < sizeof(encoded); ++i) buddy_usb_decoder_feed(&decoder, 0x41, &frame);
    check(!buddy_usb_decoder_feed(&decoder, 0, &frame) && usb_feed(&decoder, usb_reset_vector, sizeof(usb_reset_vector), &frame) == 1,
          "usb frame: an endless frame is dropped and decoding recovers");

    /* Random bytes never crash the decoder, and whatever it accepts is well-formed. */
    uint32_t seed = 12345;
    bool sane = true;
    buddy_usb_decoder_init(&decoder);
    for (unsigned i = 0; i < 2000000; ++i) {
        seed = seed * 1103515245u + 12345u;
        uint8_t byte = (seed >> 16) & 0xFF;
        if ((seed >> 8) % 97 == 0) byte = 0;
        if (buddy_usb_decoder_feed(&decoder, byte, &frame) &&
            (((frame.type < BUDDY_USB_RESET || frame.type > BUDDY_USB_CLOSE) && frame.type != BUDDY_USB_CREDIT) ||
             frame.length > BUDDY_USB_MAX_PAYLOAD)) sane = false;
    }
    check(sane, "usb frame: 2 million random bytes decode safely");
}
