/* Wi-Fi: the display's own network, chosen on the screen (USB-link builds; see buddy_wifi.h).
 *
 * Two views on one page. The list shows the saved network and how it is doing, with Forget, and
 * the networks nearby, strongest first; Other network takes a hidden one by name. Choosing one
 * opens the join view: its name (for Other network), a password with show/hide, and a keyboard
 * that covers every printable ASCII character. A join is tried before it is saved, so the view
 * waits on the result: joined goes back to the list, anything else says why and lets you retry.
 * Built for the wide 800 x 480 screen. */
#include "buddy_app.h"
#include "buddy_language_fonts.h"
#include "buddy_theme.h"
#include "buddy_ui_kit.h"
#include "buddy_wifi.h"
#include <stdio.h>
#include <string.h>

#define C_TEXT    BUDDY_COLOR_TEXT
#define C_MUTED   BUDDY_COLOR_MUTED
#define C_RULE    BUDDY_COLOR_RULE
#define C_ACCENT  BUDDY_COLOR_ACCENT
#define C_WARNING BUDDY_COLOR_WARNING
#define ROWS (BUDDY_WIFI_MAX_NETWORKS + 1) /* the networks, then Other network */
#define ROW_H 56
/* A fresh scan when the app opens, unless the last one is this recent. */
#define RESCAN_MS 15000U

typedef enum { VIEW_LIST, VIEW_JOIN } view_t;

static struct {
    lv_obj_t *page, *heading, *state;
    /* The list */
    lv_obj_t *list_view, *current_title, *current_detail, *forget, *nearby, *rescan, *list, *list_note;
    lv_obj_t *rows[ROWS], *row_names[ROWS], *row_details[ROWS];
    buddy_wifi_network_t networks[BUDDY_WIFI_MAX_NETWORKS];
    unsigned count;
    /* The join view */
    lv_obj_t *join_view, *join_title, *name_field, *password_field, *eye, *eye_label, *message, *cancel, *join, *keyboard;
    char join_ssid[33];
    bool other, secured, waiting;
    bool pending;  /* the join waits for a scan to finish */
    char pending_password[65];
    view_t view;
    bool shown;
    uint32_t scan_generation, scanned_tick;
    bool scanned;
    buddy_wifi_status_t last;
} wa;

/* ---- The keyboard: lower and upper case, and every printable symbol on the third page ---- */
#define KB(w) (LV_BTNMATRIX_CTRL_POPOVER | (w))
#define KB_FLAGS LV_KEYBOARD_CTRL_BTN_FLAGS
static const char *const map_lower[] = {
    "1#", "q", "w", "e", "r", "t", "y", "u", "i", "o", "p", LV_SYMBOL_BACKSPACE, "\n",
    "ABC", "a", "s", "d", "f", "g", "h", "j", "k", "l", "\n",
    "_", "-", "z", "x", "c", "v", "b", "n", "m", ".", ",", ":", "\n",
    LV_SYMBOL_LEFT, " ", LV_SYMBOL_RIGHT, LV_SYMBOL_OK, ""};
static const char *const map_upper[] = {
    "1#", "Q", "W", "E", "R", "T", "Y", "U", "I", "O", "P", LV_SYMBOL_BACKSPACE, "\n",
    "abc", "A", "S", "D", "F", "G", "H", "J", "K", "L", "\n",
    "_", "-", "Z", "X", "C", "V", "B", "N", "M", ".", ",", ":", "\n",
    LV_SYMBOL_LEFT, " ", LV_SYMBOL_RIGHT, LV_SYMBOL_OK, ""};
static const lv_btnmatrix_ctrl_t ctrl_letters[] = {
    KB_FLAGS | 5, KB(4), KB(4), KB(4), KB(4), KB(4), KB(4), KB(4), KB(4), KB(4), KB(4), LV_BTNMATRIX_CTRL_CHECKED | 7,
    KB_FLAGS | 6, KB(3), KB(3), KB(3), KB(3), KB(3), KB(3), KB(3), KB(3), KB(3),
    KB(1), KB(1), KB(1), KB(1), KB(1), KB(1), KB(1), KB(1), KB(1), KB(1), KB(1), KB(1),
    LV_BTNMATRIX_CTRL_CHECKED | 2, 6, LV_BTNMATRIX_CTRL_CHECKED | 2, KB_FLAGS | 2};
