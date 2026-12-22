# C extension modules in Aerolite

Aerolite 0.4.0 supports native Lua 5.3 C extension modules in **standard mode** (and in `auto` mode after fallback) on dynamic targets. Generated executables expose the official embedded Lua 5.3.6 runtime; modules load through `require`, `package.loadlib`, `package.cpath`, and `package.searchers` exactly as in reference Lua 5.3.6. Modules can also be compiled directly with `aero build-module` (alias `aero module`).

## Support matrix

| Target | Standard-mode host | C modules (`require`/`loadlib`) | Module build |
|---|---|---|---|
| Linux x86-64, glibc (`g++` native or `zig cc -target x86_64-linux-gnu`) | dynamically linked ELF, exports Lua API via `-Wl,-E` | **supported** | `aero build-module mod.c -o mod.so` |
| Linux aarch64, glibc (`zig cc -target aarch64-linux-gnu`) | dynamic ELF, `-Wl,-E`; prebuilt in `dist/bin/linux-aarch64-gnu/` | **supported** (verified under `qemu-aarch64 -L /usr/aarch64-linux-gnu`) | `aero build-module mod.c -o mod.so --cc zig --target aarch64-linux-gnu` |
| macOS x86-64 / arm64 (native clang or Zig) | dynamic Mach-O; global C API exported by default | **supported** (prebuilt; cross-built here, runtime not executed on macOS) | `aero build-module mod.c -o mod.so --cc zig --target aarch64-macos` |
| Windows x86-64 (MinGW/Zig `x86_64-windows-gnu`) | `*.exe` + `lua53.dll` + `lua53.lib` | **supported** via standard `lua53.dll` ABI; keep `lua53.dll` beside exe/module; verified under Wine | `aero build-module mod.c -o mod.dll --cc zig --target x86_64-windows-gnu` (copies `lua53.dll`/`lua53.lib`) |
| Windows ARM64 (`zig cc -target aarch64-windows-gnu`) | PE32+ ARM64, same `lua53.dll` ABI | **supported by build** (cross-built; structurally verified; not executed on ARM64 Windows) | `aero build-module mod.c -o mod.dll --cc zig --target aarch64-windows-gnu` |
| Linux aarch64 static musl (`aarch64-linux-musl`, legacy `dist/bin/linux-aarch64/`) | static musl ELF | not supported: static musl has no dynamic loader (`dlopen` unavailable) | use dynamic `aarch64-linux-gnu` instead |
| Fast AOT mode (`--mode fast`) | native C++ runtime | not supported: no `lua_State`/Lua C API; `auto` falls back to standard for `require`/`package` | — |

