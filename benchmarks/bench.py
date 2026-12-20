#!/usr/bin/env python3
"""Aerolite vs LuaJIT benchmark harness.

Builds each benchmark with aero, runs both engines, checks identical stdout,
and reports median/min wall-clock time and speedup over repeated rounds.
"""
import argparse, hashlib, json, os, shutil, statistics, subprocess, sys, tempfile, time
ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
BENCH = os.path.join(ROOT, "benchmarks", "lua")
CASES = [
    ("fannkuchredux", "11"),
    ("spectralnorm", "1000"),
    ("nbody", "1000000"),
    ("binarytrees", "16"),
    ("mandelbrot", "1600"),
]

def timed(cmd, cwd=None):
    t0 = time.perf_counter()
    p = subprocess.run(cmd, cwd=cwd, stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=600)
    dt = time.perf_counter() - t0
    if p.returncode != 0:
        raise RuntimeError(f"command failed ({p.returncode}): {' '.join(cmd)}\n{p.stderr.decode(errors='replace')[-500:]}")
    return dt, p.stdout

def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--rounds", type=int, default=5)
    ap.add_argument("--warmup", type=int, default=1)
    ap.add_argument("--luajit", default="/tmp/LuaJIT/src/luajit")
    ap.add_argument("--out", default=os.path.join(ROOT, "benchmarks", "results.json"))
    ap.add_argument("--md", default=os.path.join(ROOT, "benchmarks", "RESULTS.md"))
    ns = ap.parse_args()
    if not os.path.exists(ns.luajit):
        ns.luajit = shutil.which("luajit") or ns.luajit
    tmp = tempfile.mkdtemp(prefix="aero_bench_")
    results = []
    for name, arg in CASES:
        src = os.path.join(BENCH, name + ".lua")
        exe = os.path.join(tmp, name)
        subprocess.run([sys.executable, "-m", "compiler.cli", "build", src, "-o", exe, "--mode", "fast"], cwd=ROOT, check=True)
        # correctness
        _, a_out = timed([exe, arg])
        _, j_out = timed([ns.luajit, src, arg])
        same = a_out == j_out
        for _ in range(ns.warmup):
            timed([exe, arg]); timed([ns.luajit, src, arg])
        at, jt = [], []
        for _ in range(ns.rounds):
            d, _ = timed([exe, arg]); at.append(d)
            d, _ = timed([ns.luajit, src, arg]); jt.append(d)
        am, jm = statistics.median(at), statistics.median(jt)
        row = {
            "benchmark": name, "arg": arg, "rounds": ns.rounds,
            "aero_times_s": at, "luajit_times_s": jt,
            "aero_median_s": am, "luajit_median_s": jm,
            "aero_min_s": min(at), "luajit_min_s": min(jt),
            "aero_stdev_s": statistics.stdev(at) if len(at) > 1 else 0.0,
            "luajit_stdev_s": statistics.stdev(jt) if len(jt) > 1 else 0.0,
            "speedup_median": jm / am, "speedup_min": min(jt) / min(at),
            "stdout_identical": same, "stdout_sha256": hashlib.sha256(a_out).hexdigest(),
        }
        results.append(row)
        print(f"{name:15s} aero={am:.6f}s luajit={jm:.6f}s speedup={row['speedup_median']:.2f}x identical={same}", flush=True)
    geo = 1.0
    for r in results: geo *= r["speedup_median"]
    geo = geo ** (1.0 / len(results))
    payload = {"cpu_count": os.cpu_count(), "engine": "aero 0.2 (fast AOT mode)", "results": results, "geomean_speedup_median": geo}
    with open(ns.out, "w") as f: json.dump(payload, f, indent=2)
    lines = ["# Aerolite vs LuaJIT 2.1 benchmark results", "",
             f"Host logical CPUs: {os.cpu_count()} · rounds per benchmark: {ns.rounds} (after {ns.warmup} warm-up)",
             "", "| Benchmark | Arg | aero median (s) | LuaJIT median (s) | Speedup (median) | Speedup (min) | Output identical |",
             "|---|---:|---:|---:|---:|---:|:---:|"]
    for r in results:
        lines.append(f"| {r['benchmark']} | {r['arg']} | {r['aero_median_s']:.6f} | {r['luajit_median_s']:.6f} | **{r['speedup_median']:.2f}x** | {r['speedup_min']:.2f}x | {'yes' if r['stdout_identical'] else 'NO'} |")
    lines += ["", f"Geometric-mean speedup (medians): **{geo:.2f}x**", "",
              "All timings are wall-clock process time measured by `benchmarks/bench.py`. Stdout is compared byte-for-byte against LuaJIT."]
    with open(ns.md, "w") as f: f.write("\n".join(lines) + "\n")
    shutil.rmtree(tmp, ignore_errors=True)
    return 0 if all(r["stdout_identical"] for r in results) else 1

if __name__ == "__main__":
    sys.exit(main())
