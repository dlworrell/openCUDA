// Tests one CUDA Graph feature on one GPU and prints one line of JSON.
//
// Research tool for issue #27. Each feature runs the same work twice: with
// ordinary stream calls, and as a graph. Run it through run_graph_probe.py,
// which gives every feature its own process.

#include <cuda_runtime.h>

#include <cstdio>
#include <cstdlib>
#include <cstring>
#include <string>
#include <vector>

namespace {

constexpr int kCount = 4096;
constexpr std::size_t kBytes = kCount * sizeof(unsigned int);

// Multiplying before adding makes the result depend on the order of the steps.
__global__ void step_kernel(unsigned int *data, int count, unsigned int add) {
    const int index = static_cast<int>(blockIdx.x * blockDim.x + threadIdx.x);
    if (index < count) {
        data[index] = data[index] * 3u + add + static_cast<unsigned int>(index);
    }
}

struct Failure {
    const char *stage;
    cudaError_t code;
};

void check(cudaError_t code, const char *stage) {
    if (code != cudaSuccess) {
        throw Failure{stage, code};
    }
}

using Values = std::vector<unsigned int>;

struct Outcome {
    Values expected;
    Values actual;
};

struct DeviceBuffer {
    unsigned int *data = nullptr;
    explicit DeviceBuffer(unsigned int fill = 1u) {
        check(cudaMalloc(&data, kBytes), "setup: cudaMalloc");
        const Values start(kCount, fill);
        check(cudaMemcpy(data, start.data(), kBytes, cudaMemcpyHostToDevice), "setup: cudaMemcpy");
    }
    ~DeviceBuffer() { (void)cudaFree(data); }
    DeviceBuffer(const DeviceBuffer &) = delete;
    DeviceBuffer &operator=(const DeviceBuffer &) = delete;
    Values read() const {
        Values out(kCount);
        check(cudaMemcpy(out.data(), data, kBytes, cudaMemcpyDeviceToHost), "read: cudaMemcpy");
        return out;
    }
};

struct PinnedBuffer {
    unsigned int *data = nullptr;
    explicit PinnedBuffer(unsigned int first) {
        check(cudaMallocHost(&data, kBytes), "setup: cudaMallocHost");
        for (int i = 0; i < kCount; ++i) {
            data[i] = first + static_cast<unsigned int>(i);
        }
    }
    ~PinnedBuffer() { (void)cudaFreeHost(data); }
    PinnedBuffer(const PinnedBuffer &) = delete;
    PinnedBuffer &operator=(const PinnedBuffer &) = delete;
    Values read() const { return Values(data, data + kCount); }
};

struct Stream {
    cudaStream_t handle = nullptr;
    Stream() { check(cudaStreamCreate(&handle), "setup: cudaStreamCreate"); }
    ~Stream() { (void)cudaStreamDestroy(handle); }
    Stream(const Stream &) = delete;
    Stream &operator=(const Stream &) = delete;
    void wait() const { check(cudaStreamSynchronize(handle), "cudaStreamSynchronize"); }
    // For ordinary work only, so a failure is not counted against graphs.
    void wait_for_reference() const {
        check(cudaStreamSynchronize(handle), "reference: cudaStreamSynchronize");
    }
    void step(unsigned int *data, unsigned int add,
              const char *stage = "stream kernel launch") const {
        step_kernel<<<kCount / 128, 128, 0, handle>>>(data, kCount, add);
        check(cudaGetLastError(), stage);
    }
};

struct Event {
    cudaEvent_t handle = nullptr;
    Event() { check(cudaEventCreate(&handle), "setup: cudaEventCreate"); }
    ~Event() { (void)cudaEventDestroy(handle); }
    Event(const Event &) = delete;
    Event &operator=(const Event &) = delete;
};

// Holds the arguments for a kernel node. They must outlive the call only.
struct KernelNode {
    unsigned int *data;
    int count = kCount;
    unsigned int add;
    void *arguments[3];
    cudaKernelNodeParams params{};
    KernelNode(unsigned int *target, unsigned int value) : data(target), add(value) {
        arguments[0] = &data;
        arguments[1] = &count;
        arguments[2] = &add;
        params.func = reinterpret_cast<void *>(step_kernel);
        params.gridDim = dim3(kCount / 128);
        params.blockDim = dim3(128);
        params.kernelParams = arguments;
    }
    KernelNode(const KernelNode &) = delete;
    KernelNode &operator=(const KernelNode &) = delete;
};

struct Graph {
    cudaGraph_t handle = nullptr;
    cudaGraphExec_t exec = nullptr;
    Graph() { check(cudaGraphCreate(&handle, 0), "cudaGraphCreate"); }
    ~Graph() {
        if (exec != nullptr) {
            (void)cudaGraphExecDestroy(exec);
        }
        (void)cudaGraphDestroy(handle);
    }
    Graph(const Graph &) = delete;
    Graph &operator=(const Graph &) = delete;

