# Aerolite (`aero`)

Aerolite is a research/AOT Lua implementation that compiles Lua source to C++17 and then to a standalone native executable. It combines a Python front end (lexer, recursive-descent parser, scope resolver, shape/type inference) with a generated C++17 program and a compact native runtime.

The primary goal is **performance**: on the five Computer Language Benchmarks Game workloads below, the generated x86-64 binaries are **2.11x–9.87x faster than LuaJIT 2.1** on the test host, with byte-identical stdout.

> Status: 0.1.0 — usable for the supported Lua 5.3 subset and benchmark/kernel workloads. It is not a complete drop-in replacement for LuaJIT yet; see [Compatibility](docs/COMPATIBILITY.md).

## Quick start

```bash
cd aerolite
./bin/aero version
./bin/aero run examples/hello.lua
./bin/aero build examples/hello.lua -o hello
./hello
./bin/aero cpp examples/hello.lua | head          # inspect generated C++
./bin/aero infer benchmarks/lua/nbody.lua        # print inferred signatures
```

Requirements for building from source: Python 3.9+, a C++17 compiler (`g++` or `zig c++`). The compiler driver is plain Python; generated executables are self-contained native binaries.

## CLI

| Command | Purpose |
|---|---|
| `aero build FILE -o OUT` | AOT compile Lua to a native executable |
| `aero run FILE [args...]` | Compile to a temporary executable and run it |
| `aero cpp FILE` | Print generated C++17 to stdout |
| `aero infer FILE` | Print inferred function signatures and locals |
| `aero version` | Print version |

Useful `build` options:

