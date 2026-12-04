/* The Wi-Fi app against sim_wifi.c's fictional networks: the list, a wrong and a right password,
 * a hidden network by name on the keyboard's symbols page, forgetting the network, and Home's
 * struck-through Wi-Fi mark once it is gone. */
#include "sim_scene.h"
#include "buddy_wifi.h"
#include <stdio.h>
#include <string.h>

/* The `nth` visible object of a class on screen, in drawing order. */
static lv_obj_t *find(lv_obj_t *obj, const lv_obj_class_t *cls, unsigned *nth)
{
    if (lv_obj_has_flag(obj, LV_OBJ_FLAG_HIDDEN)) return NULL;
    if (lv_obj_check_type(obj, cls) && (*nth)-- == 0) return obj;
    for (uint32_t i = 0; i < lv_obj_get_child_cnt(obj); ++i) {
        lv_obj_t *found = find(lv_obj_get_child(obj, i), cls, nth);
        if (found) return found;
    }
    return NULL;
}

static lv_obj_t *visible(const lv_obj_class_t *cls, unsigned nth) { return find(lv_scr_act(), cls, &nth); }

static bool type(unsigned field, const char *text)
{
    lv_obj_t *area = visible(&lv_textarea_class, field);
    if (!area) return false;
    lv_textarea_set_text(area, text);
    return true;
}

int sim_scene_wifi(void)
{
    char text[96];
    if (!sim_open("wifi")) return 1;
    sim_live(2000);  /* the scan the page starts */
    snprintf(text, sizeof(text), BT(BT_WIFI_CONNECTED_TO), "Home Wi-Fi");
    if (!sim_shows(text) || !sim_shows("Attic 5G") || !sim_shows(BT(BT_WIFI_OTHER_NETWORK))) return 2;
    sim_save("wifi-list");

    sim_tap("Attic 5G");
    sim_live(300);
    snprintf(text, sizeof(text), BT(BT_WIFI_JOIN_TITLE), "Attic 5G");
    if (!sim_shows(text) || !visible(&lv_keyboard_class, 0)) return 3;
    if (!type(0, "not the password")) return 4;
    sim_save("wifi-password");
    sim_tap(BT(BT_WIFI_JOIN));
    sim_live(300);
    snprintf(text, sizeof(text), BT(BT_WIFI_CONNECTING_TO), "Attic 5G");
    if (!sim_shows(text) || visible(&lv_keyboard_class, 0)) return 5;
    sim_save("wifi-connecting");
    sim_live(2500);
    if (!sim_shows(BT(BT_WIFI_WRONG_PASSWORD))) return 6;
    sim_save("wifi-wrong-password");

    if (!type(0, "correct horse battery")) return 7;
    sim_tap(LV_SYMBOL_EYE_OPEN);
    sim_live(300);
    if (lv_textarea_get_password_mode(visible(&lv_textarea_class, 0))) return 8;
    sim_save("wifi-password-shown");
    sim_tap(BT(BT_WIFI_JOIN));
    sim_live(2800);
    snprintf(text, sizeof(text), BT(BT_WIFI_CONNECTED_TO), "Attic 5G");
    if (!sim_shows(text)) return 9;
    sim_save("wifi-joined");

    /* Other network is the list's last row, below the fold: scroll to it as a finger would. */
    lv_obj_t *label = NULL;
    for (unsigned i = 0; (label = visible(&lv_label_class, i)) != NULL; ++i)
        if (strcmp(lv_label_get_text(label), BT(BT_WIFI_OTHER_NETWORK)) == 0) break;
    if (!label) return 13;
    lv_obj_scroll_to_view_recursive(label, LV_ANIM_OFF);
    sim_live(200);
    sim_tap(BT(BT_WIFI_OTHER_NETWORK));
    sim_live(300);
    lv_obj_t *keyboard = visible(&lv_keyboard_class, 0);
    if (!keyboard || !type(0, "Studio Back Room")) return 10;
    lv_keyboard_set_mode(keyboard, LV_KEYBOARD_MODE_SPECIAL);
    sim_live(200);
    sim_save("wifi-other-symbols");
    sim_tap(BT(BT_WIFI_CANCEL));
    sim_live(300);

    sim_tap(BT(BT_WIFI_FORGET));
    sim_live(600);
    if (!sim_shows(BT(BT_WIFI_NONE_SAVED))) return 11;
    sim_save("wifi-forgotten");
    if (!sim_open("home")) return 12;
    sim_live(800);
    sim_save("wifi-home-no-wifi");
    sim_open_menu();
    sim_scroll();
    sim_live(600);
    if (!sim_shows(BT(BT_APP_WIFI_NAME))) return 14;
    sim_save("wifi-apps-tile");
    printf("PASS %dx%d: wifi app list, wrong and right password, hidden network, forget, Home without Wi-Fi\n",
           sim_width(), sim_width() == 800 ? 480 : sim_width() == 480 ? 480 : 240);
    return 0;
}
