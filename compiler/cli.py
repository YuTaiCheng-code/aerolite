#!/usr/bin/env python3
"""Aerolite driver: fast AOT native mode + complete standard Lua 5.3 mode."""
import argparse
import os
import shlex
import shutil
import subprocess
import sys
import tempfile

from .lexer import lex
from .parser import parse
from .resolver import resolve
from .typesys import infer_types
from .codegen import generate_cpp
from .stdgen import generate_std_cpp, fast_mode_compatible, LUA_SOURCES

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
RUNTIME_DIR = os.path.join(ROOT, "runtime")
LUA_DIR = os.path.join(ROOT, "vendor", "lua-5.3.6")
LUA_SRC = os.path.join(LUA_DIR, "src")


def compile_source(src: str, filename: str = "<chunk>"):
    chunk = parse(src, filename)
    res = resolve(chunk)
    ts = infer_types(res)
    cpp = generate_cpp(res, ts)
    return cpp, res, ts


def _cache_root() -> str:
    preferred = os.path.join(ROOT, ".build_cache")
    try:
        os.makedirs(preferred, exist_ok=True)
        return preferred
    except OSError:
        fallback = os.path.join(tempfile.gettempdir(), "aero_build_cache")
        os.makedirs(fallback, exist_ok=True)
        return fallback


def _toolchain(cc, target):
    """Normalize compiler command, C compiler command, cache tag and platform."""
    parts = shlex.split(cc or os.environ.get("AERO_CC") or "g++")
    exe = os.path.basename(parts[0])
    is_zig = exe == "zig" or parts[0].endswith("/zig")
    if is_zig:
        cbase = parts + ["cc"]
        if target:
            cbase += ["-target", target]
        tag = "zig-" + (target or "native")
    else:
        if "++" in exe:
            cexe = exe.replace("++", "")
            if exe.startswith("clang++"):
                cexe = "clang"
            elif exe.startswith("g++"):
                cexe = "gcc"
            elif exe.startswith("x86_64-w64-mingw32-g++"):
                cexe = exe.replace("g++", "gcc")
            cpath = os.path.join(os.path.dirname(parts[0]), cexe) if os.path.dirname(parts[0]) else cexe
        else:
            cpath = parts[0]
        cbase = [cpath] + parts[1:]
        tag = "native-" + os.path.basename(parts[0])
    if target is None:
        is_linux = sys.platform.startswith("linux")
        is_macos = sys.platform == "darwin"
        is_windows = sys.platform.startswith("win")
    else:
        is_linux = "linux" in target
        is_macos = ("macos" in target) or ("darwin" in target)
        is_windows = "windows" in target or "mingw" in target
    return parts, cbase, tag, is_linux, is_macos, is_windows


def ensure_lua_objects(cc: str, target: str = None, verbose: bool = False, export_dll: bool = False, pic: bool = False):
    """Compile (once per target) the vendored official Lua 5.3.6 C sources.
    Returns (object files, is_linux, is_macos, is_windows, cache_dir).
    With export_dll=True objects are compiled with LUA_BUILD_AS_DLL so they
    can be linked into a shared lua53.dll on Windows."""
    parts, cbase, tag, is_linux, is_macos, is_windows = _toolchain(cc, target)
    if export_dll:
        tag += "-dll"
    if pic and not is_windows:
        tag += "-pic"
    defines = ["-O2"]
    if pic and not is_windows:
        defines.append("-fPIC")
    if export_dll:
        defines.append("-DLUA_BUILD_AS_DLL")
    else:
        if is_linux:
            defines.append("-DLUA_USE_LINUX")
        elif is_macos:
            defines.append("-DLUA_USE_MACOSX")
    cache = os.path.join(_cache_root(), "lua53", tag)
    os.makedirs(cache, exist_ok=True)
    objs = []
    for name in LUA_SOURCES:
        src = os.path.join(LUA_SRC, name + ".c")
        obj = os.path.join(cache, name + ".o")
        if (not os.path.exists(obj)) or os.path.getmtime(obj) < os.path.getmtime(src):
            cmd = cbase + defines + ["-I", LUA_SRC, "-c", src, "-o", obj]
            if verbose:
                sys.stderr.write(" ".join(cmd) + "\n")
            proc = subprocess.run(cmd)
            if proc.returncode != 0:
                raise RuntimeError(f"failed to compile vendored Lua source {name}.c")
        objs.append(obj)
    return objs, is_linux, is_macos, is_windows, cache


