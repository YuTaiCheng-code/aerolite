-- Minimal Aerolite example.
local function fib(n)
  if n < 2 then return n end
  return fib(n - 1) + fib(n - 2)
end
local names = {"aero", "lua", "native"}
for i, name in ipairs(names) do
  io.write(i, ": ", name, "\n")
end
print("fib(20) =", fib(20))
