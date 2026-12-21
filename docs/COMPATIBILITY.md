# Aerolite 0.3 Compatibility

Aerolite 0.3 has two engines selected with `--mode`:

| Mode | Engine | Language / library coverage | Purpose |
|---|---|---|---|
| `standard` (`--std`) | Official Lua 5.3.6, vendored unmodified and embedded in the executable | **Complete Lua 5.3 language, complete standard library, and native Lua 5.3 C extension modules on dynamic targets** | Strict standard compliance; full Lua programs |
| `auto` (default) | Fast AOT when the program fits the fast subset, otherwise official Lua 5.3.6 | Full for fallback programs; fast-subset trade-offs for fast-path programs | Convenience default that keeps benchmark workloads on the fast native path |
| `fast` | Aerolite native AOT compiler (`compiler/*.py` → C++17) | Performance-oriented Lua 5.3 subset; see fast-mode section below | Benchmarks and numeric/algorithmic kernels ≥2x LuaJIT |

## Standard mode (`--mode standard` / `--std`)

The generated executable embeds the user script as source and links the unmodified official Lua 5.3.6 VM (`vendor/lua-5.3.6/src`, MIT license, see `THIRD_PARTY.md`). At startup it calls `luaL_newstate()`, `luaL_openlibs()`, installs the global `arg` table, loads the source with `luaL_loadbufferx(..., "t")` and runs it with `lua_pcall`. Therefore the implementation is, feature for feature, the reference Lua 5.3.6 implementation:

- **Complete language:** all value types (`nil`, boolean, 64-bit integer, 64-bit float, string, table, function/Lua closure, thread/coroutine, userdata), all operators and coercions, metatables with all metamethods, lexical closures/upvalues, varargs, multiple returns, proper tail calls, `goto`/labels, coroutines (`resume`/`yield`/`wrap`/`running`/`isyieldable`/`status`), long brackets/comments, hex floats, integer division `//`, bitwise operators.
- **Complete standard library:**
  - Basic: `assert`, `collectgarbage`, `dofile`, `error`, `getmetatable`, `ipairs`, `load`, `loadfile`, `next`, `pairs`, `pcall`, `print`, `rawequal`, `rawget`, `rawlen`, `rawset`, `select`, `setmetatable`, `tonumber`, `tostring`, `type`, `xpcall`, `_G`, `_VERSION`.
  - `coroutine`: `create`, `isyieldable`, `resume`, `running`, `status`, `wrap`, `yield`.
  - `string`: full pattern matching (`find`, `match`, `gmatch`, `gsub`) with classes, captures, anchors, `%b`, `%f`, back-references; `byte`, `char`, `dump`, `format`, `len`, `lower`, `rep`, `reverse`, `sub`, `upper`, `pack`, `unpack`, `packsize` (binary packing).
  - `table`: `concat`, `insert`, `move`, `pack`, `remove`, `sort` (with comparator), `unpack`.
  - `math`: all functions including `random`/`randomseed`, `tointeger`, `type`, `maxinteger`, `mininteger`, `ult`, `modf`, `fmod`, `log` with base, trig/hyperbolic, `deg`/`rad`, `floor`/`ceil`, `abs`, `max`/`min`, `sqrt`.
  - `io`: `close`, `flush`, `input`, `lines`, `open`, `output`, `popen`, `read`, `tmpfile`, `type`, `write`; full file methods (`read` with `*n`/`*a`/`*l`/`*L`/byte counts, `write`, `lines`, `seek`, `setvbuf`, `flush`, `close`).
  - `os`: `clock`, `date` (incl. `*t`, `!` UTC), `difftime`, `execute`, `exit`, `getenv`, `remove`, `rename`, `setlocale`, `time`, `tmpname`.
  - `utf8`: `char`, `charpattern`, `codepoint`, `codes`, `len`, `offset`.
  - `package`: `config`, `cpath`, `loaded`, `loadlib`, `path`, `preload`, `searchers`, `searchpath`, plus `require`.
  - `debug`: `debug`, `gethook`, `getinfo`, `getlocal`, `getmetatable`, `getregistry`, `getupvalue`, `getuservalue`, `sethook`, `setlocal`, `setmetatable`, `setupvalue`, `setuservalue`, `traceback`, `upvalueid`, `upvaluejoin`.
