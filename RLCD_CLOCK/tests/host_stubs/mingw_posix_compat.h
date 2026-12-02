// Force-included by run_host_tests.py on Windows only: MinGW lacks these POSIX/BSD calls that glibc has.
#pragma once
#include <stdlib.h>
#include <string.h>
#include <time.h>

static inline struct tm *localtime_r(const time_t *timer, struct tm *out) {
    return localtime_s(out, timer) == 0 ? out : nullptr;
}

static inline int setenv(const char *name, const char *value, int overwrite) {
    if (!overwrite && getenv(name) != nullptr) {
        return 0;
    }
    // The CRT only understands POSIX-style zones; the tests use the IANA name for UTC+8.
    if (strcmp(name, "TZ") == 0 && strcmp(value, "Asia/Shanghai") == 0) {
        value = "CST-8";
    }
    return _putenv_s(name, value);
}

static inline size_t strlcpy(char *dst, const char *src, size_t size) {
    size_t length = strlen(src);
    if (size != 0) {
        size_t count = length < size - 1 ? length : size - 1;
        memcpy(dst, src, count);
        dst[count] = '\0';
    }
    return length;
}
