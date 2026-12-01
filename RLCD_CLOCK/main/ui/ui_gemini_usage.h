#pragma once

#include "codex_usage_state.h"
#include <time.h>

void build_gemini_usage_page();
bool update_gemini_usage_page(const struct tm &local, const CodexUsageSnapshotView &view,
                              const CodexUsageSnapshotView &third_party, bool feature_enabled);
void clear_gemini_usage_page_object_refs();
