// Adapted from codex-usage-display (MIT); see THIRD_PARTY_NOTICES.md
#pragma once

#include "codex_usage_protocol.h"
#include "codex_usage_state_model.h"
#include "claude_detail_protocol.h"

using CodexUsageSnapshotView = CodexUsageStateData;

bool codex_usage_state_init();
void codex_usage_state_reset();
void codex_usage_state_connection_changed(bool connected, bool bonded);
CodexUsageParseResult codex_usage_state_submit(const char *payload,
                                               size_t payload_size,
                                               uint32_t now_tick_ms,
                                               bool *display_changed = nullptr);
bool codex_usage_snapshot_copy(CodexUsageSnapshotView *out);
// Claude usage arrives in the same v3 payload format on a second
// characteristic; connection and reset events apply to both snapshots.
CodexUsageParseResult claude_usage_state_submit(const char *payload,
                                                size_t payload_size,
                                                uint32_t now_tick_ms,
                                                bool *display_changed = nullptr);
bool claude_usage_snapshot_copy(CodexUsageSnapshotView *out);

struct ClaudeDetailSnapshotView {
    ClaudeDetailSnapshot snapshot{};
    uint32_t received_tick_ms = 0;
    bool valid = false;
};

ClaudeDetailParseResult claude_detail_state_submit(const uint8_t *payload,
                                                   size_t payload_size,
                                                   uint32_t now_tick_ms);
bool claude_detail_snapshot_copy(ClaudeDetailSnapshotView *out);

CodexUsageParseResult gemini_usage_state_submit(const char *payload, size_t size,
                                                uint32_t now, bool *changed = nullptr);
CodexUsageParseResult gemini3p_usage_state_submit(const char *payload, size_t size,
                                                  uint32_t now, bool *changed = nullptr);
bool gemini_usage_snapshot_copy(CodexUsageSnapshotView *out);
bool gemini3p_usage_snapshot_copy(CodexUsageSnapshotView *out);