def ensure_windows_lua_dll(cc: str, target: str = None, verbose: bool = False):
    """Build (once per target) lua53.dll and its import library from the
    vendored Lua C sources. Windows C extension modules link against the
    standard lua53.dll ABI, exactly like official Lua for Windows builds."""
    objs, _, _, _, cache = ensure_lua_objects(cc, target, verbose, export_dll=True)
    _, cbase, _, _, _, _ = _toolchain(cc, target)
    dll = os.path.join(cache, "lua53.dll")
    implib = os.path.join(cache, "lua53.lib")
    newest_obj = max((os.path.getmtime(o) for o in objs), default=0)
    if (not os.path.exists(dll)) or (not os.path.exists(implib)) or min(os.path.getmtime(dll), os.path.getmtime(implib)) < newest_obj:
        cmd = cbase + ["-shared", "-o", dll] + objs + ["-Wl,--out-implib," + implib]
        if verbose:
            sys.stderr.write(" ".join(cmd) + "\n")
        proc = subprocess.run(cmd)
        if proc.returncode != 0:
            raise RuntimeError("failed to build lua53.dll")
    return dll, implib


def _build_standard(src_path, src, cpp_path, exe_path, opt, verbose, cc, target, march, openmp):
    cpp = generate_std_cpp(src, src_path)
    with open(cpp_path, "w", encoding="utf-8") as f:
        f.write(cpp)
    cc = cc or os.environ.get("AERO_CC") or "g++"
    parts = shlex.split(cc)
    if os.path.basename(parts[0]) == "zig" or parts[0].endswith("/zig"):
        parts.append("c++")
    if target:
        parts.extend(["-target", target])
        march = False
    _, _, _, is_linux, is_macos, is_windows = _toolchain(cc, target)
    try:
        if is_windows:
            # Windows uses the standard lua53.dll ABI so C extension modules
            # compiled against Lua 5.3 for Windows load against the same DLL
            # as the generated host executable. Copy the DLL (and import
            # library for module builds) next to the output executable.
            dll, implib = ensure_windows_lua_dll(cc, target, verbose)
            cmd = parts + ["-std=c++17", opt, "-I", LUA_SRC, "-DLUA_BUILD_AS_DLL", "-o", exe_path, cpp_path, implib]
            if march:
                cmd.insert(len(parts) + 2, "-march=native")
            if verbose:
                sys.stderr.write(" ".join(cmd) + "\n")
            proc = subprocess.run(cmd)
            if proc.returncode != 0:
                sys.stderr.write("aero: C++ compilation failed (standard mode)\n")
                return proc.returncode
            outdir = os.path.dirname(os.path.abspath(exe_path))
            shutil.copy2(dll, os.path.join(outdir, "lua53.dll"))
            shutil.copy2(implib, os.path.join(outdir, "lua53.lib"))
            if verbose:
                sys.stderr.write(f"aero: built {exe_path} (standard Lua 5.3.6 mode, lua53.dll) \n")
            return 0
        objs, is_linux, is_macos, is_windows, _ = ensure_lua_objects(cc, target, verbose)
    except Exception as e:
        sys.stderr.write(f"aero: {e}\n")
        return 1
    cmd = parts + ["-std=c++17", opt, "-I", LUA_SRC, "-o", exe_path, cpp_path]
    if march:
        cmd.insert(len(parts) + 2, "-march=native")
    cmd.extend(objs)
    # Export the embedded Lua 5.3 C API so dynamically loaded C extension
    # modules (`require` of a .so/.dylib/.dll) can resolve lua_* symbols
    # against the host executable. Static musl builds cannot dlopen at all,
    # so skip the flag there.
    static_elf = bool(target and "musl" in target)
    if is_linux:
        cmd.extend(["-ldl", "-lm"])
        if not static_elf:
            cmd.append("-Wl,-E")
    elif is_macos:
        # Mach-O executables export their global C API symbols by default;
        # passing -export_dynamic is rejected by Zig's Mach-O linker.
        pass
    if verbose:
        sys.stderr.write(" ".join(cmd) + "\n")
    proc = subprocess.run(cmd)
    if proc.returncode != 0:
        sys.stderr.write("aero: C++ compilation failed (standard mode)\n")
        return proc.returncode
    if verbose:
        sys.stderr.write(f"aero: built {exe_path} (standard Lua 5.3.6 mode)\n")
    return 0



