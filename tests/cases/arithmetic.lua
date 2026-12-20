-- Arithmetic, numeric representations, bitwise operators, coercions.
print(string.format("%d %d %d %d %d", 1 + 2, 7 // 2, -7 // 2, 7 % 3, -7 % 3))
print(string.format("%.1f %.1f %.1f", 1 / 2, 10 / 2, 2 ^ 10))
print(6 & 3, 6 | 3, 6 ~ 3, ~0, 1 << 4, 256 >> 3)
print(tonumber("42"), tonumber("3.5"), tonumber("ff", 16), tostring(12))
print(string.format("%.1f %.1f %.1f", "10" + 2, "7" * 3, "9" - 4))
print(3 == 3.0, 3 < 4, 2 <= 2, 5 > 1, 5 >= 6)
print(math.floor(3.7), math.ceil(3.2), math.abs(-5), math.max(3, 9, 4), math.min(3, 9, 4))
print(string.format("%.1f %.4f", math.sqrt(81), math.sin(0)))
