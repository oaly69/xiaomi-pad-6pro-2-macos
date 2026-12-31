/* SPDX-License-Identifier: BSD-2-Clause-Patent */
/* Touch installer UI pages driven by setup.py (one JSON line on stdin, one JSON answer on stdout):
 *   {"page":"list", ...}
 *   {"page":"touch_test", "title", "text", "left_label", "right_label"}    2-point touch direction self-test
 *   {"page":"share", "mode":"unixnu", "total", "least", "most", "value", "sys_reserve_gib", "android_used_gib", "min_android_free_gib"}
 *   {"page":"hold", "title", "text", "button", "hold_ms":2000, "disabled":false}
 *   {"page":"type", ...}
 *   {"page":"work", "title", "text", "percent", "steps":[...], "step":n, "log":[...], "stop":true, "lock_power":true, "lock_exit":false}
 * Top bar always shows "退出并切回原安卓" (id: "exit_android", disabled only when lock_exit=true). */
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include "ui.h"

#define BG lv_color_hex(0x0A0B0E)
#define CARD lv_color_hex(0x181A20)
#define PRESSED lv_color_hex(0x272C36)
#define FG lv_color_hex(0xF2F4F8)
#define MUTED lv_color_hex(0x9299A6)
#define ACCENT lv_color_hex(0xF5B971)
#define DANGER lv_color_hex(0xFF7A6B)
#define OK_GREEN lv_color_hex(0x4ADE80)
#define COLUMN 1880

static lv_font_t *title_font, *large_font, *text_font, *small_font;
static lv_obj_t *page, *bar, *percent, *detail, *log_label;
static lv_obj_t *mac_part, *droid_part, *mac_size, *droid_size, *breakdown_label, *handle, *input, *go;
static lv_obj_t *hold_btn, *hold_fill, *hold_txt;
static lv_timer_t *hold_timer;
static uint32_t hold_started_ms, hold_required_ms = 2000;
static int hold_active, hold_disabled;
static char *work_key;
static int total, taken, least, most, value, step_size, android_least = 16;
static int share_unixnu_mode, sys_reserve_gib = 19, android_used_gib = 28, min_android_free_gib = 20;
static int touch_step; /* 0 = expect left, 1 = expect right */
static lv_obj_t *touch_left_btn, *touch_right_btn, *touch_hint;
static int lock_power_key;

static const char *str(const cJSON *j, const char *name)
{
    const cJSON *o = cJSON_GetObjectItem(j, name);
    const char *s = cJSON_GetStringValue(o);
    return s ? s : "";
}

static int num(const cJSON *j, const char *name)
{
    const cJSON *v = cJSON_GetObjectItem(j, name);
    return cJSON_IsNumber(v) ? v->valueint : 0;
}

static int yes(const cJSON *j, const char *name) { return cJSON_IsTrue(cJSON_GetObjectItem(j, name)); }

int ui_power_locked(void) { return lock_power_key; }

static lv_obj_t *label(lv_obj_t *parent, const char *text, lv_font_t *font, lv_color_t color)
{
    lv_obj_t *l = lv_label_create(parent);
    lv_label_set_text(l, text);
    lv_obj_set_style_text_font(l, font, 0);
    lv_obj_set_style_text_color(l, color, 0);
    lv_obj_set_style_text_line_space(l, 14, 0);
    return l;
}

static lv_obj_t *box(lv_obj_t *parent, int w, int h, lv_color_t color, int radius)
{
    lv_obj_t *o = lv_obj_create(parent);
    lv_obj_remove_style_all(o);
    lv_obj_set_size(o, w, h);
    lv_obj_set_style_bg_color(o, color, 0);
    lv_obj_set_style_bg_opa(o, LV_OPA_COVER, 0);
    lv_obj_set_style_radius(o, radius, 0);
    lv_obj_remove_flag(o, LV_OBJ_FLAG_SCROLLABLE);
    return o;
}

static void say(const char *id)
{
    cJSON *answer = cJSON_CreateObject();
    cJSON_AddStringToObject(answer, "id", id);
    ui_send(answer);
}

static void answered(void) { lv_obj_add_state(page, LV_STATE_USER_1); }
static int waiting(void) { return page && !lv_obj_has_state(page, LV_STATE_USER_1); }

static void stop_hold_timer(void)
{
    if (hold_timer) {
        lv_timer_delete(hold_timer);
        hold_timer = NULL;
    }
    hold_active = 0;
}

static void chosen(lv_event_t *e)
{
    if (!waiting())
        return;
    answered();
    stop_hold_timer();
    say(lv_event_get_user_data(e));
}

static void forget(lv_event_t *e) { free(lv_event_get_user_data(e)); }

