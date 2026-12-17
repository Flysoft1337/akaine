#pragma once
#include <sys/stat.h>
#include <fcntl.h>
#include <unistd.h>
#include <cstddef>
#include <cstdint>
#include <cstring>
#include <mutex>
#include <string>
#include <unordered_map>

namespace arclight {
struct FileStamp {
    uint64_t device, inode, size;
    int64_t mtime, mtime_ns, ctime, ctime_ns;
};

inline bool stamp(const char* path, FileStamp& out) {
    struct stat s{};
    if (lstat(path, &s) || !S_ISREG(s.st_mode) || s.st_uid != getuid() || s.st_size <= 0)
        return false;
    out = {uint64_t(s.st_dev), uint64_t(s.st_ino), uint64_t(s.st_size),
           s.st_mtim.tv_sec, s.st_mtim.tv_nsec, s.st_ctim.tv_sec, s.st_ctim.tv_nsec};
    return true;
}

inline bool is_md5(const std::string& s) {
    return s.size() == 32 && s.find_first_not_of("0123456789abcdefABCDEF") == std::string::npos;
}

// Only store digests returned by the game. Its comparison with the manifest is unchanged.
class DigestCache {
    struct Record {
        FileStamp file;
        char name[160];
        char digest[32];
        uint64_t check;
        uint64_t checksum() const {
            auto p = reinterpret_cast<const unsigned char*>(this);
            uint64_t h = 14695981039346656037ULL;
            for (size_t i = 0; i < offsetof(Record, check); ++i)
                h = (h ^ p[i]) * 1099511628211ULL;
            return h;
        }
    };
    static constexpr size_t limit = 8192;
    std::mutex mutex;
    std::unordered_map<std::string, Record> entries;
    std::string index;
    size_t count = 0;
    unsigned hits = 0, misses = 0;

    void load(const std::string& root) {
        index = root + "/arclight-md5-v1.bin";
        int fd = open(index.c_str(), O_RDONLY | O_CLOEXEC | O_NOFOLLOW);
        if (fd < 0) return;
        Record r;
        ssize_t n = 0;
        while (count < limit && (n = read(fd, &r, sizeof r)) == sizeof r) {
            ++count;
            if (r.name[sizeof r.name - 1] || r.checksum() != r.check ||
                !is_md5(std::string(r.digest, 32))) {
                entries.clear();
                count = limit;
                break;
            }
            entries[r.name] = r;
        }
        close(fd);
        if (n != 0) count = limit;
    }

    void save(const Record& r) {
        bool reset = count >= limit;
        int fd = open(index.c_str(), O_WRONLY | O_CREAT | O_CLOEXEC | O_NOFOLLOW |
                      (reset ? O_TRUNC : O_APPEND), 0600);
        if (fd < 0) return;
        if (reset) {
            entries.clear();
            count = 0;
        }
        if (write(fd, &r, sizeof r) == sizeof r) ++count;
        else count = limit;
        close(fd);
        entries[r.name] = r;
    }

public:
    template<class Hash>
    std::string compute(const std::string& path, Hash hash) {
        const auto sep = path.rfind("/files/dl/");
        if (sep == std::string::npos || path.empty() || path[0] != '/' ||
            path.find('\0') != std::string::npos) return hash();
        const auto name = path.substr(sep + 10);
        if (name.empty() || name.size() >= sizeof(Record::name) ||
            name.find('/') != std::string::npos || name.find(".tmp") != std::string::npos)
            return hash();
        const auto root = path.substr(0, sep + 6);
        Record r{};
        if (!stamp(path.c_str(), r.file)) return hash();
        {
            std::lock_guard<std::mutex> lock(mutex);
            if (index.empty()) load(root);
            if (index == root + "/arclight-md5-v1.bin") {
                const auto it = entries.find(name);
                if (it != entries.end() && !memcmp(&it->second.file, &r.file, sizeof r.file)) {
                    ++hits;
                    report();
                    return std::string(it->second.digest, 32);
                }
                ++misses;
                report();
            }
        }
        std::string digest = hash();
        FileStamp after{};
        if (is_md5(digest) && stamp(path.c_str(), after) && !memcmp(&after, &r.file, sizeof after)) {
            memcpy(r.name, name.data(), name.size());
            memcpy(r.digest, digest.data(), 32);
            r.check = r.checksum();
            std::lock_guard<std::mutex> lock(mutex);
            if (index == root + "/arclight-md5-v1.bin") save(r);
        }
        return digest;
    }
    void report() const {
#ifdef __ANDROID__
        if ((hits + misses) == 1 || (hits + misses) % 250 == 0)
            __android_log_print(ANDROID_LOG_INFO, "ArcDigest", "hits=%u misses=%u", hits, misses);
#endif
    }
};
}
