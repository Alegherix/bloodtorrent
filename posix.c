#include <stdint.h>
#include <errno.h>
#include <stdio.h>
#include <string.h>
#include <unistd.h>
#include <arpa/inet.h>
#include <sys/socket.h>
#include <sys/stat.h>
#include <sys/statvfs.h>
#include <sys/un.h>
#include <fcntl.h>
#include <signal.h>
#include <sys/wait.h>
#include <netinet/in.h>

uint32_t sock_peer_ipv4(int32_t fd) {
    struct sockaddr_in sa;
    memset(&sa, 0, sizeof(sa));
    socklen_t len = sizeof(sa);
    if (getpeername(fd, (struct sockaddr *)&sa, &len) != 0) return 0u;
    if (sa.sin_family != AF_INET) return 0u;
    return (uint32_t)ntohl(sa.sin_addr.s_addr);
}

static int valid_ifname(const uint8_t *name, uint64_t len) {
    if (!name || len == 0 || len >= 16) return 0;
    if ((len == 1 && name[0] == '.') || (len == 2 && name[0] == '.' && name[1] == '.')) return 0;
    for (uint64_t i = 0; i < len; i++) {
        uint8_t b = name[i];
        int ok = (b >= 'a' && b <= 'z') || (b >= 'A' && b <= 'Z') ||
                 (b >= '0' && b <= '9') || b == '_' || b == '-' || b == '.';
        if (!ok) return 0;
    }
    return 1;
}

int32_t sock_bind_to_device(int32_t fd, const uint8_t *name_bytes, uint64_t name_len) {
#ifdef __linux__
    if (fd < 0 || !valid_ifname(name_bytes, name_len)) {
        fprintf(stderr, "bind_interface: invalid interface name\n");
        return -1;
    }
    char dev[16];
    memcpy(dev, name_bytes, (size_t)name_len);
    dev[name_len] = '\0';
    if (setsockopt(fd, SOL_SOCKET, SO_BINDTODEVICE, dev, (socklen_t)(name_len + 1)) != 0) {
        fprintf(stderr, "bind_interface: cannot bind socket to '%s': %s\n", dev, strerror(errno));
        return -1;
    }
    return 0;
#else
    (void)fd; (void)name_bytes; (void)name_len;
    fprintf(stderr, "bind_interface is not supported on this platform\n");
    return -1;
#endif
}

int32_t tcp_connect_device(uint32_t ip, uint16_t port, const uint8_t *name_bytes, uint64_t name_len) {
    int fd = socket(AF_INET, SOCK_STREAM, 0);
    if (fd < 0) return -1;
    if (fcntl(fd, F_SETFD, FD_CLOEXEC) != 0) {
        close(fd);
        return -1;
    }
    if (name_bytes && name_len > 0) {
#ifdef __linux__
        if (!valid_ifname(name_bytes, name_len)) {
            fprintf(stderr, "bind_interface: invalid interface name\n");
            close(fd);
            return -1;
        }
        char dev[16];
        memcpy(dev, name_bytes, (size_t)name_len);
        dev[name_len] = '\0';
        if (setsockopt(fd, SOL_SOCKET, SO_BINDTODEVICE, dev, (socklen_t)(name_len + 1)) != 0) {
            fprintf(stderr, "bind_interface: cannot bind socket to '%s': %s\n", dev, strerror(errno));
            close(fd);
            return -1;
        }
#else
        fprintf(stderr, "bind_interface is not supported on this platform\n");
        close(fd);
        return -1;
#endif
    }
    int flags = fcntl(fd, F_GETFL, 0);
    if (flags < 0 || fcntl(fd, F_SETFL, flags | O_NONBLOCK) != 0) {
        close(fd);
        return -1;
    }
    struct sockaddr_in sa;
    memset(&sa, 0, sizeof(sa));
    sa.sin_family = AF_INET;
    sa.sin_port = htons(port);
    sa.sin_addr.s_addr = htonl(ip);
    int rc = connect(fd, (struct sockaddr *)&sa, sizeof(sa));
    if (rc == 0 || errno == EINPROGRESS) return (int32_t)fd;
    close(fd);
    return -1;
}

int32_t secure_private_dir(const uint8_t *path_bytes, uint64_t path_len) {
    if (!path_bytes || path_len == 0 || path_len >= 4095) return -1;
    char path[4096];
    memcpy(path, path_bytes, (size_t)path_len);
    path[path_len] = '\0';
    if (mkdir(path, 0700) != 0 && errno != EEXIST) return -1;
    struct stat st;
    if (lstat(path, &st) != 0) return -1;
    if (!S_ISDIR(st.st_mode) || S_ISLNK(st.st_mode)) return -1;
    if (chmod(path, 0700) != 0) return -1;
    return 0;
}

