#include "ui_gemini_usage.h"

#include "battery_runtime_state.h"
#include "sensor_time.h"
#include "ui_battery.h"
#include "ui_fonts.h"
#include "ui_i18n.h"
#include "ui_page_state.h"
#include "ui_progress.h"
#include "ui_usage_bottom_mode.h"
#include "ui_usage_rows.h"
#include "ui_widgets.h"
#include "ui_work_page_layout.h"
#include "ui_work_status.h"
#include "work_page_ids.h"

#include <esp_timer.h>
#include <stdio.h>
#include <time.h>

namespace {
lv_obj_t *s_online_content;
lv_obj_t *s_offline_content;
UsageRow s_rows[2];
UsageBottom s_bottom;
}

void build_gemini_usage_page()
{
    if (work_page_root(kWorkPageGeminiUsage)) return;
    lv_obj_t *screen = create_page_root();
    if (!screen) return;
    set_work_page_root(kWorkPageGeminiUsage, screen);
    build_work_page_battery_icon(screen, kWorkPageGeminiUsage);
    build_work_page_status_bar(screen, kWorkPageGeminiUsage, true, true);
    // Same top separator as the other work pages: solid line above the day progress bar.
    make_black_bar(screen, ui_work_page_layout::kTopSeparatorX, ui_work_page_layout::kTopSeparatorY,
                   ui_work_page_layout::kTopSeparatorWidth, ui_work_page_layout::kTopSeparatorHeight);
    s_online_content = usage_content_container(screen);
    s_offline_content = usage_content_container(screen);
    if (!s_online_content || !s_offline_content) return;
    usage_page_title_create(s_online_content, ui_text(UiTextId::Gemini));
    s_rows[0] = usage_row_create(s_online_content, kUsageRowY[0], ui_text(UiTextId::UsageFiveHours), true);
    s_rows[1] = usage_row_create(s_online_content, kUsageRowY[1], ui_text(UiTextId::UsageSevenDays), true);
    usage_bottom_create(s_online_content, s_bottom);
    lv_obj_t *offline_title = make_label_with_font(
        s_offline_content, 25, 56, 350, 34,
        ui_text(UiTextId::CodexBluetoothOff), ui_font(UiFontRole::Body16));
    lv_obj_t *offline_detail = make_label_with_font(
        s_offline_content, 25, 96, 350, 24,
        ui_text(UiTextId::CodexOffline), ui_font(UiFontRole::Body16));
    if (offline_title) lv_obj_set_style_text_align(offline_title, LV_TEXT_ALIGN_CENTER, LV_PART_MAIN);
    if (offline_detail) lv_obj_set_style_text_align(offline_detail, LV_TEXT_ALIGN_CENTER, LV_PART_MAIN);
    set_obj_visible(s_online_content, true);
    set_obj_visible(s_offline_content, false);
    build_work_page_day_progress(screen, kWorkPageGeminiUsage);
    lv_obj_add_flag(screen, LV_OBJ_FLAG_HIDDEN);
    update_work_page_battery_icon(kWorkPageGeminiUsage, battery_percent_load());
}

bool update_gemini_usage_page(const struct tm &local,
                              const CodexUsageSnapshotView &view,
                              const CodexUsageSnapshotView &third_party,
                              bool feature_enabled)
{
    bool changed = is_tm_plausible(local)
                       ? update_work_page_status_time(kWorkPageGeminiUsage, local) : false;
    changed |= set_obj_visible(s_online_content, feature_enabled);
    changed |= set_obj_visible(s_offline_content, !feature_enabled);
    if (!feature_enabled) return changed;
    const uint32_t now = static_cast<uint32_t>(esp_timer_get_time() / 1000ULL);
    const bool valid = view.snapshot_valid && view.data_valid;
    changed |= usage_row_window(s_rows[0], valid ? view.snapshot.limit_window_minutes : 0,
                                300, ui_text(UiTextId::UsageFiveHours));
    changed |= usage_row_window(s_rows[1], valid ? view.snapshot.secondary_limit_window_minutes : 0,
                                10080, ui_text(UiTextId::UsageSevenDays));
    changed |= usage_row_quota(s_rows[0], valid && view.snapshot.limit_window_minutes != 0,
                               view.snapshot.remaining_percent, view.snapshot.quota_reset_seconds,
                               view.received_tick_ms, now);
    changed |= usage_row_quota(s_rows[1], valid && view.snapshot.secondary_available &&
                                              view.snapshot.secondary_limit_window_minutes != 0,
                               view.snapshot.secondary_remaining_percent,
                               view.snapshot.secondary_quota_reset_seconds,
                               view.received_tick_ms, now);
    // Third-party (3P) models take the bottom section: lines labelled "3P 5H" and "3P 7D".
    const bool third_valid = third_party.snapshot_valid && third_party.data_valid;
    const CodexUsageSnapshot &snap = third_party.snapshot;
    const bool available[] = {third_valid && snap.limit_window_minutes != 0,
                              third_valid && snap.secondary_available &&
                                  snap.secondary_limit_window_minutes != 0};
    const uint8_t percents[] = {snap.remaining_percent, snap.secondary_remaining_percent};
    const uint32_t resets[] = {snap.quota_reset_seconds, snap.secondary_quota_reset_seconds};
    char left[2][16]{};
    char right[2][80]{};
    for (int i = 0; i < 2; ++i) {
        snprintf(right[i], sizeof(right[i]), "%s", ui_text(UiTextId::CodexResetPlaceholder));
        if (!available[i]) {
            snprintf(left[i], sizeof(left[i]), "%s", ui_text(UiTextId::UiPlaceholder));
            continue;
        }
        snprintf(left[i], sizeof(left[i]), "%u%%", static_cast<unsigned>(percents[i]));
        // A window that has not started yet has no reset time; keep "--", not "0m".
        if (!resets[i]) continue;
        char duration[48];
        usage_format_duration(codex_usage_countdown_seconds(resets[i], third_party.received_tick_ms, now),
                              duration, sizeof(duration));
        snprintf(right[i], sizeof(right[i]), ui_format(UiTextId::CodexResetFormat), duration);
    }
    const char *placeholder = ui_text(UiTextId::UiPlaceholder);
    changed |= usage_bottom_update(s_bottom, UsageBottomSection::Grants,
                                   ui_text(UiTextId::Usage3pFiveHours), ui_text(UiTextId::Usage3pSevenDays),
                                   left[0], right[0], left[1], right[1], nullptr, false,
                                   placeholder, placeholder, placeholder);
    // The Gemini page has no second bottom section, so the section dots stay hidden.
    for (auto *indicator : s_bottom.indicator) changed |= set_obj_visible(indicator, false);
    return changed;
}

void clear_gemini_usage_page_object_refs()
{
    s_online_content = s_offline_content = nullptr;
    for (auto &row : s_rows) row = {};
    s_bottom = {};
}
