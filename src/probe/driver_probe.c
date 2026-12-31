/*
 * Research tool for issue #30: records a small set of CUDA Driver API calls
 * and passes each one, unchanged, to the real driver library.
 *
 * It is a diagnostic, not a driver. It never reports a different compute
 * capability, and offers no symbol outside PROBE_SYMBOLS. It returns the
 * driver's results unchanged, except that cuGetProcAddress answers "not found"
 * for any other symbol, even one that the driver has. So only programs that
 * keep to the listed symbols can run under it.
 * docs/DRIVER_PROBE.md explains how to run it and what the risks are.
 */
#include <dlfcn.h>
#include <errno.h>
#include <fcntl.h>
#include <pthread.h>
#include <stdatomic.h>
#include <stdbool.h>
#include <stddef.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/stat.h>
#include <unistd.h>

#if !defined(__linux__) || !defined(__LP64__)
#error "The driver probe supports 64-bit Linux only."
#endif

#define PROBE_EXPORT __attribute__((visibility("default")))

/* Result codes from the CUDA 11.x Driver API. */
enum { PROBE_SYMBOL_NOT_FOUND = 302, PROBE_LIBRARY_INIT_FAILED = 303, PROBE_NOT_FOUND = 500 };

/* Binary-compatible with CUuuid. The contents are never recorded. */
typedef struct {
    char bytes[16];
} probe_uuid;

/*
 * Name and parameters, which must match the real driver. The parameter list is
 * part of a declaration, so it cannot be put in another pair of parentheses.
 * config/driver-probe-symbols.json lists the same names.
 */
// NOLINTBEGIN(bugprone-macro-parentheses)
#define PROBE_SYMBOLS(X)                                                                           \
    X(cuInit, (unsigned int))                                                                      \
    X(cuDriverGetVersion, (int *))                                                                 \
    X(cuDeviceGetCount, (int *))                                                                   \
    X(cuDeviceGet, (int *, int))                                                                   \
    X(cuDeviceGetName, (char *, int, int))                                                         \
    X(cuDeviceGetAttribute, (int *, int, int))                                                     \
    X(cuDeviceGetUuid, (probe_uuid *, int))                                                        \
    X(cuDeviceGetUuid_v2, (probe_uuid *, int))                                                     \
    X(cuDeviceGetPCIBusId, (char *, int, int))                                                     \
    X(cuModuleLoadData, (void **, const void *))                                                   \
    X(cuModuleLoadDataEx, (void **, const void *, unsigned int, int *, void **))                   \
    X(cuGetProcAddress, (const char *, void **, int, uint64_t))

