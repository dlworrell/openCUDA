// Source of python/tests/fixtures/ptx/nvcc-11.4-spaces.ptx.txt. It mixes proven
// and run-time-chosen address spaces so the analysis is tested on real output.
__global__ void spaces(int *output, const int *input, int count) {
    __shared__ int scratch[4];
    int stack[4];
    const int lane = threadIdx.x & 3;
    scratch[lane] = input[lane];
    __syncthreads();
    stack[lane] = scratch[(lane + 1) & 3] + count;
    const int *chosen = (count & 1) ? &scratch[lane] : &input[lane];
    if (count > 2) {
        chosen = &stack[lane];
    }
    output[lane] = *chosen;
}