def _tool_cache_dir(cc, target):
    parts, cbase, tag, is_linux, is_macos, is_windows = _toolchain(cc, target)
    d = os.path.join(_cache_root(), "tools", tag)
    os.makedirs(d, exist_ok=True)
    return parts, cbase, tag, is_linux, is_macos, is_windows, d


def build_lua_tool(kind="lua", cc=None, target=None, verbose=False):
    """Build and cache the official Lua 5.3.6 command-line front ends:
    `lua` (standalone interpreter, -e/-l/-i/REPL) and `luac` (bytecode compiler)."""
    cc = cc or os.environ.get("AERO_CC") or "gcc"
    parts, cbase, tag, is_linux, is_macos, is_windows, d = _tool_cache_dir(cc, target)
    exe = os.path.join(d, ("aero-lua.exe" if kind == "lua" else "aero-luac.exe") if is_windows
                       else ("aero-lua" if kind == "lua" else "aero-luac"))
    src = os.path.join(LUA_SRC, "lua.c" if kind == "lua" else "luac.c")
    try:
        if is_windows:
            if kind == "luac":
                # luac uses internal compiler symbols (luaU_dump, luaP_*) that
                # are not part of the public lua53.dll export table, so link
                # the bytecode compiler statically with the Lua objects.
                objs, _, _, _, _ = ensure_lua_objects(cc, target, verbose)
                newest = max([os.path.getmtime(src)] + [os.path.getmtime(o) for o in objs])
                if (not os.path.exists(exe)) or os.path.getmtime(exe) < newest:
                    cmd = cbase + ["-O2", "-I", LUA_SRC, "-o", exe, src] + objs
                    if verbose:
                        sys.stderr.write(" ".join(cmd) + "\n")
                    proc = subprocess.run(cmd)
                    if proc.returncode != 0:
                        raise RuntimeError(f"failed to build {kind} tool")
                return exe
            dll, implib = ensure_windows_lua_dll(cc, target, verbose)
            newest = max(os.path.getmtime(src), os.path.getmtime(dll), os.path.getmtime(implib))
            if (not os.path.exists(exe)) or os.path.getmtime(exe) < newest:
                cmd = cbase + ["-O2", "-I", LUA_SRC, "-DLUA_BUILD_AS_DLL",
                               "-o", exe, src, implib]
                if verbose:
                    sys.stderr.write(" ".join(cmd) + "\n")
                proc = subprocess.run(cmd)
                if proc.returncode != 0:
                    raise RuntimeError(f"failed to build {kind} tool")
            shutil.copy2(dll, os.path.join(d, "lua53.dll"))
            shutil.copy2(implib, os.path.join(d, "lua53.lib"))
            return exe
        objs, is_linux, is_macos, is_windows, _ = ensure_lua_objects(cc, target, verbose)
        newest = max([os.path.getmtime(src)] + [os.path.getmtime(o) for o in objs])
        if (not os.path.exists(exe)) or os.path.getmtime(exe) < newest:
            # lua.c/luac.c need POSIX+dlopen, but not readline (use stdio input
            # fallback so no external readline dependency is required).
            defs = ["-O2", "-I", LUA_SRC]
            if is_linux or is_macos:
                defs += ["-DLUA_USE_POSIX", "-DLUA_USE_DLOPEN"]
            cmd = cbase + defs + ["-o", exe, src] + objs + ["-lm"]
            if is_linux:
                cmd += ["-ldl"]
                if not (target and "musl" in target):
                    cmd.append("-Wl,-E")
            if verbose:
                sys.stderr.write(" ".join(cmd) + "\n")
            proc = subprocess.run(cmd)
            if proc.returncode != 0:
                raise RuntimeError(f"failed to build {kind} tool")
        return exe
    except Exception as e:
        raise RuntimeError(str(e))


