# Aerolite Design Notes

## Goal and two-engine architecture

Aerolite 0.4 provides complete Lua 5.3.6 compatibility (including C extension modules on dynamic targets), the standalone Lua 5.3.6 host tools/embeddable SDK, and a performance-oriented native compiler behind one CLI:

- **Fast AOT engine (`--mode fast`)** targets numeric/algorithmic Lua workloads where ahead-of-time specialization can beat LuaJIT's trace JIT. It is a whole-program compiler (Python front end → C++17) rather than a bytecode VM, specializing on inferred types, table shapes, call graph, and loop structure. Its supported subset and trade-offs are documented in `COMPATIBILITY.md`.
- **Standard engine (`--mode standard`)** compiles unmodified official Lua 5.3.6 source (`vendor/lua-5.3.6/`) into every executable together with the embedded user script. `compiler/stdgen.py` generates a small C++ wrapper (create state → `luaL_openlibs` → install `arg` → `luaL_loadbufferx` → `lua_pcall`). This supplies the complete language and standard library, real GC, coroutines, patterns, modules, debug library, and reference error behavior. On dynamic Linux targets the wrapper is linked with `-Wl,-E` so `require`/`package.loadlib` C modules resolve `lua_*`/`luaL_*` from the host executable; macOS Mach-O executables export global symbols by default. On Windows the Lua C objects are compiled with `-DLUA_BUILD_AS_DLL` into a cached `lua53.dll` plus `lua53.lib`; the wrapper links against the import library and `aero build` copies both next to the output executable, giving third-party Lua 5.3 modules the standard `lua53.dll` ABI.
- **`auto` mode (default)** tries the fast front end and compatibility scan (`stdgen.fast_mode_compatible`) first; if the program fails fast compilation or references a global/library path outside the fast subset, it builds with the standard engine instead. `aero build -v` reports which path was taken and why.

The rest of this document describes the fast AOT engine and runtime; the standard path simply links `vendor/lua-5.3.6/src` C objects (cached under `.build_cache/lua53/<compiler-target>/`) and the generated wrapper.

## 0.4 host tooling additions

- `compiler/cli.py` also builds and caches the official `lua.c` interpreter (`aero lua`: REPL, `-e/-l/-i`) and `luac.c` bytecode compiler (`aero luac`). On Windows `luac.exe` is linked statically (it needs internal symbols not exported by `lua53.dll`), while `lua.exe` uses `lua53.dll`.
- `aero build-module` compiles Lua 5.3 C extension modules against the vendored headers: ELF `.so`, Mach-O `.so` (`-dynamiclib -undefined dynamic_lookup`), or Windows `.dll` linked against generated `lua53.lib` with `lua53.dll`/`lua53.lib` copied beside it.
- `aero sdk -o DIR` installs headers and `liblua53` (`-fPIC` `.so`/`.dylib` + `.a` archive, or `lua53.dll`+`lua53.lib`) for embedding Lua 5.3.6 in C/C++ hosts. Prebuilt per-platform SDKs live in `dist/sdk/`.
- New prebuilt targets: dynamic `linux-aarch64-gnu` (verified under QEMU with C modules), `windows-aarch64`, `macos-aarch64`, `macos-x86_64`; the legacy static-musl `linux-aarch64` tree is retained for fully static fast binaries/`standard_demo`.

## Pipeline

```
Lua source
  → lexer.py      tokens (keywords, numbers incl. hex, strings/long strings, comments)
  → parser.py     AST (statements, expressions, table constructors, function literals)
  → resolver.py   lexical scopes, locals/globals, captured variables, FuncInfo list
  → typesys.py    fixed-point type/shape inference + expression typing
  → codegen.py    C++17 source with static functions, typed locals, runtime calls
  → g++/zig       native executable linked against runtime/runtime.hpp
```

### Type and shape inference (`typesys.py`)

- Lattice: `UNKNOWN`, `NIL`, `BOOL`, `INT`, `NUM`, `STR`, `TAB`, `DYN`, typed arrays `IARR`/`DARR`/`RARR`, records `REC(shape_id)`, `FUNC(func_id)`, `NATIVE(path)`, `MODULE(name)`.
- Locals start `UNKNOWN`; assignments, call arguments, return values and loop bounds propagate types until fixed point. `UNKNOWN` remaining after convergence is finalized to `DYN` (boxed `Value`), except empty table constructors where contextual representation is chosen in codegen.
- Tables with consistent string-key fields and consistent value types are assigned record shapes (`shapes: keys + field types`); shapes determine canonical slot order so record construction and access are direct. Empty/dense array literals can become typed arrays (`IArr` int64, `DArr` double, `RArr` Table*), enabling unboxed loops and raw pointers.
- Call sites for statically-known user functions record parameter/return constraints. Native builtins get return types and multi-return counts: `pcall/xpcall` `[BOOL,DYN]`, `select/unpack/string.byte` up to 16 dynamic values, `string.find` `[DYN,INT]`, `string.gsub` `[STR,INT]`, `math.modf` `[INT,NUM]`, `next` `[DYN,DYN]`.
- Unknown return types on dynamic/anonymous functions finalize to `DYN` rather than `NIL`, so dynamically typed function literals and metamethod closures return boxed `Value`s correctly.
- Recursive table indexing preserves element types (`t[i].field` on record arrays).

### Codegen (`codegen.py`)

Generated C++ uses static functions `fn<id>(Up<id>* up, params...)` and closure trampolines for first-class functions/upvalues. Key mechanisms:

- **Closures/upvalues:** captured locals live in arena-allocated `Value` cells; closures hold an `Up` struct with pointers to cells.
- **Numeric `for`:** integral bounds emit `int64_t` loop counters with direct branch loops; float loops emit `double`; generic iterations use runtime `IterState`.
- **Typed arrays and fast indexing:** `iarr_get/set`, `darr_get/set`, `rarr_get/set` with optional single-guard fast paths inside loops; `_collect_fast_arrays` discovers invariant array accesses; `iarr_swap` handles two-element swap statements with variable or constant indices.
- **Records and field caches:** records use `make_rec_<shape>` canonical slots; non-record tables use interned key IDs and `FieldCache`/`field_ref`. `field_get_val_meta` falls back to `__index` when a raw field is nil.
- **Lazy loop-invariant call hoisting:** pure calls in loop conditions/headers can be hoisted to the first iteration with a has-flag so zero-trip semantics are preserved.
- **Multi-return ABI:** static functions with a fixed multi-return count return a `Ret<id>` struct; functions that tail-return a variable-result call (`return select(...)`, `return unpack(...)`, dynamic calls) are detected by `_compute_dyn_ret` and return `ArgsVec`. Last-argument expansion into `ArgsVec` implements Lua's argument rule for varargs, builtins, and dynamic calls.
- **Floating point:** by default the CLI enables `-fassociative-math -fno-signed-zeros -fno-trapping-math`; `-ffp-contract=fast` is enabled only when the generated program has no floating-point comparisons (`// AERO_FP_CONTRACT_FAST` marker). `--strict-fp` disables associativity and uses contraction-off. A targeted peephole lowers `(x + x) + c` to `std::fma(x, 2.0, c)`, matching the inner complex multiply in mandelbrot while keeping the `Cr` computation strict.
- **Integer-only functions:** `_compute_float_funcs` performs fixed-point analysis over float-producing expressions and the static call graph (unknown/dynamic calls conservatively count as float). Non-float functions get `AERO_NO_VEC` (`__attribute__((optimize("no-tree-vectorize")))` on GCC) which avoids a GCC auto-vectorization slowdown in fannkuchredux without harming float kernels.
- **OpenMP parallel loops:** top-level numeric loops in `main` that pass `_parallel_for_body_ok` (read-only shared state, writes to new locals, allocation-free, only safe pure builtins, no control-flow escapes/dynamic calls) are emitted with `#pragma omp parallel for schedule(static)`. Each iteration captures `io.write`/print bytes into its own `std::string` via `thread_local t_capture`; buffers are flushed to stdout in iteration order. `lua_char(0..255)` is prewarmed before parallel execution. CLI adds `-fopenmp` when `// AERO_OPENMP` is present (unless `--no-openmp`).

## Runtime (`runtime/runtime.hpp`)

Header-only C++17. Main pieces:

- `Value` is a 16-byte tagged union (`nil/bool/int/num/str/tab/func`); booleans, int64 and double are distinct tags. Numbers stringify in a Lua-compatible minimal form (integral values without `.0`).
- `Table` stores a dense array (`arr`, `narr`), a shape/slot area for string-keyed fields (`shape`, `slots`, `nslots`), an optional hash map for other keys, and optional metatable pointer. Shape interning assigns globally unique key IDs (`lua_key_id`).
- Typed arrays `IArr`, `DArr`, `RArr` hold unboxed data with 1-based Lua indices and bounds checks at helper boundaries.
- Arena: 4 MiB zeroed blocks, bump allocation, no per-object free. `new_table`, `new_str`, `new_iarr`, `new_darr`, `new_rarr`, closures, upvalue cells all come from the arena.
- Conversions: `to_value` overloads for all internal C++ types; `conv` helpers in generated code convert between static and boxed forms. `coerce_num` allows numeric strings in arithmetic (`"10"+2`), matching Lua coercion rules.
- Builtins: registry of dynamic closures (`lua_builtin_closure`), fast static emission in codegen for hot math/string/io functions, and generic `call_builtin_vec` fallback for multi-result/vararg cases.
- Metatables: `get_bin_meta` resolves `__add/__sub/__mul/__div/__mod/__pow/__unm/__idiv/__eq/__lt/__le` (with reversed `__lt` fallback for `<=`); `table_get_meta` handles `__index` table/function chains; `__tostring` is consulted by `tostring`/print/io.write. `setmetatable` attaches metadata to boxed/record tables.
- Errors: `LuaError` thrown via `lua_error`; `main` catches it, flushes output, prints `aero: <message>` to stderr and exits non-zero. `pcall` catches `LuaError`/`std::exception` and returns `[false, message]`.

## Benchmark interpretation

- All five benchmark binaries are compiled once by `benchmarks/bench.py` with explicit `--mode fast` and native `-O3 -march=native` flags and timed as subprocesses (includes process startup). Medians over 5 measured runs after one warm-up are reported; stdout is compared byte-for-byte against LuaJIT.
- fannkuchredux (integer array permutation/search) benefits from unboxed int arrays, swap fast path, and `AERO_NO_VEC`.
- spectralnorm (floating matrix-vector products) benefits from typed double arrays and loop vectorization/reassociation; relatively short run time makes startup noise more visible.
- nbody benefits from record shapes, typed fields, and float inlining/vectorization.
- binarytrees benefits most from no-GC arena allocation and typed tree records.
- mandelbrot benefits from FMA peephole, reassociation without FP control-flow contraction, and OpenMP outer-loop parallelism (2 vCPUs); the x86-64 release binary in `dist/bin` was cross-built without OpenMP and is slower than the measured native OpenMP build.
