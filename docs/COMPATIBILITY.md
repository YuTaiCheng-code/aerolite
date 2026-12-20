# Aerolite 0.1 Compatibility Matrix

Aerolite implements a pragmatic Lua 5.3 subset aimed at algorithmic/numeric programs. The test suite (`tests/cases/*.lua`) is the authoritative regression contract and compares output with `lua5.3`.

## Supported

- Values: `nil`, booleans, integers (64-bit), doubles, strings, tables, functions.
- Lexing: decimal/hex integers, floats (incl. exponents), short/long strings, `--` and `--[[ ]]` comments.
- Statements: `local`, assignments (including multiple targets and swaps), `local function` / `function`, `do`, `while`, `repeat ... until`, numeric `for` (positive/negative/non-unit steps), generic `for` with `pairs`/`ipairs`, `if/elseif/else`, `return`, `break`, call statements.
- Expressions: arithmetic (`+ - * / // % ^`), bitwise (`& | ~ << >>`), comparisons, `and`/`or`/`not`, concatenation, length `#`, table constructors (array/record/hash fields, mixed), indexing, calls, method calls (`obj:name(...)` syntax), anonymous functions, varargs `...`, multiple returns.
- Functions: recursion, lexical closures/upvalues, multiple returns, varargs + `select`, last-argument expansion (`f(g())`, `print(string.find(...))`), tail forwarding via `return select(...)`/`unpack(...)` (dynamic `ArgsVec` return ABI).
- Tables: dense arrays 1..n, string-keyed fields/records, integer/string/bool/hash keys, `#`, `table.insert/remove/concat/sort/unpack/pack`, `pairs`/`ipairs`/`next`.
- Strings: `len/#`, `sub`, `upper`, `lower`, `reverse`, `rep`, `byte`, `char`, `format` (subset of `%d %f %g %s %x %q`-style formatting), plain `find`, plain `gsub` (returns replaced string, count). In 0.1 `find`/`gsub` do not implement Lua pattern classes/captures.
- Math: `sqrt sin cos tan asin acos atan exp log log10 sinh cosh tanh log2 log1p expm1 cbrt floor ceil abs max min pow fmod atan2 modf mod`.
- IO/OS: `print`, `io.write`, `arg` table, `os.clock`, `os.time`.
- Errors/protection: `error`, `assert`, `pcall`, custom `function` errors, numeric coercion for arithmetic strings, `type`, `tostring`, `tonumber`, `rawget`, `rawset`, `rawequal`, `getmetatable`, `setmetatable`.
- Metatables: arithmetic metamethods (`__add __sub __mul __div __mod __pow __unm __idiv`), comparisons (`__eq __lt __le`, reversed `__lt` for `<=`), `__index` (table or function), `__tostring`. Fast static paths may bypass metatables when types are statically proven; table/record values with metatables use dynamic dispatch.

## Not supported / known differences

- No coroutines (`coroutine.*`), `goto`/labels, `yield`.
- No `load`, `loadstring`, `loadfile`, `dofile`, `require`, modules/packages.
- No `debug.*`, `string.dump`, `string.match/gmatch`, `string.pack/unpack`, UTF-8 library, `os` beyond clock/time, `io` beyond write.
- No userdata, threads, weak tables, finalizers/`__gc`.
- `string.find`/`string.gsub` are plain substring operations (no Lua patterns/anchors/captures); `string.format` covers common specifiers only. `string.gsub` returns `(newstring, count)` but no pattern-driven replacement functions.
- `math.type`/`math.tointeger` are placeholders; `__mod`, etc. may not match all Lua 5.3 type-error messages.
- `pcall` error messages omit the `file:line:` prefix; errors from typed bounds checks may differ in wording from Lua.
- Memory is never collected (arena); `collectgarbage` is a stub returning 0. Programs with unbounded allocation growth are not suited.
- `array index out of bounds` errors on typed-array hot paths instead of returning nil for out-of-range reads.
- Numeric formatting follows LuaJIT-style minimal formatting (`1024.0` prints as `1024`); system Lua 5.3 prints `1024.0`. Tests use `string.format` where float formatting must match across versions.
- Associative float reassociation is on by default; use `--strict-fp` for strict association. `mandelbrot`'s FMA peephole is part of the numeric codegen path.
- `AERO_NO_VEC` only takes effect on GCC; Clang/Zig cross builds run without that attribute.
- Cross-compiled binaries built with Zig currently require `--no-openmp` (no OpenMP runtime bundled); single-threaded code is still fully functional.