static const char *const map_symbols[] = {
    "1", "2", "3", "4", "5", "6", "7", "8", "9", "0", LV_SYMBOL_BACKSPACE, "\n",
    "abc", "!", "@", "#", "$", "%", "^", "&", "*", "(", ")", "\n",
    "~", "`", "+", "=", "{", "}", "[", "]", "|", "\\", ";", "\n",
    "-", "_", "'", "\"", "<", ">", "/", "?", ":", ",", ".", "\n",
    LV_SYMBOL_LEFT, " ", LV_SYMBOL_RIGHT, LV_SYMBOL_OK, ""};
static const lv_btnmatrix_ctrl_t ctrl_symbols[] = {
    KB(1), KB(1), KB(1), KB(1), KB(1), KB(1), KB(1), KB(1), KB(1), KB(1), LV_BTNMATRIX_CTRL_CHECKED | 2,
    KB_FLAGS | 2, KB(1), KB(1), KB(1), KB(1), KB(1), KB(1), KB(1), KB(1), KB(1), KB(1),
    KB(1), KB(1), KB(1), KB(1), KB(1), KB(1), KB(1), KB(1), KB(1), KB(1), KB(1),
    KB(1), KB(1), KB(1), KB(1), KB(1), KB(1), KB(1), KB(1), KB(1), KB(1), KB(1),
    LV_BTNMATRIX_CTRL_CHECKED | 2, 6, LV_BTNMATRIX_CTRL_CHECKED | 2, KB_FLAGS | 2};

static const char *signal_word(int8_t rssi)
{
    return rssi >= -60 ? BT(BT_WIFI_SIGNAL_STRONG) : rssi >= -72 ? BT(BT_WIFI_SIGNAL_GOOD) : BT(BT_WIFI_SIGNAL_WEAK);
}

static void set_text(lv_obj_t *label, const char *text)
{
    if (strcmp(lv_label_get_text(label), text) != 0) lv_label_set_text(label, text);
}

static void style_field(lv_obj_t *field)
{
    lv_obj_set_style_bg_color(field, kit_color(BUDDY_COLOR_SURFACE), 0);
    lv_obj_set_style_bg_opa(field, LV_OPA_COVER, 0);
    lv_obj_set_style_border_color(field, kit_color(C_RULE), 0);
    lv_obj_set_style_border_color(field, kit_color(C_ACCENT), LV_STATE_FOCUSED);
    lv_obj_set_style_border_width(field, 1, 0);
    lv_obj_set_style_radius(field, buddy_theme_round(8), 0);
    lv_obj_set_style_text_color(field, kit_color(C_TEXT), 0);
    lv_obj_set_style_text_font(field, &buddy_language_font_20, 0);
    lv_obj_set_style_pad_hor(field, 12, 0);
    lv_obj_set_style_pad_ver(field, 10, 0);
    lv_obj_set_style_text_color(field, kit_color(C_MUTED), LV_PART_TEXTAREA_PLACEHOLDER);
    lv_obj_set_style_border_color(field, kit_color(C_ACCENT), LV_PART_CURSOR | LV_STATE_FOCUSED);
    lv_obj_set_style_border_width(field, 2, LV_PART_CURSOR | LV_STATE_FOCUSED);
    lv_obj_set_style_border_side(field, LV_BORDER_SIDE_LEFT, LV_PART_CURSOR | LV_STATE_FOCUSED);
    lv_obj_set_style_bg_opa(field, LV_OPA_TRANSP, LV_PART_CURSOR);
    lv_obj_clear_flag(field, LV_OBJ_FLAG_SCROLL_ON_FOCUS);
}

