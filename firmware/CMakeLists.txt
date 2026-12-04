cmake_minimum_required(VERSION 3.16)

set(CLAWPAL_BOARD "waveshare-esp32-s3-touch-lcd-4.3b" CACHE STRING "Exact ClawPal board ID")
include("${CMAKE_CURRENT_LIST_DIR}/boards/index.cmake")
list(FIND _clawpal_boards "${CLAWPAL_BOARD}" CLAWPAL_PROFILE)
if(CLAWPAL_PROFILE LESS 0)
 message(FATAL_ERROR "Unknown ClawPal board: ${CLAWPAL_BOARD}")
endif()
add_compile_definitions(CLAWPAL_PROFILE=${CLAWPAL_PROFILE})
set(SDKCONFIG_DEFAULTS "${CMAKE_CURRENT_LIST_DIR}/boards/${CLAWPAL_BOARD}.defaults")
# USB-only development builds (scripts/build-firmware.py --unsigned): no signed updates.
option(CLAWPAL_UNSIGNED "Build without signed app updates" OFF)
# The Waveshare 4.3 without the B runs the 4.3B profile but needs EXIO5 low to keep USB (board.c).
option(CLAWPAL_WAVESHARE_43 "Waveshare 4.3 (no B): keep the USB port" OFF)
if(CLAWPAL_WAVESHARE_43)
 if(NOT CLAWPAL_BOARD STREQUAL "waveshare-esp32-s3-touch-lcd-4.3b")
  message(FATAL_ERROR "CLAWPAL_WAVESHARE_43 only applies to the waveshare-esp32-s3-touch-lcd-4.3b profile")
 endif()
 add_compile_definitions(CLAWPAL_WAVESHARE_43=1)
endif()
if(CLAWPAL_UNSIGNED)
 list(APPEND SDKCONFIG_DEFAULTS "${CMAKE_CURRENT_LIST_DIR}/unsigned.defaults")
endif()
# No Wi-Fi: made-up PC data drives the UI until the USB link exists (main/network/buddy_demo_feed.c).
option(CLAWPAL_DEMO_FEED "Demo feed instead of Wi-Fi and the PC link" OFF)
if(CLAWPAL_DEMO_FEED)
 add_compile_definitions(CLAWPAL_DEMO_FEED=1)
endif()
# The PC's link over the USB port instead of Wi-Fi (main/network/buddy_usb_link.c); the console and
# its logs move to UART0 so the port carries only the link's frames.
option(CLAWPAL_USB_LINK "PC link over the USB port; Wi-Fi only for the display's own internet" OFF)
if(CLAWPAL_USB_LINK)
 if(CLAWPAL_DEMO_FEED)
  message(FATAL_ERROR "CLAWPAL_USB_LINK and CLAWPAL_DEMO_FEED are different ways to feed the display; pick one")
 endif()
 add_compile_definitions(CLAWPAL_USB_LINK=1)
 list(APPEND SDKCONFIG_DEFAULTS "${CMAKE_CURRENT_LIST_DIR}/usb-link.defaults")
endif()

set(PROJECT_VER "0.16.0")
set(EXTRA_COMPONENT_DIRS
    "${CMAKE_CURRENT_LIST_DIR}/../vendor/components"
)
set(COMPONENTS main)
include($ENV{IDF_PATH}/tools/cmake/project.cmake)
project(clawpal)

idf_component_get_property(lvgl_lib lvgl__lvgl COMPONENT_LIB)
target_compile_options(${lvgl_lib} PRIVATE -Wno-format)
# LVGL keeps out of the internal RAM that Wi-Fi and TLS need (components/board/include/board_lvgl_mem.h).
target_include_directories(${lvgl_lib} PRIVATE "${CMAKE_CURRENT_LIST_DIR}/components/board/include")
target_compile_definitions(${lvgl_lib} PRIVATE
    LV_MEM_CUSTOM_INCLUDE="board_lvgl_mem.h"
    LV_MEM_CUSTOM_ALLOC=board_lvgl_malloc
    LV_MEM_CUSTOM_FREE=board_lvgl_free
    LV_MEM_CUSTOM_REALLOC=board_lvgl_realloc)