int32_t cast_local_ipv4_for(const uint8_t *peer_bytes, uint64_t peer_len, uint8_t *out_buf, uint64_t out_cap) {
    if (!peer_bytes || peer_len == 0 || peer_len >= 64 || !out_buf || out_cap < 16) return -1;
    char peer_ip[64];
    memcpy(peer_ip, peer_bytes, (size_t)peer_len);
    peer_ip[peer_len] = '\0';
    int s = socket(AF_INET, SOCK_DGRAM, 0);
    if (s < 0) return -1;

    struct sockaddr_in dst;
    memset(&dst, 0, sizeof(dst));
    dst.sin_family = AF_INET;
    dst.sin_port = htons(8009);
    if (inet_pton(AF_INET, peer_ip, &dst.sin_addr) != 1) {
        close(s);
        return -1;
    }
    if (connect(s, (struct sockaddr *)&dst, sizeof(dst)) != 0) {
        close(s);
        return -1;
    }
    struct sockaddr_in local;
    socklen_t llen = sizeof(local);
    if (getsockname(s, (struct sockaddr *)&local, &llen) != 0) {
        close(s);
        return -1;
    }
    close(s);

    char tmp[INET_ADDRSTRLEN];
    if (!inet_ntop(AF_INET, &local.sin_addr, tmp, sizeof(tmp))) return -1;
    size_t n = strlen(tmp);
    if (n >= out_cap) return -1;
    memcpy(out_buf, tmp, n);
    return (int32_t)n;
}

uint64_t cast_disk_free_bytes(const uint8_t *path_bytes, uint64_t path_len) {
    if (!path_bytes || path_len == 0 || path_len >= 4095) return 0;
    char path[4096];
    memcpy(path, path_bytes, (size_t)path_len);
    path[path_len] = '\0';
    struct statvfs sv;
    if (statvfs(path, &sv) != 0) return 0;
    return (uint64_t)sv.f_bavail * (uint64_t)sv.f_frsize;
}


int32_t unix_listen(const uint8_t *path_bytes, uint64_t path_len) {
    struct sockaddr_un addr;
    if (!path_bytes || path_len == 0 || path_len >= sizeof(addr.sun_path)) return -1;
    memset(&addr, 0, sizeof(addr));
    addr.sun_family = AF_UNIX;
    memcpy(addr.sun_path, path_bytes, (size_t)path_len);
    addr.sun_path[path_len] = '\0';

    unlink(addr.sun_path);
    int fd = socket(AF_UNIX, SOCK_STREAM, 0);
    if (fd < 0) return -1;

    mode_t old_umask = umask(0077);
    int rc = bind(fd, (struct sockaddr *)&addr, sizeof(addr));
    umask(old_umask);
    if (rc != 0) {
        close(fd);
        return -1;
    }
    chmod(addr.sun_path, 0600);
    if (listen(fd, 64) != 0) {
        close(fd);
        unlink(addr.sun_path);
        return -1;
    }
    int flags = fcntl(fd, F_GETFL, 0);
    if (flags >= 0) fcntl(fd, F_SETFL, flags | O_NONBLOCK);
    fcntl(fd, F_SETFD, FD_CLOEXEC);
    return (int32_t)fd;
}

int32_t unix_accept_nb(int32_t lfd) {
    if (lfd < 0) return -1;
    int cfd = accept(lfd, NULL, NULL);
    if (cfd < 0) return -1;
    int flags = fcntl(cfd, F_GETFL, 0);
    if (flags >= 0) fcntl(cfd, F_SETFL, flags & ~O_NONBLOCK);
    fcntl(cfd, F_SETFD, FD_CLOEXEC);
    return (int32_t)cfd;
}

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

void cast_kill_pgroup(int32_t pid) {
    if (pid <= 1) return;
    kill(-pid, SIGTERM);
    kill(pid, SIGTERM);
    (void)waitpid(pid, NULL, WNOHANG);
}

int32_t cast_pid_alive(int32_t pid) {
    if (pid <= 1) return 0;
    int st = 0;
    pid_t w = waitpid(pid, &st, WNOHANG);
    if (w == pid) return 0;
    return (kill(pid, 0) == 0) ? 1 : 0;
}
