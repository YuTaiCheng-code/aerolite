# C extension modules in Aerolite

Aerolite 0.3.0 supports native Lua 5.3 C extension modules in **standard mode** (and in `auto` mode after fallback) on dynamic targets. Generated executables expose the standard Lua 5.3 C API through the official embedded runtime; modules are loaded with `require`, `package.loadlib`, `package.cpath`, and `package.searchers` exactly as in reference Lua 5.3.6.

## Support matrix

| Target | Standard-mode host | C modules (`require`/`loadlib`) |
|---|---|---|
| Linux x86-64, glibc (`g++` native or `zig cc -target x86_64-linux-gnu`) | dynamically linked ELF | **supported** (Lua API exported via `-Wl,-E`) |
| macOS (native/clang, dynamic) | dynamic Mach-O | supported (Lua API exported via `-Wl,-export_dynamic`) |
| Windows x86-64 (MinGW/Zig `x86_64-windows-gnu`) | `*.exe` + `lua53.dll` + `lua53.lib` | supported via standard `lua53.dll` ABI; keep `lua53.dll` beside the executable |
| Linux aarch64 (`zig cc -target aarch64-linux-musl`) | static musl ELF | not supported: static musl has no dynamic loader (`dlopen` unavailable) |
| Fast AOT mode (`--mode fast`) | native C++ runtime | not supported: no `lua_State`/Lua C API; `auto` falls back to standard for `require`/`package` |

The module must be compiled against the **Lua 5.3 C API/ABI** (headers in `vendor/lua-5.3.6/src`), for the same OS/architecture and dynamic-linking model. Lua 5.1/5.4 modules and LuaJIT-only extensions are not ABI-compatible.

## Linux x86-64 example

A minimal module (`tests/cmodules/aero_testmod.c` in the repo) exports `luaopen_aero_testmod`:

```bash
mkdir -p build/cmod
gcc -shared -fPIC -I vendor/lua-5.3.6/src tests/cmodules/aero_testmod.c -o build/cmod/aero_testmod.so

./bin/aero build tests/cases_cmodule/cmodule.lua -o build/cmod/demo --std
./build/cmod/demo build/cmod
```

The same test works with `aero run` from a directory containing the module, or with a module path added to `package.cpath` from Lua:

```lua
package.cpath = "/path/to/modules/?.so;" .. package.cpath
local m = require("aero_testmod")
local loader, err = package.loadlib("/path/to/aero_testmod.so", "luaopen_aero_testmod")
```

Why it works: `_build_standard` links dynamically linked Linux executables with `-Wl,-E` (equivalent to `-rdynamic`), exporting the embedded Lua C API symbols (`lua_*`, `luaL_*`, `luaopen_*`). A module built as a normal Lua extension leaves those symbols undefined; `dlopen` resolves them from the host executable. `nm -D` on a native standard-mode binary shows ~146 exported `lua*` functions.

## Windows x86-64 example (Zig cross build)

On Windows, official Lua uses a shared `lua53.dll`. Aerolite now builds the same ABI:

- Lua C sources are compiled with `-DLUA_BUILD_AS_DLL` into `lua53.dll` (exports the Lua 5.3 API) and its import library `lua53.lib`.
- The generated wrapper executable links against `lua53.lib` and imports `lua53.dll`.
- `aero build` automatically copies `lua53.dll` and `lua53.lib` next to each standard-mode executable.

```bash
# Standard-mode host + lua53.dll/lua53.lib in build/win/
./bin/aero build tests/cases_cmodule/cmodule.lua -o build/win/demo.exe \
  --std --cc /path/to/zig --target x86_64-windows-gnu

# Build a Lua 5.3 C module against the same lua53.dll ABI
/path/to/zig cc -target x86_64-windows-gnu -shared -DLUA_BUILD_AS_DLL \
  -I vendor/lua-5.3.6/src \
  tests/cmodules/aero_testmod.c build/win/lua53.lib \
  -o build/win/aero_testmod.dll
```

Ship `lua53.dll` next to `demo.exe` and the module DLL. Standard Lua 5.3 modules linked against `lua53.dll` use the standard `luaopen_<name>` entry point and load through `require("aero_testmod")` or `package.loadlib(path, "luaopen_aero_testmod")`.

PE verification for the cross-built artifacts: `demo.exe` imports `lua53.dll`; `lua53.dll` exports `lua_pushnumber`, `luaL_newstate`, `lua_setfield`, `luaopen_base`, etc. (148 `lua*` exports); the test module DLL imports `luaL_checknumber`/`lua_pushnumber` from `lua53.dll` and exports `luaopen_aero_testmod`. The Windows x86-64 executables and C module test were also executed on this host under Wine 6.0.3: `standard_demo.exe` and `cmod_demo.exe .` both exited 0, and the C-module test output matched the Linux/`lua5.3` reference after normalizing Windows CRLF line endings. (PE artifacts are still built with Zig/MinGW, not tested on a physical Windows machine.)

## Dynamic aarch64 / other targets

The prebuilt `linux-aarch64` artifacts are static musl ELFs and intentionally cannot load shared objects. To use C modules on aarch64 Linux, build a glibc dynamic target instead:

```bash
./bin/aero build app.lua -o app --std --cc zig --target aarch64-linux-gnu
```

That produces a dynamically linked ELF with `-Wl,-E`; compile modules for `aarch64-linux-gnu` against the same headers.

## What the C module test covers

`tests/run_tests.py` builds `tests/cmodules/aero_testmod.c` as a shared library and runs `tests/cases_cmodule/cmodule.lua` in both `auto` and `standard` modes, comparing stdout/exit status against system `lua5.3`:

- `package.loadlib(path, "luaopen_aero_testmod")` + direct loader call;
- `require("aero_testmod")` via `package.cpath`;
- numeric, string, 64-bit integer, varargs and multiple-return calls;
- Lua callback invocation from C (`lua_call`) and table field access (`lua_getfield`);
- userdata with metatable, method calls (`luaL_checkudata`/`luaL_setmetatable`), and deterministic `__gc` finalization verified via `collectgarbage("collect")`;
- C-raised error propagation through `luaL_error`/`pcall`;
- `_VERSION` visibility from C.

## Still not supported

- Fast-mode (`--mode fast`) C modules / embedding API; no `lua_State` exists on that path.
- Static target loading: static musl executables cannot `dlopen`; Windows executables need their companion `lua53.dll`.
- Modules built for other Lua versions or LuaJIT-specific APIs/FFI ABI.
- Building a C module directly with the `aero` CLI (use `gcc`/`zig cc` as shown; `aero` only builds Lua sources).
