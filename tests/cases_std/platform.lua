-- Complete Lua 5.3 language features: goto, patterns, utf8, pack/unpack, metatables, coroutines.
local function test_goto()
  local sum = 0
  local i = 0
  ::again::
  i = i + 1
  if i <= 5 then
    if i == 3 then goto skip end
    sum = sum + i
  end
  ::skip::
  if i < 5 then goto again end
  return sum
end
print("goto", test_goto())

-- Hex floats and integer/float distinctions.
print(string.format("%.2f %.2f", 0x1p4, 0x1.8p1))
print(math.type(1), math.type(1.0), math.maxinteger > 0, math.mininteger < 0)

-- Full Lua pattern matching and captures.
local s = "name=alice, age=30, city=Paris"
print(string.match(s, "name=(%a+)"))
print(string.find("abc123def", "(%d+)"))
for word in string.gmatch("one two three", "%a+") do io.write(word, ";") end
io.write("\n")
print(string.gsub("hello world", "(%w+)", "[%1]"))
print(string.match("(a(b)c)", "%b()"))
print(string.gsub("abc", "%a", function(c) return string.upper(c) end))
print(string.match("abc", "()b()"))
print(string.find("a.b", ".", 1, true))

-- string.pack / string.packsize / string.unpack
local packed = string.pack("<i4I2f", 123456, 65000, 1.5)
print(#packed, string.packsize("<i4I2f"))
local a, b, c, pos = string.unpack("<i4I2f", packed)
print(a, b, string.format("%.1f", c), pos)

-- utf8 library.
local u = "aé€😀"
print(utf8.len(u), #u)
local codes = {}
for p, cp in utf8.codes(u) do codes[#codes + 1] = p .. ":" .. cp end
print(table.concat(codes, ","))
print(utf8.char(97, 233, 8364, 128512))
local off = utf8.offset(u, 3)
print(off, utf8.codepoint(u, off))

-- table.move and full string/table/math APIs.
local t = {1, 2, 3, 4, 5}
local moved = table.move(t, 2, 4, 1, {})
print(table.concat(moved, ","))
print(table.concat(table.move(t, 2, 4, 3), ","))
print(math.tointeger(3.0), math.tointeger(3.5), math.ult(1, -1))
print(string.format("%d %u %o %x %X %e %g %c %%", 65, 65, 8, 255, 255, 1234.5, 1234.5, 66))

-- Weak tables and __gc finalizers (deterministic after full collection).
local log = {}
do
  local obj = setmetatable({}, {__gc = function() log[#log + 1] = "finalized" end})
  obj = nil
end
collectgarbage("collect")
collectgarbage("collect")
print("gc", log[1], collectgarbage("count") > 0)

-- Metatable protocol: __newindex, __call, __len, __concat, __unm, __bnot, __pairs.
local store = {}
local proxy = setmetatable({}, {
  __newindex = function(_, k, v) store[k] = v * 2 end,
  __index = function(_, k) return store[k] end,
  __call = function(self, x) return x + 1 end,
  __len = function() return 42 end,
  __concat = function(a, b) return "cat" end,
  __unm = function() return 99 end,
  __bnot = function() return 7 end,
})
proxy.a = 5
print("meta", proxy.a, proxy(10), #proxy, proxy .. "x", -proxy, ~proxy)

local pairs_count = 0
local root = setmetatable({x = 1, y = 2}, {
  __pairs = function(t) return function(_, k) if k == nil then return "z", 9 end end, t, nil end,
  __metatable = "locked",
})
for k, v in pairs(root) do pairs_count = pairs_count + v end
print("pairs", pairs_count, getmetatable(root))

-- Coroutines: create/resume/yield/status/wrap.
local co = coroutine.create(function(a, b)
  local c = coroutine.yield(a + b)
  local d, e = coroutine.yield(c * 2)
  return d + e
end)
print(coroutine.status(co))
local o1, v1 = coroutine.resume(co, 2, 3)
local o2, v2 = coroutine.resume(co, 10)
local o3, v3 = coroutine.resume(co, 4, 5)
print(o1, v1, o2, v2, o3, v3, coroutine.status(co), coroutine.isyieldable())

local gen = coroutine.wrap(function()
  for i = 1, 3 do coroutine.yield(i * i) end
end)
print(gen(), gen(), gen())

-- load, loadfile, dofile and require (full dynamic code loading).
local fn = assert(load("return ... + 1", "chunk", "t"))
print("load", fn(41))
local tmp = os.tmpname()
local wf = assert(io.open(tmp, "w"))
wf:write("return {answer = 42}\n")
wf:close()
local loaded = assert(loadfile(tmp))
print("loadfile", loaded().answer)
os.remove(tmp)

local ok, mod = pcall(require, "tests.cases_std.lib.mod_helper")
print("require", ok, mod and mod.double(21), mod and mod.NAME)

-- debug library basics.
local function dbg(a)
  local info = debug.getinfo(1, "nSl")
  local name, val = debug.getlocal(1, 1)
  return info.what, info.currentline > 0, name, val, type(debug.traceback())
end
print("debug", dbg(123))

-- io library: open/read/lines/seek/tmpfile.
local tf = assert(io.tmpfile())
tf:write("line1\nline2\n")
tf:seek("set", 0)
print("io", tf:read("*l"), tf:read("*l"), tf:read("*l"))
tf:close()
local lines = {}
for line in io.lines("tests/cases_std/data.txt") do lines[#lines + 1] = line end
print("io.lines", table.concat(lines, "|"))

-- os library.
print("os", type(os.date("%Y-%m-%d")), os.difftime(10, 4), os.clock() >= 0, os.time({year=2020, month=1, day=1, hour=12}) > 0)
print("env", type(os.getenv("PATH")))
