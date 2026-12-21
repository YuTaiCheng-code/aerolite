-- Native C extension module test (standard Lua 5.3 C API / ABI).
local dir = assert(arg[1], "module directory argument required")
local sep = package.config:sub(1, 1)
local ext = (sep == "\\") and "dll" or "so"
local modpath = dir .. sep .. "aero_testmod." .. ext
package.cpath = dir .. sep .. "?." .. ext .. ";" .. package.cpath

local loader, lerr = package.loadlib(modpath, "luaopen_aero_testmod")
print("loadlib", type(loader), type(lerr))
local direct = assert(loader)()
print("direct", direct.add(2, 3.5))

local m = require("aero_testmod")
print("require", type(m), m.add(10, 32), m.greet("aero"))
print("int", m.check_int("9007199254740993"))
print("varargs", m.varargs(1, 2.5, 3))
print("cb", m.callcb(function(x) return x * 3 end, 7))
local p = m.newpoint(3, 4)
print("point", type(p), p:norm2())
p = nil
collectgarbage("collect")
collectgarbage("collect")
print("gc", m.gc_count())
local ok, err = pcall(m.raise_error)
print("err", ok, string.match(err, "boom 42") ~= nil)
print("tbl", m.tblfield({x = 41}, "x"))
print("ver", m.version())
