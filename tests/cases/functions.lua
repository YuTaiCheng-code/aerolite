-- Functions, recursion, closures, multiple returns and varargs.
local function fib(n)
  if n < 2 then return n end
  return fib(n - 1) + fib(n - 2)
end
print(fib(15))
local function counter(start)
  local n = start
  return function(step)
    n = n + (step or 1)
    return n
  end
end
local c = counter(10)
print(c(), c(5), c())
local function multi() return 1, 2, 3 end
local a, b, c2 = multi()
print(a, b, c2)
local function sum(...)
  local s = 0
  for i = 1, select("#", ...) do s = s + select(i, ...) end
  return s, select("#", ...)
end
local s, n = sum(1, 2, 3, 4)
print(s, n)
local function tail(...) return select(2, ...) end
print(tail("a", "b", "c"))
local function apply(f, x) return f(x) end
print(apply(function(y) return y * y end, 9))
local function named(a, b) return a * 10 + b end
print(named(4, 2))
