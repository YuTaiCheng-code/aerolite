# Benchmark Methodology

- Harness: `benchmarks/bench.py` (Python 3 standard library only).
- Cases: `benchmarks/lua/{fannkuchredux,spectralnorm,nbody,binarytrees,mandelbrot}.lua` with fixed arguments (11, 1000, 1000000, 16, 1600).
- Build: for each case, the harness invokes `python3 -m compiler.cli build <src> -o <tmp>/<name> --mode fast` (`g++ -std=c++17 -O3 -march=native`, associative FP, OpenMP when marker present, FMA fast marker only when no FP comparisons). The fast engine is unchanged from 0.1.0; the numbers in `RESULTS.md` were measured on that engine on this host and remain the fast-path reference. Standard mode (`--mode standard`) runs the official Lua 5.3.6 interpreter and is not part of the LuaJIT speedup comparison.
- Correctness: first run's stdout bytes are compared with LuaJIT 2.1 stdout; the harness fails if any differ.
- Timing: 1 warm-up run of each engine, then `--rounds` (default 5) alternating aero and LuaJIT subprocess runs, measured with `time.perf_counter()` around `subprocess.run`. Reports median, min, and sample standard deviation; speedup uses medians and min.
- Environment: 2 logical vCPUs (AMD EPYC 9Y25 VM), GCC 11.4.0, LuaJIT 2.1 at `/tmp/LuaJIT/src/luajit`.
- Caveats: spectralnorm and mandelbrot are very short (~7–70 ms), so process startup and scheduler noise have larger relative effect; re-run on the target host before drawing hardware-specific conclusions.
- Results are stored in `benchmarks/RESULTS.md` and raw samples in `benchmarks/results.json`.

## Historical tuning notes

- `-O3` auto-vectorization made fannkuchredux slower; `-fno-tree-vectorize` globally hurt float kernels. Applying `__attribute__((optimize("no-tree-vectorize")))` only to integer-only functions (transitive call-graph analysis) recovered ~2.1x while preserving nbody/spectralnorm vectorization.
- Global `-ffp-contract=fast` broke byte-identical mandelbrot output at some widths (FMA contraction of `Cr`). Restricting contraction to comparison-free programs plus a targeted `std::fma` peephole for `(x+x)+c` keeps output identical.
- OpenMP outer-loop parallelism on mandelbrot gave ~1.9–2x on 2 vCPUs; `schedule(static)` was faster and more stable than `dynamic,1`.