- **Runtime behavior:** real incremental/generational GC (`collectgarbage`), weak tables, finalizers (`__gc`), full error messages with `chunk:line:` locations, stack overflow/recursion limits, bytecode dump/load (`string.dump`, `load` mode `"b"`), `load` with custom environment.
- **C extension modules:** `require`, `package.loadlib`, `package.cpath`, `package.searchers` and `package.loaded` work with standard Lua 5.3 C modules (compiled against `vendor/lua-5.3.6/src`, exporting `luaopen_<name>`). On dynamically linked Linux/macOS executables the embedded Lua C API is exported (`-Wl,-E` / `-Wl,-export_dynamic`); on Windows standard mode builds and links against `lua53.dll` (copied next to the executable, with `lua53.lib` for module builds), matching the official Lua for Windows ABI. Static musl aarch64 executables cannot `dlopen`; fast mode has no Lua C API and `auto` routes `require`/`package` to standard mode. Details and build commands: `docs/C_MODULES.md`.
- **Argument table convention:** `arg[0]` is the executable path (`argv[0]`), `arg[1..argc-1]` are user arguments, `arg.n = argc`. Unlike the standalone `lua` CLI there is no script-path element, because the script is embedded at build time.
- **Error reporting:** uncaught compile/runtime errors print `aero: compile error: ...` / `aero: runtime error: ...` to stderr and exit with status 1, matching the general behavior of the fast wrapper.

Standard-mode host limitations (not language/library gaps):

- No interactive REPL, standalone `lua` CLI flags (`-e`/`-i`/`-l`) or `luac` CLI; the CLI is `aero build/run/cpp/infer/version`. Runtime `load`/`loadfile`/`dofile`/`string.dump` still work.
- Cannot embed Aerolite as a C library (no exported `liblua`); generated executables export Lua C API symbols only to load C extension modules on dynamic targets.
- Scripts are embedded at build time; changing the main script requires rebuilding (`dofile`/`loadfile`/`require` can load external Lua files at run time).
- `arg[0]` is the executable path, with no separate script path; errors print `aero: compile error:` / `aero: runtime error:`.
- No prebuilt macOS or Windows ARM64 artifacts.
- Not compatible with LuaJIT-only extensions (`ffi`, `jit`, LuaJIT bytecode/ABI).

Validation: the official Lua test suite is published up to 5.3.4 for the 5.3 series. Running it (with `_U=true`, basic/user tests) via a standard-mode executable produced `final OK !!!` across all 24 files (`docs/official_suite.log`). The local regression suite additionally runs full-feature scripts (`tests/cases_std/*.lua`) and a native C module test (`tests/cases_cmodule/cmodule.lua`) in both `auto` and `standard` modes against system Lua 5.3.6 stdout/exit status (all **22/22** checks pass; `docs/test_run.log`).

## Auto mode boundaries

`auto` first runs the fast front end. It falls back to `standard` when:

1. the fast lexer/parser/codegen rejects the program (for example `goto`, labels, `//` in unsupported positions, bitwise ops, `collectgarbage` syntax forms, etc.), or
2. the AST compatibility scan finds a global, library function, or method whose fast implementation is missing or only a subset of Lua behavior. `compiler/stdgen.py` lists these (`UNSUPPORTED_GLOBALS`, `UNSUPPORTED_NATIVE_PATHS`): `coroutine`, `utf8`, `package`, `debug`, `require`, `load`, `loadfile`, `dofile`, `xpcall`, `rawlen`, `setmetatable`, `getmetatable`, `_G`, `_VERSION`, `collectgarbage`; `string.find/gsub/match/gmatch`; `math.random/randomseed/tointeger/type`.

