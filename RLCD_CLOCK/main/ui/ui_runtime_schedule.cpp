// 编排 UI 运行期超时、辅助页门控、唤醒间隔和小智自动返回。
#include "ui_runtime_schedule.h"

#include "active_work_page_state_internal.h"
#include "app_metadata.h"
#include "app_runtime_timing.h"
#include "app_tick_time.h"
#include "battery_runtime_state.h"
#include "codex_usage_ble.h"
#include "codex_usage_state.h"
#include "network_diagnostics_state.h"
#include "pomodoro_services.h"
#include "sensor_time.h"
#include "ui_info_page_state.h"
#include "ui_clock_seconds_state.h"
#include "ui_loop_schedule.h"
#include "ui_settings_activity_state.h"
#include "ui_work_page_catalog.h"
#include "ui_xiaozhi_auto_return.h"
#include "ui_xiaozhi.h"
#include "xiaozhi_ai.h"
#include "xiaozhi_auto_return_state.h"
#include "wifi_portal_state.h"

#include <esp_log.h>
#include <esp_timer.h>

#include <sys/time.h>

namespace {

#define UI_XIAOZHI_AUTO_RETURN_LOG "Xiaozhi idle timeout, returning to home page=%d"

constexpr int64_t kUiRuntimeUsPerSecond = 1000000LL;

int64_t current_wall_clock_us(time_t &sampled_wall_second)
{
    struct timeval now = {};
    int64_t wall_clock_us = esp_timer_get_time();
    if (gettimeofday(&now, nullptr) == 0) {
        wall_clock_us = static_cast<int64_t>(now.tv_sec) * kUiRuntimeUsPerSecond +
                        static_cast<int64_t>(now.tv_usec);
    } else {
        sampled_wall_second = static_cast<time_t>(
            wall_clock_us / kUiRuntimeUsPerSecond);
    }
    return wall_clock_us;
}

TickType_t next_second_delay_ticks(time_t sampled_wall_second)
{
    int64_t wall_clock_us = current_wall_clock_us(sampled_wall_second);
    return pdMS_TO_TICKS(ui_next_second_delay_ms(
        static_cast<int64_t>(sampled_wall_second),
        wall_clock_us));
}

TickType_t next_minute_delay_ticks(time_t sampled_wall_second)
{
    int64_t wall_clock_us = current_wall_clock_us(sampled_wall_second);
    return pdMS_TO_TICKS(ui_next_minute_delay_ms(
        static_cast<int64_t>(sampled_wall_second),
        wall_clock_us));
}

static_assert(sizeof(TickType_t) == sizeof(uint32_t),
              "UI delay candidates require 32-bit FreeRTOS ticks");
static_assert(kUiRuntimeUsPerSecond > 0,
              "UI wall-clock conversion factor must be positive");
} // namespace

bool ui_runtime_settings_timeout_elapsed(TickType_t last_activity)
{
    if (last_activity == 0) {
        return false;
    }
    TickType_t now = xTaskGetTickCount();
    TickType_t timeout_ticks = pdMS_TO_TICKS(kSettingsTimeoutMs);
    return app_tick_interval_elapsed(now, last_activity, timeout_ticks);
}

UiRuntimeSurfaceSnapshot ui_runtime_surface_snapshot_load()
{
    return {
        setup_portal_active_load(),
        settings_page_requested(),
        info_page_requested(),
        network_diag_page_requested(),
    };
}