/* ---- The list ---- */
static void show_view(view_t view);
static void open_join(const char *ssid, bool secured, bool other);

static void refresh_list(void)
{
    buddy_wifi_status_t s;
    buddy_wifi_status(&s);
    char text[96];
    if (s.link == BUDDY_WIFI_LINK_UP) {
        snprintf(text, sizeof(text), BT(BT_WIFI_CONNECTED_TO), s.ssid);
        set_text(wa.current_title, text);
        snprintf(text, sizeof(text), BT(BT_WIFI_ADDRESS_SIGNAL), s.ip, signal_word(s.rssi));
        set_text(wa.current_detail, text);
    } else if (s.ssid[0]) {
        snprintf(text, sizeof(text), BT(BT_WIFI_CONNECTING_TO), s.ssid);
        set_text(wa.current_title, text);
        snprintf(text, sizeof(text), BT(BT_WIFI_RETRYING), s.ssid);
        set_text(wa.current_detail, text);
    } else {
        set_text(wa.current_title, BT(BT_WIFI_STATUS_NOT_SET_UP));
        set_text(wa.current_detail, BT(BT_WIFI_NONE_SAVED));
    }
    kit_visible(wa.forget, s.ssid[0] != '\0');
    set_text(wa.state, s.link == BUDDY_WIFI_LINK_UP ? BT(BT_WIFI_STATUS_CONNECTED) :
        s.ssid[0] ? BT(BT_WIFI_STATUS_CONNECTING) : BT(BT_WIFI_STATUS_NOT_SET_UP));
    lv_obj_set_style_text_color(wa.state, kit_color(s.link == BUDDY_WIFI_LINK_UP ? C_ACCENT : C_WARNING), 0);
    kit_button_enabled(wa.rescan, !s.scanning);

    if (s.scan_generation != wa.scan_generation) {
        wa.scan_generation = s.scan_generation;
        wa.count = buddy_wifi_networks(wa.networks, BUDDY_WIFI_MAX_NETWORKS);
    }
    unsigned shown = 0;
    for (unsigned i = 0; i < wa.count; ++i, ++shown) {
        const buddy_wifi_network_t *n = &wa.networks[i];
        set_text(wa.row_names[i], n->ssid);
        bool saved = strcmp(n->ssid, s.ssid) == 0;
        snprintf(text, sizeof(text), "%s  ·  %s%s%s", signal_word(n->rssi), n->secured ? BT(BT_WIFI_SECURED) : BT(BT_WIFI_OPEN),
                 saved ? "  ·  " : "", saved ? (s.link == BUDDY_WIFI_LINK_UP ? BT(BT_WIFI_STATUS_CONNECTED) : BT(BT_WIFI_SAVED)) : "");
        set_text(wa.row_details[i], text);
        lv_obj_set_style_text_color(wa.row_details[i], kit_color(saved ? C_ACCENT : C_MUTED), 0);
        lv_obj_set_y(wa.rows[i], (int)i * ROW_H);
        kit_visible(wa.rows[i], true);
    }
    for (unsigned i = wa.count; i < BUDDY_WIFI_MAX_NETWORKS; ++i) kit_visible(wa.rows[i], false);
    /* Other network is always last, under whatever was found. */
    int notes_y = (int)shown * ROW_H;
    const char *note = s.scanning ? BT(BT_WIFI_SCANNING) : s.scan_failed ? BT(BT_WIFI_SCAN_FAILED) :
        wa.count == 0 && wa.scanned ? BT(BT_WIFI_NO_NETWORKS) : "";
    set_text(wa.list_note, note);
    kit_visible(wa.list_note, note[0] != '\0');
    if (note[0]) { lv_obj_set_y(wa.list_note, notes_y + 14); notes_y += ROW_H; }
    lv_obj_set_y(wa.rows[BUDDY_WIFI_MAX_NETWORKS], notes_y);
}

