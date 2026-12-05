#include "buddy_usb_frame.h"

#include <string.h>

uint16_t buddy_usb_crc16(const uint8_t *data, size_t length)
{
    uint16_t crc = 0xFFFF;
    for (size_t i = 0; i < length; ++i) {
        crc ^= (uint16_t)data[i] << 8;
        for (int bit = 0; bit < 8; ++bit) crc = crc & 0x8000 ? (uint16_t)((crc << 1) ^ 0x1021) : (uint16_t)(crc << 1);
    }
    return crc;
}

static bool known_type(uint8_t type) { return (type >= BUDDY_USB_RESET && type <= BUDDY_USB_CLOSE) || type == BUDDY_USB_CREDIT; }

size_t buddy_usb_encode(uint8_t type, uint8_t chan, const void *payload, size_t length, uint8_t *out, size_t out_size)
{
    if (!known_type(type) || length > BUDDY_USB_MAX_PAYLOAD || (length && !payload) || !out) return 0;
    uint8_t raw[BUDDY_USB_MAX_RAW];
    raw[0] = type;
    raw[1] = chan;
    if (length) memcpy(raw + 2, payload, length);
    uint16_t crc = buddy_usb_crc16(raw, 2 + length);
    raw[2 + length] = (uint8_t)(crc & 0xFF);
    raw[3 + length] = (uint8_t)(crc >> 8);
    size_t raw_length = 4 + length;
    /* COBS: each block starts with the distance to the next zero (or 0xFF for 254 non-zero bytes). */
    size_t written = 0, code_at = written++;
    uint8_t code = 1;
    if (out_size < raw_length + raw_length / 254 + 2) return 0;
    for (size_t i = 0; i < raw_length; ++i) {
        if (raw[i] == 0) {
            out[code_at] = code;
            code_at = written++;
            code = 1;
        } else {
            out[written++] = raw[i];
            if (++code == 0xFF) {
                out[code_at] = code;
                code_at = written++;
                code = 1;
            }
        }
    }
    out[code_at] = code;
    out[written++] = 0;
    return written;
}

void buddy_usb_decoder_init(buddy_usb_decoder_t *decoder)
{
    decoder->used = 0;
    decoder->overflow = false;
}

static bool decode_frame(buddy_usb_decoder_t *decoder, buddy_usb_frame_t *out)
{
    size_t length = 0;
    for (size_t i = 0; i < decoder->used;) {
        uint8_t code = decoder->encoded[i++];
        if (code == 0 || i + code - 1 > decoder->used) return false;
        for (uint8_t j = 1; j < code; ++j) {
            if (length >= sizeof(decoder->raw)) return false;
            decoder->raw[length++] = decoder->encoded[i++];
        }
        /* A block shorter than 255 stands for a zero, except at the very end. */
        if (code != 0xFF && i < decoder->used) {
            if (length >= sizeof(decoder->raw)) return false;
            decoder->raw[length++] = 0;
        }
    }
    if (length < 4 || !known_type(decoder->raw[0])) return false;
    uint16_t crc = (uint16_t)(decoder->raw[length - 2] | (decoder->raw[length - 1] << 8));
    if (crc != buddy_usb_crc16(decoder->raw, length - 2)) return false;
    out->type = decoder->raw[0];
    out->chan = decoder->raw[1];
    out->payload = decoder->raw + 2;
    out->length = length - 4;
    return true;
}

bool buddy_usb_decoder_feed(buddy_usb_decoder_t *decoder, uint8_t byte, buddy_usb_frame_t *out)
{
    if (byte != 0) {
        if (decoder->used < sizeof(decoder->encoded)) decoder->encoded[decoder->used++] = byte;
        else decoder->overflow = true;
        return false;
    }
    bool valid = !decoder->overflow && decoder->used > 0 && decode_frame(decoder, out);
    buddy_usb_decoder_init(decoder);
    return valid;
}
