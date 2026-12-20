-- This program is parseable by the fast front end, but uses metatables,
-- full pattern matching, coroutines and math.random, so auto mode must route
-- it to the embedded official Lua 5.3.6 engine.
local mt = {
  __newindex = function(t, k, v) rawset(t, k, v + 1) end,
  __call = function(_, x) return x * 3 end,
}
local t = setmetatable({}, mt)
t.a = 4
print("meta", t.a, t(7))

print("pattern", string.match("id=12345;ok", "id=(%d+)"))
print("gsub", string.gsub("a1b22c333", "%d+", "#"))
print("find", string.find("hello world", "o w"))

local co = coroutine.create(function(x) coroutine.yield(x + 1); return x + 2 end)
local _, a = coroutine.resume(co, 10)
local _, b = coroutine.resume(co)
print("coroutine", a, b, coroutine.status(co))

math.randomseed(12345)
print("random", math.random(1, 100), math.random(1, 100), math.random())

print("env", type(_G), _VERSION)
local f = load("return 6 * 7", "=x")
print("load", f())
print("xpcall", xpcall(function() error("oops") end, function(m) return "handled:" .. m end))