    cudaGraphNode_t kernel(unsigned int *data, unsigned int add,
                           const std::vector<cudaGraphNode_t> &after = {}) {
        cudaGraphNode_t node = nullptr;
        KernelNode kernel_node(data, add);
        check(
            cudaGraphAddKernelNode(&node, handle, after.data(), after.size(), &kernel_node.params),
            "cudaGraphAddKernelNode");
        return node;
    }
    cudaGraphNode_t copy(void *to, const void *from, cudaMemcpyKind kind,
                         const std::vector<cudaGraphNode_t> &after = {}) {
        cudaGraphNode_t node = nullptr;
        cudaMemcpy3DParms params{};
        params.srcPtr = make_cudaPitchedPtr(const_cast<void *>(from), kBytes, kBytes, 1);
        params.dstPtr = make_cudaPitchedPtr(to, kBytes, kBytes, 1);
        params.extent = make_cudaExtent(kBytes, 1, 1);
        params.kind = kind;
        check(cudaGraphAddMemcpyNode(&node, handle, after.data(), after.size(), &params),
              "cudaGraphAddMemcpyNode");
        return node;
    }
    void instantiate() {
        check(cudaGraphInstantiate(&exec, handle, nullptr, nullptr, 0), "cudaGraphInstantiate");
    }
    void launch(const Stream &stream) {
        check(cudaGraphLaunch(exec, stream.handle), "cudaGraphLaunch");
    }
    void run(const Stream &stream) {
        instantiate();
        launch(stream);
        stream.wait();
    }
};

Outcome lifecycle(int repeat) {
    for (int i = 0; i < repeat; ++i) {
        cudaGraph_t graph = nullptr;
        check(cudaGraphCreate(&graph, 0), "cudaGraphCreate");
        check(cudaGraphDestroy(graph), "cudaGraphDestroy");
    }
    return {};
}

Outcome kernel_node(int) {
    const Stream stream;
    const DeviceBuffer reference;
    const DeviceBuffer target;
    stream.step(reference.data, 5u);
    stream.wait_for_reference();
    Graph graph;
    graph.kernel(target.data, 5u);
    graph.run(stream);
    return {reference.read(), target.read()};
}

Outcome dependencies(int) {
    const Stream stream;
    const DeviceBuffer reference;
    const DeviceBuffer target;
    for (unsigned int add = 1; add <= 4; ++add) {
        stream.step(reference.data, add);
    }
    stream.wait_for_reference();
    Graph graph;
    // Added out of order, so only the edges can give the right result.
    const cudaGraphNode_t fourth = graph.kernel(target.data, 4u);
    const cudaGraphNode_t second = graph.kernel(target.data, 2u);
    const cudaGraphNode_t third = graph.kernel(target.data, 3u);
    const cudaGraphNode_t first = graph.kernel(target.data, 1u);
    const cudaGraphNode_t from[] = {first, second, third};
    const cudaGraphNode_t to[] = {second, third, fourth};
    check(cudaGraphAddDependencies(graph.handle, from, to, 3), "cudaGraphAddDependencies");
    std::size_t edges = 0;
    check(cudaGraphGetEdges(graph.handle, nullptr, nullptr, &edges), "cudaGraphGetEdges");
    if (edges != 3) {
        throw Failure{"cudaGraphGetEdges: wrong count", cudaErrorUnknown};
    }
    graph.run(stream);
    return {reference.read(), target.read()};
}

Outcome copy_to_device(int) {
    const Stream stream;
    const PinnedBuffer source(7u);
    const DeviceBuffer target;
    Graph graph;
    graph.copy(target.data, source.data, cudaMemcpyHostToDevice);
    graph.run(stream);
    return {source.read(), target.read()};
}

Outcome copy_to_host(int) {
    const Stream stream;
    const DeviceBuffer source(9u);
    const PinnedBuffer target(0u);
    Graph graph;
    graph.copy(target.data, source.data, cudaMemcpyDeviceToHost);
    graph.run(stream);
    return {source.read(), target.read()};
}

Outcome copy_on_device(int) {
    const Stream stream;
    const DeviceBuffer source(9u);
    const DeviceBuffer target;
    Graph graph;
    graph.copy(target.data, source.data, cudaMemcpyDeviceToDevice);
    graph.run(stream);
    return {source.read(), target.read()};
}

Outcome memset_node(int) {
    const Stream stream;
    const DeviceBuffer target;
    Graph graph;
    cudaMemsetParams params{};
    params.dst = target.data;
    params.value = 0x5a5a5a5au;
    params.elementSize = sizeof(unsigned int);
    params.width = kCount;
    params.height = 1;
    cudaGraphNode_t node = nullptr;
    check(cudaGraphAddMemsetNode(&node, graph.handle, nullptr, 0, &params),
          "cudaGraphAddMemsetNode");
    graph.run(stream);
    return {Values(kCount, 0x5a5a5a5au), target.read()};
}

void CUDART_CB add_one(void *data) {
    auto *values = static_cast<unsigned int *>(data);
    for (int i = 0; i < kCount; ++i) {
        ++values[i];
    }
}

Outcome host_node(int) {
    const Stream stream;
    const DeviceBuffer source(9u);
    const PinnedBuffer target(0u);
    Graph graph;
    const cudaGraphNode_t copied = graph.copy(target.data, source.data, cudaMemcpyDeviceToHost);
    cudaHostNodeParams params{};
    params.fn = add_one;
    params.userData = target.data;
    cudaGraphNode_t node = nullptr;
    check(cudaGraphAddHostNode(&node, graph.handle, &copied, 1, &params), "cudaGraphAddHostNode");
    graph.run(stream);
    return {Values(kCount, 10u), target.read()};
}

Outcome repeated_launch(int repeat) {
    const Stream stream;
    const DeviceBuffer reference;
    const DeviceBuffer target;
    for (int i = 0; i < repeat; ++i) {
        stream.step(reference.data, 1u);
        stream.step(reference.data, 2u);
    }
    stream.wait_for_reference();
    Graph graph;
    const cudaGraphNode_t first = graph.kernel(target.data, 1u);
    graph.kernel(target.data, 2u, {first});
    graph.instantiate();
    for (int i = 0; i < repeat; ++i) {
        graph.launch(stream);
    }
    stream.wait();
    return {reference.read(), target.read()};
}

Outcome stream_capture(int repeat) {
    const Stream stream;
    const DeviceBuffer reference;
    const DeviceBuffer target;
    for (int i = 0; i < repeat; ++i) {
        stream.step(reference.data, 1u);
        stream.step(reference.data, 2u);
    }
    stream.wait_for_reference();
    check(cudaStreamBeginCapture(stream.handle, cudaStreamCaptureModeGlobal),
          "cudaStreamBeginCapture");
    stream.step(target.data, 1u, "captured kernel launch");
    stream.step(target.data, 2u, "captured kernel launch");
    cudaGraph_t captured = nullptr;
    check(cudaStreamEndCapture(stream.handle, &captured), "cudaStreamEndCapture");
    cudaGraphExec_t exec = nullptr;
    check(cudaGraphInstantiate(&exec, captured, nullptr, nullptr, 0), "cudaGraphInstantiate");
    for (int i = 0; i < repeat; ++i) {
        check(cudaGraphLaunch(exec, stream.handle), "cudaGraphLaunch");
    }
    stream.wait();
    check(cudaGraphExecDestroy(exec), "cudaGraphExecDestroy");
    check(cudaGraphDestroy(captured), "cudaGraphDestroy");
    return {reference.read(), target.read()};
}

// One stream launches the graph. Another waits for it through an event.
Outcome events_around_launch(int repeat) {
    const Stream first;
    const Stream second;
    const Event before;
    const Event after;
    const DeviceBuffer reference;
    const DeviceBuffer target;
    for (int i = 0; i < repeat; ++i) {
        first.step(reference.data, 1u);
        first.step(reference.data, 2u);
        first.step(reference.data, 3u);
    }
    first.wait_for_reference();
    Graph graph;
    graph.kernel(target.data, 2u);
    graph.instantiate();
    for (int i = 0; i < repeat; ++i) {
        second.step(target.data, 1u);
        check(cudaEventRecord(before.handle, second.handle), "cudaEventRecord");
        check(cudaStreamWaitEvent(first.handle, before.handle, 0), "cudaStreamWaitEvent");
        graph.launch(first);
        check(cudaEventRecord(after.handle, first.handle), "cudaEventRecord");
        check(cudaStreamWaitEvent(second.handle, after.handle, 0), "cudaStreamWaitEvent");
        second.step(target.data, 3u);
    }
    second.wait();
    return {reference.read(), target.read()};
}

Outcome child_graph(int) {
    const Stream stream;
    const DeviceBuffer reference;
    const DeviceBuffer target;
    stream.step(reference.data, 1u);
    stream.step(reference.data, 2u);
    stream.wait_for_reference();
    Graph child;
    child.kernel(target.data, 1u);
    Graph parent;
    cudaGraphNode_t node = nullptr;
    check(cudaGraphAddChildGraphNode(&node, parent.handle, nullptr, 0, child.handle),
          "cudaGraphAddChildGraphNode");
    parent.kernel(target.data, 2u, {node});
    parent.run(stream);
    return {reference.read(), target.read()};
}

Outcome change_kernel_arguments(int) {
    const Stream stream;
    const DeviceBuffer reference;
    const DeviceBuffer target;
    stream.step(reference.data, 1u);
    stream.step(reference.data, 8u);
    stream.wait_for_reference();
    Graph graph;
    const cudaGraphNode_t node = graph.kernel(target.data, 1u);
    graph.instantiate();
    graph.launch(stream);
    const KernelNode changed(target.data, 8u);
    check(cudaGraphExecKernelNodeSetParams(graph.exec, node, &changed.params),
          "cudaGraphExecKernelNodeSetParams");
    graph.launch(stream);
    stream.wait();
    return {reference.read(), target.read()};
}

#if CUDART_VERSION >= 11010
Outcome event_nodes(int) {
    const Stream stream;
    const Event event;
    const DeviceBuffer reference;
    const DeviceBuffer target;
    stream.step(reference.data, 1u);
    stream.step(reference.data, 2u);
    stream.wait_for_reference();
    Graph graph;
    const cudaGraphNode_t first = graph.kernel(target.data, 1u);
    cudaGraphNode_t record = nullptr;
    check(cudaGraphAddEventRecordNode(&record, graph.handle, &first, 1, event.handle),
          "cudaGraphAddEventRecordNode");
    graph.instantiate();
    graph.launch(stream);
    Graph follower;
    cudaGraphNode_t wait = nullptr;
    check(cudaGraphAddEventWaitNode(&wait, follower.handle, nullptr, 0, event.handle),
          "cudaGraphAddEventWaitNode");
    follower.kernel(target.data, 2u, {wait});
    const Stream other;
    follower.run(other);
    stream.wait();
    return {reference.read(), target.read()};
}
#endif

#if CUDART_VERSION >= 11040
Outcome memory_nodes(int) {
    const Stream stream;
    const PinnedBuffer source(3u);
    const PinnedBuffer target(0u);
    Graph graph;
    int device = 0;
    check(cudaGetDevice(&device), "setup: cudaGetDevice");
    cudaMemAllocNodeParams params{};
    params.poolProps.allocType = cudaMemAllocationTypePinned;
    params.poolProps.location.type = cudaMemLocationTypeDevice;
    params.poolProps.location.id = device;
    params.bytesize = kBytes;
    cudaGraphNode_t allocated = nullptr;
    check(cudaGraphAddMemAllocNode(&allocated, graph.handle, nullptr, 0, &params),
          "cudaGraphAddMemAllocNode");
    const cudaGraphNode_t in =
        graph.copy(params.dptr, source.data, cudaMemcpyHostToDevice, {allocated});
    const cudaGraphNode_t out = graph.copy(target.data, params.dptr, cudaMemcpyDeviceToHost, {in});
    cudaGraphNode_t freed = nullptr;
    check(cudaGraphAddMemFreeNode(&freed, graph.handle, &out, 1, params.dptr),
          "cudaGraphAddMemFreeNode");
    graph.run(stream);
    return {source.read(), target.read()};
}
#endif

// Each GPU gets its own buffer, graph and stream. Nothing is shared.
Outcome one_graph_per_device(int repeat) {
    int count = 0;
    check(cudaGetDeviceCount(&count), "setup: cudaGetDeviceCount");
    Outcome all;
    for (int device = 0; device < count; ++device) {
        check(cudaSetDevice(device), "setup: cudaSetDevice");
        const Outcome one = repeated_launch(repeat);
        all.expected.insert(all.expected.end(), one.expected.begin(), one.expected.end());
        all.actual.insert(all.actual.end(), one.actual.begin(), one.actual.end());
    }
    return all;
}

struct Feature {
    const char *name;
    Outcome (*run)(int);
};

const Feature kFeatures[] = {
    {"lifecycle", lifecycle},
    {"kernel_node", kernel_node},
    {"dependencies", dependencies},
    {"copy_to_device", copy_to_device},
    {"copy_to_host", copy_to_host},
    {"copy_on_device", copy_on_device},
    {"memset_node", memset_node},
    {"host_node", host_node},
    {"repeated_launch", repeated_launch},
    {"stream_capture", stream_capture},
    {"events_around_launch", events_around_launch},
    {"child_graph", child_graph},
    {"change_kernel_arguments", change_kernel_arguments},
#if CUDART_VERSION >= 11010
    {"event_nodes", event_nodes},
#else
    {"event_nodes", nullptr},
#endif
#if CUDART_VERSION >= 11040
    {"memory_nodes", memory_nodes},
#else
    {"memory_nodes", nullptr},
#endif
    {"one_graph_per_device", one_graph_per_device},
};

int print_device(int device) {
    int runtime = 0;
    int driver = 0;
    cudaDeviceProp properties{};
    cudaError_t code = cudaRuntimeGetVersion(&runtime);
    if (code == cudaSuccess) {
        code = cudaDriverGetVersion(&driver);
    }
    if (code == cudaSuccess) {
        code = cudaGetDeviceProperties(&properties, device);
    }
    if (code != cudaSuccess) {
        (void)printf("{\"error\":\"%s\",\"code\":%d}\n", cudaGetErrorName(code), code);
        return 1;
    }
    (void)printf("{\"toolkit\":%d,\"runtime\":%d,\"driver\":%d,\"device_name\":\"%s\","
                 "\"compute_capability\":\"%d.%d\"}\n",
                 CUDART_VERSION, runtime, driver, properties.name, properties.major,
                 properties.minor);
    return 0;
}

} // namespace