The module must target the **Lua 5.3 C API/ABI** (headers in `vendor/lua-5.3.6/src`), for the same OS/architecture and dynamic-linking model. Lua 5.1/5.4 modules and LuaJIT-only extensions/FFI are a different VM ABI and are not binary-compatible with Lua 5.3 (LuaJIT's core C modules use the 5.1 ABI; its `ffi`/`jit` libraries are LuaJIT runtime extensions, not Lua 5.3 modules).

## Build a module with aero

```bash
# Linux x86-64
./bin/aero build-module tests/cmodules/aero_testmod.c -o build/cmod/aero_testmod.so

# Cross-compile with Zig (Linux aarch64-gnu / Windows x86-64 / Windows ARM64 / macOS)
./bin/aero build-module tests/cmodules/aero_testmod.c -o build/cmod/aero_testmod.so \
  --cc /path/to/zig --target aarch64-linux-gnu
./bin/aero build-module tests/cmodules/aero_testmod.c -o build/win/aero_testmod.dll \
  --cc /path/to/zig --target x86_64-windows-gnu
```

`build-module` compiles `FILE.c` with `-I vendor/lua-5.3.6/src`, builds a shared object (`.so` by default; `-dynamiclib -undefined dynamic_lookup` on macOS), and on Windows links against the generated Lua 5.3 import library and copies `lua53.dll` + `lua53.lib` into the output directory. Zig's per-module `.pdb`/`.lib` junk is cleaned up. Options: `-o/--output`, `--cc`, `--target`, `--O` (default `-O2`), `-v`.

## Linux x86-64 example

```bash
./bin/aero build-module tests/cmodules/aero_testmod.c -o build/cmod/aero_testmod.so
./bin/aero build tests/cases_cmodule/cmodule.lua -o build/cmod/demo --std
./build/cmod/demo build/cmod
```

Or from Lua with a custom module path:

```lua
package.cpath = "/path/to/modules/?.so;" .. package.cpath
local m = require("aero_testmod")
local loader, err = package.loadlib("/path/to/aero_testmod.so", "luaopen_aero_testmod")
```

Why it works: dynamic Linux standard executables link with `-Wl,-E` (equivalent to `-rdynamic`), exporting the embedded Lua C API symbols (`lua_*`, `luaL_*`, `luaopen_*`); the module leaves those undefined and `dlopen` resolves them from the host. `nm -D` on a native standard-mode binary shows the exported API. On macOS (Mach-O) executables export global symbols by default (292 `_lua*` globals verified in the prebuilt aarch64/x86-64 binaries); no `-export_dynamic` linker flag is needed (and Zig's Mach-O linker rejects it).

## Windows x86-64 / ARM64 example

On Windows, official Lua uses a shared `lua53.dll`. Aerolite builds the same ABI:

- Lua C sources compile with `-DLUA_BUILD_AS_DLL` into `lua53.dll` (exports the Lua 5.3 public API) and import library `lua53.lib`.
- Generated standard-mode `.exe` wrappers link `lua53.lib`, import `lua53.dll`, and `aero build` copies `lua53.dll` + `lua53.lib` next to the executable.
- `aero build-module` links a module DLL against `lua53.lib` and automatically places `lua53.dll` + `lua53.lib` beside the output module; ship `lua53.dll` next to `demo.exe` and modules.

```bash
./bin/aero build tests/cases_cmodule/cmodule.lua -o build/win/demo.exe \
  --std --cc /path/to/zig --target x86_64-windows-gnu
./bin/aero build-module tests/cmodules/aero_testmod.c -o build/win/aero_testmod.dll \
  --cc /path/to/zig --target x86_64-windows-gnu
```

The same commands with `--target aarch64-windows-gnu` produce ARM64 PE artifacts (`coff-arm64`; verified imports: exe/module import `lua53.dll`, `lua53.dll` is ARM64).

PE verification: `aero_testmod.dll` imports `luaL_checknumber`/`lua_pushnumber` from `lua53.dll` and exports `luaopen_aero_testmod`; `lua53.dll` exports the public API (`lua_pushnumber`, `luaL_newstate`, `lua_setfield`, `luaopen_base`, ...). The x86-64 Windows artifacts were executed under Wine 6.0.3: `standard_demo.exe`, `cmodule_demo.exe`, `aero-lua.exe -e ...`, `aero-luac.exe` (compile + run bytecode) all worked and the C-module output matched Linux/`lua5.3` (modulo CRLF). Windows ARM64 artifacts were cross-linked and inspected with LLVM objdump/nm, not executed on physical Windows.

## Dynamic aarch64 / packaged binaries

`dist/bin/linux-aarch64-gnu/` is the dynamic glibc aarch64 build with C-module support: `standard_demo`, `cmodule_demo`, `aero_testmod.so`, `aero-lua`, `aero-luac`. All were executed under `qemu-aarch64 -L /usr/aarch64-linux-gnu`; `cmodule_demo` loaded the aarch64 `aero_testmod.so` and printed the same results as the x86-64/Lua 5.3 reference. The older `dist/bin/linux-aarch64/` static-musl tree is kept for fully static fast benchmarks and static `standard_demo` — static musl cannot `dlopen`; build a dynamic target (`aarch64-linux-gnu`) when C modules are needed.

## What the C module test covers

`tests/run_tests.py` builds `tests/cmodules/aero_testmod.c` via `aero build-module` and runs `tests/cases_cmodule/cmodule.lua` in both `auto` and `standard` modes, comparing stdout/exit status against system `lua5.3` (requiring reference `lua5.3` to exit 0):

- `package.loadlib(path, "luaopen_aero_testmod")` + direct loader call;
- `require("aero_testmod")` via `package.cpath`;
- numeric, string, 64-bit integer, varargs and multiple-return calls;
- Lua callback invocation from C (`lua_call`) and table field access (`lua_getfield`);
- userdata with metatable, method calls (`luaL_checkudata`/`luaL_setmetatable`), and deterministic `__gc` finalization verified via `collectgarbage("collect")`;
- C-raised error propagation through `luaL_error`/`pcall`;
- `_VERSION` visibility from C.

## Host tools and embedding

See [HOST_TOOLS.md](HOST_TOOLS.md): `aero lua` (REPL + `-e/-l/-i`), `aero luac`, and `aero sdk` (headers + `liblua53` shared/static library for embedding Lua 5.3.6 in C/C++ programs).

## Remaining limits

- Fast-mode (`--mode fast`) C modules / embedding API: no `lua_State` exists on that path. Use `auto` or `standard`.
- Static musl executables cannot `dlopen`; use `aarch64-linux-gnu` or `x86_64-linux-gnu` dynamic targets.
- Lua 5.1/5.4 and LuaJIT-only ABI/extensions (`ffi`, `jit`, LuaJIT bytecode) are not compatible with the Lua 5.3 runtime; they are separate VM ABIs.
- Windows standard executables and modules using Lua API need companion `lua53.dll` (automatically copied by the CLI and included in release packages).