def build_lua_sdk(outdir, cc=None, target=None, verbose=False):
    """Install headers + liblua53 shared/static library for embedding Lua 5.3.6."""
    cc = cc or os.environ.get("AERO_CC") or "gcc"
    parts, cbase, tag, is_linux, is_macos, is_windows, cache = _tool_cache_dir(cc, target)
    incdir = os.path.join(outdir, "include")
    libdir = os.path.join(outdir, "lib")
    os.makedirs(incdir, exist_ok=True)
    os.makedirs(libdir, exist_ok=True)
    for h in ("lua.h", "luaconf.h", "lualib.h", "lauxlib.h", "lua.hpp"):
        shutil.copy2(os.path.join(LUA_SRC, h), os.path.join(incdir, h))
    try:
        if is_windows:
            dll, implib = ensure_windows_lua_dll(cc, target, verbose)
            shutil.copy2(dll, os.path.join(libdir, "lua53.dll"))
            shutil.copy2(implib, os.path.join(libdir, "lua53.lib"))
            return libdir
        objs, is_linux, is_macos, is_windows, _ = ensure_lua_objects(cc, target, verbose, pic=True)
        ext = ".dylib" if is_macos else ".so"
        shared = os.path.join(libdir, "liblua53" + ext)
        cmd = cbase + ["-shared", "-o", shared] + objs + ["-lm"]
        if is_linux:
            cmd += ["-ldl"]
        if verbose:
            sys.stderr.write(" ".join(cmd) + "\n")
        proc = subprocess.run(cmd)
        if proc.returncode != 0:
            raise RuntimeError("failed to build shared liblua53")
        # static archive (use zig ar for zig toolchains, system ar otherwise)
        exe0 = os.path.basename(parts[0])
        is_zig = exe0 == "zig" or parts[0].endswith("/zig")
        ar = ([parts[0], "ar"] if is_zig else [shutil.which("ar") or "ar"])
        static = os.path.join(libdir, "liblua53.a")
        cmd = ar + ["rcs", static] + objs
        if verbose:
            sys.stderr.write(" ".join(cmd) + "\n")
        proc = subprocess.run(cmd)
        if proc.returncode != 0:
            raise RuntimeError("failed to build static liblua53.a")
        return libdir
    except Exception as e:
        raise RuntimeError(str(e))


