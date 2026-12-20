-- Demonstrates features only available in standard (complete Lua 5.3.6) mode.
print(_VERSION .. " standard mode")
local sum = 0
for i = 1, 5 do
  if i == 3 then goto continue end
  sum = sum + i
  ::continue::
end
local co = coroutine.create(function(a) return a * 2 end)
local ok, v = coroutine.resume(co, sum)
print("goto+coroutine:", ok, v)
print("patterns:", string.gsub("a1b22", "%d+", function(n) return "[" .. n .. "]" end))
print("utf8:", utf8.len("héllo"), utf8.codepoint("é"))
print("pack:", string.unpack("<I4", string.pack("<I4", 0x12345678)))
local t = table.pack(1, nil, 3)
print("pack.n:", t.n, t[1], t[2], t[3])