static void on_tap(lv_obj_t *o, const char *id)
{
    char *copy = strdup(id);
    lv_obj_add_flag(o, LV_OBJ_FLAG_CLICKABLE);
    lv_obj_add_event_cb(o, chosen, LV_EVENT_CLICKED, copy);
    lv_obj_add_event_cb(o, forget, LV_EVENT_DELETE, copy);
    lv_obj_set_style_bg_color(o, PRESSED, LV_STATE_PRESSED);
}

/* Frame with permanent top-bar button "退出并切回原安卓". */
static lv_obj_t *frame(const cJSON *j)
{
    stop_hold_timer();
    lv_obj_t *old = page;
    page = box(NULL, SCREEN_W, SCREEN_H, BG, 0);
    lv_screen_load(page);
    if (old)
        lv_obj_delete(old);
    bar = percent = detail = log_label = NULL;
    mac_part = droid_part = mac_size = droid_size = breakdown_label = handle = input = go = NULL;
    hold_btn = hold_fill = hold_txt = touch_left_btn = touch_right_btn = touch_hint = NULL;
    lock_power_key = yes(j, "lock_power");

    lv_obj_t *head = label(page, "小米平板 6 Pro · macOS 无损双系统安装器", small_font, MUTED);
    lv_obj_set_pos(head, 120, 78);

    /* Permanent top-bar exit button to return safely to untouched Android slot. */
    int lock_exit = yes(j, "lock_exit");
    lv_obj_t *exit_btn = box(page, 460, 88, lock_exit ? lv_color_hex(0x14161B) : CARD, 44);
    lv_obj_align(exit_btn, LV_ALIGN_TOP_RIGHT, -120, 56);
    lv_obj_set_style_border_width(exit_btn, 2, 0);
    lv_obj_set_style_border_color(exit_btn, lock_exit ? lv_color_hex(0x2A2E38) : DANGER, 0);
    lv_obj_center(label(exit_btn, "退出并切回原安卓", small_font, lock_exit ? MUTED : DANGER));
    if (!lock_exit)
        on_tap(exit_btn, "exit_android");

    lv_obj_t *state = label(page, str(j, "status"), small_font, MUTED);
    lv_obj_align(state, LV_ALIGN_TOP_RIGHT, -610, 78);

    if (yes(j, "back") || yes(j, "stop")) {
        lv_obj_t *b = box(page, 240, 112, CARD, 56);
        lv_obj_set_pos(b, 120, SCREEN_H - 112 - 100);
        lv_obj_center(label(b, yes(j, "back") ? "返回" : "停下", text_font, FG));
        on_tap(b, yes(j, "back") ? "back" : "stop");
    }
    lv_obj_t *column = box(page, COLUMN, SCREEN_H - 200 - 60, BG, 0);
    lv_obj_set_style_bg_opa(column, LV_OPA_TRANSP, 0);
    lv_obj_align(column, LV_ALIGN_TOP_MID, 0, 190);
    lv_obj_set_flex_flow(column, LV_FLEX_FLOW_COLUMN);
    lv_obj_set_style_pad_row(column, 28, 0);
    label(column, str(j, "title"), title_font, FG);
    if (*str(j, "text") && strcmp(str(j, "page"), "work")) {
        lv_obj_t *t = label(column, str(j, "text"), text_font, MUTED);
        lv_obj_set_width(t, COLUMN);
        lv_obj_set_style_margin_bottom(t, 16, 0);
    }
    return column;
}

static void signal_bars(lv_obj_t *card, int bars)
{
    for (int i = 0; i < 4; i++) {
        lv_obj_t *b = box(card, 14, 18 + 12 * i, i < bars ? FG : lv_color_hex(0x3A3F4A), 4);
        lv_obj_align(b, LV_ALIGN_RIGHT_MID, -60 - 22 * (3 - i), (54 - (18 + 12 * i)) / 2);
    }
}