- `--emit-cpp` — keep `<out>.aero.cpp` alongside the binary.
- `--no-native` — omit `-march=native` (portable x86-64 build).
- `--strict-fp` — disable associative floating-point reassociation and fast contraction.
- `--O -O2` — choose optimization level (default `-O3`).
- `--cc zig --target aarch64-linux-musl` — cross-compile with a `zig c++` driver (`--target` uses Zig's `-target` syntax). Cross builds should also pass `--no-openmp` because Zig does not ship the OpenMP runtime.
- `--no-openmp` — disable OpenMP parallel loops, e.g. for cross builds.

Set `AERO_CC` to choose a default C++ compiler command.

## Performance

Host: 2 logical vCPUs (AMD EPYC 9Y25 VM), GCC 11.4.0, LuaJIT 2.1 (`/tmp/LuaJIT/src/luajit`), 5 measured rounds after 1 warm-up; wall-clock process time, median. Full samples and min/stddev are in [`benchmarks/results.json`](benchmarks/results.json).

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

The harness builds each benchmark with `aero`, checks byte-for-byte stdout against LuaJIT, and records median/min/stddev. Absolute numbers depend on CPU, compiler version, and process-time overhead (short benchmarks such as spectralnorm have higher relative noise).

## What makes it fast

1. **Static types and table shapes.** Resolver/type inference assigns `int64_t`, `double`, `Str*`, `Table*`, and typed array/record representations (`IArr`, `DArr`, `RArr`) to locals, params, and return values. Numeric loops and record fields lower to direct C++ operations.
2. **Whole-program AOT to C++17.** No bytecode dispatch, no interpreter loop, no JIT warm-up; all functions are static C++ and become inlinable by the host compiler.
3. **Shape-specialized records and field caches.** Record constructors share canonical slot layouts; field reads/writes use direct slots or cached shapes. Dense numeric arrays use unboxed `int64_t`/`double` storage with bounds guards.
4. **Bump-pointer arena allocator.** Generated programs allocate tables/strings/closures from 4 MiB zeroed blocks; there is no GC in 0.1. This removes allocation/GC overhead for short-lived benchmark workloads.
5. **Target-aware compiler flags.** `-march=native -O3` by default, `-fassociative-math` only where safe for the program, `-ffp-contract=fast` only for programs without floating-point comparisons, and a targeted FMA peephole for the complex-multiplication pattern in mandelbrot.
6. **Selective integer codegen.** Integer-only functions get `AERO_NO_VEC` (`optimize("no-tree-vectorize")` on GCC), which avoids a GCC vectorization regression in fannkuchredux without affecting floating-point kernels. Float reachability is computed through the static call graph.
7. **OpenMP output-parallel loops.** Independent top-level numeric loops in `main` that pass a conservative purity/safety analysis are emitted as parallel loops with per-iteration output capture and ordered flush. Mandelbrot's outer pixel loop is the motivating case (2 vCPUs; ~1.9–2x parallel speedup).

See [`docs/DESIGN.md`](docs/DESIGN.md) for the pipeline and codegen details.

## Tests

```bash
python3 tests/run_tests.py
```

The regression suite compiles every `tests/cases/*.lua` file to a native executable and compares stdout and exit status with system Lua 5.3. Current coverage (7 files): arithmetic/bitwise/coercions, control flow and loops, functions/closures/varargs/multiple returns, tables/table library, strings/string library, `pcall`/`error`/`assert`, and metatables (`__add`, `__eq`, `__lt`, `__tostring`, `__index`).

## Repository layout

```
compiler/          Python front end: lexer, parser, resolver, type inference, C++ codegen, CLI
runtime/           Header-only C++17 runtime (values, tables, shapes, arrays, builtins, output capture)
benchmarks/        Benchmark sources, bench.py harness, RESULTS.md, results.json
tests/             Regression cases + runner
examples/          Small example programs
bin/aero           Launcher script for the Python CLI
dist/bin/          Prebuilt multi-architecture executables (see below)
dist/*.7z          Release archive
docs/              Design, compatibility, benchmark methodology, screenshots
```

## Screenshots

![Regression tests](docs/screenshots/tests.png)

![Benchmark results](docs/screenshots/benchmarks.png)

![Multi-architecture binaries](docs/screenshots/multiarch.png)

## Prebuilt binaries

`dist/bin/` ships the five benchmarks plus `hello` for three targets:

- `dist/bin/linux-x86_64/` — ELF x86-64
- `dist/bin/linux-aarch64/` — statically linked ELF aarch64 (musl)
- `dist/bin/windows-x86_64/` — PE32+ x86-64 `.exe`

The Windows and aarch64 binaries were produced with `zig c++` 0.17.1 via `aero build --cc zig --target ... --no-openmp`; the Linux x86-64 binaries in `dist/bin` are cross-built portable executables, while benchmark numbers in this README were measured with native `g++ -march=native` builds. The same sources can be rebuilt natively:

```bash
for b in fannkuchredux spectralnorm nbody binarytrees mandelbrot; do
  ./bin/aero build benchmarks/lua/$b.lua -o /tmp/$b
done
```

Executables are named per benchmark and take the benchmark argument on the command line (e.g. `./dist/bin/linux-x86_64/nbody 1000000`). `mandelbrot` writes binary PBM output; use `sha256sum` to compare.

## Compatibility and limitations (0.1)

- Implements a substantial Lua 5.3 core subset: lexical scoping, closures/upvalues, tables (arrays, string-keyed records/objects, hash keys), numeric/generic loops, multiple returns, varargs, `pcall`/`error`/`assert`, basic metatables (`__add` and other arithmetic/comparison metamethods, `__index`, `__tostring`), and common `string`/`table`/`math`/`io`/`os` functions.
- Not implemented: coroutines, `goto`/labels, full Lua pattern matching for `string.find`/`gsub` (plain substring matching is implemented), weak tables, `debug`, `load`/`loadstring`/`dofile`, `require` modules, userdata, `__gc`, hexadecimal float literals, and full standard-library parity.
- Memory is managed by an immortal arena (no collection/reclamation). Long-running programs that allocate unboundedly will grow memory.
- Associative floating-point reassociation is enabled by default for performance; use `--strict-fp` for strict association and contraction-off semantics. The FMA peephole is still tied to the numeric codegen path.
- Runtime error messages from `pcall` currently contain the message but do not prepend `file:line:`.
- `array index out of bounds` raises a Lua error rather than returning `nil` on hot typed-array paths.
- `AERO_NO_VEC` uses a GCC-specific `optimize` attribute; on Clang/Zig it is a no-op (correctness unaffected).

## License

MIT — see [LICENSE](LICENSE).
