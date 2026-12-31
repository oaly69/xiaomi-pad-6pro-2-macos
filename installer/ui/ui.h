/* SPDX-License-Identifier: BSD-2-Clause-Patent */
#ifndef INSTALLER_UI_H
#define INSTALLER_UI_H
#include "lvgl.h"
#include "cJSON.h"
#define SCREEN_W 2880
#define SCREEN_H 1800
int ui_init(const char *font);
void ui_show(cJSON *page);                          /* draws the page; takes ownership */
void ui_send(cJSON *answer);                        /* one line on stdout; takes ownership */
int ui_locate(const char *label, lv_point_t *at);   /* the middle of the label with this text, for tests */
void ui_input(const char *text);                      /* put text into the page's text field, for tests */
int ui_power_locked(void);                            /* non-zero while critical shrink/write runs */
#endif
