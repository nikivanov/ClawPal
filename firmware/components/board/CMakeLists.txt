idf_component_register(SRCS "board.c" "lvgl_port.c" INCLUDE_DIRS "include" PRIV_INCLUDE_DIRS "."
 REQUIRES lvgl__lvgl esp_lcd esp_timer driver espressif__esp_lcd_touch_gt911)