static void list_page(const cJSON *j)
{
    lv_obj_t *column = frame(j), *into = column;
    const cJSON *items = cJSON_GetObjectItem(j, "items"), *item;
    int small = yes(j, "small");
    if (small) {
        lv_obj_t *list = box(column, COLUMN, 100, BG, 0);
        lv_obj_set_flex_grow(list, 1);
        lv_obj_set_flex_flow(list, LV_FLEX_FLOW_COLUMN);
        lv_obj_set_style_pad_row(list, 16, 0);
        lv_obj_add_flag(list, LV_OBJ_FLAG_SCROLLABLE);
        lv_obj_set_scroll_dir(list, LV_DIR_VER);
        into = list;
    }
    cJSON_ArrayForEach(item, items) {
        const char *kind = str(item, "kind"), *text = str(item, "text");
        int main_btn = !strcmp(kind, "main");
        lv_obj_t *card = box(into, COLUMN, small ? 124 : LV_SIZE_CONTENT, CARD, small ? 28 : 40);
        lv_obj_set_style_border_width(card, main_btn ? 5 : 0, 0);
        lv_obj_set_style_border_color(card, ACCENT, 0);
        if (small) {
            lv_obj_t *name = label(card, str(item, "title"), text_font, FG);
            lv_label_set_long_mode(name, LV_LABEL_LONG_MODE_DOTS);
            lv_obj_set_width(name, COLUMN - 420);
            lv_obj_set_height(name, lv_font_get_line_height(text_font));
            lv_obj_align(name, LV_ALIGN_LEFT_MID, 56, 0);
            if (cJSON_HasObjectItem(item, "bars"))
                signal_bars(card, num(item, "bars"));
            if (*text)
                lv_obj_align(label(card, text, small_font, MUTED), LV_ALIGN_RIGHT_MID, -190, 0);
        } else {
            lv_obj_set_style_pad_hor(card, 64, 0);
            lv_obj_set_style_pad_ver(card, 38, 0);
            lv_obj_set_flex_flow(card, LV_FLEX_FLOW_COLUMN);
            lv_obj_set_style_pad_row(card, 14, 0);
            label(card, str(item, "title"), large_font, !strcmp(kind, "danger") ? DANGER : main_btn ? ACCENT : FG);
            if (*text)
                lv_obj_set_width(label(card, text, small_font, MUTED), COLUMN - 128);
        }
        on_tap(card, str(item, "id"));
    }
    if (*str(j, "note"))
        lv_obj_set_width(label(column, str(j, "note"), small_font, MUTED), COLUMN);
}

/* ---- 2-point touch direction self-test (detects X-axis mirror from wrong touch-fw) */
static void touch_target_clicked(lv_event_t *e)
{
    if (!waiting())
        return;
    int side = (int)(intptr_t)lv_event_get_user_data(e); /* 0 = left target, 1 = right target */
    if (side != touch_step) {
        answered();
        say("touch_reversed");
        return;
    }
    if (touch_step == 0) {
        touch_step = 1;
        lv_obj_set_style_border_color(touch_left_btn, OK_GREEN, 0);
        lv_obj_set_style_border_width(touch_left_btn, 6, 0);
        lv_obj_set_style_border_color(touch_right_btn, ACCENT, 0);
        lv_obj_set_style_border_width(touch_right_btn, 8, 0);
        lv_label_set_text(touch_hint, "第 1 步通过！现在请点击【右上靶点】。");
    } else {
        answered();
        say("touch_ok");
    }
}

static void touch_test_page(const cJSON *j)
{
    touch_step = 0;
    lv_obj_t *column = frame(j);
    touch_hint = label(column, "第 1 步：请点击左侧【左上靶点】。", large_font, ACCENT);
    lv_obj_set_width(touch_hint, COLUMN);

    lv_obj_t *arena = box(page, SCREEN_W - 240, 460, BG, 0);
    lv_obj_set_pos(arena, 120, 660);

    const char *l_txt = *str(j, "left_label") ? str(j, "left_label") : "左上靶点";
    const char *r_txt = *str(j, "right_label") ? str(j, "right_label") : "右上靶点";

    touch_left_btn = box(arena, 520, 260, CARD, 48);
    lv_obj_align(touch_left_btn, LV_ALIGN_TOP_LEFT, 0, 0);
    lv_obj_set_style_border_color(touch_left_btn, ACCENT, 0);
    lv_obj_set_style_border_width(touch_left_btn, 8, 0);
    lv_obj_center(label(touch_left_btn, l_txt, large_font, FG));
    lv_obj_add_flag(touch_left_btn, LV_OBJ_FLAG_CLICKABLE);
    lv_obj_add_event_cb(touch_left_btn, touch_target_clicked, LV_EVENT_CLICKED, (void *)(intptr_t)0);

    touch_right_btn = box(arena, 520, 260, CARD, 48);
    lv_obj_align(touch_right_btn, LV_ALIGN_TOP_RIGHT, 0, 0);
    lv_obj_set_style_border_color(touch_right_btn, lv_color_hex(0x3A3F4A), 0);
    lv_obj_set_style_border_width(touch_right_btn, 4, 0);
    lv_obj_center(label(touch_right_btn, r_txt, large_font, FG));
    lv_obj_add_flag(touch_right_btn, LV_OBJ_FLAG_CLICKABLE);
    lv_obj_add_event_cb(touch_right_btn, touch_target_clicked, LV_EVENT_CLICKED, (void *)(intptr_t)1);
}

