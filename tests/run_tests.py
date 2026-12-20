#!/usr/bin/env python3
"""Aerolite regression suite: compiles every tests/cases/*.lua, runs it, and
compares stdout byte-for-byte with the system Lua 5.3 reference interpreter."""
import glob, os, shutil, subprocess, sys, tempfile
ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
REF = shutil.which("lua5.3") or shutil.which("lua")

def main():
    cases = sorted(glob.glob(os.path.join(ROOT, "tests", "cases", "*.lua")))
    failed = 0
    tmp = tempfile.mkdtemp(prefix="aero_tests_")
    for case in cases:
        name = os.path.basename(case)
        exe = os.path.join(tmp, name[:-4])
        cp = subprocess.run([sys.executable, "-m", "compiler.cli", "build", case, "-o", exe],
                            cwd=ROOT, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
        if cp.returncode != 0:
            print(f"FAIL {name}: compile error\n{cp.stderr[-800:]}")
            failed += 1; continue
        run = subprocess.run([exe], stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=60)
        if REF:
            ref = subprocess.run([REF, case], stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=60)
            ok = run.returncode == ref.returncode and run.stdout == ref.stdout
        else:
            ok = run.returncode == 0
        if ok:
            print(f"PASS {name}")
        else:
            failed += 1
            print(f"FAIL {name}: rc={run.returncode} stderr={run.stderr[-300:]!r}")
            print("  aero:", repr(run.stdout))
            if REF: print("  ref :", repr(ref.stdout))
    shutil.rmtree(tmp, ignore_errors=True)
    print(f"\n{len(cases)-failed}/{len(cases)} passed")
    return 1 if failed else 0

if __name__ == "__main__":
    sys.exit(main())
