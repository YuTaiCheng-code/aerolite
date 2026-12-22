# Aerolite (`aero`)

Aerolite is a Lua 5.3 implementation with two execution engines behind one CLI:

1. **`standard` — complete, standard-compliant Lua 5.3.6.** Unmodified official Lua 5.3.6 source (`vendor/lua-5.3.6/`) is compiled into every generated executable together with the embedded user program. The complete language (coroutines, `goto`, full patterns, full metatables, real GC, weak tables, `__gc`) and full standard library (`string`, `table`, `math`, `io`, `os`, `coroutine`, `debug`, `utf8`, `package`/`require`, `load`/`loadfile`/`dofile`, `string.dump`/bytecode loading) are available.
2. **`fast` — Aerolite's native AOT compiler.** A Python front end (lexer, parser, resolver, shape/type inference) compiles Lua source to C++17, specializing numeric loops, records, typed arrays and closures. On five Computer Language Benchmarks Game workloads the native binaries are **2.11x–9.87x faster than LuaJIT 2.1** with byte-identical stdout. It supports the performance-oriented Lua 5.3 subset documented in [Compatibility](docs/COMPATIBILITY.md).

`auto` (default) tries the fast AOT path first and automatically switches to the embedded official Lua 5.3.6 engine when the source fails fast parsing or uses features outside the fast subset. Use `--mode standard` when strict Lua 5.3 semantics are required in every case (the fast path intentionally makes documented trade-offs such as arena allocation without GC and relaxed floating-point association).

> Status: **0.4.0** — complete Lua 5.3.6 standard mode + full standard library, auto fallback, native Lua 5.3 C extension modules (now with a built-in module compiler, dynamic aarch64 GNU/Linux, macOS and Windows ARM64 builds), standalone `lua`/`luac` CLIs and an embeddable Lua 5.3.6 SDK, plus the 0.1 native fast path. See [Compatibility](docs/COMPATIBILITY.md), [C extension modules](docs/C_MODULES.md) and [host tools/SDK](docs/HOST_TOOLS.md).

## Quick start

```bash
cd aerolite
./bin/aero version
./bin/aero run examples/hello.lua                        # auto (fast for this file)
./bin/aero run examples/hello.lua --std                  # strict Lua 5.3.6 standard mode
./bin/aero run examples/standard_demo.lua --std          # goto + coroutine + patterns + utf8 + pack
./bin/aero build script.lua -o script                    # auto: fast if supported, else standard
./bin/aero build script.lua -o script --mode standard    # force complete standard engine
./bin/aero build benchmarks/lua/nbody.lua -o nbody --mode fast
./bin/aero cpp examples/hello.lua | head                 # inspect fast-mode generated C++
./bin/aero infer benchmarks/lua/nbody.lua                # print inferred signatures
./bin/aero build-module mod.c -o mod.so                  # compile a Lua 5.3 C module
./bin/aero lua -e 'print(1+2)'                           # official Lua 5.3.6 CLI (-e/-l/-i/REPL)
./bin/aero lua                                            # interactive REPL
./bin/aero luac -o out.luac script.lua                   # bytecode compiler
./bin/aero sdk -o lua53-sdk                              # headers + liblua53 for embedding
```

Requirements for building from source: Python 3.9+, a C++17 compiler (`g++` or `zig c++`). The compiler driver is plain Python; generated executables are self-contained native binaries and do not need Python or a Lua installation at run time.

In `standard` mode the first build compiles the bundled Lua 5.3.6 C sources into `.build_cache/lua53/<compiler-target>/`; later builds reuse that cache, so generating an executable only compiles the small wrapper program and links the cached objects. Dynamically linked Linux/macOS standard-mode executables export the Lua C API so native Lua 5.3 C extension modules load through `require`/`package.loadlib`; on Windows, standard mode emits `lua53.dll` + `lua53.lib` next to the executable (see [C extension modules](docs/C_MODULES.md)).

## CLI

