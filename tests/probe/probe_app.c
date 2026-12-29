/* A small Driver API program. It does not know whether the probe is present. */
#include <dirent.h>
#include <dlfcn.h>
#include <pthread.h>
#include <stddef.h>
#include <stdint.h>
#include <stdio.h>
#include <string.h>

typedef int (*init_fn)(unsigned int);
typedef int (*int_out_fn)(int *);
typedef int (*device_fn)(int *, int);
typedef int (*text_fn)(char *, int, int);
typedef int (*attribute_fn)(int *, int, int);
typedef int (*uuid_fn)(char *, int);
typedef int (*module_fn)(void **, const void *);
typedef int (*module_ex_fn)(void **, const void *, unsigned int, int *, void **);
typedef int (*proc_fn)(const char *, void **, int, uint64_t);

static void *library;

static void *must_find(const char *name) {
    void *address = dlsym(library, name);
    if (address == NULL) {
        (void)printf("%s: missing\n", name);
    }
    return address;
}

static int discover(void) {
    const init_fn init = (init_fn)must_find("cuInit");
    const int_out_fn version_of = (int_out_fn)must_find("cuDriverGetVersion");
    const int_out_fn count_of = (int_out_fn)must_find("cuDeviceGetCount");
    const device_fn get = (device_fn)must_find("cuDeviceGet");
    const text_fn name_of = (text_fn)must_find("cuDeviceGetName");
    const attribute_fn attribute_of = (attribute_fn)must_find("cuDeviceGetAttribute");
    const uuid_fn uuid_of = (uuid_fn)must_find("cuDeviceGetUuid");
    const text_fn bus_of = (text_fn)must_find("cuDeviceGetPCIBusId");
    const module_fn load = (module_fn)must_find("cuModuleLoadData");
    const module_ex_fn load_ex = (module_ex_fn)must_find("cuModuleLoadDataEx");
    if (!init || !version_of || !count_of || !get || !name_of || !attribute_of || !uuid_of ||
        !bus_of || !load || !load_ex) {
        return 1;
    }
    int version = 0;
    int count = 0;
    const int started = init(0);
    (void)printf("init %d, bad flags %d\n", started, init(1));
    const int version_result = version_of(&version);
    (void)printf("version %d %d\n", version_result, version);
    const int count_result = count_of(&count);
    (void)printf("count %d %d\n", count_result, count);
    for (int i = 0; i <= count; ++i) {
        int device = -1;
        const int found = get(&device, i);
        (void)printf("device %d: %d %d\n", i, found, device);
        if (found != 0) {
            continue;
        }
        char name[64] = "";
        char bus[32] = "";
        char uuid[16] = {0};
        int major = 0;
        int minor = 0;
        const int named = name_of(name, (int)sizeof name, device);
        const int placed = bus_of(bus, (int)sizeof bus, device);
        const int identified = uuid_of(uuid, device);
        const int measured = attribute_of(&major, 75, device) + attribute_of(&minor, 76, device);
        (void)printf("  %d %s, %d %s, %d %.16s, %d %d.%d\n", named, name, placed, bus, identified,
                     uuid, measured, major, minor);
    }
    void *module = NULL;
    (void)printf("module %d", load(&module, ".version 7.4 SECRETKERNEL"));
    (void)printf(" %d\n", load_ex(&module,
                                  "\x7f"
                                  "ELF",
                                  0u, NULL, NULL));
    return 0;
}

static void *worker(void *unused) {
    (void)unused;
    const init_fn init = (init_fn)dlsym(library, "cuInit");
    const device_fn get = (device_fn)dlsym(library, "cuDeviceGet");
    static char failed;
    int failures = 0;
    for (int i = 0; i < 200; ++i) {
        int device = -1;
        failures += init(0) != 0 || get(&device, 1) != 0 || device != 1;
    }
    return failures == 0 ? NULL : &failed;
}

static int threads(void) {
    pthread_t running[8];
    for (size_t i = 0; i < 8; ++i) {
        if (pthread_create(&running[i], NULL, worker, NULL) != 0) {
            return 1;
        }
    }
    int failed = 0;
    for (size_t i = 0; i < 8; ++i) {
        void *failures = NULL;
        (void)pthread_join(running[i], &failures);
        failed |= failures != NULL;
    }
    return failed;
}

static int open_files(void) {
    DIR *directory = opendir("/proc/self/fd");
    int count = 0;
    if (directory == NULL) {
        return -1;
    }
    while (readdir(directory) != NULL) {
        ++count;
    }
    (void)closedir(directory);
    return count;
}

/* Loading and unloading the library again and again must not leak files. */
static int reload(const char *path) {
    int before = 0;
    for (int i = 0; i < 50; ++i) {
        void *handle = dlopen(path, RTLD_NOW | RTLD_LOCAL);
        if (handle == NULL) {
            return 1;
        }
        const init_fn init = (init_fn)dlsym(handle, "cuInit");
        if (init == NULL || init(0) != 0) {
            return 1;
        }
        (void)dlclose(handle);
        if (i == 0) {
            before = open_files();
        }
    }
    return before > 0 && open_files() == before ? 0 : 1;
}

/* Only supported functions may be handed out by name. */
static int lookup(void) {
    const proc_fn find = (proc_fn)must_find("cuGetProcAddress");
    void *init = NULL;
    void *allocate = (void *)find;
    if (find == NULL || find("cuInit", &init, 11040, 0) != 0 || init != dlsym(library, "cuInit")) {
        return 1;
    }
    if (find("cuMemAlloc", &allocate, 11040, 0) != 500 || allocate != NULL) {
        return 1;
    }
    const uuid_fn missing = (uuid_fn)must_find("cuDeviceGetUuid_v2");
    char uuid[16];
    if (missing == NULL || missing(uuid, 0) != 302) {
        return 1;
    }
    return dlsym(library, "cuMemAlloc_v2") == NULL ? 0 : 1;
}

int main(int argc, char **argv) {
    const char *mode = argc > 1 ? argv[1] : "discover";
    if (strcmp(mode, "reload") == 0) {
        return reload("libcuda.so.1");
    }
    library = dlopen("libcuda.so.1", RTLD_NOW | RTLD_GLOBAL);
    if (library == NULL) {
        (void)fputs(dlerror(), stderr);
        return 2;
    }
    if (strcmp(mode, "threads") == 0) {
        return threads();
    }
    if (strcmp(mode, "lookup") == 0) {
        return lookup();
    }
    if (strcmp(mode, "init") == 0) {
        const init_fn init = (init_fn)must_find("cuInit");
        (void)printf("%d\n", init == NULL ? -1 : init(0));
        return 0;
    }
    return discover();
}