int main(int argc, char **argv) {
    if (argc == 2 && std::strcmp(argv[1], "list") == 0) {
        for (const Feature &feature : kFeatures) {
            (void)std::puts(feature.name);
        }
        return 0;
    }
    if (argc == 3 && std::strcmp(argv[1], "device") == 0) {
        return print_device(std::atoi(argv[2]));
    }
    if (argc != 4) {
        (void)std::fputs("usage: graph_probe list | device N | FEATURE N REPEAT\n", stderr);
        return 2;
    }
    const int repeat = std::atoi(argv[3]);
    if (repeat < 1) {
        (void)std::fputs("graph_probe: REPEAT must be at least 1\n", stderr);
        return 2;
    }
    for (const Feature &feature : kFeatures) {
        if (std::strcmp(argv[1], feature.name) != 0) {
            continue;
        }
        if (feature.run == nullptr) {
            (void)printf("{\"outcome\":\"unavailable\"}\n");
            return 0;
        }
        try {
            check(cudaSetDevice(std::atoi(argv[2])), "setup: cudaSetDevice");
            const Outcome outcome = feature.run(repeat);
            check(cudaDeviceSynchronize(), "cudaDeviceSynchronize");
            (void)printf("{\"outcome\":\"%s\"}\n",
                         outcome.expected == outcome.actual ? "correct" : "incorrect");
        } catch (const Failure &failure) {
            (void)printf("{\"outcome\":\"error\",\"stage\":\"%s\",\"code\":%d,\"name\":\"%s\"}\n",
                         failure.stage, failure.code, cudaGetErrorName(failure.code));
        }
        return 0;
    }
    (void)std::fputs("graph_probe: unknown feature\n", stderr);
    return 2;
}