static lv_obj_t *button(lv_obj_t *parent, const char *text)
{
    lv_obj_t *b = box(parent, 560, 144, ACCENT, 72);
    lv_obj_center(label(b, text, large_font, BG));
    lv_obj_add_flag(b, LV_OBJ_FLAG_CLICKABLE);
    lv_obj_set_style_bg_color(b, lv_color_hex(0xD79A50), LV_STATE_PRESSED);
    return b;
}

/* ---- 2-second hold-to-confirm page */
static void hold_tick(lv_timer_t *timer)
{
    (void)timer;
    if (!hold_active || !waiting()) {
        stop_hold_timer();
        return;
    }
    uint32_t elapsed = lv_tick_elaps(hold_started_ms);
    if (elapsed >= hold_required_ms) {
        int full_w = lv_obj_get_width(hold_btn);
        lv_obj_set_width(hold_fill, full_w);
        stop_hold_timer();
        answered();
        cJSON *ans = cJSON_CreateObject();
        cJSON_AddStringToObject(ans, "id", "go");
        cJSON_AddNumberToObject(ans, "held_ms", (double)elapsed);
        ui_send(ans);
        return;
    }
    int fill_w = (int)((int64_t)lv_obj_get_width(hold_btn) * elapsed / hold_required_ms);
    lv_obj_set_width(hold_fill, fill_w < 8 ? 8 : fill_w);
    lv_label_set_text_fmt(hold_txt, "继续按住… %.1f / %.1f 秒", elapsed / 1000.0, hold_required_ms / 1000.0);
}

static char hold_btn_caption[128];
static void hold_release_cb(lv_event_t *e)
{
    (void)e;
    if (hold_active) {
        stop_hold_timer();
        lv_obj_set_width(hold_fill, 0);
        lv_label_set_text(hold_txt, hold_btn_caption);
    }
}

static void hold_event(lv_event_t *e)
{
    if (hold_disabled || !waiting())
        return;
    if (lv_event_get_code(e) == LV_EVENT_PRESSED) {
        hold_active = 1;
        hold_started_ms = lv_tick_get();
        if (!hold_timer)
            hold_timer = lv_timer_create(hold_tick, 20, NULL);
    }
}

static void hold_page(const cJSON *j)
{
    lv_obj_t *column = frame(j);
    hold_required_ms = num(j, "hold_ms") > 0 ? (uint32_t)num(j, "hold_ms") : 2000;
    hold_disabled = yes(j, "disabled");
    snprintf(hold_btn_caption, sizeof hold_btn_caption, "%s", *str(j, "button") ? str(j, "button") : "按住 2 秒确认");

    hold_btn = box(column, COLUMN, 160, hold_disabled ? lv_color_hex(0x2B2F3A) : CARD, 80);
    lv_obj_set_style_border_width(hold_btn, 4, 0);
    lv_obj_set_style_border_color(hold_btn, hold_disabled ? MUTED : ACCENT, 0);
    lv_obj_set_style_clip_corner(hold_btn, true, 0);

    hold_fill = box(hold_btn, 0, 160, ACCENT, 0);
    lv_obj_set_pos(hold_fill, 0, 0);
    lv_obj_remove_flag(hold_fill, LV_OBJ_FLAG_CLICKABLE);

    hold_txt = label(hold_btn, hold_btn_caption, large_font, hold_disabled ? MUTED : FG);
    lv_obj_center(hold_txt);

    if (!hold_disabled) {
        lv_obj_add_flag(hold_btn, LV_OBJ_FLAG_CLICKABLE);
        lv_obj_add_event_cb(hold_btn, hold_event, LV_EVENT_PRESSED, NULL);
        lv_obj_add_event_cb(hold_btn, hold_release_cb, LV_EVENT_RELEASED, NULL);
        lv_obj_add_event_cb(hold_btn, hold_release_cb, LV_EVENT_PRESS_LOST, NULL);
    }
}

