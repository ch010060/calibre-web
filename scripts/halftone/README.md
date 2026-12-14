# Comic reader descreening

The optional WebAssembly kernel mirrors `cps/static/js/kthoom-halftone.js`.
The server serves the checked-in binary as a static asset. Running the reader
requires no compiler, WASI runtime, shared memory, or Rust code.

## Rebuild

Use Python 3.7+, Clang with the wasm32 target and SIMD intrinsic headers, and
`wasm-ld`. The build finds the linker on PATH or in the rustup host toolchain.
Set `CLANG` and `WASM_LD` to override the executable paths. The checked-in
module was built with Apple Clang 21.0.0 (clang-2100.4.1.1) and LLD 23.1.5.

From the repository root, verify the module without changing it.

```sh
python scripts/halftone/build.py --check
python -m unittest discover -s test -p test_halftone_wasm.py
```

To publish a kernel change, run `python scripts/halftone/build.py`. Verify
the rebuilt module against the JavaScript implementation, including tiled
rendering, then update the SHA-256 in `test/test_halftone_wasm.py` and the
first eight digits in the render worker's module URL. Finally,
repeat the checks. Different compiler versions may change the binary.
Standard SIMD and bulk memory are used. Relaxed SIMD is forbidden.

## Worker contract

The module exports `memory`, `__heap_base` and
`screen(address, width, height, first, last, blend)`. It has no imports.
Before copying the input, grow memory from `address = __heap_base.value`
to hold the following number of bytes.

```text
5 * width * height + 2 * (floor(width / 16) + 2) * (floor(height / 16) + 2)
```

The first four bytes per pixel are interleaved RGBA8. The rest contains
original green samples and two padded tile grids. Each invocation processes
at most 16,777,216 pixels. `first` is a nonnegative multiple of 16 and
`last` is exclusive. Tile starts within this range select whole tiles.
Only the selected tiles change. The worker copies back after success and
uses the original input for JavaScript fallback. A zero blend selects
the legacy fixed weight. Otherwise pass the JS-computed blend from 136
through 232. The result is the number of filtered tiles, or −1 for invalid
parameters or insufficient memory. Fall back to JavaScript on failure.