static void row_clicked(lv_event_t *event)
{
    unsigned i = (unsigned)(uintptr_t)lv_event_get_user_data(event);
    if (i == BUDDY_WIFI_MAX_NETWORKS) { open_join("", true, true); return; }
    if (i >= wa.count) return;
    buddy_wifi_status_t s;
    buddy_wifi_status(&s);
    /* The network in use needs nothing. */
    if (s.link == BUDDY_WIFI_LINK_UP && strcmp(s.ssid, wa.networks[i].ssid) == 0) return;
    open_join(wa.networks[i].ssid, wa.networks[i].secured, false);
}

static void scan(void)
{
    buddy_wifi_scan();
    wa.scanned = true;
    wa.scanned_tick = lv_tick_get();
    refresh_list();
}

static void rescan_clicked(lv_event_t *event) { (void)event; scan(); }

static void forget_clicked(lv_event_t *event)
{
    (void)event;
    buddy_wifi_forget();
    refresh_list();
    buddy_ui_refresh_status();
}

/* ---- The join view ---- */
static void clear_fields(void)
{
    lv_textarea_set_text(wa.password_field, "");
    lv_textarea_set_text(wa.name_field, "");
}

static void set_password_shown(bool shown)
{
    lv_textarea_set_password_mode(wa.password_field, !shown);
    lv_label_set_text(wa.eye_label, shown ? LV_SYMBOL_EYE_CLOSE : LV_SYMBOL_EYE_OPEN);
}

static void join_layout(void)
{
    /* Other network asks for the name beside the password; a listed one only for the password. */
    kit_visible(wa.name_field, wa.other);
    kit_visible(wa.password_field, wa.secured || wa.other);
    kit_visible(wa.eye, wa.secured || wa.other);
    if (wa.other) {
        lv_obj_set_pos(wa.name_field, 28, 62); lv_obj_set_width(wa.name_field, 330);
        lv_obj_set_pos(wa.password_field, 370, 62); lv_obj_set_width(wa.password_field, 338);
    } else {
        lv_obj_set_pos(wa.password_field, 28, 62); lv_obj_set_width(wa.password_field, 680);
    }
    bool typing = !wa.waiting && (wa.secured || wa.other);
    kit_visible(wa.keyboard, typing);
    kit_button_enabled(wa.join, !wa.waiting);
    kit_button_enabled(wa.cancel, !wa.waiting);
    lv_obj_t *fields[] = {wa.name_field, wa.password_field};
    for (unsigned i = 0; i < 2; ++i) {
        if (wa.waiting) lv_obj_add_state(fields[i], LV_STATE_DISABLED);
        else lv_obj_clear_state(fields[i], LV_STATE_DISABLED);
    }
}

static void focus_field(lv_obj_t *field)
{
    lv_obj_clear_state(wa.name_field, LV_STATE_FOCUSED);
    lv_obj_clear_state(wa.password_field, LV_STATE_FOCUSED);
    lv_obj_add_state(field, LV_STATE_FOCUSED);
    lv_keyboard_set_textarea(wa.keyboard, field);
}

static void say(const char *text, bool warning)
{
    set_text(wa.message, text);
    lv_obj_set_style_text_color(wa.message, kit_color(warning ? C_WARNING : C_MUTED), 0);
}

static void start_join(void)
{
    const char *password = (wa.secured || wa.other) ? lv_textarea_get_text(wa.password_field) : "";
    if (wa.other) {
        const char *name = lv_textarea_get_text(wa.name_field);
        if (!name[0]) { say(BT(BT_WIFI_NAME_RULES), true); focus_field(wa.name_field); return; }
        snprintf(wa.join_ssid, sizeof(wa.join_ssid), "%s", name);
    }
    if (!buddy_wifi_password_valid(password) || (wa.secured && !wa.other && !password[0])) {
        say(BT(BT_WIFI_PASSWORD_RULES), true);
        focus_field(wa.password_field);
        return;
    }
    buddy_wifi_status_t s;
    buddy_wifi_status(&s);
    if (s.scanning) {
        wa.pending = true;
        snprintf(wa.pending_password, sizeof(wa.pending_password), "%s", password);
    } else if (!buddy_wifi_join(wa.join_ssid, password)) {
        char text[96];
        snprintf(text, sizeof(text), BT(BT_WIFI_JOIN_FAILED), wa.join_ssid);
        say(text, true);
        return;
    }
    wa.waiting = true;
    char text[96];
    snprintf(text, sizeof(text), BT(BT_WIFI_CONNECTING_TO), wa.join_ssid);
    say(text, false);
    join_layout();
}

