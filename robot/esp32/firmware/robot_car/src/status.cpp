#include "status.h"

#include <cstdarg>
#include <cstdio>
#include <cstring>

namespace pie {

int build_ascii(char* out, int max_len, const char* fmt, ...) {
    if (max_len <= 0) {
        out[0] = '\0';
        return 0;
    }
    va_list ap;
    va_start(ap, fmt);
    int n = vsnprintf(out, static_cast<size_t>(max_len), fmt, ap);
    va_end(ap);
    if (n < 0) {
        out[0] = '\0';
        return 0;
    }
    return n > max_len - 1 ? max_len - 1 : n;
}

}  // namespace pie