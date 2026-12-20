-- Protected calls, error propagation and assertions.
local ok, res = pcall(function() return 1 + 2 end)
print(ok, res)
local ok2, err = pcall(function() error("boom") end)
print(ok2, type(err), string.sub(err, -4))
local ok3, err3 = pcall(function() return nil + 1 end)
print(ok3, type(err3))
local ok4 = pcall(function() assert(false, "bad") end)
print(ok4)
print(pcall(assert, true, "unused"))
local function risky(x)
  if x < 0 then error("negative") end
  return x * 2
end
print(pcall(risky, 5))
local ok5, err5 = pcall(risky, -1)
print(ok5, string.sub(err5, -8))
