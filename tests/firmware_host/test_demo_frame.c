/* The demo feed's frames (firmware/main/network/buddy_demo_frame.c) must always pass the real
 * telemetry parser. Included by test_parsers.c after test_telemetry.c. */
#include "buddy_demo_frame.h"

static void demo_frame_checks(void)
{
    static char frame[BUDDY_DEMO_FRAME_MAX];
    static buddy_stats_t stats;
    const uint64_t epoch = 1796256000; /* 2026-12-03 */
    bool all_parse = true, all_ordered = true, all_valid = true;
    unsigned frames = 0;
    /* Every second of the first hour, then hourly steps across more than a week of uptime. */
    for (uint32_t t = 0; t < 8u * 24 * 3600; t += t < 3600 ? 1 : 3599) {
        size_t length = buddy_demo_frame(frame, sizeof(frame), t, epoch);
        ++frames;
        if (!length || !buddy_telemetry_parse(frame, length, &stats)) {
            if (all_parse) printf("Rejected demo frame at t=%u: %s\n", (unsigned)t, frame);
            all_parse = false;
            continue;
        }
        if (stats.sequence != (uint64_t)t + 1 || stats.timestamp_ms != (int64_t)((epoch + t) * 1000)) all_ordered = false;
        if (!telemetry_invariants(&stats) || !stats.music.playing || !stats.claude.available || !stats.codex.available ||
            stats.auto_open_apps) all_valid = false;
    }
    check(all_parse, "demo feed: every frame passes the telemetry parser");
    check(all_ordered, "demo feed: sequence and timestamp advance with t");
    check(all_valid, "demo feed: frames carry music, Claude and Codex and keep auto-open off");
    check(buddy_demo_frame(frame, 64, 0, epoch) == 0, "demo feed: a too-small buffer writes nothing usable");
    printf("demo feed: %u frames checked\n", frames);
}
