#!/usr/bin/env python3
"""Aerolite Python driver: compile a Lua source file to C++ and build it."""
import argparse
import os
import subprocess
import sys
import tempfile

from .lexer import lex
from .parser import parse
from .resolver import resolve
from .typesys import infer_types
from .codegen import generate_cpp

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
RUNTIME_DIR = os.path.join(ROOT, "runtime")


def compile_source(src: str, filename: str = "<chunk>"):
    chunk = parse(src, filename)
    res = resolve(chunk)
    ts = infer_types(res)
    cpp = generate_cpp(res, ts)
    return cpp, res, ts


def build(src_path: str, out_path: str, emit_cpp: bool = False, verbose: bool = False,
          opt: str = "-O3", march: bool = True, extra_flags=None, associative: bool = True,
          cc: str = None, target: str = None, openmp: bool = True):
    with open(src_path, "r", encoding="utf-8") as f:
        src = f.read()
    try:
        cpp, res, ts = compile_source(src, src_path)
    except Exception as e:
        sys.stderr.write(f"aero: compile error: {e}\n")
        return 1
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
    with open(cpp_path, "w", encoding="utf-8") as f:
        f.write(cpp)
    if base.endswith(".cpp"):
        return 0
    cc = cc or os.environ.get("AERO_CC") or "g++"
    cc_parts = cc.split()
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


def main(argv=None):
    ap = argparse.ArgumentParser(prog="aero", description="Aerolite: ahead-of-time Lua compiler")
    sub = ap.add_subparsers(dest="cmd")
    b = sub.add_parser("build", help="compile a Lua file to a native executable")
    b.add_argument("file")
    b.add_argument("-o", "--output", default="a.out")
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
    r.add_argument("--emit-cpp", action="store_true")
    r.add_argument("--keep", action="store_true")
    p = sub.add_parser("cpp", help="emit generated C++ to stdout")
    p.add_argument("file")
    q = sub.add_parser("infer", help="print inferred function signatures")
    q.add_argument("file")
    sub.add_parser("version")

    ns = ap.parse_args(argv)
    if ns.cmd == "version":
        print("Aerolite 0.1 (aero)")
        return 0
    if ns.cmd in ("cpp", "infer"):
        with open(ns.file, "r", encoding="utf-8") as f:
            src = f.read()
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
    if ns.cmd == "build":
        return build(ns.file, ns.output, emit_cpp=ns.emit_cpp, verbose=ns.verbose,
                     opt=ns.O, march=not ns.no_native and not ns.target, associative=not ns.strict_fp,
                     cc=ns.cc, target=ns.target, openmp=not ns.no_openmp)
    if ns.cmd == "run":
        args = list(ns.args)
        if args and args[0] == "--":
            args = args[1:]
        exe = os.path.abspath(ns.file) + ".aero.bin"
        if not ns.keep:
            exe = tempfile.mktemp(prefix="aero_bin_")
        rc = build(ns.file, exe, emit_cpp=ns.emit_cpp, verbose=False, march=True)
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