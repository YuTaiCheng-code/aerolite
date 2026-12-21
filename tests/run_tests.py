#!/usr/bin/env python3
"""Aerolite regression suite.

- tests/cases/*.lua       -> compiled with `--mode fast` (native AOT path)
- tests/cases_std/*.lua   -> compiled with default `--mode auto` (should route
                             to the embedded official Lua 5.3.6 engine for full
                             language/stdlib features)
Both are compared byte-for-byte against system Lua 5.3.
"""
import glob, os, shutil, subprocess, sys, tempfile
ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
REF = shutil.which("lua5.3") or shutil.which("lua")

def run_group(cases, mode, tmp, extra_args=None):
    failed = 0
    extra_args = extra_args or []
    for case in cases:
        name = os.path.relpath(case, ROOT)
        exe = os.path.join(tmp, mode + "_" + os.path.basename(case)[:-4])
        cp = subprocess.run([sys.executable, "-m", "compiler.cli", "build", case, "-o", exe, "--mode", mode],
                            cwd=ROOT, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
        if cp.returncode != 0:
            print(f"FAIL [{mode}] {name}: compile error\n{cp.stderr[-800:]}")
            failed += 1; continue
        run = subprocess.run([exe] + extra_args, cwd=ROOT, stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=60)
        if REF:
            ref = subprocess.run([REF, case] + extra_args, cwd=ROOT, stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=60)
            # Reference must itself succeed; compares stdout and exit status.
            ok = ref.returncode == 0 and run.returncode == ref.returncode and run.stdout == ref.stdout
        else:
            ok = run.returncode == 0
        if ok:
            print(f"PASS [{mode}] {name}")
        else:
            failed += 1
            print(f"FAIL [{mode}] {name}: rc={run.returncode} stderr={run.stderr[-300:]!r}")
            print("  aero:", repr(run.stdout))
            if REF: print("  ref :", repr(ref.stdout))
    return failed

def main():
    fast_cases = sorted(glob.glob(os.path.join(ROOT, "tests", "cases", "*.lua")))
    std_cases = sorted(glob.glob(os.path.join(ROOT, "tests", "cases_std", "*.lua")))
    tmp = tempfile.mkdtemp(prefix="aero_tests_")
    failed = run_group(fast_cases, "fast", tmp)
    # Fast-subset programs must also behave identically on the standard engine.
    failed += run_group(fast_cases, "standard", tmp)
    failed += run_group(std_cases, "auto", tmp)
    # Explicit standard mode must also run the full suite correctly.
    failed += run_group(std_cases, "standard", tmp)
    total = 2 * len(fast_cases) + 2 * len(std_cases)
    # Native C extension module tests: build a shared library against the
    # vendored Lua 5.3 headers, then require/loadlib it from generated
    # auto-fallback and standard-mode executables. System lua5.3 is the
    # reference when available.
    cmod_src = os.path.join(ROOT, "tests", "cmodules", "aero_testmod.c")
    cmod_case = os.path.join(ROOT, "tests", "cases_cmodule", "cmodule.lua")
    cc = os.environ.get("CC") or shutil.which("gcc") or shutil.which("cc")
    ext = ".dll" if sys.platform.startswith("win") else ".so"
    if cc and os.path.exists(cmod_src) and os.path.exists(cmod_case):
        cmod = os.path.join(tmp, "aero_testmod" + ext)
        if sys.platform == "darwin":
            cc_cmd = [cc, "-dynamiclib", "-undefined", "dynamic_lookup"]
        elif sys.platform.startswith("win"):
            cc_cmd = [cc, "-shared"]
        else:
            cc_cmd = [cc, "-shared", "-fPIC"]
        cc_cmd += ["-I", os.path.join(ROOT, "vendor", "lua-5.3.6", "src"), cmod_src, "-o", cmod]
        cp = subprocess.run(cc_cmd, cwd=ROOT, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
        if cp.returncode != 0:
            print(f"FAIL [cmodule] build error: {cp.stderr[-500:]}")
            failed += 2
        else:
            failed += run_group([cmod_case], "auto", tmp, [tmp])
            failed += run_group([cmod_case], "standard", tmp, [tmp])
        total += 2
    else:
        print("SKIP [cmodule] no C compiler available")
    shutil.rmtree(tmp, ignore_errors=True)
    print(f"\n{total - failed}/{total} passed")
    return 1 if failed else 0

if __name__ == "__main__":
    sys.exit(main())
