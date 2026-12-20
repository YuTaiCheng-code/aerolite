-- Basic metatables: arithmetic, indexing and comparison.
local mt = {}
mt.__add = function(a, b) return a.v + b.v end
mt.__eq = function(a, b) return a.v == b.v end
mt.__lt = function(a, b) return a.v < b.v end
mt.__tostring = function(a) return "V(" .. a.v .. ")" end
local function box(v) return setmetatable({v = v}, mt) end
local a, b = box(3), box(4)
print(a + b, a == b, a < b, tostring(a))
local base = {greeting = "hello"}
local obj = setmetatable({}, {__index = base})
print(obj.greeting)