/* ---- lossless storage sharing slider */
#define TRACK COLUMN
static void draw_share(void)
{
    int w;
    if (share_unixnu_mode) {
        int android_total = total - value;
        int android_free = android_total - android_used_gib;
        int data_est = value - sys_reserve_gib - 1;
        if (data_est < 0)
            data_est = 0;
        w = (int)((int64_t)TRACK * android_total / total);
        lv_obj_set_width(droid_part, w);
        lv_obj_set_width(mac_part, TRACK - w - 10);
        lv_obj_set_x(mac_part, w + 10);
        lv_obj_set_x(handle, w + 5 - 24);
        lv_label_set_text_fmt(droid_size, "%d GiB", android_total);
        lv_label_set_text_fmt(mac_size, "%d GiB", value);
        if (breakdown_label) {
            int ok = android_free >= min_android_free_gib;
            lv_obj_set_style_text_color(breakdown_label, ok ? MUTED : DANGER, 0);
            lv_label_set_text_fmt(
                breakdown_label,
                "macOS 总分区 %d GiB = 只读系统卷与预留 ~%d GiB + 可写 Data 卷 ~%d GiB  |  原安卓缩容后剩余约 %d GiB%s",
                value, sys_reserve_gib, data_est, android_free,
                ok ? "" : "（低于安全保底，已禁用下一步）"
            );
            if (go)
                lv_obj_set_style_bg_opa(go, ok ? LV_OPA_COVER : LV_OPA_30, 0);
        }
    } else {
        w = (int)((int64_t)TRACK * value / total);
        lv_obj_set_width(droid_part, w);
        lv_obj_set_width(mac_part, TRACK - w - 10);
        lv_obj_set_x(mac_part, w + 10);
        lv_obj_set_x(handle, w + 5 - 24);
        lv_label_set_text_fmt(droid_size, "%d GB", value);
        lv_label_set_text_fmt(mac_size, "%d GB", total - value);
    }
}

static void set_share(int v)
{
    v = (v + step_size / 2) / step_size * step_size;
    value = v < least ? least : v > most ? most : v;
    if (!share_unixnu_mode && value < android_least)
        value = android_least <= most ? android_least : least;
    draw_share();
}

static void drag(lv_event_t *e)
{
    lv_point_t at;
    lv_area_t area;
    lv_indev_get_point(lv_indev_active(), &at);
    lv_obj_get_coords(lv_event_get_target_obj(e), &area);
    int pos = (int)((int64_t)(at.x - area.x1) * total / TRACK);
    set_share(share_unixnu_mode ? (total - pos) : pos);
}

static void preset(lv_event_t *e) { set_share((int)(intptr_t)lv_event_get_user_data(e)); }

static void share_done(lv_event_t *e)
{
    (void)e;
    if (!waiting())
        return;
    if (share_unixnu_mode && ((total - value - android_used_gib) < min_android_free_gib))
        return;
    answered();
    cJSON *answer = cJSON_CreateObject();
    cJSON_AddNumberToObject(answer, "value", value);
    ui_send(answer);
}

static void share_page(const cJSON *j)
{
    lv_obj_t *column = frame(j);
    share_unixnu_mode = !strcmp(str(j, "mode"), "unixnu");
    total = num(j, "total"), taken = num(j, "taken"), least = num(j, "least"), most = num(j, "most"), step_size = 1;
    android_least = num(j, "android_least") > 0 ? num(j, "android_least") : 16;
    sys_reserve_gib = num(j, "sys_reserve_gib") > 0 ? num(j, "sys_reserve_gib") : 19;
    android_used_gib = num(j, "android_used_gib") > 0 ? num(j, "android_used_gib") : 28;
    min_android_free_gib = num(j, "min_android_free_gib") > 0 ? num(j, "min_android_free_gib") : 20;
    if (total < 1)
        total = 1;
    lv_obj_t *names = box(column, COLUMN, 230, BG, 0);
    lv_obj_set_style_margin_top(names, 20, 0);
    lv_obj_align(label(names, "原安卓（无损保留）", text_font, MUTED), LV_ALIGN_TOP_LEFT, 0, 0);
    lv_obj_align(label(names, share_unixnu_mode ? "macOS (unixnu)" : "macOS", text_font, ACCENT), LV_ALIGN_TOP_RIGHT, 0, 0);
    droid_size = label(names, "", title_font, FG);
    lv_obj_align(droid_size, LV_ALIGN_TOP_LEFT, 0, 82);
    mac_size = label(names, "", title_font, ACCENT);
    lv_obj_align(mac_size, LV_ALIGN_TOP_RIGHT, 0, 82);
    lv_obj_t *track = box(column, TRACK, 190, BG, 0);
    lv_obj_add_flag(track, LV_OBJ_FLAG_CLICKABLE | LV_OBJ_FLAG_OVERFLOW_VISIBLE);
    lv_obj_add_event_cb(track, drag, LV_EVENT_PRESSED, NULL);
    lv_obj_add_event_cb(track, drag, LV_EVENT_PRESSING, NULL);
    droid_part = box(track, 10, 100, lv_color_hex(0x59606E), 24);
    mac_part = box(track, 10, 100, ACCENT, 24);
    handle = box(track, 48, 160, FG, 24);
    lv_obj_set_y(droid_part, 45);
    lv_obj_set_y(mac_part, 45);
    lv_obj_set_y(handle, 15);
    lv_obj_remove_flag(droid_part, LV_OBJ_FLAG_CLICKABLE);
    lv_obj_remove_flag(mac_part, LV_OBJ_FLAG_CLICKABLE);
    lv_obj_remove_flag(handle, LV_OBJ_FLAG_CLICKABLE);

    if (share_unixnu_mode) {
        breakdown_label = label(column, "", small_font, MUTED);
        lv_obj_set_width(breakdown_label, COLUMN);
    }

    lv_obj_t *row = box(column, COLUMN, 144, BG, 0);
    static const int unixnu_sizes[] = {32, 36, 40, 44, 48};
    static const int legacy_sizes[] = {16, 32, 64, 128};
    const int *sizes = share_unixnu_mode ? unixnu_sizes : legacy_sizes;
    unsigned n_sizes = share_unixnu_mode ? 5 : 4;
    int x = 0;
    for (unsigned i = 0; i < n_sizes; i++) {
        if (sizes[i] < least || sizes[i] > most)
            continue;
        char text[24];
        snprintf(text, sizeof text, "%d GiB", sizes[i]);
        lv_obj_t *b = box(row, 230, 112, CARD, 56);
        lv_obj_set_pos(b, x, 16);
        lv_obj_center(label(b, text, text_font, FG));
        lv_obj_add_flag(b, LV_OBJ_FLAG_CLICKABLE);
        lv_obj_set_style_bg_color(b, PRESSED, LV_STATE_PRESSED);
        lv_obj_add_event_cb(b, preset, LV_EVENT_CLICKED, (void *)(intptr_t)sizes[i]);
        x += 248;
    }
    go = button(row, str(j, "button"));
    lv_obj_align(go, LV_ALIGN_RIGHT_MID, 0, 0);
    lv_obj_add_event_cb(go, share_done, LV_EVENT_CLICKED, NULL);
    if (*str(j, "note")) {
        lv_obj_t *n = label(column, str(j, "note"), small_font, MUTED);
        lv_obj_set_width(n, COLUMN);
        lv_obj_set_style_margin_top(n, 20, 0);
    }
    set_share(num(j, "value"));
}

