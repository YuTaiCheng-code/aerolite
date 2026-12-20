-- Branching and all loop forms.
local c = 0
for i = 1, 10 do c = c + i end
for i = 10, 1, -3 do c = c + i end
print(c)
local i = 0
while i < 5 do i = i + 1 end
repeat i = i - 2 until i <= 0
print(i)
local out = {}
for k = 1, 10 do
  if k % 2 == 0 then
    if k == 6 then break end
    out[#out + 1] = k
  end
end
print(table.concat(out, ","))
local function classify(x)
  if x < 0 then return "neg"
  elseif x == 0 then return "zero"
  else return "pos" end
end
print(classify(-2), classify(0), classify(5))
local a = {10, 20, 30}
local s = 0
for idx, v in ipairs(a) do s = s + idx * v end
print(s)
local keys = {}
for k in pairs({b = 2, a = 1, c = 3}) do keys[#keys + 1] = k end
table.sort(keys)
print(table.concat(keys, ""))
local n = 0
for _ = 1, 3 do
  for _ = 1, 4 do n = n + 1 end
end
print(n)
