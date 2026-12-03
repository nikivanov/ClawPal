#include "buddy_demo_feed.h"

#if CLAWPAL_DEMO_FEED

#include "buddy_demo_frame.h"
#include "buddy_telemetry_parse.h"
#include "esp_log.h"
#include "freertos/FreeRTOS.h"
#include "freertos/task.h"

static const char *TAG = "demo_feed";
static buddy_network_callbacks_t callbacks;

static void feed_task(void *arg)
{
    /* Both are several kilobytes: kept off this task's stack. Only this task uses them. */
    static char frame[BUDDY_DEMO_FRAME_MAX];
    static buddy_stats_t stats;
    callbacks.on_state(BUDDY_PC_CONNECTED, "", "", "Demo data");
    TickType_t wake = xTaskGetTickCount();
    for (uint32_t t = 0;; ++t) {
        size_t length = buddy_demo_frame(frame, sizeof(frame), t, CLAWPAL_DEMO_EPOCH);
        if (length && buddy_telemetry_parse(frame, length, &stats)) callbacks.on_stats(&stats);
        else ESP_LOGE(TAG, "Demo frame %u was rejected", (unsigned)t);
        vTaskDelayUntil(&wake, pdMS_TO_TICKS(1000));
    }
}

esp_err_t buddy_demo_feed_start(const buddy_network_callbacks_t *start_callbacks)
{
    if (!start_callbacks || !start_callbacks->on_state || !start_callbacks->on_stats) return ESP_ERR_INVALID_ARG;
    callbacks = *start_callbacks;
    ESP_LOGW(TAG, "Demo feed: no Wi-Fi, made-up PC data once a second");
    return xTaskCreate(feed_task, "demo_feed", 6144, NULL, 4, NULL) == pdPASS ? ESP_OK : ESP_ERR_NO_MEM;
}

#else

esp_err_t buddy_demo_feed_start(const buddy_network_callbacks_t *callbacks)
{
    (void)callbacks;
    return ESP_ERR_NOT_SUPPORTED;
}

#endif