def build(src_path: str, out_path: str, emit_cpp: bool = False, verbose: bool = False,
          opt: str = "-O3", march: bool = True, extra_flags=None, associative: bool = True,
          cc: str = None, target: str = None, openmp: bool = True, mode: str = "auto"):
    with open(src_path, "r", encoding="utf-8") as f:
        src = f.read()
    base = os.path.abspath(out_path)
    keep_cpp = emit_cpp or base.endswith(".cpp")
    if base.endswith(".cpp"):
        cpp_path = base
        exe_path = base[:-4]
    else:
        cpp_path = base + ".aero.cpp"
        exe_path = base
    workdir = None
    if not keep_cpp:
        workdir = tempfile.mkdtemp(prefix="aero_")
        cpp_path = os.path.join(workdir, "program.cpp")

    use_std = mode == "standard"
    cpp = None
    res = ts = None
    if not use_std:
        try:
            cpp, res, ts = compile_source(src, src_path)
        except Exception as e:
            if mode == "fast":
                sys.stderr.write(f"aero: compile error: {e}\n")
                return 1
            if verbose:
                sys.stderr.write(f"aero: fast front end rejected program ({e}); using standard Lua mode\n")
            use_std = True
        if (not use_std) and mode == "auto":
            ok, reason = fast_mode_compatible(res, ts)
            if not ok:
                if verbose:
                    sys.stderr.write(f"aero: `{reason}` requires standard mode; embedding official Lua 5.3.6\n")
                use_std = True
    if use_std:
        return _build_standard(src_path, src, cpp_path, exe_path, opt, verbose, cc, target,
                               march and not target, openmp)
    if base.endswith(".cpp"):
        with open(cpp_path, "w", encoding="utf-8") as f:
            f.write(cpp)
        return 0
    with open(cpp_path, "w", encoding="utf-8") as f:
        f.write(cpp)
    cc = cc or os.environ.get("AERO_CC") or "g++"
    cc_parts = shlex.split(cc)
    if os.path.basename(cc_parts[0]) == "zig" or cc_parts[0].endswith("/zig"):
        cc_parts.append("c++")
    if target:
        cc_parts.extend(["-target", target])
        march = False
    cmd = cc_parts + ["-std=c++17", opt, "-I", RUNTIME_DIR, "-o", exe_path, cpp_path]
    if march:
        cmd.insert(len(cc_parts) + 2, "-march=native")
    # Contraction changes printed/branch results when floating-point values
    # drive control flow; enable it only for pure numeric kernels.
    if associative and "// AERO_FP_CONTRACT_FAST" in cpp:
        cmd.append("-ffp-contract=fast")
    else:
        cmd.append("-ffp-contract=off")
    if associative:
        # Allow reassociation of floating-point sums so loops can vectorize.
        cmd.extend(["-fassociative-math", "-fno-signed-zeros", "-fno-trapping-math"])
    if openmp and "// AERO_OPENMP" in cpp:
        cmd.append("-fopenmp")
    if extra_flags:
        cmd.extend(extra_flags)
    if verbose:
        sys.stderr.write(" ".join(cmd) + "\n")
    proc = subprocess.run(cmd)
    if proc.returncode != 0:
        sys.stderr.write("aero: C++ compilation failed\n")
        return proc.returncode
    if verbose:
        sys.stderr.write(f"aero: built {exe_path}\n")
    return 0


def build_cmodule(src_path, out_path=None, cc=None, target=None, opt="-O2", verbose=False):
    """Compile a Lua 5.3 C extension module (.so/.dll/.bundle) against the
    bundled Lua 5.3.6 headers. On Windows this links against the generated
    lua53.lib and places lua53.dll/lua53.lib next to the module."""
    cc_arg = cc or os.environ.get("AERO_CC") or "gcc"
    _, cbase, _, is_linux, is_macos, is_windows = _toolchain(cc_arg, target)
    ext = ".dll" if is_windows else ".so"
    if out_path is None:
        out_path = os.path.splitext(os.path.basename(src_path))[0] + ext
    outdir = os.path.dirname(os.path.abspath(out_path))
    if outdir:
        os.makedirs(outdir, exist_ok=True)
    cmd = cbase + [opt, "-I", LUA_SRC, "-DLUA_BUILD_AS_DLL"] if is_windows else cbase + [opt, "-I", LUA_SRC]
    if is_windows:
        try:
            dll, implib = ensure_windows_lua_dll(cc_arg, target, verbose)
        except Exception as e:
            sys.stderr.write(f"aero: {e}\n")
            return 1
        cmd += ["-shared", src_path, implib, "-o", out_path]
        if verbose:
            sys.stderr.write(" ".join(cmd) + "\n")
        proc = subprocess.run(cmd)
        if proc.returncode != 0:
            sys.stderr.write("aero: C module compilation failed\n")
            return proc.returncode
        shutil.copy2(dll, os.path.join(outdir, "lua53.dll"))
        shutil.copy2(implib, os.path.join(outdir, "lua53.lib"))
        # Zig emits a .pdb and an import library for the module itself; neither
        # is needed to load it, so keep the output directory tidy.
        for junk in (out_path + ".pdb", os.path.splitext(out_path)[0] + ".pdb",
                     os.path.splitext(out_path)[0] + ".lib"):
            try:
                os.remove(junk)
            except OSError:
                pass
    elif is_macos:
        cmd += ["-dynamiclib", "-fPIC", "-undefined", "dynamic_lookup", src_path, "-o", out_path]
        if verbose:
            sys.stderr.write(" ".join(cmd) + "\n")
        proc = subprocess.run(cmd)
        if proc.returncode != 0:
            sys.stderr.write("aero: C module compilation failed\n")
            return proc.returncode
    else:
        cmd += ["-shared", "-fPIC", src_path, "-o", out_path]
        if is_linux:
            cmd += ["-lm", "-ldl"]
        if verbose:
            sys.stderr.write(" ".join(cmd) + "\n")
        proc = subprocess.run(cmd)
        if proc.returncode != 0:
            sys.stderr.write("aero: C module compilation failed\n")
            return proc.returncode
    if verbose:
        sys.stderr.write(f"aero: built C module {out_path}\n")
    return 0


