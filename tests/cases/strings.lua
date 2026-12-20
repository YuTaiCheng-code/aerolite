-- Strings and the string library.
local s = "Hello, Aerolite"
print(string.len(s), #s)
print(string.sub(s, 1, 5), string.sub(s, -8))
print(string.upper("abc"), string.lower("XYZ"), string.reverse("abc"))
print(string.rep("xy", 3), string.rep("-", 5))
print(string.byte("A"), string.char(65, 66, 67))
print(string.format("%d|%.2f|%s|%x|%q", 7, 1.5, "hi", 255, "a\"b"))
print(s .. " " .. 2026)
local a, b = string.find("hello world", "world")
print(a, b)
print(string.gsub("aabbcc", "b", "X"))
print(tostring(nil), tostring(true), tostring(123))