static void join_clicked(lv_event_t *event) { (void)event; if (!wa.waiting) start_join(); }

static void cancel_clicked(lv_event_t *event)
{
    (void)event;
    if (wa.waiting) return;
    clear_fields();
    show_view(VIEW_LIST);
}

static void eye_clicked(lv_event_t *event)
{
    (void)event;
    set_password_shown(lv_textarea_get_password_mode(wa.password_field));
}

static void field_clicked(lv_event_t *event)
{
    if (!wa.waiting) focus_field(lv_event_get_target(event));
}

static void keyboard_event(lv_event_t *event)
{
    if (lv_event_get_code(event) == LV_EVENT_READY && !wa.waiting) start_join();
}

static void open_join(const char *ssid, bool secured, bool other)
{
    snprintf(wa.join_ssid, sizeof(wa.join_ssid), "%s", ssid);
    wa.secured = secured;
    wa.other = other;
    wa.waiting = false;
    clear_fields();
    set_password_shown(false);
    lv_keyboard_set_mode(wa.keyboard, LV_KEYBOARD_MODE_TEXT_LOWER);
    char text[96];
    if (other) set_text(wa.join_title, BT(BT_WIFI_OTHER_NETWORK));
    else { snprintf(text, sizeof(text), BT(BT_WIFI_JOIN_TITLE), ssid); set_text(wa.join_title, text); }
    say(other ? BT(BT_WIFI_OTHER_NETWORK_DETAIL) : "", false);
    show_view(VIEW_JOIN);
    join_layout();
    if (other) focus_field(wa.name_field);
    else if (secured) focus_field(wa.password_field);
    else start_join();  /* an open network has nothing to type */
}

/* The join's result, once it has one. */
static void watch_join(const buddy_wifi_status_t *s)
{
    if (wa.pending && !s->scanning) {
        wa.pending = false;
        bool started = buddy_wifi_join(wa.join_ssid, wa.pending_password);
        memset(wa.pending_password, 0, sizeof(wa.pending_password));
        if (!started) {
            wa.waiting = false;
            char text[96];
            snprintf(text, sizeof(text), BT(BT_WIFI_JOIN_FAILED), wa.join_ssid);
            say(text, true);
            join_layout();
        }
        return;
    }
    if (!wa.waiting || s->join == BUDDY_WIFI_JOIN_TRYING || s->join == BUDDY_WIFI_JOIN_IDLE) return;
    wa.waiting = false;
    buddy_wifi_join_seen();
    if (s->join == BUDDY_WIFI_JOIN_JOINED) {
        clear_fields();
        show_view(VIEW_LIST);
        return;
    }
    char text[96];
    if (s->join == BUDDY_WIFI_JOIN_WRONG_PASSWORD) snprintf(text, sizeof(text), "%s", BT(BT_WIFI_WRONG_PASSWORD));
    else snprintf(text, sizeof(text), s->join == BUDDY_WIFI_JOIN_NOT_FOUND ? BT(BT_WIFI_NOT_FOUND) : BT(BT_WIFI_JOIN_FAILED), s->join_ssid);
    say(text, true);
    join_layout();
    if (wa.secured || wa.other) focus_field(wa.password_field);
}

static void show_view(view_t view)
{
    wa.view = view;
    kit_visible(wa.heading, view == VIEW_LIST);
    kit_visible(wa.state, view == VIEW_LIST);
    kit_visible(wa.list_view, view == VIEW_LIST);
    kit_visible(wa.join_view, view == VIEW_JOIN);
    if (view == VIEW_LIST) refresh_list();
}

