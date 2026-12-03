#pragma once

#include <stddef.h>
#include <stdint.h>

/* One companion `pc.stats` message with made-up, slowly changing values, in exactly the format
 * the PC app sends (see buddy_telemetry_parse.h). `t` is seconds since the feed started and
 * `epoch_s` the wall-clock time at t = 0. Returns the length written, or 0 if `size` is too small.
 * Pure formatting, so tests/firmware_host checks every frame against the real parser. */
size_t buddy_demo_frame(char *out, size_t size, uint32_t t, uint64_t epoch_s);

/* Large enough for any frame buddy_demo_frame writes. */
#define BUDDY_DEMO_FRAME_MAX 4096
