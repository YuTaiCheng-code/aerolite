# Host tools, REPL, luac and embeddable SDK (0.4.0)

Aerolite 0.3 embedded the official Lua 5.3.6 runtime into generated script executables. 0.4 adds the official host tools and an embeddable library so the CLI covers the standalone Lua workflows too.

## `aero lua` — official Lua 5.3.6 CLI / REPL

```bash
./bin/aero lua                         # interactive REPL (reads stdin; fgets fallback, no readline dependency)
./bin/aero lua -e 'print(1+2)'          # evaluate expression/statement
./bin/aero lua -l mylib -i script.lua  # load library, then inspect interactively
./bin/aero lua script.lua arg1 arg2    # run a Lua file with official arg table
./bin/aero lua -v                      # version banner
```

The first call builds `aero-lua` for the host compiler/target and caches it under `.build_cache/tools/<compiler-target>/`; rebuilds happen only when Lua 5.3.6 sources or the tool change. `aero-lua` is the unmodified official `lua.c` linked with the vendored Lua 5.3.6 objects. On Linux/macOS it is compiled with `-DLUA_USE_POSIX -DLUA_USE_DLOPEN` (without readline, so no extra library is needed); on Windows it links `lua53.dll` and the DLL is copied beside the tool.

`aero luac [args...]` does the same for the official bytecode compiler `luac.c` (`-l` list, `-o` output, `-s` strip, `-v`, ...). On Windows, `luac.exe` needs internal compiler symbols (`luaU_dump`, `luaP_opnames`, `luaP_opmodes`) that are not in the public `lua53.dll` exports, so it is linked statically with the Lua objects while `lua.exe` uses `lua53.dll`.

Examples:

```bash
./bin/aero luac -v
echo 'print("from bytecode", 40+2)' > /tmp/t.lua
./bin/aero luac -o /tmp/t.luac /tmp/t.lua
./bin/aero lua /tmp/t.luac
```

Cross-target tools are produced in the cache and can be copied into `dist/bin/<platform>/`; to run a cross-compiled Windows tool on Linux use Wine (`wine64 .build_cache/tools/zig-x86_64-windows-gnu/aero-lua.exe -e '...'`). `AERO_CC`/`AERO_TARGET` select the compiler/target for `aero lua`/`luac`; a cross-built tool cannot be executed natively and will report an execution error from `subprocess`.

## `aero sdk -o DIR` — embed Lua 5.3.6

```bash
./bin/aero sdk -o lua53-sdk
```

Creates:

- `DIR/include/`: `lua.h`, `luaconf.h`, `lualib.h`, `lauxlib.h`, `lua.hpp` (official 5.3.6 headers)
- `DIR/lib/`:
  - Linux: `liblua53.so` (compiled with `-fPIC`) + `liblua53.a`
  - macOS: `liblua53.dylib` + `liblua53.a`
  - Windows: `lua53.dll` + `lua53.lib`

Options: `--cc`, `--target`, `-v`. Cross-target SDKs are available under `dist/sdk/<platform>/` (`linux-x86_64`, `linux-aarch64-gnu`, `windows-x86_64`, `windows-aarch64`, `macos-aarch64`, `macos-x86_64`).

Example C host:

```c
#include <lua.h>
#include <lauxlib.h>
#include <lualib.h>
int main(void) {
    lua_State *L = luaL_newstate();
    luaL_openlibs(L);
    luaL_dostring(L, "print('embedded', math.sin(0), _VERSION)");
    lua_close(L);
    return 0;
}
```

```bash
gcc -I lua53-sdk/include host.c -L lua53-sdk/lib -Wl,-rpath,$PWD/lua53-sdk/lib -llua53 -lm -ldl -o host
./host   # embedded 0.0 Lua 5.3
```

On Windows link `lua53.lib` (MSVC or MinGW) and keep `lua53.dll` beside the host executable.

## `aero build-module` — compile C extensions

```bash
./bin/aero build-module tests/cmodules/aero_testmod.c -o build/cmod/aero_testmod.so
./bin/aero build-module tests/cmodules/aero_testmod.c -o build/win/aero_testmod.dll \
  --cc zig --target x86_64-windows-gnu
```

See [C_MODULES.md](C_MODULES.md) for the full support matrix, Windows/link details and remaining ABI limits.

## Prebuilt host artifacts (0.4.0)

- `dist/bin/linux-x86_64/aero-lua`, `aero-luac`, `cmodule_demo`, `aero_testmod.so`
- `dist/bin/linux-aarch64-gnu/`: dynamic glibc aarch64 `standard_demo`, `cmodule_demo`, `aero-lua`, `aero-luac`, `aero_testmod.so` (QEMU-run verified)
- `dist/bin/windows-x86_64/`: `aero-lua.exe`, `aero-luac.exe`, `cmodule_demo.exe`, `aero_testmod.dll`, `lua53.dll`, `lua53.lib` (Wine-run verified)
- `dist/bin/windows-aarch64/`: ARM64 PE equivalents (cross-built, structural checks)
- `dist/bin/macos-aarch64/`, `dist/bin/macos-x86_64/`: `standard_demo`, `cmodule_demo`, `aero-lua`, `aero-luac`, `aero_testmod.so` (cross-built, symbol/export checks)
- `dist/sdk/<platform>/`: headers + libraries for embedding