/* ---- Building the page ---- */
static lv_obj_t *create(lv_obj_t *screen)
{
    wa.page = kit_box(screen, 0, 0, 800, 436);
    wa.heading = kit_text(wa.page, BT(BT_APP_WIFI_NAME), 28, 26, 420, &buddy_language_font_24, C_TEXT);
    wa.state = kit_text(wa.page, "", 508, 29, 264, &buddy_language_font_16, C_ACCENT);
    lv_obj_set_style_text_align(wa.state, LV_TEXT_ALIGN_RIGHT, 0);

    wa.list_view = kit_box(wa.page, 0, 0, 800, 436);
    kit_rule(wa.list_view, 28, 84, 744, 1);
    wa.current_title = kit_text(wa.list_view, "", 28, 102, 560, &buddy_language_font_20, C_TEXT);
    wa.current_detail = kit_text(wa.list_view, "", 28, 134, 560, &buddy_language_font_16, C_MUTED);
    lv_obj_t *caption;
    wa.forget = kit_action_button(wa.list_view, BT(BT_WIFI_FORGET), 612, 104, 160, 48, &caption);
    lv_obj_add_event_cb(wa.forget, forget_clicked, LV_EVENT_CLICKED, NULL);
    kit_rule(wa.list_view, 28, 172, 744, 1);
    wa.nearby = kit_text(wa.list_view, BT(BT_WIFI_NETWORKS_NEARBY), 28, 192, 400, &buddy_language_font_16, C_MUTED);
    wa.rescan = kit_action_button(wa.list_view, BT(BT_WIFI_SCAN_AGAIN), 572, 182, 200, 42, &caption);
    lv_obj_add_event_cb(wa.rescan, rescan_clicked, LV_EVENT_CLICKED, NULL);

    wa.list = kit_box(wa.list_view, 28, 232, 744, 204);
    kit_scrollable(wa.list);
    for (unsigned i = 0; i < ROWS; ++i) {
        lv_obj_t *row = wa.rows[i] = kit_box(wa.list, 0, (int)i * ROW_H, 736, ROW_H);
        lv_obj_add_flag(row, LV_OBJ_FLAG_CLICKABLE);
        lv_obj_set_style_bg_color(row, kit_color(BUDDY_COLOR_PRESSED), LV_STATE_PRESSED);
        lv_obj_set_style_bg_opa(row, LV_OPA_COVER, LV_STATE_PRESSED);
        lv_obj_set_style_radius(row, buddy_theme_round(8), 0);
        lv_obj_add_event_cb(row, row_clicked, LV_EVENT_CLICKED, (void *)(uintptr_t)i);
        bool other = i == BUDDY_WIFI_MAX_NETWORKS;
        wa.row_names[i] = kit_text(row, other ? BT(BT_WIFI_OTHER_NETWORK) : "", 12, 6, 712, &buddy_language_font_20, C_TEXT);
        wa.row_details[i] = kit_text(row, other ? BT(BT_WIFI_OTHER_NETWORK_DETAIL) : "", 12, 32, 712, &buddy_language_font_14, C_MUTED);
        kit_rule(row, 12, ROW_H - 1, 712, 1);
        if (!other) kit_visible(row, false);
    }
    wa.list_note = kit_text(wa.list, "", 12, 14, 712, &buddy_language_font_16, C_MUTED);

    wa.join_view = kit_box(wa.page, 0, 0, 800, 436);
    wa.join_title = kit_text(wa.join_view, "", 28, 22, 744, &buddy_language_font_24, C_TEXT);
    wa.name_field = lv_textarea_create(wa.join_view);
    wa.password_field = lv_textarea_create(wa.join_view);
    lv_textarea_set_placeholder_text(wa.name_field, BT(BT_WIFI_NETWORK_NAME));
    lv_textarea_set_placeholder_text(wa.password_field, BT(BT_WIFI_PASSWORD));
    lv_textarea_set_max_length(wa.name_field, 32);
    lv_textarea_set_max_length(wa.password_field, 64);
    lv_obj_t *fields[] = {wa.name_field, wa.password_field};
    for (unsigned i = 0; i < 2; ++i) {
        lv_textarea_set_one_line(fields[i], true);
        lv_obj_set_height(fields[i], 50);
        style_field(fields[i]);
        lv_obj_add_event_cb(fields[i], field_clicked, LV_EVENT_CLICKED, NULL);
    }
    wa.eye = kit_action_button(wa.join_view, LV_SYMBOL_EYE_OPEN, 718, 62, 54, 50, &wa.eye_label);
    lv_obj_add_event_cb(wa.eye, eye_clicked, LV_EVENT_CLICKED, NULL);
    wa.message = kit_text(wa.join_view, "", 28, 128, 400, &buddy_language_font_16, C_MUTED);
    wa.cancel = kit_action_button(wa.join_view, BT(BT_WIFI_CANCEL), 440, 120, 160, 44, &caption);
    lv_obj_add_event_cb(wa.cancel, cancel_clicked, LV_EVENT_CLICKED, NULL);
    wa.join = kit_action_button(wa.join_view, BT(BT_WIFI_JOIN), 612, 120, 160, 44, &caption);
    kit_prompt_primary(wa.join, caption, C_ACCENT);
    lv_obj_add_event_cb(wa.join, join_clicked, LV_EVENT_CLICKED, NULL);

    wa.keyboard = lv_keyboard_create(wa.join_view);
    /* A new keyboard aligns itself to its parent's bottom; place it from the top like the rest. */
    lv_obj_set_align(wa.keyboard, LV_ALIGN_TOP_LEFT);
    lv_obj_set_pos(wa.keyboard, 0, 176);
    lv_obj_set_size(wa.keyboard, 800, 260);
    lv_keyboard_set_map(wa.keyboard, LV_KEYBOARD_MODE_TEXT_LOWER, (const char **)map_lower, ctrl_letters);
    lv_keyboard_set_map(wa.keyboard, LV_KEYBOARD_MODE_TEXT_UPPER, (const char **)map_upper, ctrl_letters);
    lv_keyboard_set_map(wa.keyboard, LV_KEYBOARD_MODE_SPECIAL, (const char **)map_symbols, ctrl_symbols);
    lv_keyboard_set_mode(wa.keyboard, LV_KEYBOARD_MODE_TEXT_LOWER);
    lv_obj_add_event_cb(wa.keyboard, keyboard_event, LV_EVENT_READY, NULL);
    lv_obj_set_style_bg_color(wa.keyboard, kit_color(BUDDY_COLOR_BG), 0);
    lv_obj_set_style_bg_opa(wa.keyboard, LV_OPA_COVER, 0);
    lv_obj_set_style_border_width(wa.keyboard, 0, 0);
    lv_obj_set_style_radius(wa.keyboard, 0, 0);
    lv_obj_set_style_pad_all(wa.keyboard, 8, 0);
    lv_obj_set_style_pad_gap(wa.keyboard, 6, 0);
    lv_obj_set_style_text_font(wa.keyboard, &buddy_language_font_20, LV_PART_ITEMS);
    lv_obj_set_style_text_color(wa.keyboard, kit_color(C_TEXT), LV_PART_ITEMS);
    lv_obj_set_style_bg_color(wa.keyboard, kit_color(BUDDY_COLOR_PRESSED), LV_PART_ITEMS);
    lv_obj_set_style_bg_color(wa.keyboard, kit_color(C_RULE), LV_PART_ITEMS | LV_STATE_CHECKED);
    lv_obj_set_style_bg_color(wa.keyboard, kit_color(C_ACCENT), LV_PART_ITEMS | LV_STATE_PRESSED);
    lv_obj_set_style_text_color(wa.keyboard, kit_color(C_TEXT), LV_PART_ITEMS | LV_STATE_CHECKED);
    lv_obj_set_style_radius(wa.keyboard, buddy_theme_round(6), LV_PART_ITEMS);
    lv_obj_set_style_border_width(wa.keyboard, 0, LV_PART_ITEMS);
    lv_obj_set_style_shadow_width(wa.keyboard, 0, LV_PART_ITEMS);

    show_view(VIEW_LIST);
    kit_visible(wa.page, false);
    return wa.page;
}

