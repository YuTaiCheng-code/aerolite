# Aerolite vs LuaJIT 2.1 benchmark results

Host logical CPUs: 2 · rounds per benchmark: 5 (after 1 warm-up)

| Benchmark | Arg | aero median (s) | LuaJIT median (s) | Speedup (median) | Speedup (min) | Output identical |
|---|---:|---:|---:|---:|---:|:---:|
| fannkuchredux | 11 | 1.593630 | 3.356947 | **2.11x** | 2.08x | yes |
| spectralnorm | 1000 | 0.007917 | 0.045342 | **5.73x** | 6.01x | yes |
| nbody | 1000000 | 0.047981 | 0.103118 | **2.15x** | 2.15x | yes |
| binarytrees | 16 | 0.056024 | 0.552821 | **9.87x** | 9.86x | yes |
| mandelbrot | 1600 | 0.068051 | 0.148643 | **2.18x** | 2.19x | yes |

Geometric-mean speedup (medians): **3.54x**

All timings are wall-clock process time measured by `benchmarks/bench.py`. Stdout is compared byte-for-byte against LuaJIT.
