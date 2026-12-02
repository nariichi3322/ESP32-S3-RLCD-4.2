#include "nvs.h"
esp_err_t nvs_get_u16(nvs_handle_t, const char *, uint16_t *) { return ESP_ERR_NVS_NOT_FOUND; }
esp_err_t nvs_set_u16(nvs_handle_t, const char *, uint16_t) { return ESP_FAIL; }