#define PROBE_DECLARE(name, params)                                                                \
    typedef int(*name##_fn) params;                                                                \
    PROBE_EXPORT int name params;
PROBE_SYMBOLS(PROBE_DECLARE)
#undef PROBE_DECLARE

/* Real entry points. Null means that the real library does not have one. */
static struct {
#define PROBE_FIELD(name, params) name##_fn name;
    PROBE_SYMBOLS(PROBE_FIELD)
#undef PROBE_FIELD
} real;
// NOLINTEND(bugprone-macro-parentheses)

static pthread_once_t once = PTHREAD_ONCE_INIT;
static bool ready;
static int trace_fd = -1;
static atomic_ullong sequence;

/* Set while the real library runs, so a call it makes back is not traced. */
static _Thread_local bool inside_real_library;

static void report(const char *message) {
    (void)fputs("opencuda-probe: ", stderr);
    (void)fputs(message, stderr);
    (void)fputc('\n', stderr);
}

/* A text buffer that marks itself as full instead of cutting a record short. */
typedef struct {
    char text[2048];
    size_t used;
    bool full;
} record;

static void put_char(record *out, char value) {
    if (out->used + 1 >= sizeof out->text) {
        out->full = true;
        return;
    }
    out->text[out->used++] = value;
    out->text[out->used] = '\0';
}

static void put(record *out, const char *text) {
    while (*text != '\0') {
        put_char(out, *text++);
    }
}

static void put_number(record *out, long long value) {
    char digits[24];
    size_t count = 0;
    /* Unsigned, so the lowest negative value does not overflow. */
    unsigned long long rest =
        value < 0 ? 0ULL - (unsigned long long)value : (unsigned long long)value;
    if (value < 0) {
        put_char(out, '-');
    }
    do {
        digits[count++] = (char)('0' + (int)(rest % 10U));
        rest /= 10U;
    } while (rest != 0U);
    while (count > 0) {
        put_char(out, digits[--count]);
    }
}

/* Writes at most `limit` bytes as a JSON string. Other bytes become \u00XX. */
static void put_string(record *out, const char *text, size_t limit) {
    put_char(out, '"');
    for (size_t i = 0; i < limit && text[i] != '\0'; ++i) {
        const unsigned char byte = (unsigned char)text[i];
        if (byte == '"' || byte == '\\') {
            put_char(out, '\\');
            put_char(out, (char)byte);
        } else if (byte < 0x20 || byte > 0x7e) {
            static const char hex[] = "0123456789abcdef";
            put(out, "\\u00");
            put_char(out, hex[byte >> 4U]);
            put_char(out, hex[byte & 15U]);
        } else {
            put_char(out, (char)byte);
        }
    }
    put_char(out, '"');
}

/* One write per record keeps lines whole when several threads append. */
static void emit(record *out) {
    put(out, "}\n");
    if (out->full) {
        report("a trace record was too long and was left out");
        return;
    }
    size_t sent = 0;
    while (sent < out->used) {
        const ssize_t count = write(trace_fd, out->text + sent, out->used - sent);
        if (count < 0 && errno == EINTR) {
            continue;
        }
        if (count <= 0) {
            report("could not write the trace");
            return;
        }
        sent += (size_t)count;
    }
}

static bool begin_call(record *out, const char *symbol, int result) {
    if (trace_fd < 0 || inside_real_library) {
        return false;
    }
    out->used = 0;
    out->full = false;
    put(out, "{\"schema_version\":1,\"event\":\"call\",\"sequence\":");
    put_number(out, (long long)atomic_fetch_add(&sequence, 1u));
    put(out, ",\"symbol\":");
    put_string(out, symbol, 128);
    put(out, ",\"result\":");
    put_number(out, result);
    return true;
}

static void put_field(record *out, const char *name, long long value) {
    put(out, ",\"");
    put(out, name);
    put(out, "\":");
    put_number(out, value);
}

static void put_text_field(record *out, const char *name, size_t limit, const char *value) {
    put(out, ",\"");
    put(out, name);
    put(out, "\":");
    put_string(out, value, limit);
}

static void open_trace(void) {
    const char *path = secure_getenv("OPENCUDA_PROBE_TRACE");
    if (path == NULL || path[0] == '\0') {
        return;
    }
    trace_fd = open(path, O_WRONLY | O_CREAT | O_APPEND | O_NOFOLLOW | O_CLOEXEC, 0600);
    if (trace_fd < 0) {
        report("could not open the trace file, so calls are not recorded");
        return;
    }
    record out = {.used = 0, .full = false};
    put(&out, "{\"schema_version\":1,\"event\":\"open\",\"symbols\":{");
    bool first = true;
#define PROBE_AVAILABILITY(name, params)                                                           \
    if (!first) {                                                                                  \
        put_char(&out, ',');                                                                       \
    }                                                                                              \
    first = false;                                                                                 \
    put(&out, "\"" #name "\":");                                                                   \
    put(&out, real.name != NULL ? "true" : "false");
    PROBE_SYMBOLS(PROBE_AVAILABILITY)
#undef PROBE_AVAILABILITY
    put_char(&out, '}');
    emit(&out);
}

/* Finds a symbol, and refuses one that leads back into this library. */
static void *resolve(void *library, const Dl_info *own, const char *name) {
    void *address = dlsym(library, name);
    Dl_info info;
    if (address == NULL) {
        return NULL;
    }
    if (dladdr(address, &info) == 0 || info.dli_fbase == own->dli_fbase) {
        report("a symbol resolved to the probe itself and was refused");
        return NULL;
    }
    return address;
}

static void initialize(void) {
    /* secure_getenv ignores the variable in set-user-ID programs. */
    const char *path = secure_getenv("OPENCUDA_PROBE_REAL_LIBCUDA");
    if (path == NULL || path[0] != '/') {
        report("set OPENCUDA_PROBE_REAL_LIBCUDA to the absolute path of the real libcuda");
        return;
    }
    Dl_info own;
    if (dladdr((const void *)&real, &own) == 0) {
        report("could not find the probe's own address");
        return;
    }
    struct stat probe_file;
    struct stat real_file;
    if (stat(path, &real_file) != 0 || !S_ISREG(real_file.st_mode)) {
        report("the real libcuda path is not a readable file");
        return;
    }
    if (stat(own.dli_fname, &probe_file) == 0 && probe_file.st_dev == real_file.st_dev &&
        probe_file.st_ino == real_file.st_ino) {
        report("the real libcuda path points back to the probe");
        return;
    }
    /* Left open on purpose. A driver is not safe to unload while it is in use. */
    void *library = dlopen(path, RTLD_NOW | RTLD_LOCAL);
    if (library == NULL) {
        report("the real libcuda could not be loaded");
        return;
    }
    /* POSIX defines the conversion from a dlsym result to a function pointer. */
#define PROBE_RESOLVE(name, params) real.name = (name##_fn)resolve(library, &own, #name);
    PROBE_SYMBOLS(PROBE_RESOLVE)
#undef PROBE_RESOLVE
    if (real.cuInit == NULL) {
        report("the file is not a CUDA driver library, because it has no cuInit");
        return;
    }
    ready = true;
    open_trace();
}

__attribute__((destructor)) static void close_trace(void) {
    if (trace_fd >= 0) {
        (void)close(trace_fd);
        trace_fd = -1;
    }
}

/* Calls the real function, or returns an error if there is none to call. */
#define PROBE_FORWARD(result, name, arguments)                                                     \
    do {                                                                                           \
        (void)pthread_once(&once, initialize);                                                     \
        if (!ready) {                                                                              \
            return PROBE_LIBRARY_INIT_FAILED;                                                      \
        }                                                                                          \
        if (real.name == NULL) {                                                                   \
            (result) = PROBE_SYMBOL_NOT_FOUND;                                                     \
        } else {                                                                                   \
            const bool outer = inside_real_library;                                                \
            inside_real_library = true;                                                            \
            (result) = real.name arguments;                                                        \
            inside_real_library = outer;                                                           \
        }                                                                                          \
    } while (0)

int cuInit(unsigned int flags) {
    int result;
    record out;
    PROBE_FORWARD(result, cuInit, (flags));
    if (begin_call(&out, "cuInit", result)) {
        put_field(&out, "flags", flags);
        emit(&out);
    }
    return result;
}

int cuDriverGetVersion(int *version) {
    int result;
    record out;
    PROBE_FORWARD(result, cuDriverGetVersion, (version));
    if (begin_call(&out, "cuDriverGetVersion", result)) {
        if (result == 0 && version != NULL) {
            put_field(&out, "version", *version);
        }
        emit(&out);
    }
    return result;
}

int cuDeviceGetCount(int *count) {
    int result;
    record out;
    PROBE_FORWARD(result, cuDeviceGetCount, (count));
    if (begin_call(&out, "cuDeviceGetCount", result)) {
        if (result == 0 && count != NULL) {
            put_field(&out, "count", *count);
        }
        emit(&out);
    }
    return result;
}

int cuDeviceGet(int *device, int ordinal) {
    int result;
    record out;
    PROBE_FORWARD(result, cuDeviceGet, (device, ordinal));
    if (begin_call(&out, "cuDeviceGet", result)) {
        put_field(&out, "ordinal", ordinal);
        emit(&out);
    }
    return result;
}

int cuDeviceGetName(char *name, int length, int device) {
    int result;
    record out;
    PROBE_FORWARD(result, cuDeviceGetName, (name, length, device));
    if (begin_call(&out, "cuDeviceGetName", result)) {
        put_field(&out, "device", device);
        if (result == 0 && name != NULL && length > 0) {
            put_text_field(&out, "name", (size_t)length < 128 ? (size_t)length : 128, name);
        }
        emit(&out);
    }
    return result;
}

int cuDeviceGetAttribute(int *value, int attribute, int device) {
    int result;
    record out;
    PROBE_FORWARD(result, cuDeviceGetAttribute, (value, attribute, device));
    if (begin_call(&out, "cuDeviceGetAttribute", result)) {
        put_field(&out, "device", device);
        put_field(&out, "attribute", attribute);
        if (result == 0 && value != NULL) {
            put_field(&out, "value", *value);
        }
        emit(&out);
    }
    return result;
}

/* A UUID identifies one physical board, so only the call is recorded. */
int cuDeviceGetUuid(probe_uuid *uuid, int device) {
    int result;
    record out;
    PROBE_FORWARD(result, cuDeviceGetUuid, (uuid, device));
    if (begin_call(&out, "cuDeviceGetUuid", result)) {
        put_field(&out, "device", device);
        put_text_field(&out, "uuid", 16, "redacted");
        emit(&out);
    }
    return result;
}

int cuDeviceGetUuid_v2(probe_uuid *uuid, int device) {
    int result;
    record out;
    PROBE_FORWARD(result, cuDeviceGetUuid_v2, (uuid, device));
    if (begin_call(&out, "cuDeviceGetUuid_v2", result)) {
        put_field(&out, "device", device);
        put_text_field(&out, "uuid", 16, "redacted");
        emit(&out);
    }
    return result;
}

int cuDeviceGetPCIBusId(char *bus_id, int length, int device) {
    int result;
    record out;
    PROBE_FORWARD(result, cuDeviceGetPCIBusId, (bus_id, length, device));
    if (begin_call(&out, "cuDeviceGetPCIBusId", result)) {
        put_field(&out, "device", device);
        if (result == 0 && bus_id != NULL && length > 0) {
            put_text_field(&out, "pci_bus_id", (size_t)length < 32 ? (size_t)length : 32, bus_id);
        }
        emit(&out);
    }
    return result;
}

/* Names the kind of module from its first bytes. The contents are not kept. */
static const char *image_kind(const void *image) {
    static const unsigned char elf[4] = {0x7f, 'E', 'L', 'F'};
    static const unsigned char fat_binary[4] = {0x50, 0xed, 0x55, 0xba};
    const unsigned char *bytes = image;
    size_t length = 0;
    if (bytes == NULL) {
        return "null";
    }
    while (length < 4 && bytes[length] != 0) {
        ++length;
    }
    if (length == 4 && memcmp(bytes, elf, 4) == 0) {
        return "elf";
    }
    if (length == 4 && memcmp(bytes, fat_binary, 4) == 0) {
        return "fatbin";
    }
    for (size_t i = 0; i < length; ++i) {
        if (bytes[i] > 0x7e) {
            return "unknown";
        }
    }
    return "text";
}

int cuModuleLoadData(void **module, const void *image) {
    int result;
    record out;
    PROBE_FORWARD(result, cuModuleLoadData, (module, image));
    if (begin_call(&out, "cuModuleLoadData", result)) {
        put_text_field(&out, "image_kind", 16, image_kind(image));
        emit(&out);
    }
    return result;
}

int cuModuleLoadDataEx(void **module, const void *image, unsigned int option_count, int *options,
                       void **option_values) {
    int result;
    record out;
    PROBE_FORWARD(result, cuModuleLoadDataEx,
                  (module, image, option_count, options, option_values));
    if (begin_call(&out, "cuModuleLoadDataEx", result)) {
        put_text_field(&out, "image_kind", 16, image_kind(image));
        put_field(&out, "option_count", option_count);
        emit(&out);
    }
    return result;
}

/*
 * The real driver picks the version of the function. If that is one of ours,
 * the program gets the probe's copy. Anything else is reported as not found,
 * because an untraced or wrongly typed entry point would be worse than none.
 */
int cuGetProcAddress(const char *symbol, void **address, int cuda_version, uint64_t flags) {
    int result;
    record out;
    PROBE_FORWARD(result, cuGetProcAddress, (symbol, address, cuda_version, flags));
    if (result == 0 && address != NULL) {
        void *found = *address;
        *address = NULL;
#define PROBE_MATCH(name, params)                                                                  \
    if (*address == NULL && found != NULL &&                                                       \
        (found == (void *)real.name || found == (void *)(name))) {                                 \
        *address = (void *)(name);                                                                 \
    }
        PROBE_SYMBOLS(PROBE_MATCH)
#undef PROBE_MATCH
        if (*address == NULL) {
            result = PROBE_NOT_FOUND;
        }
    }
    if (begin_call(&out, "cuGetProcAddress", result)) {
        if (symbol != NULL) {
            put_text_field(&out, "requested", 128, symbol);
        }
        put_field(&out, "cuda_version", cuda_version);
        emit(&out);
    }
    return result;
}
