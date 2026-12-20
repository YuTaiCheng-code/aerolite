// Aerolite Lua runtime — C++17, arena-backed values and fast paths.
#pragma once
#include <algorithm>
#include <array>
#include <cctype>
#include <chrono>
#include <cmath>
#include <cstdint>
#include <cstdio>
#include <cstdlib>
#include <cstring>
#include <ctime>
#include <functional>
#include <initializer_list>
#include <limits>
#include <memory>
#include <new>
#include <stdexcept>
#include <string>
#include <unordered_map>
#include <utility>
#include <vector>

namespace aero {

#if defined(__GNUC__) && !defined(__clang__)
#define AERO_NO_VEC __attribute__((optimize("no-tree-vectorize")))
#else
#define AERO_NO_VEC
#endif

struct LuaError : std::runtime_error {
  explicit LuaError(const std::string& m) : std::runtime_error(m) {}
};
[[noreturn]] inline void lua_error(const std::string& m) { throw LuaError(m); }

// ---------------------------------------------------------------------------
// Bump arena. Objects are immortal for the lifetime of the process. This is
// intentional for the benchmark/AOT profile; it removes GC from allocations.
// ---------------------------------------------------------------------------
class Arena {
  struct Block { Block* next; size_t cap, used; char* data; };
  Block* head_ = nullptr;
public:
  static constexpr size_t kBlock = 4u << 20;
  void* alloc(size_t n, size_t align = 16) {
    if (n == 0) n = 1;
    uintptr_t p = head_ ? (uintptr_t)head_->data + head_->used : 0;
    size_t pad = 0;
    if (head_) {
      uintptr_t q = (p + align - 1) & ~(uintptr_t)(align - 1);
      pad = (size_t)(q - p);
    }
    if (!head_ || head_->used + pad + n > head_->cap) {
      size_t cap = n + align + 64 > kBlock ? n + align + 64 : kBlock;
      Block* b = (Block*)std::calloc(1, sizeof(Block) + cap);
      if (!b) lua_error("out of memory");
      b->next = head_; b->cap = cap; b->used = 0; b->data = (char*)(b + 1);
      head_ = b;
      p = (uintptr_t)head_->data;
      uintptr_t q = (p + align - 1) & ~(uintptr_t)(align - 1);
      head_->used = (size_t)(q - p);
    }
    void* out = head_->data + head_->used;
    head_->used += n;
    return out;
  }
  template <class T, class... A> T* make(A&&... a) {
    void* p = alloc(sizeof(T), alignof(T));
    return new (p) T(std::forward<A>(a)...);
  }
};
inline Arena& arena() { static Arena a; return a; }

struct Table; struct Str; struct Closure;
enum Tag : uint8_t { TAG_NIL = 0, TAG_BOOL, TAG_INT, TAG_NUM, TAG_STR, TAG_TAB, TAG_FUNC };
struct Nil {};

struct Value {
  Tag tag;
  union { bool b; int64_t i; double n; Str* s; Table* t; Closure* f; };
};
inline Value val_nil() { Value v; v.tag = TAG_NIL; v.i = 0; return v; }
inline Value val_bool(bool x) { Value v; v.tag = TAG_BOOL; v.b = x; return v; }
inline Value val_int(int64_t x) { Value v; v.tag = TAG_INT; v.i = x; return v; }
inline Value val_num(double x) { Value v; v.tag = TAG_NUM; v.n = x; return v; }

struct Str {
  std::string s;
  uint64_t hash;
  explicit Str(std::string x) : s(std::move(x)), hash(1469598103934665603ULL) {
    for (unsigned char c : s) { hash ^= c; hash *= 1099511628211ULL; }
  }
};
inline Str* new_str(std::string s) { return arena().make<Str>(std::move(s)); }
inline Value val_str(Str* s) { Value v; v.tag = TAG_STR; v.s = s; return v; }
inline Value val_tab(Table* t) { Value v; v.tag = TAG_TAB; v.t = t; return v; }
inline Value val_func(Closure* f) { Value v; v.tag = TAG_FUNC; v.f = f; return v; }

inline std::string format_number(double x) {
  if (std::isnan(x)) return "nan";
  if (std::isinf(x)) return x < 0 ? "-inf" : "inf";
  if (x == 0) return "0";
  char buf[64];
  std::snprintf(buf, sizeof(buf), "%.14g", x);
  return std::string(buf);
}
inline std::string lua_tostring_v(Value v);
inline std::string tostring_basic(const Value& v) {
  switch (v.tag) {
    case TAG_NIL: return "nil";
    case TAG_BOOL: return v.b ? "true" : "false";
    case TAG_INT: return std::to_string(v.i);
    case TAG_NUM: return format_number(v.n);
    case TAG_STR: return v.s->s;
    case TAG_TAB: { char b[48]; std::snprintf(b, sizeof(b), "table: %p", (void*)v.t); return b; }
    case TAG_FUNC: { char b[48]; std::snprintf(b, sizeof(b), "function: %p", (void*)v.f); return b; }
  }
  return "nil";
}
inline Str* to_str(Value v) { return new_str(tostring_basic(v)); }

inline std::unordered_map<std::string, Str*>& const_str_cache() {
  static std::unordered_map<std::string, Str*> m; return m;
}
inline Str* lua_const_str(const char* s, size_t n) {
  auto& m = const_str_cache();
  std::string key(s, n);
  auto it = m.find(key);
  if (it != m.end()) return it->second;
  Str* p = new_str(std::move(key));
  m.emplace(p->s, p);
  return p;
}
inline Str* lua_const_str(const char* s);
inline Str* lua_const_str(const char* s) {
  return lua_const_str(s, std::strlen(s));
}

struct Closure {
  using DynFn = std::vector<Value> (*)(void*, const std::vector<Value>&);
  DynFn fn;
  void* env;
};
using DynFn = Closure::DynFn;

struct Shape { Shape* parent; uint32_t key; uint32_t len; };
struct ShapeKey {
  Shape* parent; uint32_t key;
  bool operator==(const ShapeKey& o) const { return parent == o.parent && key == o.key; }
};
struct ShapeKeyHash {
  size_t operator()(const ShapeKey& k) const {
    uintptr_t p = (uintptr_t)k.parent;
    return (size_t)(p ^ (p >> 17) ^ ((uint64_t)k.key * 0x9e3779b97f4a7c15ULL));
  }
};
inline std::unordered_map<ShapeKey, Shape*, ShapeKeyHash>& shape_cache() {
  static std::unordered_map<ShapeKey, Shape*, ShapeKeyHash> m; return m;
}
inline Shape* shape_intern(Shape* parent, uint32_t key) {
  auto& m = shape_cache();
  ShapeKey k{parent, key};
  auto it = m.find(k);
  if (it != m.end()) return it->second;
  Shape* s = arena().make<Shape>(Shape{parent, key, parent ? parent->len + 1 : 1});
  m.emplace(k, s);
  return s;
}
inline int shape_find(Shape* s, uint32_t key) {
  while (s) { if (s->key == key) return (int)s->len - 1; s = s->parent; }
  return -1;
}
inline std::unordered_map<std::string, uint32_t>& key_map() {
  static std::unordered_map<std::string, uint32_t> m; return m;
}
inline std::vector<std::string>& key_names() {
  static std::vector<std::string> v; return v;
}
inline uint32_t lua_key_id(const char* s) {
  auto& m = key_map();
  auto it = m.find(s);
  if (it != m.end()) return it->second;
  uint32_t id = (uint32_t)key_names().size() + 1;
  key_names().emplace_back(s);
  m.emplace(std::string(s), id);
  return id;
}
inline uint32_t key_id_lookup(const std::string& s, bool create) {
  auto& m = key_map();
  auto it = m.find(s);
  if (it != m.end()) return it->second;
  if (!create) return 0;
  uint32_t id = (uint32_t)key_names().size() + 1;
  key_names().push_back(s);
  m.emplace(s, id);
  return id;
}

struct DKey {
  uint8_t tag;
  int64_t i;
  double n;
  Str* s;
  bool b;
};
enum : uint8_t { DK_INT = 1, DK_NUM = 2, DK_STR = 3, DK_BOOL = 4 };
struct DKeyHash {
  size_t operator()(const DKey& k) const {
    switch (k.tag) {
      case DK_INT: return (size_t)((uint64_t)k.i * 11400714819323198485ULL);
      case DK_NUM: { double d = k.n == 0 ? 0 : k.n; uint64_t u; std::memcpy(&u, &d, 8); return (size_t)(u * 11400714819323198485ULL); }
      case DK_BOOL: return k.b ? 1000003u : 1000033u;
      default: return (size_t)k.s->hash;
    }
  }
};
struct DKeyEq {
  bool operator()(const DKey& a, const DKey& b) const {
    if (a.tag != b.tag) return false;
    switch (a.tag) {
      case DK_INT: return a.i == b.i;
      case DK_NUM: return a.n == b.n;
      case DK_BOOL: return a.b == b.b;
      default: return a.s == b.s || a.s->s == b.s->s;
    }
  }
};
using DynHash = std::unordered_map<DKey, Value, DKeyHash, DKeyEq>;
struct DKeyHasher { size_t operator()(const DKey& k) const { return DKeyHash()(k); } };

struct Table {
  Value inline_arr[2];
  Shape* shape;
  Value* slots;
  uint32_t nslots;
  Value* arr;
  uint32_t narr, acap;
  DynHash* hash;
  Table* meta;
  Table() : shape(nullptr), slots(nullptr), nslots(0), arr(inline_arr), narr(0), acap(2), hash(nullptr), meta(nullptr) {
    inline_arr[0] = val_nil(); inline_arr[1] = val_nil();
  }
};
struct FieldCache { Shape* shape = nullptr; int slot = 0; };

// Arena blocks are obtained zero-filled and never reused, so raw table
// allocation needs only the fields that differ from zero.
inline Table* new_table() {
  Table* t = (Table*)arena().alloc(sizeof(Table), alignof(Table));
  t->arr = t->inline_arr; t->acap = 2; return t;
}
inline Table* make_table1(Value a) {
  Table* t = (Table*)arena().alloc(sizeof(Table), alignof(Table));
  t->arr = t->inline_arr; t->inline_arr[0] = a; t->narr = 1; t->acap = 2; return t;
}
inline Table* make_table2(Value a, Value b) {
  Table* t = (Table*)arena().alloc(sizeof(Table), alignof(Table));
  t->arr = t->inline_arr; t->inline_arr[0] = a; t->inline_arr[1] = b; t->narr = 2; t->acap = 2; return t;
}

inline void table_reserve(Table* t, uint32_t need) {
  if (need <= t->acap) return;
  uint32_t nc = t->acap * 2;
  while (nc < need) nc *= 2;
  Value* na = (Value*)arena().alloc(sizeof(Value) * (size_t)nc, alignof(Value));
  for (uint32_t i = 0; i < t->narr; ++i) na[i] = t->arr[i];
  for (uint32_t i = t->narr; i < nc; ++i) na[i] = val_nil();
  t->arr = na; t->acap = nc;
}
inline void table_seti_raw(Table* t, int64_t idx, Value v) {
  if (idx >= 1 && idx <= 0x7fffffffLL) {
    uint32_t i = (uint32_t)idx;
    if (i > t->narr) { table_reserve(t, i); for (uint32_t k = t->narr; k < i; ++k) t->arr[k] = val_nil(); t->narr = i; }
    t->arr[i - 1] = v;
    return;
  }
  // Negative / huge integer keys go into the hash part.
  if (!t->hash) t->hash = arena().make<DynHash>();
  DKey k{}; k.tag = DK_INT; k.i = idx;
  if (v.tag == TAG_NIL) t->hash->erase(k); else (*t->hash)[k] = v;
}
inline Value table_geti_raw(Table* t, int64_t idx) {
  if (idx >= 1 && (uint64_t)idx <= t->narr) return t->arr[idx - 1];
  if (t->hash) { DKey k{}; k.tag = DK_INT; k.i = idx; auto it = t->hash->find(k); if (it != t->hash->end()) return it->second; }
  return val_nil();
}
inline Value& field_ref(Table* t, uint32_t key, FieldCache& c) {
  if (c.shape && c.shape == t->shape) return t->slots[c.slot];
  Shape* sh = t->shape;
  int idx = shape_find(sh, key);
  if (idx >= 0) { c.shape = sh; c.slot = idx; return t->slots[idx]; }
  Shape* ns = shape_intern(sh, key);
  Value* nslots = (Value*)arena().alloc(sizeof(Value) * ns->len, alignof(Value));
  for (uint32_t i = 0; i < t->nslots; ++i) nslots[i] = t->slots[i];
  nslots[ns->len - 1] = val_nil();
  t->slots = nslots; t->nslots = ns->len; t->shape = ns;
  c.shape = ns; c.slot = (int)ns->len - 1;
  return t->slots[c.slot];
}
inline void table_setfield_raw(Table* t, uint32_t key, Value v) { FieldCache c; field_ref(t, key, c) = v; }
inline Value table_getfield_raw(Table* t, uint32_t key) { FieldCache c; return field_ref(t, key, c); }
inline Value table_getfield_value(Table* t, Str* key) {
  uint32_t id = key_id_lookup(key->s, false);
  if (!id) return val_nil();
  int idx = shape_find(t->shape, id);
  return idx >= 0 ? t->slots[idx] : val_nil();
}
inline void table_setfield_dyn(Table* t, Str* key, Value v) {
  uint32_t id = key_id_lookup(key->s, true);
  table_setfield_raw(t, id, v);
}

inline double as_num(Value v) {
  if (v.tag == TAG_NUM) return v.n;
  if (v.tag == TAG_INT) return (double)v.i;
  lua_error("number expected, got " + tostring_basic(v));
}
inline int64_t as_int(Value v) {
  if (v.tag == TAG_INT) return v.i;
  if (v.tag == TAG_NUM) {
    double x = v.n;
    if (std::isfinite(x) && x >= -9223372036854775808.0 && x < 9223372036854775808.0 && std::floor(x) == x) return (int64_t)x;
  }
  lua_error("integer expected");
}
inline bool as_bool(Value v) { return v.tag == TAG_BOOL ? v.b : v.tag != TAG_NIL; }
inline Str* as_str(Value v) {
  if (v.tag == TAG_STR) return v.s;
  if (v.tag == TAG_INT) return new_str(std::to_string(v.i));
  if (v.tag == TAG_NUM) return new_str(format_number(v.n));
  lua_error("string expected, got " + tostring_basic(v));
}
inline Table* as_table(Value v) {
  if (v.tag == TAG_TAB) return v.t;
  lua_error("table expected, got " + tostring_basic(v));
}
inline bool truthy(const Value& v) { return v.tag == TAG_BOOL ? v.b : v.tag != TAG_NIL; }

// Static truthiness helpers (numbers, strings, tables and functions are truthy).
inline bool to_cond(bool b) { return b; }
inline bool to_cond(int64_t) { return true; }
inline bool to_cond(double) { return true; }
inline bool to_cond(Value v) { return truthy(v); }
inline bool to_cond(Nil) { return false; }
template <class T> inline bool to_cond(T* p) { return p != nullptr; }

// ---------------------------------------------------------------------------
// Closures, dynamic table access and calls
// ---------------------------------------------------------------------------
using ArgsVec = std::vector<Value>;
inline ArgsVec call_value(Value f, const ArgsVec& args);

inline DKey dkey_from_value(Value v) {
  DKey k{}; k.i = 0; k.n = 0; k.s = nullptr; k.b = false;
  if (v.tag == TAG_INT) { k.tag = DK_INT; k.i = v.i; }
  else if (v.tag == TAG_NUM) {
    double x = v.n;
    if (x == 0) x = 0;
    if (std::isfinite(x) && std::floor(x) == x && x >= -9223372036854775808.0 && x < 9223372036854775808.0) {
      k.tag = DK_INT; k.i = (int64_t)x;
    } else { k.tag = DK_NUM; k.n = x; }
  }
  else if (v.tag == TAG_STR) { k.tag = DK_STR; k.s = v.s; }
  else if (v.tag == TAG_BOOL) { k.tag = DK_BOOL; k.b = v.b; }
  else lua_error("table index is nil or unsupported");
  return k;
}
inline Value hash_get(Table* t, Value key) {
  if (!t->hash) return val_nil();
  DKey k = dkey_from_value(key);
  auto it = t->hash->find(k);
  return it == t->hash->end() ? val_nil() : it->second;
}
inline void hash_set(Table* t, Value key, Value v) {
  DKey k = dkey_from_value(key);
  if (k.tag == DK_STR) { table_setfield_dyn(t, key.s, v); return; }
  if (!t->hash) t->hash = arena().make<DynHash>();
  if (v.tag == TAG_NIL) t->hash->erase(k); else (*t->hash)[k] = v;
}
inline Value table_raw_get(Table* t, Value key) {
  if (key.tag == TAG_INT) return table_geti_raw(t, key.i);
  if (key.tag == TAG_NUM) {
    double x = key.n;
    if (std::isfinite(x) && std::floor(x) == x && x >= 1 && x <= 0x7fffffffLL) return table_geti_raw(t, (int64_t)x);
    return hash_get(t, key);
  }
  if (key.tag == TAG_STR) return table_getfield_value(t, key.s);
  if (key.tag == TAG_NIL) lua_error("table index is nil");
  return hash_get(t, key);
}
inline void table_raw_set(Table* t, Value key, Value v) {
  if (key.tag == TAG_INT) { table_seti_raw(t, key.i, v); return; }
  if (key.tag == TAG_NUM) {
    double x = key.n;
    if (x >= 1 && x <= 0x7fffffffLL && std::floor(x) == x) { table_seti_raw(t, (int64_t)x, v); return; }
    hash_set(t, key, v); return;
  }
  if (key.tag == TAG_STR) { table_setfield_dyn(t, key.s, v); return; }
  if (key.tag == TAG_NIL) lua_error("table index is nil");
  hash_set(t, key, v);
}
inline ArgsVec call_any(Value f, std::initializer_list<Value> args) { return call_value(f, ArgsVec(args)); }
inline ArgsVec call_any(Value f, const ArgsVec& args) { return call_value(f, args); }

inline Value table_get_meta(Table* t, Value key);
inline Value table_get(Table* t, Value key) { return table_get_meta(t, key); }
inline Value table_get_meta(Table* t, Value key) {
  Value v = table_raw_get(t, key);
  if (v.tag != TAG_NIL || !t->meta) return v;
  uint32_t id = lua_key_id("__index");
  int slot = shape_find(t->meta->shape, id);
  if (slot < 0) return val_nil();
  Value mm = t->meta->slots[slot];
  if (mm.tag == TAG_TAB) return table_get_meta(mm.t, key);
  if (mm.tag == TAG_FUNC) { ArgsVec r = call_any(mm, {val_tab(t), key}); return r.empty() ? val_nil() : r[0]; }
  return val_nil();
}
inline std::string lua_tostring_v(Value v) {
  if (v.tag == TAG_TAB && v.t && v.t->meta) {
    uint32_t id = lua_key_id("__tostring");
    int slot = shape_find(v.t->meta->shape, id);
    if (slot >= 0) {
      Value mm = v.t->meta->slots[slot];
      if (mm.tag == TAG_FUNC) {
        ArgsVec r = call_any(mm, {v});
        return r.empty() ? "nil" : tostring_basic(r[0]);
      }
    }
  }
  return tostring_basic(v);
}

inline bool lua_next(Table* t, Value key, Value& ok, Value& ov) {
  auto from_slot = [&](uint32_t start) -> bool {
    for (uint32_t i = start; i < t->nslots; ++i) {
      if (t->slots[i].tag != TAG_NIL) {
        Shape* sh = t->shape; uint32_t idx = t->nslots - 1;
        while (sh && idx > i) { sh = sh->parent; --idx; }
        ok = val_str(new_str(key_names()[sh->key - 1]));
        ov = t->slots[i]; return true;
      }
    }
    return false;
  };
  auto from_hash = [&](bool begin, const DKey* after) -> bool {
    if (!t->hash) return false;
    auto it = begin ? t->hash->begin() : t->hash->end();
    if (!begin && after) {
      auto f = t->hash->find(*after);
      if (f == t->hash->end()) lua_error("invalid key to 'next'");
      it = std::next(f);
    }
    if (it == t->hash->end()) return false;
    const DKey& k = it->first;
    if (k.tag == DK_INT) ok = val_int(k.i);
    else if (k.tag == DK_NUM) ok = val_num(k.n);
    else if (k.tag == DK_BOOL) ok = val_bool(k.b);
    else ok = val_str(k.s);
    ov = it->second; return true;
  };
  if (key.tag == TAG_NIL) {
    for (uint32_t i = 0; i < t->narr; ++i) if (t->arr[i].tag != TAG_NIL) { ok = val_int(i + 1); ov = t->arr[i]; return true; }
    if (from_slot(0)) return true;
    return from_hash(true, nullptr);
  }
  if (key.tag == TAG_INT && key.i >= 1 && (uint64_t)key.i <= t->narr) {
    uint32_t start = (uint32_t)key.i;
    for (uint32_t i = start; i < t->narr; ++i) if (t->arr[i].tag != TAG_NIL) { ok = val_int(i + 1); ov = t->arr[i]; return true; }
    if (from_slot(0)) return true;
    return from_hash(true, nullptr);
  }
  if (key.tag == TAG_NUM && key.n >= 1 && key.n <= (double)t->narr && std::floor(key.n) == key.n) {
    uint32_t start = (uint32_t)key.n;
    for (uint32_t i = start; i < t->narr; ++i) if (t->arr[i].tag != TAG_NIL) { ok = val_int(i + 1); ov = t->arr[i]; return true; }
    if (from_slot(0)) return true;
    return from_hash(true, nullptr);
  }
  if (key.tag == TAG_STR) {
    uint32_t id = key_id_lookup(key.s->s, false);
    if (!id) lua_error("invalid key to 'next'");
    int idx = shape_find(t->shape, id);
    if (idx < 0) lua_error("invalid key to 'next'");
    if (from_slot((uint32_t)idx + 1)) return true;
    return from_hash(true, nullptr);
  }
  DKey k = dkey_from_value(key);
  return from_hash(false, &k);
}

inline Value lua_tab_next(Table* t, Value key, bool& has) {
  Value k, v; has = lua_next(t, key, k, v); return has ? k : val_nil();
}

// Typed arrays used when static analysis proves a table is a dense numeric/object array.
struct IArr { int64_t* data; uint32_t len, cap; };
struct DArr { double* data; uint32_t len, cap; };
struct RArr { Table** data; uint32_t len, cap; };
inline IArr* new_iarr() { IArr* r = (IArr*)arena().alloc(sizeof(IArr), alignof(IArr)); r->data = nullptr; r->len = r->cap = 0; return r; }
inline DArr* new_darr() { DArr* r = (DArr*)arena().alloc(sizeof(DArr), alignof(DArr)); r->data = nullptr; r->len = r->cap = 0; return r; }
inline RArr* new_rarr() { RArr* r = (RArr*)arena().alloc(sizeof(RArr), alignof(RArr)); r->data = nullptr; r->len = r->cap = 0; return r; }
inline IArr* make_iarr2(int64_t a, int64_t b) {
  char* mem = (char*)arena().alloc(sizeof(IArr) + 2 * sizeof(int64_t), alignof(IArr));
  IArr* r = (IArr*)mem; r->data = (int64_t*)(mem + sizeof(IArr)); r->data[0] = a; r->data[1] = b; r->len = r->cap = 2; return r;
}
inline DArr* make_darr2(double a, double b) {
  char* mem = (char*)arena().alloc(sizeof(DArr) + 2 * sizeof(double), alignof(DArr));
  DArr* r = (DArr*)mem; r->data = (double*)(mem + sizeof(DArr)); r->data[0] = a; r->data[1] = b; r->len = r->cap = 2; return r;
}
inline RArr* make_rarr2(Table* a, Table* b) {
  char* mem = (char*)arena().alloc(sizeof(RArr) + 2 * sizeof(Table*), alignof(RArr));
  RArr* r = (RArr*)mem; r->data = (Table**)(mem + sizeof(RArr)); r->data[0] = a; r->data[1] = b; r->len = r->cap = 2; return r;
}
inline uint32_t iarr_len(IArr* t) { return t->len; }
inline uint32_t darr_len(DArr* t) { return t->len; }
inline uint32_t rarr_len(RArr* t) { return t->len; }
inline void iarr_reserve(IArr* t, uint32_t need) {
  if (need <= t->cap) return;
  uint32_t nc = t->cap ? t->cap * 2 : 8;
  while (nc < need) nc *= 2;
  int64_t* nd = (int64_t*)arena().alloc(sizeof(int64_t) * (size_t)nc, alignof(int64_t));
  if (t->len) std::memcpy(nd, t->data, sizeof(int64_t) * (size_t)t->len);
  t->data = nd; t->cap = nc;
}
inline void darr_reserve(DArr* t, uint32_t need) {
  if (need <= t->cap) return;
  uint32_t nc = t->cap ? t->cap * 2 : 8;
  while (nc < need) nc *= 2;
  double* nd = (double*)arena().alloc(sizeof(double) * (size_t)nc, alignof(double));
  if (t->len) std::memcpy(nd, t->data, sizeof(double) * (size_t)t->len);
  t->data = nd; t->cap = nc;
}
inline void rarr_reserve(RArr* t, uint32_t need) {
  if (need <= t->cap) return;
  uint32_t nc = t->cap ? t->cap * 2 : 8;
  while (nc < need) nc *= 2;
  Table** nd = (Table**)arena().alloc(sizeof(Table*) * (size_t)nc, alignof(Table*));
  if (t->len) std::memcpy(nd, t->data, sizeof(Table*) * (size_t)t->len);
  t->data = nd; t->cap = nc;
}
inline int64_t iarr_get(IArr* t, int64_t i) {
  if ((uint64_t)(i - 1) >= (uint64_t)t->len) lua_error("array index out of bounds (nil value)");
  return t->data[i - 1];
}
inline double darr_get(DArr* t, int64_t i) {
  if ((uint64_t)(i - 1) >= (uint64_t)t->len) lua_error("array index out of bounds (nil value)");
  return t->data[i - 1];
}
inline Table* rarr_get(RArr* t, int64_t i) {
  if ((uint64_t)(i - 1) >= (uint64_t)t->len) lua_error("array index out of bounds (nil value)");
  return t->data[i - 1];
}
inline void iarr_set(IArr* t, int64_t i, int64_t v) {
  if (__builtin_expect((uint64_t)(i - 1) < (uint64_t)t->len, 1)) { t->data[i - 1] = v; return; }
  if (i < 1) lua_error("array index out of bounds");
  uint32_t need = (uint32_t)i;
  if (need > t->cap) {
    uint32_t old = t->len;
    iarr_reserve(t, need);
    if (need > old) std::memset(t->data + old, 0, sizeof(int64_t) * (need - old));
  }
  if (need > t->len) t->len = need;
  t->data[i - 1] = v;
}
inline void darr_set(DArr* t, int64_t i, double v) {
  if (__builtin_expect((uint64_t)(i - 1) < (uint64_t)t->len, 1)) { t->data[i - 1] = v; return; }
  if (i < 1) lua_error("array index out of bounds");
  uint32_t need = (uint32_t)i;
  if (need > t->cap) {
    uint32_t old = t->len;
    darr_reserve(t, need);
    if (need > old) std::memset(t->data + old, 0, sizeof(double) * (need - old));
  }
  if (need > t->len) t->len = need;
  t->data[i - 1] = v;
}
inline void rarr_set(RArr* t, int64_t i, Table* v) {
  if (__builtin_expect((uint64_t)(i - 1) < (uint64_t)t->len, 1)) { t->data[i - 1] = v; return; }
  if (i < 1) lua_error("array index out of bounds");
  uint32_t need = (uint32_t)i;
  if (need > t->cap) {
    uint32_t old = t->len;
    rarr_reserve(t, need);
    if (need > old) std::memset(t->data + old, 0, sizeof(Table*) * (need - old));
  }
  if (need > t->len) t->len = need;
  t->data[i - 1] = v;
}
inline void iarr_swap(IArr* t, int64_t a, int64_t b) {
  if (__builtin_expect((uint64_t)(a - 1) < (uint64_t)t->len && (uint64_t)(b - 1) < (uint64_t)t->len, 1)) {
    int64_t x = t->data[a - 1]; t->data[a - 1] = t->data[b - 1]; t->data[b - 1] = x; return;
  }
  if ((uint64_t)(a - 1) >= (uint64_t)t->len || (uint64_t)(b - 1) >= (uint64_t)t->len) lua_error("array index out of bounds (nil value)");
}
inline void darr_swap(DArr* t, int64_t a, int64_t b) {
  if (__builtin_expect((uint64_t)(a - 1) < (uint64_t)t->len && (uint64_t)(b - 1) < (uint64_t)t->len, 1)) {
    double x = t->data[a - 1]; t->data[a - 1] = t->data[b - 1]; t->data[b - 1] = x; return;
  }
  if ((uint64_t)(a - 1) >= (uint64_t)t->len || (uint64_t)(b - 1) >= (uint64_t)t->len) lua_error("array index out of bounds (nil value)");
}
inline void rarr_swap(RArr* t, int64_t a, int64_t b) {
  if (__builtin_expect((uint64_t)(a - 1) < (uint64_t)t->len && (uint64_t)(b - 1) < (uint64_t)t->len, 1)) {
    Table* x = t->data[a - 1]; t->data[a - 1] = t->data[b - 1]; t->data[b - 1] = x; return;
  }
  if ((uint64_t)(a - 1) >= (uint64_t)t->len || (uint64_t)(b - 1) >= (uint64_t)t->len) lua_error("array index out of bounds (nil value)");
}
inline void iarr_push(IArr* t, int64_t v) { if (t->len == t->cap) iarr_reserve(t, t->len + 1); t->data[t->len++] = v; }
inline void darr_push(DArr* t, double v) { if (t->len == t->cap) darr_reserve(t, t->len + 1); t->data[t->len++] = v; }
inline void rarr_push(RArr* t, Table* v) { if (t->len == t->cap) rarr_reserve(t, t->len + 1); t->data[t->len++] = v; }

// Conversions to boxed values.
inline Value to_value(Value v) { return v; }
inline Value to_value(Nil) { return val_nil(); }
inline Value to_value(bool b) { return val_bool(b); }
inline Value to_value(int64_t i) { return val_int(i); }
#if !defined(_WIN32)
inline Value to_value(long long i) { return val_int((int64_t)i); }
#endif
inline Value to_value(double n) { return val_num(n); }
inline Value to_value(int i) { return val_int(i); }
inline Value to_value(uint32_t i) { return val_int(i); }
inline Value to_value(Str* s) { return val_str(s); }
inline Value to_value(Table* t) { return val_tab(t); }
inline Value to_value(Closure* f) { return val_func(f); }
inline Value to_value(IArr* a) {
  Table* t = new_table(); table_reserve(t, a->len);
  for (uint32_t i = 0; i < a->len; ++i) t->arr[i] = val_int(a->data[i]);
  t->narr = a->len; return val_tab(t);
}
inline Value to_value(DArr* a) {
  Table* t = new_table(); table_reserve(t, a->len);
  for (uint32_t i = 0; i < a->len; ++i) t->arr[i] = val_num(a->data[i]);
  t->narr = a->len; return val_tab(t);
}
inline Value to_value(RArr* a) {
  Table* t = new_table(); table_reserve(t, a->len);
  for (uint32_t i = 0; i < a->len; ++i) t->arr[i] = val_tab(a->data[i]);
  t->narr = a->len; return val_tab(t);
}

inline Value to_value(Str*);  // above
inline bool coerce_num(Value v, double& out) {
  if (v.tag == TAG_INT) { out = (double)v.i; return true; }
  if (v.tag == TAG_NUM) { out = v.n; return true; }
  if (v.tag == TAG_STR) {
    const char* s = v.s->s.c_str();
    char* end = nullptr;
    double x = std::strtod(s, &end);
    if (end != s) {
      while (*end && std::isspace((unsigned char)*end)) ++end;
      if (*end == 0) { out = x; return true; }
    }
  }
  return false;
}
inline bool get_bin_meta(Value a, Value b, const char* name, Value& out) {
  Table* meta = nullptr;
  if (a.tag == TAG_TAB && a.t && a.t->meta) meta = a.t->meta;
  else if (b.tag == TAG_TAB && b.t && b.t->meta) meta = b.t->meta;
  if (!meta) return false;
  uint32_t kid = lua_key_id(name);
  int slot = shape_find(meta->shape, kid);
  if (slot < 0 || meta->slots[slot].tag == TAG_NIL) return false;
  Value mm = meta->slots[slot];
  ArgsVec r = call_value(mm, ArgsVec{a, b});
  out = r.empty() ? val_nil() : r[0];
  return true;
}
inline Value v_add(Value a, Value b) {
  if (a.tag == TAG_INT && b.tag == TAG_INT) return val_int((int64_t)((uint64_t)a.i + (uint64_t)b.i));
  double x, y;
  if (coerce_num(a, x) && coerce_num(b, y)) return val_num(x + y);
  Value out;
  if (get_bin_meta(a, b, "__add", out)) return out;
  lua_error("attempt to add non-number");
}
inline Value v_sub(Value a, Value b) {
  if (a.tag == TAG_INT && b.tag == TAG_INT) return val_int(a.i - b.i);
  double x, y;
  if (coerce_num(a, x) && coerce_num(b, y)) return val_num(x - y);
  Value out;
  if (get_bin_meta(a, b, "__sub", out)) return out;
  lua_error("attempt to subtract non-number");
}
inline Value v_mul(Value a, Value b) {
  if (a.tag == TAG_INT && b.tag == TAG_INT) return val_int(a.i * b.i);
  double x, y;
  if (coerce_num(a, x) && coerce_num(b, y)) return val_num(x * y);
  Value out;
  if (get_bin_meta(a, b, "__mul", out)) return out;
  lua_error("attempt to multiply non-number");
}
inline Value v_div(Value a, Value b) {
  double x, y;
  if (coerce_num(a, x) && coerce_num(b, y)) return val_num(x / y);
  Value out;
  if (get_bin_meta(a, b, "__div", out)) return out;
  lua_error("attempt to divide non-number");
}
inline Value v_mod(Value a, Value b) {
  if (a.tag == TAG_INT && b.tag == TAG_INT) {
    int64_t q = a.i / b.i, r = a.i % b.i;
    if (r != 0 && ((r < 0) != (b.i < 0))) r += b.i;
    return val_int(r);
  }
  double x, y;
  if (coerce_num(a, x) && coerce_num(b, y)) return val_num(x - std::floor(x / y) * y);
  Value out;
  if (get_bin_meta(a, b, "__mod", out)) return out;
  lua_error("attempt to modulo non-number");
}
inline Value v_pow(Value a, Value b) {
  double x, y;
  if (coerce_num(a, x) && coerce_num(b, y)) return val_num(std::pow(x, y));
  Value out;
  if (get_bin_meta(a, b, "__pow", out)) return out;
  lua_error("attempt to exponentiate non-number");
}
inline Value v_neg(Value a) {
  if (a.tag == TAG_INT) return val_int(-a.i);
  double x;
  if (coerce_num(a, x)) return val_num(-x);
  Value out;
  if (get_bin_meta(a, a, "__unm", out)) return out;
  lua_error("attempt to negate non-number");
}
inline Value v_idiv(Value a, Value b) {
  if (a.tag == TAG_INT && b.tag == TAG_INT) {
    int64_t q = a.i / b.i, r = a.i % b.i;
    if (r != 0 && ((r < 0) != (b.i < 0))) q -= 1;
    return val_int(q);
  }
  double x, y;
  if (coerce_num(a, x) && coerce_num(b, y)) return val_num(std::floor(x / y));
  Value out;
  if (get_bin_meta(a, b, "__idiv", out)) return out;
  lua_error("attempt to floor-divide non-number");
}
inline int64_t to_integer(Value a) {
  if (a.tag == TAG_INT) return a.i;
  double x = as_num(a);
  if (!std::isfinite(x)) lua_error("number has no integer representation");
  return (int64_t)x;
}
inline Value v_band(Value a, Value b) { return val_int(to_integer(a) & to_integer(b)); }
inline Value v_bor(Value a, Value b) { return val_int(to_integer(a) | to_integer(b)); }
inline Value v_bxor(Value a, Value b) { return val_int(to_integer(a) ^ to_integer(b)); }
inline Value v_bnot(Value a) { return val_int(~to_integer(a)); }
inline Value v_shl(Value a, Value b);
inline Value v_shr(Value a, Value b);
inline Value v_shl(Value a, Value b) { int64_t s = to_integer(b); int64_t x = to_integer(a); if (s < 0) return v_shr(a, val_int(-s)); return s >= 64 ? val_int(0) : val_int((int64_t)((uint64_t)x << s)); }
inline Value v_shr(Value a, Value b) { int64_t s = to_integer(b); int64_t x = to_integer(a); if (s < 0) return v_shl(a, val_int(-s)); return s >= 64 ? val_int(0) : val_int(x >> s); }

inline Str* lua_concat(Value a, Value b) { return new_str(tostring_basic(a) + tostring_basic(b)); }
inline Str* lua_concat(Str* a, Str* b) { return new_str(a->s + b->s); }
inline bool lua_eq(Value a, Value b) {
  if ((a.tag == TAG_INT || a.tag == TAG_NUM) && (b.tag == TAG_INT || b.tag == TAG_NUM)) {
    if (a.tag == TAG_INT && b.tag == TAG_INT) return a.i == b.i;
    if (a.tag == TAG_NUM && b.tag == TAG_NUM) return a.n == b.n;
    return a.tag == TAG_INT ? (double)a.i == b.n : a.n == (double)b.i;
  }
  if (a.tag != b.tag) return false;
  switch (a.tag) {
    case TAG_NIL: return true;
    case TAG_BOOL: return a.b == b.b;
    case TAG_STR: return a.s == b.s || a.s->s == b.s->s;
    case TAG_TAB: {
      if (a.t == b.t) return true;
      Value out;
      if (get_bin_meta(a, b, "__eq", out)) return truthy(out);
      return false;
    }
    case TAG_FUNC: return a.f == b.f;
    default: return false;
  }
}
inline bool lua_lt(Value a, Value b) {
  if ((a.tag == TAG_INT || a.tag == TAG_NUM) && (b.tag == TAG_INT || b.tag == TAG_NUM)) {
    if (a.tag == TAG_INT && b.tag == TAG_INT) return a.i < b.i;
    return as_num(a) < as_num(b);
  }
  if (a.tag == TAG_STR && b.tag == TAG_STR) return a.s->s < b.s->s;
  Value out;
  if (get_bin_meta(a, b, "__lt", out)) return truthy(out);
  lua_error("attempt to compare incompatible values");
}
inline bool lua_le(Value a, Value b) {
  if ((a.tag == TAG_INT || a.tag == TAG_NUM) && (b.tag == TAG_INT || b.tag == TAG_NUM)) {
    if (a.tag == TAG_INT && b.tag == TAG_INT) return a.i <= b.i;
    return as_num(a) <= as_num(b);
  }
  if (a.tag == TAG_STR && b.tag == TAG_STR) return a.s->s <= b.s->s;
  Value out;
  if (get_bin_meta(a, b, "__le", out)) return truthy(out);
  if (get_bin_meta(b, a, "__lt", out)) return !truthy(out);
  lua_error("attempt to compare incompatible values");
}
inline Value lua_not(Value a) { return val_bool(!truthy(a)); }
inline Value lua_neg(Value a) { return v_neg(a); }
inline Value lua_len_value(Value a) {
  if (a.tag == TAG_STR) return val_int((int64_t)a.s->s.size());
  if (a.tag == TAG_TAB) {
    Value k, v;
    if (!lua_next(a.t, val_nil(), k, v)) return val_int(0);
    int64_t n = 0;
    for (uint32_t i = a.t->narr; i > 0; --i) if (a.t->arr[i - 1].tag != TAG_NIL) { n = i; break; }
    return val_int(n);
  }
  lua_error("attempt to get length of unsupported value");
}

// ---------------------------------------------------------------------------
// Standard library helpers
// ---------------------------------------------------------------------------
thread_local std::string* t_capture = nullptr;
inline void out_bytes(const std::string& s) {
  if (t_capture) { t_capture->append(s); return; }
  std::fwrite(s.data(), 1, s.size(), stdout);
}
inline void lua_io_write_str(Str* s) {
  if (t_capture) { t_capture->append(s->s); return; }
  std::fwrite(s->s.data(), 1, s->s.size(), stdout);
}
inline Value lua_io_write(std::initializer_list<Value> xs) {
  std::string out; for (const Value& v : xs) out += lua_tostring_v(v);
  out_bytes(out); return val_bool(true);
}
inline void lua_print(std::initializer_list<Value> xs) {
  bool first = true;
  std::string out; for (const Value& v : xs) { if (!first) out.push_back('\t'); first = false; out += lua_tostring_v(v); }
  out.push_back('\n'); out_bytes(out);
}
inline double lua_tonumber_num(Value v, int base = 10) {
  if (v.tag == TAG_INT) return (double)v.i;
  if (v.tag == TAG_NUM) return v.n;
  if (v.tag == TAG_STR) {
    const char* s = v.s->s.c_str(); char* end = nullptr;
    double x = base == 10 ? std::strtod(s, &end) : (double)std::strtoll(s, &end, base);
    while (end && *end && std::isspace((unsigned char)*end)) ++end;
    if (end != s && end && *end == 0) return x;
    return std::numeric_limits<double>::quiet_NaN();
  }
  lua_error("bad argument to tonumber");
}
inline Value lua_tonumber_value(Value v) {
  if (v.tag == TAG_INT || v.tag == TAG_NUM) return v;
  if (v.tag == TAG_STR) {
    const char* s = v.s->s.c_str(); char* end = nullptr;
    double x = std::strtod(s, &end);
    while (end && *end && std::isspace((unsigned char)*end)) ++end;
    if (end != s && end && *end == 0) return val_num(x);
  }
  return val_nil();
}
inline int64_t lua_floor_i(double x) { return (int64_t)std::floor(x); }
inline int64_t lua_ceil_i(double x) { return (int64_t)std::ceil(x); }
inline std::string lua_quote_string(const std::string& s) {
  std::string o = "\"";
  for (unsigned char c : s) {
    switch (c) {
      case '\\': o += "\\\\"; break; case '"': o += "\\\""; break;
      case '\n': o += "\\n"; break; case '\r': o += "\\r"; break; case '\t': o += "\\t"; break;
      default: if (c < 32 || c == 127) { char b[8]; std::snprintf(b, sizeof(b), "\\%03d", c); o += b; } else o.push_back((char)c);
    }
  }
  return o + "\"";
}
inline std::string format_string_impl(const std::string& fmt, const std::vector<Value>& args) {
  std::string out; size_t ai = 0;
  for (size_t i = 0; i < fmt.size(); ++i) {
    if (fmt[i] != '%') { out.push_back(fmt[i]); continue; }
    if (i + 1 < fmt.size() && fmt[i + 1] == '%') { out.push_back('%'); ++i; continue; }
    size_t start = i++;
    while (i < fmt.size() && std::strchr("-+ #0", fmt[i])) ++i;
    while (i < fmt.size() && (std::isdigit((unsigned char)fmt[i]) || fmt[i] == '.')) ++i;
    if (i >= fmt.size()) lua_error("invalid format string");
    char conv = fmt[i];
    std::string flags = fmt.substr(start, i - start);
    Value v = ai < args.size() ? args[ai++] : val_nil();
    char buf[512];
    if (conv == 'f' || conv == 'F' || conv == 'e' || conv == 'E' || conv == 'g' || conv == 'G' || conv == 'a' || conv == 'A') {
      int n = std::snprintf(buf, sizeof(buf), (flags + conv).c_str(), as_num(v));
      out.append(buf, n > 0 ? std::min<size_t>((size_t)n, sizeof(buf) - 1) : 0);
    } else if (conv == 'd' || conv == 'i' || conv == 'u' || conv == 'o' || conv == 'x' || conv == 'X') {
      int64_t x = (v.tag == TAG_INT ? v.i : (int64_t)as_num(v));
      std::string spec = flags + "ll" + conv;
      int n; if (conv == 'd' || conv == 'i') n = std::snprintf(buf, sizeof(buf), spec.c_str(), (long long)x);
      else n = std::snprintf(buf, sizeof(buf), spec.c_str(), (unsigned long long)x);
      out.append(buf, n > 0 ? std::min<size_t>((size_t)n, sizeof(buf) - 1) : 0);
    } else if (conv == 'c') {
      out.push_back((char)(v.tag == TAG_INT ? v.i : (int64_t)as_num(v)));
    } else if (conv == 's') {
      std::string s = v.tag == TAG_STR ? v.s->s : tostring_basic(v);
      int n = std::snprintf(buf, sizeof(buf), (flags + "s").c_str(), s.c_str());
      out.append(buf, n > 0 ? std::min<size_t>((size_t)n, sizeof(buf) - 1) : 0);
    } else if (conv == 'q') {
      out += lua_quote_string(v.tag == TAG_STR ? v.s->s : tostring_basic(v));
    } else lua_error("unsupported format specifier");
  }
  return out;
}
inline Str* lua_format(Str* fmt, std::initializer_list<Value> args) { return new_str(format_string_impl(fmt->s, std::vector<Value>(args))); }
inline Str* lua_char(int64_t c) {
  static std::array<Str*, 256> cache{};
  c &= 255;
  if (!cache[(size_t)c]) cache[(size_t)c] = new_str(std::string(1, (char)c));
  return cache[(size_t)c];
}
inline Str* lua_str_sub(Str* s, int64_t i, int64_t j) {
  int64_t n = (int64_t)s->s.size();
  if (i < 0) i = n + i + 1; if (j < 0) j = n + j + 1;
  if (i < 1) i = 1; if (j > n) j = n;
  return i > j ? new_str("") : new_str(s->s.substr((size_t)i - 1, (size_t)(j - i + 1)));
}
inline Str* lua_str_rep(Str* s, int64_t n) {
  if (n <= 0) return new_str("");
  std::string o; o.reserve(s->s.size() * (size_t)n);
  for (int64_t i = 0; i < n; ++i) o += s->s;
  return new_str(std::move(o));
}
inline Str* lua_str_upper(Str* s) { std::string o = s->s; for (char& c : o) c = (char)std::toupper((unsigned char)c); return new_str(std::move(o)); }
inline Str* lua_str_lower(Str* s) { std::string o = s->s; for (char& c : o) c = (char)std::tolower((unsigned char)c); return new_str(std::move(o)); }
inline Str* lua_str_reverse(Str* s) { std::string o(s->s.rbegin(), s->s.rend()); return new_str(std::move(o)); }
inline int64_t lua_str_byte(Str* s, int64_t i) {
  int64_t n = (int64_t)s->s.size();
  if (i < 0) i = n + i + 1;
  if (i < 1 || i > n) return -1;
  return (unsigned char)s->s[(size_t)i - 1];
}
inline int64_t lua_str_find_plain(Str* s, Str* pat, int64_t init) {
  int64_t n = (int64_t)s->s.size();
  if (init < 0) init = n + init + 1;
  if (init < 1) init = 1;
  if (init > n + 1) return -1;
  size_t p = s->s.find(pat->s, (size_t)init - 1);
  return p == std::string::npos ? -1 : (int64_t)p + 1;
}
inline Str* lua_str_gsub_plain(Str* s, Str* pat, Str* rep) {
  if (pat->s.empty()) return s;
  std::string o; size_t pos = 0;
  while (true) {
    size_t f = s->s.find(pat->s, pos);
    if (f == std::string::npos) { o.append(s->s, pos, std::string::npos); break; }
    o.append(s->s, pos, f - pos); o += rep->s; pos = f + pat->s.size();
  }
  return new_str(std::move(o));
}
inline std::string lua_table_concat(Table* t, Str* sep, int64_t i, int64_t j) {
  if (i < 1) i = 1;
  if (j < 0) j = (int64_t)t->narr + j + 1;
  if (j > (int64_t)t->narr) j = (int64_t)t->narr;
  std::string o;
  for (int64_t k = i; k <= j; ++k) {
    if (k > i) o += sep->s;
    Value v = table_geti_raw(t, k);
    if (v.tag != TAG_STR && v.tag != TAG_INT && v.tag != TAG_NUM) lua_error("invalid value in table.concat");
    o += tostring_basic(v);
  }
  return o;
}
inline double lua_os_clock() {
  static auto start = std::chrono::steady_clock::now();
  return std::chrono::duration<double>(std::chrono::steady_clock::now() - start).count();
}
inline int64_t lua_os_time() { return (int64_t)std::time(nullptr); }

// Dynamic operation helpers used when static analysis cannot prove a type.
inline Value dyn_len(Value v) { return lua_len_value(v); }
inline Value dyn_get(Value t, Value k) {
  Table* tab = as_table(t);
  if (k.tag == TAG_INT) {
    Value v = table_raw_get(tab, k);
    if (v.tag == TAG_NIL && tab->meta) return table_get_meta(tab, k);
    return v;
  }
  if (tab->meta) return table_get_meta(tab, k);
  return table_raw_get(tab, k);
}
inline void dyn_set(Value t, Value k, Value v) {
  Table* tab = as_table(t);
  if (!tab->meta) { table_raw_set(tab, k, v); return; }
  Value old = table_raw_get(tab, k);
  uint32_t id = lua_key_id("__newindex");
  int slot = shape_find(tab->meta->shape, id);
  if (old.tag == TAG_NIL && slot >= 0) {
    Value mm = tab->meta->slots[slot];
    if (mm.tag == TAG_TAB) { dyn_set(val_tab(mm.t), k, v); return; }
    if (mm.tag == TAG_FUNC) { call_any(mm, {val_tab(tab), k, v}); return; }
  }
  table_raw_set(tab, k, v);
}

// ---------------------------------------------------------------------------
// Dynamic call dispatch and iterator protocol
// ---------------------------------------------------------------------------
inline ArgsVec call_value(Value f, const ArgsVec& args) {
  if (f.tag != TAG_FUNC) lua_error("attempt to call " + tostring_basic(f));
  return f.f->fn(f.f->env, args);
}

struct IterState { Value f, s, ctrl; };
inline bool iter_next(IterState& it, std::vector<Value>& out) {
  out = call_value(it.f, ArgsVec{it.s, it.ctrl});
  if (out.empty() || out[0].tag == TAG_NIL) return false;
  it.ctrl = out[0];
  return true;
}
inline IterState iter_begin(std::initializer_list<Value> vals) {
  std::vector<Value> v(vals);
  IterState it{val_nil(), val_nil(), val_nil()};
  if (!v.empty()) it.f = v[0];
  if (v.size() > 1) it.s = v[1];
  if (v.size() > 2) it.ctrl = v[2];
  return it;
}

inline Closure* make_native(DynFn fn) { return arena().make<Closure>(Closure{fn, nullptr}); }

inline ArgsVec bi_next(void*, const ArgsVec& a);
inline ArgsVec bi_inext(void*, const ArgsVec& a);
inline ArgsVec bi_pairs(void*, const ArgsVec& a) {
  Value t = a.empty() ? val_nil() : a[0];
  as_table(t);
  return {val_func(make_native(bi_next)), t, val_nil()};
}
inline ArgsVec bi_ipairs(void*, const ArgsVec& a) {
  Value t = a.empty() ? val_nil() : a[0];
  as_table(t);
  return {val_func(make_native(bi_inext)), t, val_int(0)};
}
inline ArgsVec bi_next(void*, const ArgsVec& a) {
  Table* t = as_table(a.empty() ? val_nil() : a[0]);
  Value k, v; if (!lua_next(t, a.size() > 1 ? a[1] : val_nil(), k, v)) return {};
  return {k, v};
}
inline ArgsVec bi_inext(void*, const ArgsVec& a) {
  Table* t = as_table(a.empty() ? val_nil() : a[0]);
  int64_t i = (a.size() > 1 ? as_int(a[1]) : 0) + 1;
  Value v = table_geti_raw(t, i);
  if (v.tag == TAG_NIL) return {};
  return {val_int(i), v};
}
inline ArgsVec bi_unpack(void*, const ArgsVec& a) {
  Table* t = as_table(a.empty() ? val_nil() : a[0]);
  int64_t i = a.size() > 1 ? as_int(a[1]) : 1;
  int64_t j = a.size() > 2 ? as_int(a[2]) : (int64_t)t->narr;
  ArgsVec out;
  for (int64_t k = i; k <= j; ++k) out.push_back(table_geti_raw(t, k));
  return out;
}
inline ArgsVec bi_pack(void*, const ArgsVec& a) {
  Table* t = new_table(); table_reserve(t, (uint32_t)a.size());
  for (size_t i = 0; i < a.size(); ++i) table_seti_raw(t, (int64_t)i + 1, a[i]);
  table_setfield_dyn(t, lua_const_str("n"), val_int((int64_t)a.size()));
  return {val_tab(t)};
}
inline ArgsVec bi_select(void*, const ArgsVec& a) {
  if (a.empty()) lua_error("bad argument to select");
  if (a[0].tag == TAG_STR && a[0].s->s == "#") return {val_int((int64_t)a.size() - 1)};
  int64_t i = as_int(a[0]);
  int64_t n = (int64_t)a.size() - 1;
  if (i < 0) i = n + i + 1;
  if (i < 1) lua_error("bad argument to select");
  ArgsVec out;
  for (size_t k = (size_t)i; k < a.size(); ++k) out.push_back(a[k]);
  return out;
}
inline ArgsVec bi_tonumber(void*, const ArgsVec& a) {
  if (a.empty()) return {val_nil()};
  if (a.size() > 1) {
    double x = lua_tonumber_num(a[0], (int)as_int(a[1]));
    return {std::isnan(x) ? val_nil() : val_num(x)};
  }
  return {lua_tonumber_value(a[0])};
}
inline ArgsVec bi_tostring(void*, const ArgsVec& a) { return {val_str(new_str(lua_tostring_v(a.empty() ? val_nil() : a[0])))}; }
inline ArgsVec bi_type(void*, const ArgsVec& a) {
  static const char* names[] = {"nil", "boolean", "number", "number", "string", "table", "function"};
  if (a.empty()) return {val_str(new_str("nil"))};
  return {val_str(new_str(names[(int)a[0].tag]))};
}
inline ArgsVec bi_print(void*, const ArgsVec& a) {
  std::string out; for (size_t i = 0; i < a.size(); ++i) { if (i) out.push_back('\t'); out += lua_tostring_v(a[i]); }
  out.push_back('\n'); out_bytes(out); return {};
}
inline ArgsVec bi_io_write(void*, const ArgsVec& a) {
  for (const Value& v : a) out_bytes(tostring_basic(v));
  return {val_bool(true)};
}
inline ArgsVec bi_assert(void*, const ArgsVec& a) {
  if (a.empty() || !truthy(a[0])) lua_error(a.size() > 1 ? tostring_basic(a[1]) : "assertion failed!");
  return a;
}
inline ArgsVec bi_error(void*, const ArgsVec& a) { lua_error(a.empty() ? "error" : (a[0].tag == TAG_STR ? a[0].s->s : tostring_basic(a[0]))); }
inline ArgsVec bi_pcall(void*, const ArgsVec& a) {
  if (a.empty()) lua_error("bad argument #1 to 'pcall' (value expected)");
  try {
    ArgsVec args(a.begin() + 1, a.end());
    ArgsVec r = call_value(a[0], args);
    ArgsVec out; out.push_back(val_bool(true)); out.insert(out.end(), r.begin(), r.end()); return out;
  } catch (const LuaError& e) {
    return {val_bool(false), val_str(new_str(e.what()))};
  } catch (const std::exception& e) {
    return {val_bool(false), val_str(new_str(e.what()))};
  }
}
inline ArgsVec bi_rawget(void*, const ArgsVec& a) { return {table_raw_get(as_table(a[0]), a[1])}; }
inline ArgsVec bi_rawset(void*, const ArgsVec& a) { Table* t = as_table(a[0]); table_raw_set(t, a[1], a[2]); return {a[0]}; }
inline ArgsVec bi_rawequal(void*, const ArgsVec& a) { return {val_bool(lua_eq(a[0], a[1]))}; }
inline ArgsVec bi_getmetatable(void*, const ArgsVec& a) { Table* t = as_table(a[0]); return {t->meta ? val_tab(t->meta) : val_nil()}; }
inline ArgsVec bi_setmetatable(void*, const ArgsVec& a) {
  Table* t = as_table(a[0]);
  if (a[1].tag != TAG_NIL && a[1].tag != TAG_TAB) lua_error("bad argument to setmetatable");
  t->meta = a[1].tag == TAG_TAB ? a[1].t : nullptr;
  return {a[0]};
}
inline ArgsVec bi_format(void*, const ArgsVec& a) {
  Str* f = as_str(a[0]);
  return {val_str(new_str(format_string_impl(f->s, ArgsVec(a.begin() + 1, a.end()))))};
}
inline ArgsVec bi_char(void*, const ArgsVec& a) {
  std::string s; s.reserve(a.size()); for (const Value& v : a) s.push_back((char)as_int(v));
  return {val_str(new_str(std::move(s)))};
}
inline ArgsVec bi_string_sub(void*, const ArgsVec& a) {
  int64_t j = a.size() > 2 ? as_int(a[2]) : -1;
  return {val_str(lua_str_sub(as_str(a[0]), as_int(a[1]), j))};
}
inline ArgsVec bi_string_rep(void*, const ArgsVec& a) { return {val_str(lua_str_rep(as_str(a[0]), as_int(a[1])))}; }
inline ArgsVec bi_string_byte(void*, const ArgsVec& a) {
  Str* s = as_str(a[0]); int64_t n = (int64_t)s->s.size();
  int64_t i = a.size() > 1 ? as_int(a[1]) : 1, j = a.size() > 2 ? as_int(a[2]) : i;
  if (i < 0) i = n + i + 1; if (j < 0) j = n + j + 1;
  ArgsVec out; for (int64_t k = std::max<int64_t>(1, i); k <= std::min(n, j); ++k) out.push_back(val_int((unsigned char)s->s[(size_t)k - 1]));
  return out;
}
inline ArgsVec bi_string_find(void*, const ArgsVec& a) {
  Str* s = as_str(a[0]); Str* p = as_str(a[1]); int64_t init = a.size() > 2 ? as_int(a[2]) : 1;
  int64_t pos = lua_str_find_plain(s, p, init);
  if (pos < 0) return {val_nil()};
  return {val_int(pos), val_int(pos + (int64_t)p->s.size() - 1)};
}
inline ArgsVec bi_string_gsub(void*, const ArgsVec& a) {
  Str* s = as_str(a[0]); Str* p = as_str(a[1]); Str* r = as_str(a[2]);
  if (s->s.find(p->s) == std::string::npos) return {val_str(s), val_int(0)};
  size_t cnt = 0, pos = 0;
  while ((pos = s->s.find(p->s, pos)) != std::string::npos) { ++cnt; pos += p->s.size(); }
  return {val_str(lua_str_gsub_plain(s, p, r)), val_int((int64_t)cnt)};
}
inline ArgsVec bi_str_upper(void*, const ArgsVec& a) { return {val_str(lua_str_upper(as_str(a[0])))}; }
inline ArgsVec bi_str_lower(void*, const ArgsVec& a) { return {val_str(lua_str_lower(as_str(a[0])))}; }
inline ArgsVec bi_str_reverse(void*, const ArgsVec& a) { return {val_str(lua_str_reverse(as_str(a[0])))}; }
inline ArgsVec bi_str_len(void*, const ArgsVec& a) { return {val_int((int64_t)as_str(a[0])->s.size())}; }
inline ArgsVec bi_tab_concat(void*, const ArgsVec& a) {
  Table* t = as_table(a.empty() ? val_nil() : a[0]);
  Str* sep = a.size() > 1 && a[1].tag != TAG_NIL ? as_str(a[1]) : new_str("");
  int64_t i = a.size() > 2 ? as_int(a[2]) : 1;
  int64_t j = a.size() > 3 ? as_int(a[3]) : (int64_t)t->narr;
  return {val_str(new_str(lua_table_concat(t, sep, i, j)))};
}
inline ArgsVec bi_tab_insert(void*, const ArgsVec& a) {
  Table* t = as_table(a[0]); uint32_t n = t->narr;
  if (a.size() == 2) { table_seti_raw(t, (int64_t)n + 1, a[1]); return {}; }
  int64_t pos = as_int(a[1]);
  if (pos < 1 || pos > (int64_t)n + 1) lua_error("bad argument to table.insert");
  table_seti_raw(t, (int64_t)n + 1, table_geti_raw(t, (int64_t)n));
  for (int64_t i = (int64_t)n; i > pos; --i) table_seti_raw(t, i, table_geti_raw(t, i - 1));
  table_seti_raw(t, pos, a[2]); return {};
}
inline ArgsVec bi_tab_remove(void*, const ArgsVec& a) {
  Table* t = as_table(a[0]); int64_t n = (int64_t)t->narr;
  int64_t pos = a.size() > 1 ? as_int(a[1]) : n;
  if (pos < 1 || pos > n) return {val_nil()};
  Value old = table_geti_raw(t, pos);
  for (int64_t i = pos; i < n; ++i) table_seti_raw(t, i, table_geti_raw(t, i + 1));
  table_seti_raw(t, n, val_nil()); t->narr = (uint32_t)n - 1; return {old};
}
inline ArgsVec bi_tab_sort(void*, const ArgsVec& a) {
  Table* t = as_table(a[0]); size_t n = t->narr;
  bool has_cmp = a.size() > 1 && a[1].tag != TAG_NIL;
  std::vector<Value> v(t->arr, t->arr + n);
  auto less = [&](const Value& x, const Value& y) { return lua_lt(x, y); };
  if (has_cmp) {
    std::stable_sort(v.begin(), v.end(), [&](const Value& x, const Value& y) {
      ArgsVec r = call_value(a[1], {x, y}); return r.size() && truthy(r[0]);
    });
  } else std::stable_sort(v.begin(), v.end(), less);
  for (size_t i = 0; i < n; ++i) t->arr[i] = v[i];
  return {};
}
inline ArgsVec bi_math_fn(void* env, const ArgsVec& a) {
  int id = (int)(intptr_t)env;
  double x = a.empty() ? 0 : as_num(a[0]);
  switch (id) {
    case 0: return {val_num(std::sqrt(x))};
    case 1: return {val_num(std::sin(x))};
    case 2: return {val_num(std::cos(x))};
    case 3: return {val_num(std::tan(x))};
    case 4: return {val_num(std::asin(x))};
    case 5: return {val_num(std::acos(x))};
    case 6: return {val_num(std::atan(x))};
    case 7: return {val_num(std::exp(x))};
    case 8: return {val_num(std::log(x))};
    case 9: return {val_num(std::log10(x))};
    case 10: return {val_num(std::sinh(x))};
    case 11: return {val_num(std::cosh(x))};
    case 12: return {val_num(std::tanh(x))};
    case 13: return {val_num(std::log2(x))};
    case 14: return {val_num(std::log1p(x))};
    case 15: return {val_num(std::expm1(x))};
    case 16: return {val_num(std::cbrt(x))};
    case 17: return {val_int(lua_floor_i(x))};
    case 18: return {val_int(lua_ceil_i(x))};
    case 19: return {a.empty() ? val_num(0) : (a[0].tag == TAG_INT ? a[0] : val_num(std::fabs(x)))};
    case 20: return {val_num(std::pow(x, a.size() > 1 ? as_num(a[1]) : 0.0))};
    case 21: return {val_num(std::fmod(x, a.size() > 1 ? as_num(a[1]) : 0.0))};
    case 22: return {val_num(std::atan2(x, a.size() > 1 ? as_num(a[1]) : 0.0))};
    case 23: { double ip; double fp = std::modf(x, &ip); return {val_int((int64_t)ip), val_num(fp)}; }
    case 24: { double lo = x, hi = a.size() > 1 ? as_num(a[1]) : 0; return {val_int((int64_t)std::floor(std::fmod(lo, hi)))}; }
    default: return {val_num(x)};
  }
}
inline ArgsVec bi_math_minmax(void* env, const ArgsVec& a) {
  bool ismax = (intptr_t)env != 0;
  if (a.empty()) lua_error("bad argument to min/max");
  Value best = a[0];
  for (size_t i = 1; i < a.size(); ++i) if (ismax ? lua_lt(best, a[i]) : lua_lt(a[i], best)) best = a[i];
  return {best};
}
inline ArgsVec bi_os_clock(void*, const ArgsVec&) { return {val_num(lua_os_clock())}; }
inline ArgsVec bi_os_time(void*, const ArgsVec&) { return {val_int(lua_os_time())}; }
inline ArgsVec bi_collectgarbage(void*, const ArgsVec&) { return {val_int(0)}; }
inline ArgsVec bi_dummy(void*, const ArgsVec&) { return {}; }

inline std::unordered_map<std::string, Closure*>& builtin_registry() {
  static std::unordered_map<std::string, Closure*> m;
  static bool init = false;
  if (!init) {
    init = true;
    auto reg = [&](const char* n, DynFn f, void* env = nullptr) { m[n] = arena().make<Closure>(Closure{f, env}); };
    reg("print", bi_print); reg("io.write", bi_io_write); reg("tonumber", bi_tonumber); reg("tostring", bi_tostring);
    reg("type", bi_type); reg("assert", bi_assert); reg("error", bi_error); reg("pcall", bi_pcall);
    reg("pairs", bi_pairs); reg("ipairs", bi_ipairs); reg("next", bi_next); reg("select", bi_select);
    reg("unpack", bi_unpack); reg("rawget", bi_rawget); reg("rawset", bi_rawset); reg("rawequal", bi_rawequal);
    reg("getmetatable", bi_getmetatable); reg("setmetatable", bi_setmetatable); reg("collectgarbage", bi_collectgarbage);
    reg("string.format", bi_format); reg("string.char", bi_char); reg("string.sub", bi_string_sub);
    reg("string.rep", bi_string_rep); reg("string.byte", bi_string_byte); reg("string.find", bi_string_find);
    reg("string.gsub", bi_string_gsub); reg("string.upper", bi_str_upper); reg("string.lower", bi_str_lower);
    reg("string.reverse", bi_str_reverse); reg("string.len", bi_str_len);
    reg("table.concat", bi_tab_concat); reg("table.insert", bi_tab_insert); reg("table.remove", bi_tab_remove);
    reg("table.sort", bi_tab_sort); reg("table.unpack", bi_unpack); reg("table.pack", bi_pack);
    reg("os.clock", bi_os_clock); reg("os.time", bi_os_time);
    const char* math_names[] = {"sqrt","sin","cos","tan","asin","acos","atan","exp","log","log10","sinh","cosh","tanh","log2","log1p","expm1","cbrt","floor","ceil","abs","pow","fmod","atan2","modf","mod"};
    for (int i = 0; i < 25; ++i) m[std::string("math.") + math_names[i]] = arena().make<Closure>(Closure{bi_math_fn, (void*)(intptr_t)i});
    reg("math.max", bi_math_minmax, (void*)(intptr_t)1); reg("math.min", bi_math_minmax, (void*)(intptr_t)0);
    reg("math.tointeger", bi_dummy); reg("math.type", bi_dummy);
  }
  return m;
}
inline Closure* lua_builtin_closure(const char* name) {
  auto& m = builtin_registry(); auto it = m.find(name);
  if (it == m.end()) return nullptr;
  return it->second;
}
inline Value lua_builtin(const char* name) {
  Closure* c = lua_builtin_closure(name);
  if (!c) return val_nil();
  return val_func(c);
}
inline Value lua_module(const char* name) {
  static std::unordered_map<std::string, Value> cache;
  auto it = cache.find(name); if (it != cache.end()) return it->second;
  Table* t = new_table();
  std::string prefix = std::string(name) + ".";
  for (auto& kv : builtin_registry()) {
    if (kv.first.compare(0, prefix.size(), prefix) == 0) {
      Str* key = new_str(kv.first.substr(prefix.size()));
      table_setfield_dyn(t, key, val_func(kv.second));
    }
  }
  Value v = val_tab(t); cache.emplace(name, v); return v;
}

inline Closure* as_func(Value v) {
  if (v.tag == TAG_FUNC) return v.f;
  lua_error("function expected, got " + tostring_basic(v));
}
inline IArr* to_iarr(Value v) {
  Table* t = as_table(v);
  IArr* a = new_iarr();
  for (uint32_t i = 0; i < t->narr; ++i) iarr_push(a, as_int(t->arr[i]));
  return a;
}
inline DArr* to_darr(Value v) {
  Table* t = as_table(v);
  DArr* a = new_darr();
  for (uint32_t i = 0; i < t->narr; ++i) darr_push(a, as_num(t->arr[i]));
  return a;
}
inline RArr* to_rarr(Value v) {
  Table* t = as_table(v);
  RArr* a = new_rarr();
  for (uint32_t i = 0; i < t->narr; ++i) rarr_push(a, as_table(t->arr[i]));
  return a;
}
inline DArr* iarr_to_darr(IArr* a) {
  DArr* d = new_darr();
  darr_reserve(d, a->len);
  for (uint32_t i = 0; i < a->len; ++i) d->data[i] = (double)a->data[i];
  d->len = a->len;
  return d;
}
inline Value lua_len_tab(Table* t) {
  for (uint32_t i = t->narr; i > 0; --i) if (t->arr[i - 1].tag != TAG_NIL) return val_int((int64_t)i);
  return val_int(0);
}
inline Value tab_geti(Table* t, int64_t i) {
  Value v = table_geti_raw(t, i);
  if (v.tag == TAG_NIL && t->meta) return table_get_meta(t, val_int(i));
  return v;
}
inline int64_t lua_mod_i(int64_t a, int64_t b) {
  int64_t r = a % b;
  if (r != 0 && ((r < 0) != (b < 0))) r += b;
  return r;
}
inline int64_t lua_idiv_i(int64_t a, int64_t b) {
  int64_t q = a / b, r = a % b;
  if (r != 0 && ((r < 0) != (b < 0))) q -= 1;
  return q;
}
inline double lua_mod_num(double a, double b) { return a - std::floor(a / b) * b; }
inline bool as_bool_strict(Value v) {
  if (v.tag == TAG_BOOL) return v.b;
  if (v.tag == TAG_NIL) return false;
  return true;
}

// Numeric-for helper: loop control is always double, while the exposed loop
// variable may be integer when start/step are statically integral.
inline int64_t loop_i(double x) { return (int64_t)x; }

// Tiny helpers used by generated code for typed field access.
inline double field_get_num(Table* t, uint32_t key, FieldCache& c) {
  Value& v = field_ref(t, key, c);
  if (v.tag == TAG_NUM) return v.n;
  if (v.tag == TAG_INT) return (double)v.i;
  lua_error("number expected in field");
}
inline int64_t field_get_int(Table* t, uint32_t key, FieldCache& c) {
  Value& v = field_ref(t, key, c);
  if (v.tag == TAG_INT) return v.i;
  if (v.tag == TAG_NUM) return as_int(v);
  lua_error("integer expected in field");
}
inline Value field_get_val(Table* t, uint32_t key, FieldCache& c) { return field_ref(t, key, c); }
inline Value field_get_val_meta(Table* t, uint32_t key, FieldCache& c) {
  Value v = field_ref(t, key, c);
  if (v.tag != TAG_NIL || !t->meta) return v;
  Str* ks = new_str(key_names()[key - 1]);
  return table_get_meta(t, val_str(ks));
}

// Fast slot access for statically known record shapes. Aerolite emits every
// record constructor for a shape in one canonical slot order, so a statically
// typed record needs neither a shape lookup nor a hash probe here.
inline double rec_get_num_slot(Table* t, uint32_t slot) { return t->slots[slot].n; }
inline int64_t rec_get_int_slot(Table* t, uint32_t slot) { return t->slots[slot].i; }
inline Value rec_get_val_slot(Table* t, uint32_t slot) { return t->slots[slot]; }
inline void rec_set_num_slot(Table* t, uint32_t slot, double x) { t->slots[slot] = val_num(x); }
inline void rec_set_int_slot(Table* t, uint32_t slot, int64_t x) { t->slots[slot] = val_int(x); }
inline void rec_set_val_slot(Table* t, uint32_t slot, Value x) { t->slots[slot] = x; }
inline void field_set_num(Table* t, uint32_t key, double x, FieldCache& c) { field_ref(t, key, c) = val_num(x); }
inline void field_set_int(Table* t, uint32_t key, int64_t x, FieldCache& c) { field_ref(t, key, c) = val_int(x); }
inline void field_set_val(Table* t, uint32_t key, Value x, FieldCache& c) { field_ref(t, key, c) = x; }

inline ArgsVec call_builtin_vec(const char* name, const ArgsVec& args) {
  Closure* c = lua_builtin_closure(name);
  if (!c) lua_error(std::string("unknown builtin: ") + name);
  return call_value(val_func(c), args);
}
inline Value call_builtin1(const char* name, const ArgsVec& args) {
  ArgsVec r = call_builtin_vec(name, args);
  return r.empty() ? val_nil() : r[0];
}
inline IterState iter_pairs(Value t, bool ipairs_mode) {
  as_table(t);
  return IterState{val_func(make_native(ipairs_mode ? bi_inext : bi_next)), t, ipairs_mode ? val_int(0) : val_nil()};
}
inline Table* make_arg_table(int argc, char** argv) {
  Table* t = new_table();
  for (int i = 0; i < argc; ++i) table_seti_raw(t, i, val_str(new_str(argv[i])));
  table_setfield_dyn(t, lua_const_str("n"), val_int(argc));
  return t;
}

} // namespace aero