def main(argv=None):
    raw_args = list(sys.argv[1:] if argv is None else argv)
    if raw_args and raw_args[0] in ("lua", "luac"):
        kind = raw_args[0]
        args = raw_args[1:]
        if args and args[0] == "--":
            args = args[1:]
        try:
            tool = build_lua_tool(kind, cc=os.environ.get("AERO_CC"), target=os.environ.get("AERO_TARGET"), verbose=False)
        except Exception as e:
            sys.stderr.write(f"aero: {e}\n")
            return 1
        try:
            return subprocess.call([tool] + args)
        except OSError as e:
            sys.stderr.write(f"aero: cannot execute {tool} on this host ({e}); cross-compiled tools must be run on their target OS/arch (use wine64/qemu-user for emulation)\n")
            return 1
    ap = argparse.ArgumentParser(prog="aero", description="Aerolite: AOT Lua compiler with full Lua 5.3 standard mode")
    sub = ap.add_subparsers(dest="cmd")
    b = sub.add_parser("build", help="compile a Lua file to a native executable")
    b.add_argument("file")
    b.add_argument("-o", "--output", default="a.out")
    b.add_argument("--mode", choices=["auto", "fast", "standard"], default="auto",
                   help="auto: fast native path when safe, else full Lua 5.3.6 mode; fast: force native; standard: force complete Lua 5.3.6")
    b.add_argument("--std", action="store_true", help="alias for --mode standard")
    b.add_argument("--emit-cpp", action="store_true", help="keep generated C++ next to the binary")
    b.add_argument("--no-native", action="store_true", help="do not pass -march=native")
    b.add_argument("--strict-fp", action="store_true", help="keep strict floating-point association")
    b.add_argument("--O", default="-O3")
    b.add_argument("--cc", default=None, help="C++ compiler command (use 'zig' for cross builds)")
    b.add_argument("--target", default=None, help="zig target triple, e.g. aarch64-linux-musl")
    b.add_argument("--no-openmp", action="store_true", help="disable OpenMP (e.g. for zig cross builds)")
    b.add_argument("-v", "--verbose", action="store_true")
    r = sub.add_parser("run", help="compile and run")
    r.add_argument("file")
    r.add_argument("args", nargs=argparse.REMAINDER)
    r.add_argument("--mode", choices=["auto", "fast", "standard"], default="auto")
    r.add_argument("--std", action="store_true")
    r.add_argument("--emit-cpp", action="store_true")
    r.add_argument("--keep", action="store_true")
    p = sub.add_parser("cpp", help="emit generated C++ to stdout")
    p.add_argument("file")
    p.add_argument("--mode", choices=["auto", "fast", "standard"], default="fast")
    q = sub.add_parser("infer", help="print inferred function signatures")
    q.add_argument("file")
    m = sub.add_parser("build-module", aliases=["module"], help="compile a Lua 5.3 C extension module (.so/.dll)")
    m.add_argument("file")
    m.add_argument("-o", "--output", default=None, help="output shared library (default: <stem>.so/.dll)")
    m.add_argument("--cc", default=None, help="C compiler command (use 'zig' for cross builds)")
    m.add_argument("--target", default=None, help="zig target triple, e.g. x86_64-windows-gnu, aarch64-linux-gnu")
    m.add_argument("--O", default="-O2")
    m.add_argument("-v", "--verbose", action="store_true")
    lp = sub.add_parser("lua", help="run the official Lua 5.3.6 CLI: REPL, -e/-l/-i, scripts")
    lp.add_argument("args", nargs=argparse.REMAINDER)
    lp.add_argument("--cc", default=None)
    lp.add_argument("--target", default=None)
    lc = sub.add_parser("luac", help="run the official Lua 5.3.6 bytecode compiler")
    lc.add_argument("args", nargs=argparse.REMAINDER)
    lc.add_argument("--cc", default=None)
    lc.add_argument("--target", default=None)
    sd = sub.add_parser("sdk", help="install Lua 5.3.6 headers and embeddable liblua53")
    sd.add_argument("-o", "--output", default="lua53-sdk")
    sd.add_argument("--cc", default=None)
    sd.add_argument("--target", default=None)
    sd.add_argument("-v", "--verbose", action="store_true")
    sub.add_parser("version")

    ns = ap.parse_args(argv)
    if ns.cmd == "version":
        print("Aerolite 0.4.0 (aero) — fast AOT + official Lua 5.3.6 standard mode + C modules + host tools/SDK")
        return 0
    if ns.cmd in ("cpp", "infer"):
        with open(ns.file, "r", encoding="utf-8") as f:
            src = f.read()
        if ns.cmd == "cpp" and getattr(ns, "mode", "fast") == "standard":
            sys.stdout.write(generate_std_cpp(src, ns.file)); return 0
        try:
            cpp, res, ts = compile_source(src, ns.file)
        except Exception as e:
            sys.stderr.write(f"aero: compile error: {e}\n")
            return 1
        if ns.cmd == "cpp":
            sys.stdout.write(cpp)
        else:
            for fn in res.funcs:
                ps = ", ".join(f"{p.name}:{(p.ty or ts and '?')}" for p in fn.params)
                rts = ", ".join(str(t) for t in fn.return_types)
                print(f"fn{fn.id} {fn.name_hint}({ps}) -> ({rts})")
                for s in fn.locals:
                    if s.kind in ("local", "loop"):
                        print(f"    {s.name}:{s.ty} captured={s.captured}")
        return 0
    if ns.cmd in ("build-module", "module"):
        return build_cmodule(ns.file, ns.output, cc=ns.cc, target=ns.target, opt=ns.O, verbose=ns.verbose)
    if ns.cmd in ("lua", "luac"):
        args = list(ns.args)
        if args and args[0] == "--":
            args = args[1:]
        try:
            tool = build_lua_tool(ns.cmd, cc=ns.cc, target=ns.target, verbose=False)
        except Exception as e:
            sys.stderr.write(f"aero: {e}\n")
            return 1
        try:
            return subprocess.call([tool] + args)
        except OSError as e:
            sys.stderr.write(f"aero: cannot execute {tool} on this host ({e})\n")
            return 1
    if ns.cmd == "sdk":
        try:
            libdir = build_lua_sdk(ns.output, cc=ns.cc, target=ns.target, verbose=ns.verbose)
        except Exception as e:
            sys.stderr.write(f"aero: {e}\n")
            return 1
        print(f"Aerolite Lua 5.3.6 SDK written to {os.path.abspath(ns.output)}")
        print(f"  headers: {os.path.join(os.path.abspath(ns.output), 'include')}")
        print(f"  libs:    {os.path.abspath(libdir)}")
        return 0
    if ns.cmd == "build":
        mode = "standard" if ns.std else ns.mode
        return build(ns.file, ns.output, emit_cpp=ns.emit_cpp, verbose=ns.verbose,
                     opt=ns.O, march=not ns.no_native and not ns.target, associative=not ns.strict_fp,
                     cc=ns.cc, target=ns.target, openmp=not ns.no_openmp, mode=mode)
    if ns.cmd == "run":
        args = list(ns.args)
        if args and args[0] == "--":
            args = args[1:]
        exe = os.path.abspath(ns.file) + ".aero.bin"
        if not ns.keep:
            exe = tempfile.mktemp(prefix="aero_bin_")
        mode = "standard" if ns.std else ns.mode
        rc = build(ns.file, exe, emit_cpp=ns.emit_cpp, verbose=False, march=True, mode=mode)
        if rc != 0:
            return rc
        try:
            proc = subprocess.run([exe] + args)
            return proc.returncode
        finally:
            if not ns.keep:
                try:
                    os.unlink(exe)
                except OSError:
                    pass
    ap.print_help()
    return 2


if __name__ == "__main__":
    sys.exit(main())