/* ---- text input page */
static void typed(lv_event_t *e)
{
    (void)e;
    if (!waiting() || (int)strlen(lv_textarea_get_text(input)) < least)
        return;
    answered();
    cJSON *answer = cJSON_CreateObject();
    cJSON_AddStringToObject(answer, "text", lv_textarea_get_text(input));
    ui_send(answer);
}

static void typing(lv_event_t *e)
{
    (void)e;
    int enough = (int)strlen(lv_textarea_get_text(input)) >= least;
    lv_obj_set_style_bg_opa(go, enough ? LV_OPA_COVER : LV_OPA_30, 0);
}

static void type_page(const cJSON *j)
{
    lv_obj_t *column = frame(j);
    least = num(j, "least");
    lv_obj_t *row = box(column, COLUMN, 160, BG, 0);
    input = lv_textarea_create(row);
    lv_obj_remove_style_all(input);
    lv_obj_set_size(input, COLUMN - 600, 144);
    lv_obj_set_style_bg_color(input, CARD, 0);
    lv_obj_set_style_bg_opa(input, LV_OPA_COVER, 0);
    lv_obj_set_style_radius(input, 36, 0);
    lv_obj_set_style_pad_hor(input, 56, 0);
    lv_obj_set_style_pad_ver(input, (144 - lv_font_get_line_height(large_font)) / 2, 0);
    lv_obj_set_style_text_font(input, large_font, 0);
    lv_obj_set_style_text_color(input, FG, 0);
    lv_obj_set_style_border_width(input, 5, LV_PART_CURSOR | LV_STATE_FOCUSED);
    lv_obj_set_style_border_side(input, LV_BORDER_SIDE_LEFT, LV_PART_CURSOR | LV_STATE_FOCUSED);
    lv_obj_set_style_border_color(input, ACCENT, LV_PART_CURSOR | LV_STATE_FOCUSED);
    lv_textarea_set_one_line(input, true);
    lv_textarea_set_max_length(input, 63);
    if (yes(j, "mask")) {
        lv_textarea_set_password_mode(input, true);
        lv_textarea_set_password_bullet(input, "•");
    }
    lv_textarea_set_text(input, str(j, "value"));
    lv_obj_add_state(input, LV_STATE_FOCUSED);
    go = button(row, str(j, "button"));
    lv_obj_align(go, LV_ALIGN_TOP_RIGHT, 0, 0);
    lv_obj_add_event_cb(go, typed, LV_EVENT_CLICKED, NULL);
    lv_obj_add_event_cb(input, typing, LV_EVENT_VALUE_CHANGED, NULL);
    typing(NULL);
    lv_obj_t *keys = lv_keyboard_create(page);
    lv_obj_remove_style_all(keys);
    lv_obj_set_size(keys, 2560, 860);
    lv_obj_align(keys, LV_ALIGN_BOTTOM_MID, 0, -240);
    lv_obj_set_style_pad_gap(keys, 18, 0);
    lv_obj_set_style_text_font(keys, large_font, LV_PART_ITEMS);
    lv_obj_set_style_text_color(keys, FG, LV_PART_ITEMS);
    lv_obj_set_style_bg_color(keys, CARD, LV_PART_ITEMS);
    lv_obj_set_style_bg_opa(keys, LV_OPA_COVER, LV_PART_ITEMS);
    lv_obj_set_style_bg_color(keys, lv_color_hex(0x59606E), LV_PART_ITEMS | LV_STATE_PRESSED);
    lv_obj_set_style_radius(keys, 24, LV_PART_ITEMS);
    static const char *const low[] = {"1", "2", "3", "4", "5", "6", "7", "8", "9", "0", LV_SYMBOL_BACKSPACE, "\n",
                                      "q", "w", "e", "r", "t", "y", "u", "i", "o", "p", "\n",
                                      "ABC", "a", "s", "d", "f", "g", "h", "j", "k", "l", "\n",
                                      "1#", "z", "x", "c", "v", "b", "n", "m", ",", ".", "\n", "-", "_", " ", "@", ":", ""};
    static const char *const up[] = {"1", "2", "3", "4", "5", "6", "7", "8", "9", "0", LV_SYMBOL_BACKSPACE, "\n",
                                     "Q", "W", "E", "R", "T", "Y", "U", "I", "O", "P", "\n",
                                     "abc", "A", "S", "D", "F", "G", "H", "J", "K", "L", "\n",
                                     "1#", "Z", "X", "C", "V", "B", "N", "M", ",", ".", "\n", "-", "_", " ", "@", ":", ""};
    static const char *const other[] = {"1", "2", "3", "4", "5", "6", "7", "8", "9", "0", LV_SYMBOL_BACKSPACE, "\n",
                                        "!", "@", "#", "$", "%", "^", "&", "*", "(", ")", "\n",
                                        "abc", "-", "_", "=", "+", "[", "]", "{", "}", "|", "\n",
                                        "abc", "\\", ";", ":", "'", "\"", "<", ">", "?", "/", "\n", ",", ".", " ", "~", "`", ""};
    static lv_buttonmatrix_ctrl_t ctrl[46];
    for (unsigned i = 0; i < 46; i++)
        ctrl[i] = LV_BUTTONMATRIX_CTRL_WIDTH_1;
    ctrl[10] = LV_BUTTONMATRIX_CTRL_WIDTH_2;
    ctrl[43] = LV_BUTTONMATRIX_CTRL_WIDTH_6;
    lv_keyboard_set_map(keys, LV_KEYBOARD_MODE_TEXT_LOWER, low, ctrl);
    lv_keyboard_set_map(keys, LV_KEYBOARD_MODE_TEXT_UPPER, up, ctrl);
    lv_keyboard_set_map(keys, LV_KEYBOARD_MODE_SPECIAL, other, ctrl);
    lv_keyboard_set_textarea(keys, input);
}

