#include <stdint.h>
#include <stdio.h>
#include <string.h>

int32_t cast_tls_connect(const uint8_t *host_bytes, uint64_t host_len, uint16_t port, int32_t timeout_ms) {
    (void)host_bytes; (void)host_len; (void)port; (void)timeout_ms;
    fprintf(stderr, "casting not available yet on Linux\n");
    return -1;
}

int32_t cast_tls_send(int32_t handle, const uint8_t *buf, uint64_t len, int32_t timeout_ms) {
    (void)handle; (void)buf; (void)len; (void)timeout_ms;
    return -1;
}

int32_t cast_tls_recv_exact(int32_t handle, uint8_t *buf, uint64_t len, int32_t timeout_ms) {
    (void)handle; (void)buf; (void)len; (void)timeout_ms;
    return -1;
}

void cast_tls_close(int32_t handle) {
    (void)handle;
}

int32_t cast_discover_json(uint8_t *out_buf, uint64_t out_cap, int32_t timeout_ms) {
    (void)timeout_ms;
    const char *msg = "{\"devices\":[],\"error\":\"casting not available yet on Linux\"}";
    size_t n = strlen(msg);
    if (!out_buf || out_cap < n) return -1;
    memcpy(out_buf, msg, n);
    return (int32_t)n;
}