static void theme(void)
{
    buddy_theme_heading(wa.heading);
    buddy_theme_heading(wa.join_title);
}

static void show(bool shown)
{
    kit_visible(wa.page, shown);
    wa.shown = shown;
    if (shown) {
        if (wa.view == VIEW_LIST) refresh_list();
        if (!wa.scanned || lv_tick_elaps(wa.scanned_tick) >= RESCAN_MS) scan();
    } else if (wa.view == VIEW_JOIN && !wa.waiting) {
        /* Nothing typed stays behind on a page nobody is looking at. */
        clear_fields();
        show_view(VIEW_LIST);
    }
}

/* About every 300 ms: follow the scan, the link and a join in progress. */
static void tick(void)
{
    buddy_wifi_status_t s;
    buddy_wifi_status(&s);
    if (s.link != wa.last.link || strcmp(s.ssid, wa.last.ssid) != 0) buddy_ui_refresh_status();
    if (wa.shown || wa.waiting) {
        watch_join(&s);
        if (wa.view == VIEW_LIST && (s.link != wa.last.link || s.scanning != wa.last.scanning ||
            s.scan_generation != wa.last.scan_generation || strcmp(s.ip, wa.last.ip) != 0 || s.rssi != wa.last.rssi ||
            strcmp(s.ssid, wa.last.ssid) != 0)) refresh_list();
    }
    wa.last = s;
}