A program that stays inside the fast subset is run by the native AOT engine, which may keep fast-path semantic trade-offs listed below (no GC, relaxed FP association, different error wording, bounds errors on typed arrays, no `_G`/`_VERSION`). If **every** program must follow reference Lua 5.3.6 semantics exactly, use `--mode standard`; `auto` is a hybrid tuned to preserve benchmark speed while accepting full-Lua programs. `--std`/`--mode standard` is the authoritative complete-Lua mode.

## Fast mode (`--mode fast`)

The fast engine is the original 0.1 compiler: a Python front end (lexer, recursive-descent parser, scope resolver, type/shape inference) emits C++17 with static functions and an arena-based header-only runtime. See `DESIGN.md`. Its supported subset (authoritative regression cases in `tests/cases/*.lua`, also verified against Lua 5.3.6 in standard mode):

- Values: `nil`, booleans, integers (64-bit), doubles, strings, tables, functions.
- Lexing: decimal/hex integers, floats, short/long strings, comments.
- Statements: `local`, assignments including multiple targets/swaps, `local function`/`function`, `do`, `while`, `repeat ... until`, numeric `for` (positive/negative/non-unit steps), generic `for` over `pairs`/`ipairs`, `if/elseif/else`, `return`, `break`, calls.
- Expressions/operators: `+ - * / // % ^`, `& | ~ << >>`, comparisons, `and`/`or`/`not`, concatenation, `#`, table constructors, indexing, calls, method-call syntax, anonymous functions, varargs/`select`, multiple returns, last-argument expansion.
- Functions: recursion, lexical closures/upvalues, multiple returns, varargs, dynamic multi-return ABI (`ArgsVec` for tail forwarding).
- Tables: dense arrays 1..n, string-keyed fields/records, integer/string/bool/hash keys, `#`, `table.insert/remove/concat/sort/unpack/pack`, `pairs`/`ipairs`/`next`, plus arithmetic/comparison/`__index`/`__tostring` metamethods.
- Strings: `len/#`, `sub`, `upper`, `lower`, `reverse`, `rep`, `byte`, `char`, `format` (common specifiers subset).
- Math: `sqrt sin cos tan asin acos atan exp log log10 sinh cosh tanh log2 log1p expm1 cbrt floor ceil abs max min pow fmod atan2 modf mod`.
- I/O and OS: `print`, `io.write`, `arg`, `os.clock`, `os.time`.

Known fast-mode differences from standard Lua:

- No coroutines, `goto`/labels, full Lua patterns (`find`/`gsub` are plain substring operations), `string.match/gmatch/pack/unpack`, UTF-8, `debug`, modules/`require`/`load`, userdata/threads, weak tables/finalizers. Use `standard`/`auto` fallback for these.
- No GC in fast mode: arena allocation with a 4 MiB block size, never freed; `collectgarbage` is unsupported. Unbounded allocation growth is not suitable.
- Associative float reassociation is on by default (`--strict-fp` disables); contraction is enabled only for programs without FP comparisons plus a targeted FMA peephole.
- Numeric formatting follows LuaJIT-style minimal formatting (`1024.0` prints `1024`); system Lua 5.3 prints `1024.0`. Tests use `string.format` where float formatting must match.
- `pcall` error messages omit the `file:line:` prefix; typed-array bounds checks raise errors on out-of-range reads instead of returning `nil`; some type-error message wording differs.
- Reference errors/limitations in niche cases may exist; the fast path is a performance subset, not a drop-in semantic replacement. Use `--mode standard` for strict compliance.

## Cross-compilation notes

- `--cc zig --target aarch64-linux-musl` works in both fast mode (pass `--no-openmp`) and standard mode. Standard mode needs no OpenMP and links only the Lua C objects plus a small C++ wrapper.
- Standard-mode Windows target: `--cc zig --target x86_64-windows-gnu --mode standard`; the first build compiles the Lua C objects into `.build_cache/` (several minutes), later builds reuse them.
- `--target` is translated to Zig's single-dash `-target` flag.
- `--mode standard` never enables `-fassociative-math`, `-ffp-contract=fast` or OpenMP, so behavior is that of reference Lua.
