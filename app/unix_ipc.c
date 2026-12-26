#include <stdint.h>
#include <stddef.h>
#include <stdbool.h>
#include <string.h>
#include <unistd.h>
#include <fcntl.h>
#include <sys/socket.h>
#include <sys/un.h>

#ifdef __APPLE__
#include <objc/objc.h>
#include <objc/runtime.h>
#include <objc/message.h>
#endif

int32_t unix_connect(const uint8_t *path_bytes, uint64_t path_len) {
    struct sockaddr_un addr;
    if (!path_bytes || path_len == 0 || path_len >= sizeof(addr.sun_path)) return -1;
    memset(&addr, 0, sizeof(addr));
    addr.sun_family = AF_UNIX;
    memcpy(addr.sun_path, path_bytes, (size_t)path_len);
    addr.sun_path[path_len] = '\0';
    int fd = socket(AF_UNIX, SOCK_STREAM, 0);
    if (fd < 0) return -1;
    if (connect(fd, (struct sockaddr *)&addr, sizeof(addr)) != 0) {
        close(fd);
        return -1;
    }
    fcntl(fd, F_SETFD, FD_CLOEXEC);
    return (int32_t)fd;
}

// Native macOS NSOpenPanel file picker for .torrent and video files (runs on UI thread).
// Writes UTF-8 POSIX path into out_buf and returns byte length, or 0 if cancelled.
uint64_t pick_media_file(uint8_t *out_buf, uint64_t out_cap) {
#ifdef __APPLE__
    if (!out_buf || out_cap < 2) return 0;
    typedef id (*MsgId)(id, SEL);
    typedef void (*MsgVoidBool)(id, SEL, bool);
    typedef void (*MsgVoidId)(id, SEL, id);
    typedef int64_t (*MsgI64)(id, SEL);
    typedef const char *(*MsgCStr)(id, SEL);
    typedef id (*MsgIdCStr)(id, SEL, const char *);

    id cls_panel = (id)objc_getClass("NSOpenPanel");
    if (!cls_panel) return 0;
    id panel = ((MsgId)objc_msgSend)(cls_panel, sel_registerName("openPanel"));
    if (!panel) return 0;

    ((MsgVoidBool)objc_msgSend)(panel, sel_registerName("setCanChooseFiles:"), true);
    ((MsgVoidBool)objc_msgSend)(panel, sel_registerName("setCanChooseDirectories:"), false);
    ((MsgVoidBool)objc_msgSend)(panel, sel_registerName("setAllowsMultipleSelection:"), false);

    id cls_str = (id)objc_getClass("NSString");
    if (cls_str) {
        id title = ((MsgIdCStr)objc_msgSend)(cls_str, sel_registerName("stringWithUTF8String:"), "Choose a video or .torrent file");
        if (title) ((MsgVoidId)objc_msgSend)(panel, sel_registerName("setMessage:"), title);
        id prompt = ((MsgIdCStr)objc_msgSend)(cls_str, sel_registerName("stringWithUTF8String:"), "Open");
        if (prompt) ((MsgVoidId)objc_msgSend)(panel, sel_registerName("setPrompt:"), prompt);
    }

    int64_t res = ((MsgI64)objc_msgSend)(panel, sel_registerName("runModal"));
    if (res != 1) return 0; // NSModalResponseOK == 1

    id url = ((MsgId)objc_msgSend)(panel, sel_registerName("URL"));
    if (!url) return 0;
    id path = ((MsgId)objc_msgSend)(url, sel_registerName("path"));
    if (!path) return 0;
    const char *cpath = ((MsgCStr)objc_msgSend)(path, sel_registerName("UTF8String"));
    if (!cpath) return 0;
    size_t len = strlen(cpath);
    if (len == 0 || len >= (size_t)out_cap) return 0;
    memcpy(out_buf, cpath, len);
    return (uint64_t)len;
#else
    (void)out_buf;
    (void)out_cap;
    return 0;
#endif
}
