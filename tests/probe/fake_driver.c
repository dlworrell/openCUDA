/* A stand-in for libcuda.so.1, so the probe can be tested without a GPU. */
#include <stddef.h>
#include <stdint.h>
#include <string.h>

int cuInit(unsigned int flags);
int cuDriverGetVersion(int *version);
int cuDeviceGetCount(int *count);
int cuDeviceGet(int *device, int ordinal);
int cuDeviceGetName(char *name, int length, int device);
int cuDeviceGetAttribute(int *value, int attribute, int device);
int cuDeviceGetUuid(char *uuid, int device);
int cuDeviceGetPCIBusId(char *bus_id, int length, int device);
int cuModuleLoadData(void **module, const void *image);
int cuModuleLoadDataEx(void **module, const void *image, unsigned int option_count, int *options,
                       void **option_values);
int cuMemAlloc_v2(uint64_t *address, size_t bytes);
int cuGetProcAddress(const char *symbol, void **address, int cuda_version, uint64_t flags);

/* Copies `text`, with '#' replaced by the digit, if it fits in `length`. */
static int write_text(char *out, int length, const char *text, int digit) {
    if (length < 0 || strlen(text) >= (size_t)length) {
        return 1;
    }
    while (*text != '\0') {
        if (*text == '#') {
            *out = "0123456789"[digit];
        } else {
            *out = *text;
        }
        ++out;
        ++text;
    }
    *out = '\0';
    return 0;
}

/* cuDeviceGetUuid_v2 is left out on purpose, to test a missing symbol. */

int cuInit(unsigned int flags) { return flags == 0u ? 0 : 1; }

int cuDriverGetVersion(int *version) {
    *version = 11040;
    return 0;
}

int cuDeviceGetCount(int *count) {
    *count = 2;
    return 0;
}

int cuDeviceGet(int *device, int ordinal) {
    int count = 0;
    /* Goes through the global symbol, so the probe sees a call from inside. */
    (void)cuDeviceGetCount(&count);
    if (ordinal < 0 || ordinal >= count) {
        return 101;
    }
    *device = ordinal;
    return 0;
}

int cuDeviceGetName(char *name, int length, int device) {
    return write_text(name, length, "Fake \"K80\" #", device);
}

int cuDeviceGetAttribute(int *value, int attribute, int device) {
    *value = attribute == 75 ? 3 : attribute == 76 ? 7 : 1000 + device;
    return 0;
}

int cuDeviceGetUuid(char *uuid, int device) {
    for (int i = 0; i < 16; ++i) {
        uuid[i] = (char)('S' + device);
    }
    return 0;
}

int cuDeviceGetPCIBusId(char *bus_id, int length, int device) {
    return write_text(bus_id, length, "0000:0#:00.0", 5 + device);
}

int cuModuleLoadData(void **module, const void *image) {
    *module = NULL;
    return image == NULL ? 1 : 200;
}

int cuModuleLoadDataEx(void **module, const void *image, unsigned int option_count, int *options,
                       void **option_values) {
    (void)option_count;
    (void)options;
    (void)option_values;
    return cuModuleLoadData(module, image);
}

int cuMemAlloc_v2(uint64_t *address, size_t bytes) {
    *address = bytes;
    return 0;
}

/* The parameters are those of the real driver. */
// NOLINTNEXTLINE(bugprone-easily-swappable-parameters)
int cuGetProcAddress(const char *symbol, void **address, int cuda_version, uint64_t flags) {
    (void)cuda_version;
    (void)flags;
    *address = NULL;
    if (strcmp(symbol, "cuInit") == 0) {
        *address = (void *)cuInit;
    } else if (strcmp(symbol, "cuMemAlloc") == 0) {
        *address = (void *)cuMemAlloc_v2;
    }
    return *address == NULL ? 500 : 0;
}
