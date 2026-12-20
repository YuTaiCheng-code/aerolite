-- Extended standard library coverage (Lua 5.3.6).
local t = {10, 20, x = 1}
print("raw", rawlen(t), rawlen("abc"), rawequal(1, 1), rawequal({}, {}))

local arr = {5, 2, 8, 1, 9}
table.sort(arr, function(a, b) return a > b end)
print("sort", table.concat(arr, ","))
local a = {1, 2, 3, 4, 5}
table.move(a, 1, 3, 3)
print("move", table.concat(a, ","))

local f = function(x) return x * 2 + 1 end
local dumped = string.dump(f)
local g = assert(load(dumped, "dumped", "b"))
print("dump", #dumped > 0, g(20))
local env = {y = 7}
local h = assert(load("return y + 1", "envchunk", "t", env))
local h2 = assert(load("return _ENV.y", "e2", "t", env))
print("envload", h(), h2())

local packed = string.pack("j n z s1", -1234567890123, 3.25, "hi", "abc")
local jj, nn, zz, ss, pos = string.unpack("j n z s1", packed)
print("pack2", jj, string.format("%.2f", nn), zz, ss, pos)
print("fmt", string.format("%5d|%-5s|%05.1f|%q", 42, "ab", 3.14159, 'a\n"b'))
print("str", string.rep("ab", 3, "-"), string.sub("abcdef", 2, -2), string.byte("ABC", 1, 3))
print("gsubtab", string.gsub("a b c", "%a", {a = "A", b = false, c = "C"}))
print("gsub0", string.gsub("abc", "b", "%0%0"))

print("math", math.type(math.maxinteger), math.tointeger("8"), math.ult(1, 2), math.fmod(-7, 3), math.modf(2.75))
print("math2", string.format("%.4f %.4f %.4f", math.deg(math.pi), math.rad(180), math.log(8, 2)))
math.randomseed(7)
local r1 = math.random(5, 10)
local r2 = math.random()
print("random", r1, r2 >= 0 and r2 < 1)

local pk = table.pack(1, nil, 3)
print("pack", pk.n, pk[1], pk[2], pk[3])

local tmp = os.tmpname()
local fh = assert(io.open(tmp, "w+"))
print("iotype", io.type(fh), io.type(io.stdout), io.type(42))
fh:write("abc\ndef\n123")
fh:flush()
fh:seek("set", 0)
print("reada", fh:read("*a"))
fh:seek("set", 0)
print("rn", fh:read(3), fh:read("*l"), fh:read("*n"))
fh:seek("set", 0)
local ls = {}
for l in fh:lines() do ls[#ls + 1] = l end
print("flines", table.concat(ls, "|"))
fh:close()
print("closed", io.type(fh))
assert(os.rename(tmp, tmp .. ".bak"))
assert(os.remove(tmp .. ".bak"))
print("os", os.difftime(100, 40), type(os.date("*t")), os.date("!%Y", 0))

print("pkg", type(package.path), type(package.loaded), type(package.searchers), type(package.config))
local sp = package.searchpath("tests.cases_std.lib.mod_helper", package.path)
print("searchpath", sp ~= nil)

local upv = 99
local function dtest(x)
  local name, val = debug.getlocal(1, 1)
  local uname, uval = debug.getupvalue(dtest, 1)
  local n2, v2 = debug.getupvalue(dtest, 2)
  return name, val, uname, type(uval), n2, v2 == dtest
end
print("debug2", dtest(5))
print("trace", type(debug.traceback("msg")), debug.getmetatable("").__index == string)
print("xpcall", xpcall(function(x, y) return x + y end, debug.traceback, 3, 4))
local tt = {a = 1}
print("next", next(tt))
print("nextnil", next(tt, "a"), next({}))

local co = coroutine.create(function()
  local c, r = coroutine.running()
  coroutine.yield(c == c, r)
  return 5
end)
local ok, ca, cb = coroutine.resume(co)
print("running", ok, ca, cb == false)
print("resume", coroutine.resume(co))
local w = coroutine.wrap(function() error("werr") end)
local okw, ew = pcall(w)
print("werr", okw, string.match(ew, "werr"))
