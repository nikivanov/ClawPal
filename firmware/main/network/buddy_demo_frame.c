#include "buddy_demo_frame.h"

#include <math.h>
#include <stdio.h>

/* A smooth wave between `low` and `high` with the given period in seconds. */
static double wave(uint32_t t, double period, double low, double high)
{
    return low + (high - low) * 0.5 * (1.0 + sin(2.0 * M_PI * (double)t / period));
}

size_t buddy_demo_frame(char *out, size_t size, uint32_t t, uint64_t epoch_s)
{
    const uint64_t now_s = epoch_s + t;
    const double memory_total = 32768, memory_used = wave(t, 97, 11000, 17500);
    const double vram_total = 12288, vram_used = wave(t, 71, 3500, 7800);
    const unsigned track_length = 214;
    /* Agent limits drain slowly and refill at their reset, like the real windows. */
    const double five_hour_left = 100.0 - fmod(t / 30.0 + 36.0, 100.0);
    const double weekly_left = 100.0 - fmod(t / 300.0 + 19.0, 100.0);
    int length = snprintf(out, size,
        "{\"type\":\"pc.stats\",\"v\":1,\"seq\":%lu,\"timestamp\":%llu,\"hostname\":\"Demo PC\",\"uptime_s\":%lu,"
        "\"auto_open_apps\":false,"
        "\"cpu\":{\"name\":\"Demo CPU\",\"usage\":%.1f,\"temperature\":%.1f},"
        "\"gpu\":{\"name\":\"Demo GPU\",\"usage\":%.1f,\"temperature\":%.1f,\"vram_used_mb\":%.0f,\"vram_total_mb\":%.0f},"
        "\"memory\":{\"usage\":%.1f,\"used_mb\":%.0f,\"total_mb\":%.0f},"
        "\"network\":{\"rx_bps\":%.0f,\"tx_bps\":%.0f},"
        "\"music\":{\"running\":true,\"available\":true,\"playing\":true,\"can_play_pause\":true,\"can_next\":true,"
        "\"can_previous\":true,\"title\":\"Golden Hour Drive\",\"artist\":\"Neon Harbor\",\"album\":\"Coastline\","
        "\"position_s\":%u,\"duration_s\":%u},"
        "\"claude\":{\"running\":true,\"available\":true,\"stale\":false,\"status\":\"ok\",\"plan\":\"max\",\"age_s\":5,"
        "\"primary\":{\"available\":true,\"remaining_percent\":%.0f,\"window_minutes\":300,\"reset_text\":\"\",\"resets_at\":%llu},"
        "\"secondary\":{\"available\":true,\"remaining_percent\":%.0f,\"window_minutes\":10080,\"reset_text\":\"\",\"resets_at\":%llu},"
        "\"activity\":{\"available\":true,\"stale\":false,\"status\":\"local\",\"age_s\":2,\"working_count\":1,\"total_count\":1,"
        "\"items\":[{\"title\":\"Port ClawPal to Linux\",\"project\":\"clawpal\",\"state\":\"working\",\"age_s\":%lu}]}},"
        "\"codex\":{\"running\":true,\"available\":true,\"stale\":false,\"status\":\"ok\",\"plan\":\"pro\",\"age_s\":5,"
        "\"primary\":{\"available\":true,\"remaining_percent\":%.0f,\"window_minutes\":300,\"reset_text\":\"\",\"resets_at\":%llu},"
        "\"secondary\":null}}",
        (unsigned long)t + 1, (unsigned long long)now_s * 1000ULL, 3600UL + (unsigned long)t,
        wave(t, 23, 8, 64), wave(t, 41, 48, 71),
        wave(t, 29, 5, 92), wave(t, 53, 45, 74), vram_used, vram_total,
        100.0 * memory_used / memory_total, memory_used, memory_total,
        wave(t, 17, 2e5, 9e6), wave(t, 13, 4e4, 1.2e6),
        (unsigned)(t % track_length), track_length,
        five_hour_left, (unsigned long long)(now_s + 7200 - t % 7200),
        weekly_left, (unsigned long long)(now_s + 302400 - t % 302400),
        (unsigned long)(t % 600),
        wave(t, 600, 30, 90), (unsigned long long)(now_s + 9000 - t % 9000));
    return length > 0 && (size_t)length < size ? (size_t)length : 0;
}
