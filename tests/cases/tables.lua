-- Tables: arrays, records, dictionary keys, standard table library.
local t = {10, 20, 30, 40}
print(#t, t[1], t[4], t[5])
table.insert(t, 50)
table.insert(t, 2, 15)
print(#t, table.concat(t, ":"))
local removed = table.remove(t, 2)
print(removed, #t, table.concat(t, ","))
table.sort(t)
print(table.concat(t, ","))
local r = {x = 3, y = 7, name = "point"}
r.z = r.x + r.y
print(r.x, r.y, r.name, r.z)
local d = {}
d[1] = 5
d[2] = 6
d["a"] = 7
d[true] = 8
print(d[1], d[2], d.a, d[true], #d)
local nested = {{v = 1}, {v = 2}, {v = 3}}
local total = 0
for i = 1, #nested do total = total + nested[i].v end
print(total)
local copy = {}
for i, v in ipairs(t) do copy[i] = v end
print(#copy, copy[1], copy[#copy])
local unpacked = table.unpack({4, 5, 6})
local u1, u2, u3 = table.unpack({4, 5, 6})
print(u1, u2, u3)
local packed = table.pack(7, 8)
print(packed.n, packed[1], packed[2])