TickType_t ui_runtime_next_loop_delay_ticks(time_t sampled_wall_second,
                                            const BatteryRuntimeSnapshot &battery,
                                            bool battery_blink_visible,
                                            int active_page,
                                            const UiRuntimeSurfaceSnapshot &surfaces)
{
    bool low_idle = ui_low_battery_minute_idle(
        battery.low_battery_mode,
        surfaces.auxiliary_page_requested());
    bool low_refresh_page_idle = ui_low_refresh_page_minute_idle(
        work_page_uses_low_refresh_idle(active_page),
        battery.low_battery_mode,
        surfaces.setup_portal_active,
        surfaces.auxiliary_page_requested());
    const bool hidden_seconds_idle = ui_hidden_clock_seconds_minute_idle(
        active_page == kWorkPageWeatherClock ||
            active_page == kWorkPageFlipClock,
        weather_clock_seconds_visible_load(),
        battery.low_battery_mode,
        surfaces.setup_portal_active,
        surfaces.auxiliary_page_requested());
    const bool minute_level_wait = low_idle || low_refresh_page_idle ||
                                   hidden_seconds_idle;
    const TickType_t second_delay_ticks =
        (!minute_level_wait || battery_blink_visible)
            ? next_second_delay_ticks(sampled_wall_second)
            : 0;
    uint32_t delay_candidates[5] = {};
    delay_candidates[0] = minute_level_wait
                              ? next_minute_delay_ticks(sampled_wall_second)
                              : second_delay_ticks;
    if (active_page == kWorkPageXiaozhiAI &&
        !battery.low_battery_mode &&
        !surfaces.setup_portal_active &&
        !surfaces.auxiliary_page_requested()) {
        if (pomodoro_is_running()) {
            PomodoroSnapshot pomodoro = {};
            pomodoro_get_snapshot(&pomodoro);
            uint32_t boundary_ms = pomodoro_next_display_boundary_ms(
                pomodoro.remaining_ms);
            if (boundary_ms > 0) {
                delay_candidates[1] = app_tick_nonzero_delay(
                    pdMS_TO_TICKS(ui_pomodoro_boundary_delay_ms(boundary_ms)));
            }
        }
        uint32_t subtitle_delay_ms = xiaozhi_subtitle_animation_delay_ms();
        if (subtitle_delay_ms > 0) {
            delay_candidates[2] = app_tick_nonzero_delay(
                pdMS_TO_TICKS(subtitle_delay_ms));
        }
    }
    if (battery_blink_visible) {
        delay_candidates[3] = second_delay_ticks;
    }
    UiCodexWaitInput codex_wait{};
    {
        CodexPairingSnapshot pairing{};
        if (codex_usage_ble_pairing_snapshot(&pairing) && pairing.visible) {
            codex_wait.pairing_visible = true;
            codex_wait.pairing_expiry_ms = pairing.expires_tick_ms;
        }
        CodexUsageSnapshotView view{};
        const bool claude_page = active_page == kWorkPageClaudeUsage;
        const bool gemini_page = active_page == kWorkPageGeminiUsage;
        if (gemini_page ? gemini_usage_snapshot_copy(&view)
                        : claude_page ? claude_usage_snapshot_copy(&view)
                        : codex_usage_snapshot_copy(&view)) {
            codex_wait.last_valid_ms = view.last_valid_tick_ms;
            codex_wait.snapshot_valid = view.snapshot_valid;
            codex_wait.data_valid = view.data_valid;
            codex_wait.ble_connected = view.ble_connected;
            if ((active_page == kWorkPageCodexUsage || claude_page || gemini_page) &&
                !surfaces.auxiliary_page_requested()) {
                codex_wait.received_ms = view.received_tick_ms;
                codex_wait.quota_reset_seconds = view.snapshot.quota_reset_seconds;
                codex_wait.secondary_quota_reset_seconds =
                    view.snapshot.secondary_quota_reset_seconds;
                codex_wait.credit_expiry_seconds =
                    view.snapshot.next_credit_expiry_seconds;
            }
        }
    }
    // Sample after copying the BLE snapshot so a concurrent heartbeat cannot
    // make last_valid_ms appear to come from the future.
    codex_wait.now_ms = static_cast<uint32_t>(esp_timer_get_time() / 1000ULL);
    const uint32_t codex_delay_ms = ui_codex_wait_delay_ms(codex_wait);
    if (codex_delay_ms != UINT32_MAX) {
        delay_candidates[4] = app_tick_nonzero_delay(pdMS_TO_TICKS(codex_delay_ms));
    }
    return static_cast<TickType_t>(ui_shortest_delay_ticks(
        delay_candidates,
        sizeof(delay_candidates) / sizeof(delay_candidates[0])));
}

void ui_runtime_update_xiaozhi_auto_return(int active_page,
                                           bool low_battery_mode,
                                           const UiRuntimeSurfaceSnapshot &surfaces,
                                           TickType_t tick_now,
                                           TickType_t &last_activity_tick,
                                           uint32_t &last_activity_sequence)
{
    if (active_page == kWorkPageXiaozhiAI &&
        !low_battery_mode &&
        !surfaces.setup_portal_active &&
        !surfaces.auxiliary_page_requested()) {
        const XiaozhiActivitySnapshot snapshot =
            xiaozhi_ai_activity_snapshot_load();
        bool conversation_active = snapshot.state == kXiaozhiAiListening ||
                                   snapshot.state == kXiaozhiAiSpeaking;
        XiaozhiAutoReturnDecision auto_return = xiaozhi_auto_return_decision(
            tick_now,
            last_activity_tick,
            pdMS_TO_TICKS(kXiaozhiAutoReturnTimeoutMs),
            xiaozhi_auto_return_enabled_load(),
            pomodoro_is_running(),
            conversation_active,
            snapshot.activity_sequence != last_activity_sequence);
        if (auto_return.record_activity) {
            last_activity_tick = tick_now;
            last_activity_sequence = snapshot.activity_sequence;
        } else if (auto_return.return_home) {
            int home_page = first_enabled_work_page();
            if (home_page != kWorkPageXiaozhiAI) {
                ESP_LOGI(TAG, UI_XIAOZHI_AUTO_RETURN_LOG, home_page);
                active_work_page_store(home_page);
            }
            last_activity_tick = tick_now;
        }
    } else if (active_page != kWorkPageXiaozhiAI) {
        last_activity_tick = 0;
        last_activity_sequence = 0;
    }
}
