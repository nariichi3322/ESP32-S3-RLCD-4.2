// 为不检查日志内容的主机测试提供无副作用 ESP 日志桩。
#pragma once
#define ESP_LOGW(...) ((void)0)
#define ESP_LOGI(...) ((void)0)
#define ESP_LOGE(...) ((void)0)
#define ESP_LOGD(...) ((void)0)