/* ---- progress page with live scrolling log */
static void work_page(const cJSON *j)
{
    const cJSON *steps = cJSON_GetObjectItem(j, "steps"), *one;
    char *key = cJSON_PrintUnformatted(steps);
    char *whole = malloc((key ? strlen(key) : 1) + 24);
    int now = num(j, "step"), done = num(j, "percent"), i = 0;
    sprintf(whole, "%d%s", now, key ? key : "[]");
    free(key);
    if (!bar || !work_key || strcmp(work_key, whole)) {
        lv_obj_t *column = frame(j);
        lv_obj_t *list = box(column, COLUMN, LV_SIZE_CONTENT, BG, 0);
        lv_obj_set_style_margin_ver(list, 20, 0);
        lv_obj_set_flex_flow(list, LV_FLEX_FLOW_COLUMN);
        lv_obj_set_style_pad_row(list, 24, 0);
        cJSON_ArrayForEach(one, steps) {
            lv_obj_t *row = box(list, COLUMN, 72, BG, 0);
            lv_obj_t *dot = box(row, 26, 26, i < now ? FG : i == now ? ACCENT : lv_color_hex(0x3A3F4A), 13);
            lv_obj_align(dot, LV_ALIGN_LEFT_MID, 0, 0);
            lv_obj_t *l = label(row, cJSON_GetStringValue(one), large_font, i < now ? FG : i == now ? ACCENT : MUTED);
            lv_obj_align(l, LV_ALIGN_LEFT_MID, 72, 0);
            i++;
        }
        lv_obj_t *track = box(column, COLUMN, 24, CARD, 12);
        bar = box(track, 24, 24, ACCENT, 12);
        lv_obj_t *below = box(column, COLUMN, 64, BG, 0);
        percent = label(below, "", text_font, FG);
        detail = label(below, "", text_font, MUTED);

        lv_obj_t *log_box = box(column, COLUMN, 360, CARD, 24);
        lv_obj_set_style_pad_all(log_box, 24, 0);
        lv_obj_add_flag(log_box, LV_OBJ_FLAG_SCROLLABLE);
        lv_obj_set_scroll_dir(log_box, LV_DIR_VER);
        log_label = label(log_box, "", small_font, MUTED);
        lv_obj_set_width(log_label, COLUMN - 48);

        if (*str(j, "note")) {
            lv_obj_t *n = label(column, str(j, "note"), small_font, MUTED);
            lv_obj_set_width(n, COLUMN);
        }
    }
    free(work_key);
    work_key = whole;
    lock_power_key = yes(j, "lock_power");
    done = done < 0 ? 0 : done > 100 ? 100 : done;
    lv_obj_set_width(bar, done * COLUMN / 100 < 24 ? 24 : done * COLUMN / 100);
    lv_label_set_text_fmt(percent, "%d%%", done);
    lv_obj_align(percent, LV_ALIGN_LEFT_MID, 0, 0);
    lv_label_set_text(detail, str(j, "text"));
    lv_obj_align(detail, LV_ALIGN_RIGHT_MID, 0, 0);

    const cJSON *logs = cJSON_GetObjectItem(j, "log");
    if (log_label && cJSON_IsArray(logs)) {
        size_t cap = 4096;
        char *buf = calloc(1, cap);
        size_t off = 0;
        const cJSON *line;
        cJSON_ArrayForEach(line, logs) {
            const char *s = cJSON_GetStringValue(line);
            if (!s) continue;
            size_t n = strlen(s);
            if (off + n + 2 < cap) {
                memcpy(buf + off, s, n);
                off += n;
                buf[off++] = '\n';
            }
        }
        lv_label_set_text(log_label, buf);
        free(buf);
        lv_obj_scroll_to_y(lv_obj_get_parent(log_label), LV_COORD_MAX, LV_ANIM_OFF);
    }
}

