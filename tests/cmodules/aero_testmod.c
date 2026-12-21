/* Native C extension module used to test Aerolite C-module loading.
 * Built as a shared library with unresolved Lua 5.3 C API symbols; the host
 * executable (Aerolite standard mode or reference lua5.3) provides them. */
#include "lua.h"
#include "lauxlib.h"

typedef struct { double x, y; } AeroPoint;

static int l_add(lua_State *L) {
  lua_pushnumber(L, luaL_checknumber(L, 1) + luaL_checknumber(L, 2));
  return 1;
}

static int l_greet(lua_State *L) {
  const char *name = luaL_checkstring(L, 1);
  lua_pushfstring(L, "hello, %s", name);
  return 1;
}

static int l_check_int(lua_State *L) {
  lua_pushinteger(L, luaL_checkinteger(L, 1));
  return 1;
}

static int l_varargs(lua_State *L) {
  int n = lua_gettop(L);
  int i;
  double sum = 0.0;
  for (i = 1; i <= n; i++) sum += luaL_checknumber(L, i);
  lua_pushinteger(L, n);
  lua_pushnumber(L, sum);
  return 2;
}

static int l_callcb(lua_State *L) {
  lua_Number v;
  luaL_checktype(L, 1, LUA_TFUNCTION);
  lua_pushvalue(L, 1);
  lua_pushvalue(L, 2);
  lua_call(L, 1, 1);
  v = luaL_checknumber(L, -1);
  lua_pushnumber(L, v * 2.0);
  return 1;
}

static int l_tblfield(lua_State *L) {
  luaL_checktype(L, 1, LUA_TTABLE);
  lua_getfield(L, 1, luaL_checkstring(L, 2));
  return 1;
}

static int l_version(lua_State *L) {
  lua_getglobal(L, "_VERSION");
  return 1;
}

static int l_raise_error(lua_State *L) {
  return luaL_error(L, "boom %d", 42);
}

static int l_point_norm2(lua_State *L) {
  AeroPoint *p = (AeroPoint *)luaL_checkudata(L, 1, "aero.point");
  lua_pushnumber(L, p->x * p->x + p->y * p->y);
  return 1;
}

static int l_point_gc(lua_State *L) {
  lua_getfield(L, LUA_REGISTRYINDEX, "aero.c.gc_count");
  lua_pushinteger(L, lua_tointeger(L, -1) + 1);
  lua_setfield(L, LUA_REGISTRYINDEX, "aero.c.gc_count");
  return 0;
}

static int l_gc_count(lua_State *L) {
  lua_getfield(L, LUA_REGISTRYINDEX, "aero.c.gc_count");
  return 1;
}

static int l_newpoint(lua_State *L) {
  AeroPoint *p = (AeroPoint *)lua_newuserdata(L, sizeof(AeroPoint));
  p->x = luaL_checknumber(L, 1);
  p->y = luaL_checknumber(L, 2);
  luaL_setmetatable(L, "aero.point");
  return 1;
}

static const luaL_Reg point_methods[] = {
  {"norm2", l_point_norm2},
  {NULL, NULL}
};

static const luaL_Reg mod_funcs[] = {
  {"add", l_add},
  {"greet", l_greet},
  {"check_int", l_check_int},
  {"varargs", l_varargs},
  {"callcb", l_callcb},
  {"tblfield", l_tblfield},
  {"version", l_version},
  {"raise_error", l_raise_error},
  {"newpoint", l_newpoint},
  {"gc_count", l_gc_count},
  {NULL, NULL}
};

int luaopen_aero_testmod(lua_State *L) {
  lua_pushinteger(L, 0);
  lua_setfield(L, LUA_REGISTRYINDEX, "aero.c.gc_count");
  luaL_newmetatable(L, "aero.point");
  lua_pushvalue(L, -1);
  lua_setfield(L, -2, "__index");
  lua_pushcfunction(L, l_point_gc);
  lua_setfield(L, -2, "__gc");
  luaL_setfuncs(L, point_methods, 0);
  lua_pop(L, 1);
  luaL_newlib(L, mod_funcs);
  return 1;
}
