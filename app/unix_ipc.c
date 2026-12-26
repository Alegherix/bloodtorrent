#define _GNU_SOURCE
#include <stdint.h>
#include <stddef.h>
#include <stdbool.h>
#include <errno.h>
#include <stdio.h>
#include <string.h>
#include <unistd.h>
#include <fcntl.h>
#include <signal.h>
#include <net/if.h>
#include <sys/socket.h>
#include <sys/stat.h>
#include <sys/time.h>
#include <sys/un.h>
#include <sys/file.h>

#ifdef __APPLE__
#include <objc/objc.h>
#include <objc/runtime.h>
#include <objc/message.h>
#endif

int32_t unix_connect(const uint8_t *path_bytes, uint64_t path_len) {
    struct sockaddr_un addr;
    if (!path_bytes || path_len == 0 || path_len >= sizeof(addr.sun_path)) return -1;
    if (memchr(path_bytes, '\0', (size_t)path_len) != NULL) return -1;
    memset(&addr, 0, sizeof(addr));
    addr.sun_family = AF_UNIX;
    memcpy(addr.sun_path, path_bytes, (size_t)path_len);
    addr.sun_path[path_len] = '\0';
#ifdef SOCK_CLOEXEC
    int fd = socket(AF_UNIX, SOCK_STREAM | SOCK_CLOEXEC, 0);
#else
    int fd = socket(AF_UNIX, SOCK_STREAM, 0);
#endif
    if (fd < 0) return -1;
#ifndef SOCK_CLOEXEC
    fcntl(fd, F_SETFD, FD_CLOEXEC);
#endif
    struct timeval tv;
    tv.tv_sec = 5;
    tv.tv_usec = 0;
    (void)setsockopt(fd, SOL_SOCKET, SO_RCVTIMEO, &tv, sizeof(tv));
    (void)setsockopt(fd, SOL_SOCKET, SO_SNDTIMEO, &tv, sizeof(tv));
    if (connect(fd, (struct sockaddr *)&addr, sizeof(addr)) != 0) {
        close(fd);
        return -1;
    }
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
        id title = ((MsgIdCStr)objc_msgSend)(cls_str, sel_registerName("stringWithUTF8String:"), "Choose a .torrent or media file");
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

// Instant native macOS NSPasteboard text read (<0.05ms vs spawning /usr/bin/pbpaste).
uint64_t read_clipboard_native(uint8_t *out_buf, uint64_t out_cap) {
#ifdef __APPLE__
    if (!out_buf || out_cap < 2) return 0;
    typedef id (*MsgId)(id, SEL);
    typedef id (*MsgIdId)(id, SEL, id);
    typedef id (*MsgIdCStr)(id, SEL, const char *);
    typedef const char *(*MsgCStr)(id, SEL);

    id cls_pb = (id)objc_getClass("NSPasteboard");
    id cls_str = (id)objc_getClass("NSString");
    if (!cls_pb || !cls_str) return 0;
    id pb = ((MsgId)objc_msgSend)(cls_pb, sel_registerName("generalPasteboard"));
    if (!pb) return 0;
    id ptype = ((MsgIdCStr)objc_msgSend)(cls_str, sel_registerName("stringWithUTF8String:"), "public.utf8-plain-text");
    if (!ptype) return 0;
    id str_val = ((MsgIdId)objc_msgSend)(pb, sel_registerName("stringForType:"), ptype);
    if (!str_val) return 0;
    const char *cstr = ((MsgCStr)objc_msgSend)(str_val, sel_registerName("UTF8String"));
    if (!cstr) return 0;
    size_t len = strlen(cstr);
    if (len == 0) return 0;
    if (len >= (size_t)out_cap) len = (size_t)out_cap - 1;
    memcpy(out_buf, cstr, len);
    return (uint64_t)len;
#else
    (void)out_buf;
    (void)out_cap;
    return 0;
#endif
}

// Non-blocking self-pipe for instant CFRunLoop fd wakeups (`Shell.fd`) from background I/O threads.
int32_t wake_pipe_open(int32_t *out_fds, uint64_t out_cap) {
    if (!out_fds || out_cap < 2) return -1;
    int fds[2];
#ifdef __linux__
    if (pipe2(fds, O_NONBLOCK | O_CLOEXEC) != 0) return -1;
#else
    if (pipe(fds) != 0) return -1;
    for (int i = 0; i < 2; i++) {
        int fl = fcntl(fds[i], F_GETFL, 0);
        if (fl >= 0) fcntl(fds[i], F_SETFL, fl | O_NONBLOCK);
        fcntl(fds[i], F_SETFD, FD_CLOEXEC);
    }
#endif
    out_fds[0] = (int32_t)fds[0];
    out_fds[1] = (int32_t)fds[1];
    return 0;
}

void wake_pipe_signal(int32_t wfd) {
    if (wfd < 0) return;
    uint8_t b = 1;
    (void)write(wfd, &b, 1);
}

void wake_pipe_drain(int32_t rfd) {
    if (rfd < 0) return;
    uint8_t buf[64];
    while (read(rfd, buf, sizeof(buf)) > 0) {}
}

void wake_pipe_close(int32_t fd) {
    if (fd >= 0) close(fd);
}

int32_t ensure_private_dir(const uint8_t *path_bytes, uint64_t path_len) {
    if (!path_bytes || path_len == 0 || path_len >= 4096) return -1;
    if (memchr(path_bytes, '\0', (size_t)path_len) != NULL) return -1;
    char path[4096];
    memcpy(path, path_bytes, (size_t)path_len);
    path[path_len] = '\0';
    if (mkdir(path, 0700) != 0 && errno != EEXIST) return -1;
    int fd = open(path, O_RDONLY | O_DIRECTORY | O_NOFOLLOW | O_CLOEXEC);
    if (fd < 0) return -1;
    struct stat st;
    if (fstat(fd, &st) != 0 || !S_ISDIR(st.st_mode) || st.st_uid != geteuid()) {
        close(fd);
        return -1;
    }
    if ((st.st_mode & 07777) != 0700) {
        if (fchmod(fd, 0700) != 0) {
            close(fd);
            return -1;
        }
    }
    close(fd);
    return 0;
}

int32_t gui_instance_lock(const uint8_t *path_bytes, uint64_t path_len) {
    if (!path_bytes || path_len == 0 || path_len >= 4096) return -1;
    if (memchr(path_bytes, '\0', (size_t)path_len) != NULL) return -1;
    char path[4096];
    memcpy(path, path_bytes, (size_t)path_len);
    path[path_len] = '\0';
    int fd = open(path, O_RDWR | O_CREAT | O_NOFOLLOW | O_CLOEXEC, 0600);
    if (fd < 0) return -1;
    struct stat st;
    if (fstat(fd, &st) != 0 || !S_ISREG(st.st_mode)) {
        close(fd);
        return -1;
    }
    if (flock(fd, LOCK_EX | LOCK_NB) != 0) {
        int err = errno;
        close(fd);
        return (err == EWOULDBLOCK || err == EAGAIN) ? -2 : -1;
    }
    return (int32_t)fd;
}

int32_t write_queue_item(
    const uint8_t *tmp_bytes,
    uint64_t tmp_len,
    const uint8_t *final_bytes,
    uint64_t final_len,
    const uint8_t *data_bytes,
    uint64_t data_len
) {
    if (!tmp_bytes || tmp_len == 0 || tmp_len >= 4096) return -1;
    if (!final_bytes || final_len == 0 || final_len >= 4096) return -1;
    if (memchr(tmp_bytes, '\0', (size_t)tmp_len) != NULL) return -1;
    if (memchr(final_bytes, '\0', (size_t)final_len) != NULL) return -1;
    if (data_len > 0 && !data_bytes) return -1;
    char tmp_path[4096];
    char final_path[4096];
    memcpy(tmp_path, tmp_bytes, (size_t)tmp_len);
    tmp_path[tmp_len] = '\0';
    memcpy(final_path, final_bytes, (size_t)final_len);
    final_path[final_len] = '\0';
    int fd = open(tmp_path, O_WRONLY | O_CREAT | O_EXCL | O_NOFOLLOW | O_CLOEXEC, 0600);
    if (fd < 0) return -1;
    size_t written = 0;
    while (written < (size_t)data_len) {
        ssize_t n = write(fd, data_bytes + written, (size_t)data_len - written);
        if (n < 0) {
            if (errno == EINTR) continue;
            close(fd);
            unlink(tmp_path);
            return -1;
        }
        written += (size_t)n;
    }
    if (close(fd) != 0) {
        unlink(tmp_path);
        return -1;
    }
    if (rename(tmp_path, final_path) != 0) {
        unlink(tmp_path);
        return -1;
    }
    return 0;
}

uint64_t get_cwd(uint8_t *out_buf, uint64_t out_cap) {
    if (!out_buf || out_cap < 2) return 0;
    if (!getcwd((char *)out_buf, (size_t)out_cap)) return 0;
    return (uint64_t)strlen((const char *)out_buf);
}

int32_t net_if_exists(const uint8_t *name_bytes, uint64_t name_len) {
    if (!name_bytes || name_len == 0 || name_len > 15) return 0;
    if (memchr(name_bytes, '\0', (size_t)name_len) != NULL) return 0;
    char name[16];
    memcpy(name, name_bytes, (size_t)name_len);
    name[name_len] = '\0';
    return if_nametoindex(name) != 0 ? 1 : 0;
}

void terminate_pgroup(int32_t pid) {
    if (pid <= 1) return;
    kill(-pid, SIGTERM);
    kill(pid, SIGTERM);
}