void ui_show(cJSON *j)
{
    const char *kind = str(j, "page");
    if (!strcmp(kind, "list"))
        list_page(j);
    else if (!strcmp(kind, "touch_test"))
        touch_test_page(j);
    else if (!strcmp(kind, "share"))
        share_page(j);
    else if (!strcmp(kind, "hold"))
        hold_page(j);
    else if (!strcmp(kind, "type"))
        type_page(j);
    else if (!strcmp(kind, "work"))
        work_page(j);
    else
        fprintf(stderr, "no page \"%s\"\n", kind);
    cJSON_Delete(j);
}

static lv_obj_t *find(lv_obj_t *o, const char *text)
{
    if (lv_obj_check_type(o, &lv_label_class) && !strcmp(lv_label_get_text(o), text))
        return o;
    for (uint32_t i = 0; i < lv_obj_get_child_count(o); i++) {
        lv_obj_t *found = find(lv_obj_get_child(o, (int32_t)i), text);
        if (found)
            return found;
    }
    return NULL;
}

void ui_input(const char *text)
{
    if (input)
        lv_textarea_set_text(input, text);
}

int ui_locate(const char *text, lv_point_t *at)
{
    lv_obj_update_layout(page);
    lv_obj_t *o = find(page, text);
    if (!o)
        return 0;
    lv_area_t a;
    lv_obj_get_coords(o, &a);
    at->x = (a.x1 + a.x2) / 2;
    at->y = (a.y1 + a.y2) / 2;
    return 1;
}

int ui_init(const char *path)
{
    FILE *f = path ? fopen(path, "rb") : NULL;
    if (!f) {
        fprintf(stderr, "no font\n");
        return 1;
    }
    fseek(f, 0, SEEK_END);
    long size = ftell(f);
    rewind(f);
    void *data = malloc((size_t)size);
    if (!data || fread(data, 1, (size_t)size, f) != (size_t)size)
        return 1;
    fclose(f);
    lv_font_t **fonts[] = {&title_font, &large_font, &text_font, &small_font};
    static const int sizes[] = {92, 56, 44, 36};
    for (int i = 0; i < 4; i++) {
        *fonts[i] = lv_tiny_ttf_create_data(data, (size_t)size, sizes[i]);
        if (!*fonts[i]) {
            fprintf(stderr, "the font cannot be read\n");
            return 1;
        }
        (*fonts[i])->fallback = &lv_font_montserrat_48;
    }
    return 0;
}