| Command | Purpose |
|---|---|
| `aero build FILE -o OUT` | AOT compile Lua to a native executable |
| `aero run FILE [args...]` | Compile to a temporary executable and run it |
| `aero cpp FILE` | Print fast-mode generated C++17 to stdout (or standard wrapper with `--mode standard`) |
| `aero infer FILE` | Print inferred function signatures and locals (fast front end) |
| `aero build-module FILE.c -o OUT` (alias `module`) | Compile a Lua 5.3 C extension module (`.so`/`.dll`); `--cc`, `--target` for cross builds; on Windows links/imports `lua53.lib` and copies `lua53.dll` + `lua53.lib` next to the module |
| `aero lua [args...]` | Build-cached official Lua 5.3.6 CLI: REPL, `-e`, `-l`, `-i`, scripts |
| `aero luac [args...]` | Build-cached official Lua 5.3.6 bytecode compiler |
| `aero sdk -o DIR` | Install Lua 5.3.6 headers + embeddable `liblua53` (`.so`/`.dylib` + `.a`, or `lua53.dll` + `lua53.lib` on Windows) |
| `aero version` | Print version |

Useful `build` / `run` options:

- `--mode auto` (default) — fast AOT when the program is inside the fast subset, otherwise embedded official Lua 5.3.6.
- `--mode standard` / `--std` — force the complete official Lua 5.3.6 engine and full standard library.
- `--mode fast` — force native AOT; fails if the program uses unsupported features.
- `--emit-cpp` — keep `<out>.aero.cpp` alongside the binary.
- `--no-native` — omit `-march=native` (portable x86-64 build).
- `--strict-fp` — disable associative floating-point reassociation and fast contraction in fast mode.
- `--O -O2` — choose optimization level (default `-O3`).
- `--cc zig --target aarch64-linux-musl` — cross-compile with a `zig c++` driver (`--target` uses Zig's `-target` syntax). Fast-mode cross builds should also pass `--no-openmp` because Zig does not ship the OpenMP runtime; standard mode never uses OpenMP.
- `--no-openmp` — disable OpenMP parallel loops in fast mode.
- `-v` — print which engine was selected and the commands executed.

Set `AERO_CC` to choose a default C++ compiler command.

## Complete Lua 5.3 standard mode

`--mode standard` compiles the user script into a C++ wrapper that creates a Lua state, opens all official libraries (`luaL_openlibs`), sets the global `arg` table, loads the embedded source via `luaL_loadbufferx(..., "t")` and calls `lua_pcall`. The executable embeds the Lua VM and libraries, so it is standalone.

- Source: official Lua 5.3.6 release tarball (`https://www.lua.org/ftp/lua-5.3.6.tar.gz`), unmodified under `vendor/lua-5.3.6/` with its MIT license.
- C extension modules: `require`, `package.loadlib`, `package.cpath` and `package.searchers` work with standard Lua 5.3 ABI modules on dynamic Linux (x86-64 and aarch64-gnu), macOS (x86-64/arm64) and Windows (x86-64/ARM64, via `lua53.dll`). Dynamic Linux/macOS executables export the full embedded Lua C API (Linux uses `-Wl,-E`; Mach-O executables export global symbols by default). Windows standard executables link against a generated `lua53.dll` (copied next to the `.exe`, together with `lua53.lib` for building modules) and expose the standard `lua53.dll` module ABI. `aero build-module` compiles modules directly; `aero sdk` installs headers and an embeddable runtime. Static musl aarch64 binaries still cannot `dlopen` (use the dynamic `linux-aarch64-gnu` prebuilt or target). Fast mode has no Lua C API; `auto` routes `require`/`package` programs to standard mode. See [docs/C_MODULES.md](docs/C_MODULES.md).
- Language: everything in the Lua 5.3 reference manual — integers/floats, metatables and all metamethods, closures/upvalues, varargs, tail calls, `goto`/labels, coroutines, full Lua pattern matching, `load`/`loadfile`/`dofile`, bytecode dump/load, GC, weak tables, `__gc` finalizers, full error messages and stack traces.
- Standard library: complete `basic`, `coroutine`, `table`, `io`, `os`, `string`, `math`, `utf8`, `debug` and `package` libraries, including `require` module loading via `package.path`/`package.cpath`, `string.pack`/`unpack`/`packsize`, `table.move`, `math.random`, `io.lines`, file seeking/reading, `os.date`/`os.time`/`os.rename`/`os.remove`/`os.tmpname`, `debug.getinfo`/`getlocal`/`getupvalue`/`traceback`, etc.
- `arg` convention for generated executables: `arg[0]` is the executable path, `arg[1..n]` are user arguments, and `arg.n = n` (same as fast mode; a standalone compiled script has no separate script path argument).
- Cross-compilation with Zig works for `x86_64-linux-gnu`, `aarch64-linux-gnu`, `aarch64-linux-musl`, `x86_64-windows-gnu`, `aarch64-windows-gnu`, `aarch64-macos` and `x86_64-macos` (fast-mode cross builds should pass `--no-openmp`; standard mode needs no OpenMP).

The official Lua test suite is bootstrapped by `tests` only on the official `lua` host; Aerolite's standard mode wraps the exact same unmodified sources. We ran the published Lua 5.3.4 test suite (the closest official suite for the 5.3 series) through a standard-mode executable: all 24 test files completed with `final OK !!!` (see `docs/official_suite.log`).

## Fast native AOT mode and performance

The fast engine is the original 0.1 AOT compiler, retained unchanged for performance workloads. Host: 2 logical vCPUs (AMD EPYC 9Y25 VM), GCC 11.4.0, LuaJIT 2.1 (`/tmp/LuaJIT/src/luajit`), 5 measured rounds after 1 warm-up; wall-clock process time, median. Full samples in [`benchmarks/results.json`](benchmarks/results.json); harness uses `--mode fast` explicitly.

| Benchmark | Arg | aero median (s) | LuaJIT median (s) | Speedup (median) | Speedup (min) | Output identical |
| fannkuchredux | 11 | 1.593630 | 3.356947 | **2.11x** | 2.08x | yes |
| spectralnorm | 1000 | 0.007917 | 0.045342 | **5.73x** | 6.01x | yes |
| nbody | 1000000 | 0.047981 | 0.103118 | **2.15x** | 2.15x | yes |
| binarytrees | 16 | 0.056024 | 0.552821 | **9.87x** | 9.86x | yes |
| mandelbrot | 1600 | 0.068051 | 0.148643 | **2.18x** | 2.19x | yes |

**Geometric-mean speedup: 3.54x.** Reproduce with:

```bash
python3 benchmarks/bench.py --rounds 5 --warmup 1
```

(The standard mode is an interpreter-backed engine like reference Lua and is not expected to beat LuaJIT; the ≥2x target applies to the fast AOT path, which the harness selects.)

What makes the fast path fast:

1. **Static types and table shapes.** Resolver/type inference assigns `int64_t`, `double`, `Str*`, `Table*`, and typed array/record representations (`IArr`, `DArr`, `RArr`) to locals, params, and return values.
2. **Whole-program AOT to C++17.** No bytecode dispatch, no interpreter loop, no JIT warm-up; all functions are static C++ and inlinable by the host compiler.
3. **Shape-specialized records and field caches**, with unboxed `int64_t`/`double` arrays and bounds guards.
4. **Bump-pointer arena allocator.** No GC in fast mode, removing allocation/GC overhead for short-lived benchmark workloads (standard mode uses Lua's real GC).
5. **Target-aware flags** (`-march=native -O3`, guarded associative FP, selective FMA peephole) and **selective integer codegen** (`AERO_NO_VEC` for integer-only functions).
6. **OpenMP output-parallel loops** for independent top-level numeric loops in `main` (mandelbrot's outer pixel loop uses this; ~1.9–2x on 2 vCPUs).

See [`docs/DESIGN.md`](docs/DESIGN.md) for architecture and [`docs/COMPATIBILITY.md`](docs/COMPATIBILITY.md) for feature boundaries and fast-mode deviations.

## Tests

```bash
python3 tests/run_tests.py
```

The regression suite (currently **22/22 passed**, log in `docs/test_run.log`) compares stdout and exit status with system Lua 5.3.6:

- 7 fast-subset programs in `tests/cases/*.lua` are checked in both `--mode fast` and `--mode standard`.
- 3 full-feature programs in `tests/cases_std/*.lua` are checked in both `auto` (fallback) and `standard`: `platform.lua` (goto, coroutines, patterns, `load`/`require`, pack/unpack, utf8, weak tables/`__gc`, full metamethods, io/os, debug), `stdlib.lua` (extended library coverage: `string.dump` bytecode, environment load, `string.pack` variants, `%q`, pattern table replacement, `math` extras, `io` read/seek/lines, `package.searchpath`, `debug.getlocal/getupvalue/traceback`, `xpcall` args, `next`, `coroutine.wrap` errors), and `auto_fallback.lua` (fast-parsable but stdlib-dependent, proving auto fallback).
- 1 native C module program (`tests/cases_cmodule/cmodule.lua`, built from `tests/cmodules/aero_testmod.c`) is checked in both `auto` and `standard` modes against system `lua5.3`, covering `require`, `package.loadlib`, C callbacks, userdata/metatables, `__gc`, errors and 64-bit integers.

## Repository layout

```
compiler/          Python front end + stdgen (standard-mode wrapper) + CLI
runtime/           Header-only C++17 fast-mode runtime
vendor/lua-5.3.6/  Unmodified official Lua 5.3.6 source (MIT), used by standard mode
benchmarks/        Benchmark sources, bench.py harness, RESULTS.md, results.json
tests/             Regression cases, standard-mode full-Lua cases, runner
examples/          Small example programs
bin/aero           Launcher script for the Python CLI
dist/bin/          Prebuilt multi-architecture executables (fast + standard + C module demos + lua/luac)
dist/sdk/          Headers + embeddable liblua53 per platform
dist/*.7z          Release archive
docs/              Design, compatibility, C module + host tools guides, official suite log, screenshots
```

## Screenshots

![Regression tests](docs/screenshots/tests.png)

![Benchmark results](docs/screenshots/benchmarks.png)

![Multi-architecture binaries](docs/screenshots/multiarch.png)

![Official Lua test suite in standard mode](docs/screenshots/official_suite.png)

![Native C extension module demo](docs/screenshots/cmodule.png)

![Host tools, REPL, luac and C modules](docs/screenshots/host_tools.png)

## Prebuilt binaries

`dist/bin/` ships prebuilt fast benchmarks/`hello` plus standard-mode demos, module builds, `aero-lua`/`aero-luac` and SDKs:

- `dist/bin/linux-x86_64/` — dynamic ELF x86-64: fast benchmarks, `hello`, `standard_demo`, `cmodule_demo`, `aero_testmod.so`, `aero-lua`, `aero-luac`
- `dist/bin/linux-aarch64/` — legacy static musl ELF aarch64 (fast benchmarks + static `standard_demo`; no `dlopen`)
- `dist/bin/linux-aarch64-gnu/` — dynamic glibc ELF aarch64 (C modules supported): `standard_demo`, `cmodule_demo`, `aero_testmod.so`, `aero-lua`, `aero-luac`; verified under `qemu-aarch64 -L /usr/aarch64-linux-gnu`
- `dist/bin/windows-x86_64/` — PE32+ x86-64: fast benchmarks, `hello.exe`, `standard_demo.exe`, `cmodule_demo.exe`, `aero_testmod.dll`, `aero-lua.exe`, `aero-luac.exe`, plus `lua53.dll`/`lua53.lib`
- `dist/bin/windows-aarch64/` — PE32+ ARM64: standard-mode tools, module and DLLs (`lua53.dll`, `aero_testmod.dll`, `aero-lua.exe`, `aero-luac.exe`); cross-built and structurally verified, not executed on physical ARM64 Windows
- `dist/bin/macos-aarch64/` and `dist/bin/macos-x86_64/` — Mach-O: `standard_demo`, `cmodule_demo`, `aero_testmod.so`, `aero-lua`, `aero-luac` (cross-built with Zig, export tables verified; not executed on macOS here)
- `dist/sdk/<platform>/` — headers + embeddable `liblua53` for each target (`include/`, `lib/liblua53.so|.dylib|.a` or `lua53.dll|lua53.lib`)

C-module compatibility is Lua 5.3 ABI only; Lua 5.1/5.4 and LuaJIT-only extensions/FFI remain out of scope (see docs/C_MODULES.md). Fast-mode binaries stay free of `lua_State`/C API and are performance-focused.

Cross builds use `zig c++` 0.17.1 via `aero build --cc zig --target ... --no-openmp` (fast) or `--mode standard` (no OpenMP needed); benchmark numbers above were measured with native `g++ -march=native` builds. Rebuild natively:

```bash
for b in fannkuchredux spectralnorm nbody binarytrees mandelbrot; do
  ./bin/aero build benchmarks/lua/$b.lua -o /tmp/$b --mode fast
done
./bin/aero build examples/standard_demo.lua -o /tmp/standard_demo --std
```

## License

Aerolite is MIT-licensed (see `LICENSE`). It bundles unmodified Lua 5.3.6 sources copyright Lua.org, PUC-Rio under the MIT license; the full Lua license text is in `vendor/lua-5.3.6/doc/readme.html` and `THIRD_PARTY.md`.