static const char *status(char *buffer, size_t size, bool home)
{
    buddy_wifi_status_t s;
    buddy_wifi_status(&s);
    const char *state = s.link == BUDDY_WIFI_LINK_UP ? BT(BT_WIFI_STATUS_CONNECTED) :
        s.ssid[0] ? BT(BT_WIFI_STATUS_CONNECTING) : BT(BT_WIFI_STATUS_NOT_SET_UP);
    if (home) snprintf(buffer, size, "%s", s.ssid[0] ? s.ssid : state);
    else snprintf(buffer, size, "%s\n%s", state, s.ssid[0] ? s.ssid : BT(BT_WIFI_CHOOSE_NETWORK));
    return buffer;
}

static bool offered(void) { return buddy_wifi_supported(); }

/* Three arcs over a dot, the usual Wi-Fi mark, drawn as line art. */
static void icon(buddy_icon_pen_t *pen)
{
    static const int arcs[][7] = {
        {14, 44, 32, 30, 50, 24, 0}, {26, 56, 38, 46, 50, 42, 0}, {38, 68, 44, 62, 50, 60, 0}};
    for (unsigned i = 0; i < 3; ++i) {
        const int *a = arcs[i];
        buddy_icon_line(pen, a[0], a[1], a[2], a[3]); buddy_icon_line(pen, a[2], a[3], a[4], a[5]);
        buddy_icon_line(pen, 100 - a[0], a[1], 100 - a[2], a[3]); buddy_icon_line(pen, 100 - a[2], a[3], 100 - a[4], a[5]);
    }
    pen->rect.bg_opa = LV_OPA_COVER; pen->rect.bg_color = pen->line.color;
    buddy_icon_box(pen, 43, 74, 14, 14, LV_RADIUS_CIRCLE);
}

const buddy_app_def_t buddy_wifi_app = {
    .id = 12, .key = "wifi",
    .name = BT_APP_WIFI_NAME, .short_name = BT_APP_WIFI_NAME, .description = BT_APP_WIFI_DESCRIPTION,
    .sizes = BUDDY_APP_SIZE_WIDE,
    .icon = icon,
    .create = create, .theme = theme, .show = show, .tick = tick,
    .status = status, .offered = offered,
};
