import math
import struct
from typing import Dict, List, Optional, Tuple
from . import ast as A
from .resolver import Resolver, Symbol, FuncInfo
from .typesys import TypeSystem, LT, UNKNOWN, NIL, BOOL, INT, NUM, STR, TAB, IARR, DARR, DYN, join, is_num

CPP_TYPE = {
    "unknown": "Value", "dyn": "Value", "module": "Value",
    "nil": "Nil", "bool": "bool", "int": "int64_t", "num": "double",
    "str": "Str*", "tab": "Table*", "rec": "Table*",
    "iarr": "IArr*", "darr": "DArr*", "rarr": "RArr*",
    "func": "Closure*", "native": "Closure*",
}

MULTI_BUILTINS = {
    "pairs", "ipairs", "next", "pcall", "xpcall", "select", "unpack", "table.unpack",
    "string.find", "string.gsub", "string.byte", "math.modf", "rawget", "getmetatable",
}
VAR_RETURN_BUILTINS = {
    "select", "unpack", "table.unpack", "string.byte", "string.find", "string.gsub",
    "pcall", "xpcall", "next", "math.modf",
}


def ctype(t: LT) -> str:
    return CPP_TYPE.get(t.kind, "Value")


def default_code(t: LT) -> str:
    k = t.kind
    if k in ("dyn", "unknown", "module"):
        return "val_nil()"
    if k == "nil":
        return "Nil{}"
    if k == "bool":
        return "false"
    if k == "int":
        return "INT64_C(0)"
    if k == "num":
        return "0.0"
    return "nullptr"


def c_bytes(s: str) -> str:
    data = s.encode("utf-8")
    out = ['"']
    for b in data:
        if 32 <= b <= 126 and b not in (34, 92):
            out.append(chr(b))
        elif b == 34:
            out.append('\\"')
        elif b == 92:
            out.append("\\\\")
        elif b == 10:
            out.append("\\n")
        elif b == 13:
            out.append("\\r")
        elif b == 9:
            out.append("\\t")
        else:
            out.append("\\%03o" % b)
    out.append('"')
    return "".join(out)


def c_num(x) -> str:
    if isinstance(x, float):
        if math.isnan(x):
            return "std::numeric_limits<double>::quiet_NaN()"
        if math.isinf(x):
            return ("-" if x < 0 else "") + "std::numeric_limits<double>::infinity()"
        s = repr(x)
        if "." not in s and "e" not in s and "E" not in s:
            s += ".0"
        return s
    return f"INT64_C({int(x)})"


class CVal:
    __slots__ = ("code", "ty")
    def __init__(self, code: str, ty: LT):
        self.code = code
        self.ty = ty
    def __repr__(self):
        return f"CVal({self.ty}:{self.code})"


class MultiVals:
    def __init__(self, items: Optional[List[CVal]] = None, vec_code: Optional[str] = None, vec_ty: LT = DYN):
        self.items = items or []
        self.vec_code = vec_code
        self.vec_ty = vec_ty
    def get(self, i: int) -> CVal:
        if self.vec_code is not None:
            return CVal(f"({self.vec_code}.size() > {i} ? {self.vec_code}[{i}] : val_nil())", DYN)
        if i < len(self.items):
            return self.items[i]
        return CVal("Nil{}", NIL)


class CodeGen:
    def __init__(self, res: Resolver, ts: TypeSystem):
        self.res = res
        self.ts = ts
        self.key_map: Dict[str, int] = {}
        self.key_order: List[str] = []
        self.lines: List[str] = []
        self.indent = 0
        self.tmpn = 0
        self.cachen = 0
        self.cur: Optional[FuncInfo] = None
        self.emitted_caches = set()
        self.ret_helpers = set()
        self.in_loop = 0
        self.assigned_syms = set()
        self._scan_assigned(res.funcs[0].node)
        # Active fast-path typed-array guards: (base_sym, loop_sym, array_ty).
        self.fast_index = []
        self.hoist_sub = {}
        self.pure_funcs = self._compute_pure_funcs()
        self.alloc_returns = self._compute_alloc_returns()
        self._float_fn_ids = self._compute_float_funcs()
        self._dyn_ret_ids = self._compute_dyn_ret()
        self.used_openmp = False

    def _compute_dyn_ret(self):
        """Functions that perform a tail multi-return (`return select(...)`,
        `return f(...)` for a dynamic/multi-result callee) return ArgsVec so
        the runtime result count is preserved instead of being padded."""
        funcs = [f for f in self.res.funcs if not f.is_main]
        out = {f.id: False for f in funcs}
        def tail_expr_multi(e, cur):
            while isinstance(e, A.Paren): e = e.expr
            if isinstance(e, A.Vararg): return True
            if isinstance(e, A.Call):
                bp = getattr(e, "builtin_path", None)
                if bp is not None: return bp in VAR_RETURN_BUILTINS
                ft = getattr(e.func, "ty", None)
                if ft is not None and ft.kind == "func": return out.get(ft.arg, False)
                return True
            if isinstance(e, A.MethodCall):
                bp = getattr(e, "builtin_path", None)
                if bp is not None: return bp in VAR_RETURN_BUILTINS
                return True
            return False
        def has_multi_return(node, cur):
            if node is None: return False
            if isinstance(node, list):
                return any(has_multi_return(x, cur) for x in node)
            if isinstance(node, A.FunctionExpr):
                return False
            if isinstance(node, A.Return):
                if node.exprs and tail_expr_multi(node.exprs[-1], cur): return True
            if hasattr(node, "__dataclass_fields__"):
                for k in node.__dataclass_fields__:
                    if k in ("sym", "syms", "info", "func", "ty"): continue
                    if has_multi_return(getattr(node, k, None), cur): return True
            return False
        for _ in range(12):
            changed = False
            for f in funcs:
                if out[f.id]: continue
                if has_multi_return(f.node.body, f.id):
                    out[f.id] = True; changed = True
            if not changed: break
        return {fid for fid, v in out.items() if v}

    def _compute_alloc_returns(self):
        funcs = [f for f in self.res.funcs if not f.is_main]
        out = {f.id: False for f in funcs}
        def expr_alloc(e):
            if e is None: return False
            if isinstance(e, A.Paren): return expr_alloc(e.expr)
            if isinstance(e, A.Table): return True
            if isinstance(e, A.FunctionExpr): return True
            if isinstance(e, A.Call):
                if isinstance(e.func, A.Name):
                    sym = getattr(e.func, "sym", None)
                    ty = getattr(sym, "ty", None) if sym is not None else None
                    if ty is not None and ty.kind == "func" and out.get(ty.arg, False):
                        return True
                return any(expr_alloc(a) for a in e.args)
            if isinstance(e, A.BinOp): return expr_alloc(e.left) or expr_alloc(e.right)
            if isinstance(e, A.UnOp): return expr_alloc(e.operand)
            if isinstance(e, A.Index): return expr_alloc(e.base) or expr_alloc(e.key)
            return False
        def collect_returns(node):
            found = []
            if node is None: return found
            if isinstance(node, (list, tuple)):
                for x in node: found += collect_returns(x)
                return found
            if isinstance(node, A.FunctionExpr):
                return found
            if isinstance(node, A.Return):
                for e in node.exprs:
                    if expr_alloc(e): found.append(True)
                return found
            if hasattr(node, "__dataclass_fields__"):
                for k in node.__dataclass_fields__:
                    if k in ("sym", "syms", "info", "func"): continue
                    found += collect_returns(getattr(node, k, None))
            return found
        for _ in range(12):
            changed = False
            for f in funcs:
                if out[f.id]: continue
                if collect_returns(f.node.body):
                    out[f.id] = True; changed = True
            if not changed: break
        return out

    def _compute_pure_funcs(self):
        funcs = [f for f in self.res.funcs if not f.is_main]
        pure = {f.id: True for f in funcs}
        def node_pure(node, cur_fid):
            if node is None or isinstance(node, (A.Nil, A.Bool, A.Number, A.String, A.Name, A.Vararg)):
                return True
            if isinstance(node, A.Paren):
                return node_pure(node.expr, cur_fid)
            if isinstance(node, A.FunctionExpr):
                return True
            if isinstance(node, A.Table):
                return all(node_pure(f[2], cur_fid) for f in node.fields if f[0] == "pos") and all(
                    node_pure(f[1], cur_fid) and node_pure(f[2], cur_fid) for f in node.fields if f[0] != "pos")
            if isinstance(node, A.Index):
                return node_pure(node.base, cur_fid) and node_pure(node.key, cur_fid)
            if isinstance(node, A.UnOp):
                return node_pure(node.operand, cur_fid)
            if isinstance(node, A.BinOp):
                return node_pure(node.left, cur_fid) and node_pure(node.right, cur_fid)
            if isinstance(node, A.MethodCall):
                return False
            if isinstance(node, A.Call):
                if not isinstance(node.func, A.Name):
                    return False
                sym = getattr(node.func, "sym", None)
                if sym is None:
                    return False
                if sym.kind == "builtin":
                    path = getattr(sym, "builtin_path", "")
                    if path.startswith("math.") or path in ("tonumber", "tostring", "string.len", "string.sub", "string.byte", "string.char", "string.rep", "string.upper", "string.lower"):
                        ok = True
                    else:
                        return False
                else:
                    ty = getattr(sym, "ty", None)
                    if ty is None or ty.kind != "func":
                        return False
                    ok = (ty.arg == cur_fid) or pure.get(ty.arg, False)
                return ok and all(node_pure(a, cur_fid) for a in node.args)
            if isinstance(node, A.Local):
                return all(node_pure(e, cur_fid) for e in node.exprs)
            if isinstance(node, A.LocalFunction):
                return True
            if isinstance(node, A.Assign):
                for t in node.targets:
                    if isinstance(t, A.Index):
                        return False
                    if isinstance(t, A.Name):
                        sym = getattr(t, "sym", None)
                        if sym is None or sym.kind == "global" or sym.captured:
                            return False
                    else:
                        return False
                return all(node_pure(e, cur_fid) for e in node.exprs)
            if isinstance(node, A.FunctionDecl):
                if isinstance(node.target, A.Index):
                    return False
                if isinstance(node.target, A.Name):
                    sym = getattr(node.target, "sym", None)
                    if sym is None or sym.kind == "global" or sym.captured:
                        return False
                else:
                    return False
                return True
            if isinstance(node, A.CallStmt):
                return node_pure(node.call, cur_fid)
            if isinstance(node, A.Do):
                return node_pure(node.body, cur_fid)
            if isinstance(node, A.If):
                for c, b in node.clauses:
                    if not node_pure(c, cur_fid) or not node_pure(b, cur_fid):
                        return False
                return node_pure(node.orelse, cur_fid) if node.orelse is not None else True
            if isinstance(node, (A.While, A.Repeat)):
                cond = getattr(node, "cond", None)
                return node_pure(cond, cur_fid) and node_pure(node.body, cur_fid)
            if isinstance(node, A.NumericFor):
                return node_pure(node.start, cur_fid) and node_pure(node.stop, cur_fid) and node_pure(node.step, cur_fid) and node_pure(node.body, cur_fid)
            if isinstance(node, A.GenericFor):
                return False
            if isinstance(node, A.Return):
                return all(node_pure(e, cur_fid) for e in node.exprs)
            if isinstance(node, A.Block):
                return all(node_pure(st, cur_fid) for st in node.body)
            if hasattr(node, "__dataclass_fields__"):
                return all(node_pure(getattr(node, k, None), cur_fid) for k in node.__dataclass_fields__ if k not in ("sym", "syms", "info", "func", "ty"))
            return False
        for _ in range(12):
            changed = False
            for f in funcs:
                if not pure[f.id]:
                    continue
                ok = node_pure(f.node.body, f.id)
                if not ok:
                    pure[f.id] = False; changed = True
            if not changed:
                break
        return pure

    def _loop_modified_syms(self, body):
        out = set()
        def walk(node):
            if node is None:
                return
            if isinstance(node, (list, tuple)):
                for x in node: walk(x)
                return
            if not hasattr(node, "__dataclass_fields__"):
                return
            if isinstance(node, A.Assign):
                for t in node.targets:
                    if isinstance(t, A.Name) and getattr(t, "sym", None) is not None:
                        out.add(t.sym)
            elif isinstance(node, (A.Local, A.LocalFunction, A.NumericFor)):
                # declarations create shadowing binds, no outer mutation
                pass
            for name in node.__dataclass_fields__:
                if name in ("sym", "syms", "info", "func"):
                    continue
                walk(getattr(node, name, None))
        walk(body)
        return out

    def _first_stmt_hoistable(self, body, loop_sym):
        if not body or not body.body:
            return None
        modified = self._loop_modified_syms(body)
        def inv_expr(e):
            if isinstance(e, (A.Nil, A.Bool, A.Number, A.String)):
                return True
            if isinstance(e, A.Paren):
                return inv_expr(e.expr)
            if isinstance(e, A.Name):
                sym = getattr(e, "sym", None)
                return sym is not None and sym is not loop_sym and sym not in modified and not sym.captured
            if isinstance(e, A.UnOp):
                return inv_expr(e.operand)
            if isinstance(e, A.BinOp):
                return inv_expr(e.left) and inv_expr(e.right)
            if isinstance(e, A.Call):
                if not isinstance(e.func, A.Name):
                    return False
                fsym = getattr(e.func, "sym", None)
                if fsym is None or fsym.ty is None or fsym.ty.kind != "func":
                    return False
                if not self.pure_funcs.get(fsym.ty.arg, False) or fsym in self.assigned_syms:
                    return False
                return all(inv_expr(a) for a in e.args)
            return False
        def find_call(e):
            if isinstance(e, A.Paren):
                return find_call(e.expr)
            if isinstance(e, A.Call):
                if isinstance(e.func, A.Name):
                    fsym = getattr(e.func, "sym", None)
                    if (fsym is not None and fsym.ty is not None and fsym.ty.kind == "func"
                            and self.pure_funcs.get(fsym.ty.arg, False)
                            and not self.alloc_returns.get(fsym.ty.arg, False)
                            and fsym not in self.assigned_syms
                            and len(getattr(e, "ret_types", [])) <= 1
                            and all(inv_expr(a) for a in e.args)):
                        return e
                for a in e.args:
                    r = find_call(a)
                    if r is not None: return r
                return None
            if isinstance(e, A.BinOp):
                r = find_call(e.left)
                return r if r is not None else find_call(e.right)
            if isinstance(e, A.UnOp):
                return find_call(e.operand)
            return None
        st = body.body[0]
        if isinstance(st, A.CallStmt):
            return find_call(st.call)
        if isinstance(st, A.Assign) and len(st.targets) == 1:
            for rhs in st.exprs:
                r = find_call(rhs)
                if r is not None:
                    # Do not hoist across an earlier side-effecting argument.
                    return r
        return None

    def _key_offset(self, key, loop_sym):
        if isinstance(key, A.Name) and getattr(key, "sym", None) is loop_sym:
            return 0
        if isinstance(key, A.BinOp) and isinstance(key.left, A.Name) and getattr(key.left, "sym", None) is loop_sym:
            r = key.right
            if isinstance(r, A.Number) and isinstance(r.value, int) and not isinstance(r.value, bool):
                if key.op == "+":
                    return int(r.value)
                if key.op == "-":
                    return -int(r.value)
        return None

    def _fast_match(self, base, key):
        if not isinstance(base, A.Name):
            return None
        bsym = getattr(base, "sym", None)
        if bsym is None:
            return None
        for a, b, ty in reversed(self.fast_index):
            if a is bsym:
                off = self._key_offset(key, b)
                if off is not None:
                    return ty
        return None

    def _collect_fast_arrays(self, body, loop_sym):
        found = {}
        def note(node, allow_offset):
            base, key = node.base, node.key
            if not isinstance(base, A.Name):
                return
            bsym = getattr(base, "sym", None)
            if bsym is None:
                return
            off = self._key_offset(key, loop_sym)
            if off is None or (off != 0 and not allow_offset):
                return
            ty = bsym.ty
            if ty is None or ty.kind not in ("iarr", "darr", "rarr"):
                return
            if bsym in self.assigned_syms or bsym.captured or bsym is loop_sym:
                return
            if bsym.kind not in ("local", "param"):
                return
            old = found.get(bsym)
            if old is None:
                found[bsym] = (ty, off, off)
            else:
                found[bsym] = (ty, min(old[1], off), max(old[2], off))
        def walk(node, allow_offset=True):
            if node is None:
                return
            if isinstance(node, (list, tuple)):
                for x in node: walk(x, allow_offset)
                return
            if not hasattr(node, "__dataclass_fields__"):
                return
            if isinstance(node, A.Index):
                note(node, allow_offset)
                walk(node.base, False); walk(node.key, False); return
            if isinstance(node, A.Assign):
                for t in node.targets:
                    if isinstance(t, A.Index):
                        note(t, False)
                    else:
                        walk(t, False)
                walk(node.exprs, True); return
            for name in node.__dataclass_fields__:
                if name in ("sym", "syms", "info", "func"):
                    continue
                walk(getattr(node, name, None), allow_offset)
        walk(body)
        return sorted(found.items(), key=lambda kv: kv[0].id)

    def _scan_assigned(self, node):
        if node is None or not hasattr(node, "__dataclass_fields__"):
            if isinstance(node, (list, tuple)):
                for x in node:
                    self._scan_assigned(x)
            return
        if isinstance(node, A.Assign):
            for t in node.targets:
                if isinstance(t, A.Name) and getattr(t, "sym", None) is not None:
                    self.assigned_syms.add(t.sym)
        elif isinstance(node, A.FunctionDecl):
            if isinstance(node.target, A.Name) and getattr(node.target, "sym", None) is not None:
                self.assigned_syms.add(node.target.sym)
        for name in node.__dataclass_fields__:
            if name in ("sym", "syms", "info", "func", "sym"):
                continue
            val = getattr(node, name, None)
            if isinstance(val, (list, tuple)):
                for x in val:
                    if isinstance(x, tuple):
                        for y in x:
                            self._scan_assigned(y)
                    else:
                        self._scan_assigned(x)
            elif hasattr(val, "__dataclass_fields__"):
                self._scan_assigned(val)

    # ---------------- low-level emit ----------------
    def emit(self, line: str):
        self.lines.append("  " * self.indent + line)

    def blank(self):
        if self.lines and self.lines[-1] != "":
            self.lines.append("")

    def tmp(self, prefix: str = "_t") -> str:
        self.tmpn += 1
        return f"{prefix}{self.tmpn}"

    def key(self, name: str) -> str:
        if name not in self.key_map:
            idx = len(self.key_order)
            self.key_map[name] = idx
            self.key_order.append(name)
        return f"K{self.key_map[name]}"

    def field_cache(self) -> str:
        self.cachen += 1
        idx = self.cachen
        if idx not in self.emitted_caches:
            self.emitted_caches.add(idx)
            self.emit(f"static FieldCache fc{idx};")
        return f"fc{idx}"

    def strlit(self, s: str) -> str:
        return f"lua_const_str({c_bytes(s)}, {len(s.encode('utf-8'))})"

    # ---------------- conversions ----------------
    def conv(self, cv: CVal, dst: Optional[LT]) -> str:
        if dst is None:
            return cv.code
        src = cv.ty
        if src == dst:
            return cv.code
        if dst.kind in ("unknown",):
            dst = DYN
        if dst.kind == "dyn":
            if src.kind == "dyn":
                return cv.code
            return f"to_value({cv.code})"
        if src.kind == "dyn":
            return self.from_dyn(cv.code, dst)
        if src.kind == "unknown":
            return self.from_dyn(f"to_value({cv.code})", dst)
        if src.kind == "int" and dst.kind == "num":
            return f"(double)({cv.code})"
        if src.kind == "num" and dst.kind == "int":
            return f"((int64_t)({cv.code}))"
        if src.kind == "iarr" and dst.kind == "darr":
            return f"iarr_to_darr({cv.code})"
        if src.kind == "rec" and dst.kind == "tab":
            return cv.code
        if src.kind in ("tab", "rec") and dst.kind in ("tab", "rec"):
            return cv.code
        if src.kind == "nil":
            if dst.kind == "dyn":
                return f"to_value({cv.code})"
            # A statically missing value flowing into a concrete slot is a
            # type-system bug; fall back to a checked runtime conversion.
            return self.from_dyn(f"to_value({cv.code})", dst)
        if dst.kind == "nil":
            return "Nil{}"
        # Runtime-checked fallbacks.
        return self.from_dyn(f"to_value({cv.code})", dst)

    def from_dyn(self, code: str, dst: LT) -> str:
        k = dst.kind
        if k == "dyn":
            return code
        if k == "int":
            return f"as_int({code})"
        if k == "num":
            return f"as_num({code})"
        if k == "bool":
            return f"as_bool_strict({code})"
        if k == "str":
            return f"as_str({code})"
        if k in ("tab", "rec"):
            return f"as_table({code})"
        if k == "iarr":
            return f"to_iarr({code})"
        if k == "darr":
            return f"to_darr({code})"
        if k == "rarr":
            return f"to_rarr({code})"
        if k in ("func", "native"):
            return f"as_func({code})"
        if k == "nil":
            return "Nil{}"
        return code

    def to_val(self, cv: CVal) -> str:
        if cv.ty.kind in ("dyn", "unknown", "module"):
            return cv.code
        return f"to_value({cv.code})"

    def to_num(self, cv: CVal) -> str:
        k = cv.ty.kind
        if k == "num":
            return cv.code
        if k == "int":
            return f"(double)({cv.code})"
        if k in ("dyn", "unknown"):
            return self.from_dyn(self.to_val(cv), NUM)
        return f"as_num({self.to_val(cv)})"

    def to_int(self, cv: CVal) -> str:
        k = cv.ty.kind
        if k == "int":
            return cv.code
        if k == "num":
            return f"((int64_t)({cv.code}))"
        if k in ("dyn", "unknown"):
            return self.from_dyn(self.to_val(cv), INT)
        return f"as_int({self.to_val(cv)})"

    def to_str(self, cv: CVal) -> str:
        k = cv.ty.kind
        if k == "str":
            return cv.code
        if k == "int":
            return f"new_str(std::to_string({cv.code}))"
        if k == "num":
            return f"new_str(format_number({cv.code}))"
        if k in ("dyn", "unknown"):
            return f"as_str({self.to_val(cv)})"
        return f"as_str({self.to_val(cv)})"

    def cond(self, cv: CVal) -> str:
        if cv.ty.kind == "bool":
            return cv.code
        return f"to_cond({cv.code})"

    def bind_temp(self, cv: CVal, prefix: str = "_v") -> str:
        t = self.tmp(prefix)
        self.emit(f"{ctype(cv.ty)} {t} = {cv.code};")
        return t

    # ---------------- expressions ----------------
    def expr(self, node: A.Node, expected: Optional[LT] = None) -> CVal:
        h = self.hoist_sub.get(id(node))
        if h is not None and expected is None:
            return h
        if isinstance(node, A.Nil):
            return CVal("Nil{}", NIL)
        if isinstance(node, A.Bool):
            return CVal("true" if node.value else "false", BOOL)
        if isinstance(node, A.Number):
            if isinstance(node.value, int) and not isinstance(node.value, bool):
                if -(1 << 63) <= node.value < (1 << 63):
                    return CVal(c_num(node.value), INT)
                return CVal(f"val_num({float(node.value)!r})", DYN)
            return CVal(c_num(node.value), NUM)
        if isinstance(node, A.String):
            return CVal(self.strlit(node.value), STR)
        if isinstance(node, A.Paren):
            return self.expr(node.expr, expected)
        if isinstance(node, A.Vararg):
            return CVal("(_va.empty() ? val_nil() : _va[0])", DYN)
        if isinstance(node, A.Name):
            return self.read_var(node)
        if isinstance(node, A.FunctionExpr):
            return CVal(self.make_closure(node.info.id), LT("func", node.info.id))
        if isinstance(node, A.Table):
            return self.emit_table(node, expected)
        if isinstance(node, A.Index):
            return self.emit_index(node)
        if isinstance(node, A.Call):
            mv = self.emit_call_values(node)
            return mv.get(0)
        if isinstance(node, A.MethodCall):
            mv = self.emit_call_values(node)
            return mv.get(0)
        if isinstance(node, A.UnOp):
            return self.emit_unop(node)
        if isinstance(node, A.BinOp):
            return self.emit_binop(node)
        raise RuntimeError(f"codegen: unhandled expression {type(node).__name__}")

    def read_var(self, node: A.Name) -> CVal:
        sym: Symbol = node.sym
        ty = sym.ty or DYN
        if sym.kind == "builtin":
            p = sym.builtin_path
            if p == "arg":
                return CVal("g_arg", TAB)
            if p in ("math", "string", "table", "io", "os"):
                return CVal(f"lua_module(\"{p}\")", LT("module", p))
            if p == "_G":
                return CVal("lua_module(\"_G\")", TAB)
            if p == "_VERSION":
                return CVal('lua_const_str("Aerolite 0.1", 12)', STR)
            return CVal(f"lua_builtin_closure(\"{p}\")", LT("native", p))
        if sym.kind == "global":
            return CVal(f"g{sym.id}", ty)
        # local / param / loop
        if sym.captured:
            if sym in self.cur.free_symbols:
                cell = f"up->u{sym.id}"
            else:
                cell = f"v{sym.id}_cell"
            code = self.from_dyn(f"(*{cell})", ty)
            return CVal(code, ty)
        return CVal(f"v{sym.id}", ty)

    def cell_ptr(self, sym: Symbol) -> str:
        if sym.func is self.cur:
            if not sym.captured:
                raise RuntimeError(f"internal: symbol {sym} is not captured")
            return f"v{sym.id}_cell"
        return f"up->u{sym.id}"

    def make_closure(self, fid: int) -> str:
        fn = self.res.funcs[fid]
        args = [self.cell_ptr(s) for s in fn.free_symbols]
        return f"make_closure_{fid}({', '.join(args)})"

    def emit_table(self, node: A.Table, expected: Optional[LT]) -> CVal:
        if not node.fields:
            if expected is not None and expected.kind in ("iarr", "darr", "rarr"):
                return CVal({"iarr": "new_iarr()", "darr": "new_darr()", "rarr": "new_rarr()"}[expected.kind], expected)
            if expected is not None and expected.kind in ("tab", "rec"):
                t = self.tmp("_tab")
                self.emit(f"Table* {t} = new_table();")
                return CVal(t, expected)
            t = self.tmp("_tab")
            self.emit(f"Table* {t} = new_table();")
            return CVal(f"val_tab({t})", DYN)
        kinds = [f[0] for f in node.fields]
        # Pure named fields -> record.
        if all(k == "named" for k in kinds):
            sid = node.shape_id
            sh = self.ts.shapes[sid]
            t = self.tmp("_rec")
            self.emit(f"Table* {t} = make_rec_{sid}();")
            for _, name, val in node.fields:
                ft = sh.fields.get(name, DYN)
                if ft.kind == "unknown":
                    ft = DYN
                cv = self.expr(val, ft)
                slot = sh.keys.index(name)
                if ft.kind == "num":
                    self.emit(f"rec_set_num_slot({t}, {slot}, {self.conv(cv, NUM)});")
                elif ft.kind == "int":
                    self.emit(f"rec_set_int_slot({t}, {slot}, {self.conv(cv, INT)});")
                else:
                    self.emit(f"rec_set_val_slot({t}, {slot}, {self.to_val(cv)});")
            return CVal(t, LT("rec", sid))
        # Pure positional -> typed dense array when possible.
        if all(k == "pos" for k in kinds):
            ty = node.ty
            if ty.kind == "dyn" and expected is not None and expected.kind in ("iarr", "darr", "rarr", "tab"):
                ty = expected
            if ty.kind in ("iarr", "darr", "rarr"):
                elem_ty = {"iarr": INT, "darr": NUM, "rarr": (TAB if ty.arg == "tab" else LT("rec", ty.arg))}[ty.kind]
                t = self.tmp("_arr")
                vals = []
                for _, _, val in node.fields:
                    cv = self.expr(val, elem_ty)
                    vals.append(self.conv(cv, elem_ty))
                if ty.kind == "rarr" and len(vals) == 2:
                    self.emit(f"RArr* {t} = make_rarr2({vals[0]}, {vals[1]});")
                    return CVal(t, ty)
                if ty.kind == "iarr" and len(vals) == 2:
                    self.emit(f"IArr* {t} = make_iarr2({vals[0]}, {vals[1]});")
                    return CVal(t, ty)
                if ty.kind == "darr" and len(vals) == 2:
                    self.emit(f"DArr* {t} = make_darr2({vals[0]}, {vals[1]});")
                    return CVal(t, ty)
                ctor = {"iarr": "new_iarr()", "darr": "new_darr()", "rarr": "new_rarr()"}[ty.kind]
                self.emit(f"{ctype(ty)} {t} = {ctor};")
                push = {"iarr": "iarr_push", "darr": "darr_push", "rarr": "rarr_push"}[ty.kind]
                for arg in vals:
                    self.emit(f"{push}({t}, {arg});")
                return CVal(t, ty)
            if len(node.fields) <= 2:
                vtemps = []
                for _, _, val in node.fields:
                    cv = self.expr(val)
                    vt = self.bind_temp(CVal(self.to_val(cv), DYN), "_tv")
                    vtemps.append(vt)
                t = self.tmp("_tab")
                if len(vtemps) == 1:
                    self.emit(f"Table* {t} = make_table1({vtemps[0]});")
                else:
                    self.emit(f"Table* {t} = make_table2({vtemps[0]}, {vtemps[1]});")
                return CVal(t, TAB)
            t = self.tmp("_tab")
            self.emit(f"Table* {t} = new_table();")
            for i, (_, _, val) in enumerate(node.fields, 1):
                cv = self.expr(val)
                self.emit(f"table_seti_raw({t}, {i}, {self.to_val(cv)});")
            return CVal(t, TAB)
        # Mixed / computed keys -> generic table.
        t = self.tmp("_tab")
        self.emit(f"Table* {t} = new_table();")
        pos = 0
        for kind, key, val in node.fields:
            if kind == "pos":
                pos += 1
                cv = self.expr(val)
                self.emit(f"table_seti_raw({t}, {pos}, {self.to_val(cv)});")
            elif kind == "named":
                cv = self.expr(val)
                c = self.field_cache()
                self.emit(f"field_set_val({t}, {self.key(key)}, {self.to_val(cv)}, {c});")
            else:
                kv = self.expr(key)
                vv = self.expr(val)
                self.emit(f"table_raw_set({t}, {self.to_val(kv)}, {self.to_val(vv)});")
        return CVal(t, TAB)

    def emit_index(self, node: A.Index) -> CVal:
        base_ty = node.base.ty
        # module function lookup
        if base_ty.kind == "module" and isinstance(node.key, A.String):
            path = f"{base_ty.arg}.{node.key.value}"
            if node.ty.kind == "native":
                return CVal(f"lua_builtin_closure(\"{path}\")", node.ty)
            bcv = self.expr(node.base)
            kcv = CVal(self.strlit(node.key.value), STR)
            return CVal(f"dyn_get({self.to_val(bcv)}, {self.to_val(kcv)})", DYN)
        bcv = self.expr(node.base)
        bt = bcv.ty
        if bt.kind in ("iarr", "darr", "rarr"):
            kcv = self.expr(node.key)
            idx = self.to_int(kcv)
            rt = {"iarr": INT, "darr": NUM, "rarr": (TAB if bt.arg == "tab" else LT("rec", bt.arg))}[bt.kind]
            if self._fast_match(node.base, node.key) is not None:
                return CVal(f"(({bcv.code})->data[({idx}) - 1])", rt)
            fn = {"iarr": "iarr_get", "darr": "darr_get", "rarr": "rarr_get"}[bt.kind]
            return CVal(f"{fn}({bcv.code}, {idx})", rt)
        if bt.kind == "rec":
            if isinstance(node.key, A.String):
                sh = self.ts.shapes[bt.arg]
                ft = sh.fields.get(node.key.value, DYN)
                if ft.kind == "unknown":
                    ft = DYN
                sid = bt.arg
                try:
                    slot = self.ts.shapes[sid].keys.index(node.key.value)
                except ValueError:
                    slot = -1
                if slot >= 0:
                    if ft.kind == "num":
                        return CVal(f"rec_get_num_slot({bcv.code}, {slot})", NUM)
                    if ft.kind == "int":
                        return CVal(f"rec_get_int_slot({bcv.code}, {slot})", INT)
                    return CVal(f"rec_get_val_slot({bcv.code}, {slot})", ft)
                c = self.field_cache()
                k = self.key(node.key.value)
                if ft.kind == "num":
                    return CVal(f"field_get_num({bcv.code}, {k}, {c})", NUM)
                if ft.kind == "int":
                    return CVal(f"field_get_int({bcv.code}, {k}, {c})", INT)
                return CVal(f"field_get_val({bcv.code}, {k}, {c})", ft)
            kcv = self.expr(node.key)
            return CVal(f"dyn_get({self.to_val(bcv)}, {self.to_val(kcv)})", DYN)
        if bt.kind == "tab":
            if node.key.ty.kind in ("int", "num"):
                kcv = self.expr(node.key)
                return CVal(f"tab_geti({bcv.code}, {self.to_int(kcv)})", DYN)
            if isinstance(node.key, A.String):
                c = self.field_cache()
                k = self.key(node.key.value)
                return CVal(f"field_get_val_meta({bcv.code}, {k}, {c})", DYN)
            kcv = self.expr(node.key)
            return CVal(f"dyn_get({self.to_val(bcv)}, {self.to_val(kcv)})", DYN)
        # dynamic base
        kcv = self.expr(node.key)
        return CVal(f"dyn_get({self.to_val(bcv)}, {self.to_val(kcv)})", DYN)

    def emit_binop(self, node: A.BinOp) -> CVal:
        op = node.op
        rt = node.ty
        if op == "and":
            lcv = self.expr(node.left)
            # Statically always-truthy left: evaluate for side effects, then right.
            if lcv.ty.kind in ("int", "num", "str", "tab", "rec", "iarr", "darr", "rarr", "func", "native", "module"):
                self.emit(f"(void)({self.to_val(lcv)});")
                return self.expr(node.right, rt if rt.kind != "dyn" else None)
            lt = self.tmp("_and")
            self.emit(f"{ctype(lcv.ty)} {lt} = {lcv.code};")
            res = self.tmp("_and")
            self.emit(f"{ctype(rt)} {res} = {default_code(rt)};")
            self.emit(f"if (to_cond({lt})) {{")
            self.indent += 1
            rcv = self.expr(node.right, rt)
            self.emit(f"{res} = {self.conv(rcv, rt)};")
            self.indent -= 1
            self.emit("} else {")
            self.indent += 1
            self.emit(f"{res} = {self.conv(CVal(lt, lcv.ty), rt)};")
            self.indent -= 1
            self.emit("}")
            return CVal(res, rt)
        if op == "or":
            # `(cond and A) or B` where both arms are statically truthy.
            if isinstance(node.left, A.BinOp) and node.left.op == "and":
                andn = node.left
                cty = getattr(andn.left, "ty", UNKNOWN)
                aty = getattr(andn.right, "ty", UNKNOWN)
                is_ternary = False
                if cty.kind == "bool" and is_num(aty) and is_num(rt):
                    is_ternary = True
                elif cty.kind == "bool" and aty.kind == rt.kind and rt.kind in ("str", "tab", "rec"):
                    is_ternary = True
                if is_ternary and rt.kind != "dyn" and rt.kind != "unknown":
                    ccv = self.expr(andn.left)
                    ctmp = self.bind_temp(ccv, "_tc")
                    res = self.tmp("_tern")
                    self.emit(f"{ctype(rt)} {res} = {default_code(rt)};")
                    self.emit(f"if ({self.cond(CVal(ctmp, ccv.ty))}) {{")
                    self.indent += 1
                    acv = self.expr(andn.right, rt)
                    self.emit(f"{res} = {self.conv(acv, rt)};")
                    self.indent -= 1
                    self.emit("} else {")
                    self.indent += 1
                    bcv = self.expr(node.right, rt)
                    self.emit(f"{res} = {self.conv(bcv, rt)};")
                    self.indent -= 1
                    self.emit("}")
                    return CVal(res, rt)
            # Special-case `tonumber(x) or default`: keep the result numeric.
            if isinstance(node.left, A.Call) and getattr(node.left, "builtin_path", None) == "tonumber":
                argcvs = [self.expr(a) for a in node.left.args]
                if len(argcvs) == 1:
                    lcode = f"lua_tonumber_value({self.to_val(argcvs[0])})"
                else:
                    lcode = f"call_builtin1(\"tonumber\", ArgsVec{{{self.to_val(argcvs[0])}, {self.to_val(argcvs[1])}}})"
                lt = self.tmp("_numor")
                self.emit(f"Value {lt} = {lcode};")
                res = self.tmp("_or")
                self.emit(f"{ctype(rt)} {res} = {default_code(rt)};")
                self.emit(f"if (truthy({lt})) {{")
                self.indent += 1
                self.emit(f"{res} = {self.from_dyn(lt, rt)};")
                self.indent -= 1
                self.emit("} else {")
                self.indent += 1
                rcv = self.expr(node.right, rt)
                self.emit(f"{res} = {self.conv(rcv, rt)};")
                self.indent -= 1
                self.emit("}")
                return CVal(res, rt)
            lcv = self.expr(node.left)
            if lcv.ty.kind in ("int", "num", "str", "tab", "rec", "iarr", "darr", "rarr", "func", "native", "module"):
                # Always truthy: the right operand is never evaluated.
                return lcv
            lt = self.tmp("_orl")
            self.emit(f"{ctype(lcv.ty)} {lt} = {lcv.code};")
            res = self.tmp("_or")
            self.emit(f"{ctype(rt)} {res} = {default_code(rt)};")
            self.emit(f"if (to_cond({lt})) {{")
            self.indent += 1
            self.emit(f"{res} = {self.conv(CVal(lt, lcv.ty), rt)};")
            self.indent -= 1
            self.emit("} else {")
            self.indent += 1
            rcv = self.expr(node.right, rt)
            self.emit(f"{res} = {self.conv(rcv, rt)};")
            self.indent -= 1
            self.emit("}")
            return CVal(res, rt)

        # Peephole: `(x + x) + c` on floating-point locals becomes a single
        # fused multiply-add `fma(x, 2, c)`, shortening the critical path.
        if op == "+" and rt.kind == "num" and isinstance(node.left, A.BinOp) and node.left.op == "+":
            ln = node.left
            if (isinstance(ln.left, A.Name) and isinstance(ln.right, A.Name)
                    and getattr(ln.left, "sym", None) is getattr(ln.right, "sym", None)
                    and getattr(node.right, "ty", None) is not None and node.right.ty.kind == "num"):
                xsym = getattr(ln.left, "sym", None)
                if (xsym is not None and getattr(xsym, "ty", None) is not None and xsym.ty.kind == "num"
                        and not getattr(xsym, "captured", False)
                        and getattr(xsym, "func", None) is self.cur):
                    rcv0 = self.expr(node.right)
                    xcv0 = self.expr(ln.left)
                    return CVal(f"std::fma({self.to_num(xcv0)}, 2.0, {self.to_num(rcv0)})", NUM)

        lcv = self.expr(node.left)
        rcv = self.expr(node.right)

        # comparisons
        if op in ("==", "~="):
            if lcv.ty.kind == "int" and rcv.ty.kind == "int":
                code = f"(({lcv.code}) == ({rcv.code}))"
            elif is_num(lcv.ty) and is_num(rcv.ty):
                a, b = self.to_num(lcv), self.to_num(rcv)
                code = f"(({a}) == ({b}))"
            elif lcv.ty == STR and rcv.ty == STR:
                code = f"(lua_eq({self.to_val(lcv)}, {self.to_val(rcv)}))"
            elif lcv.ty.kind in ("tab", "rec", "func", "native", "bool", "nil") and rcv.ty.kind in ("tab", "rec", "func", "native", "bool", "nil"):
                code = f"({self.to_val(lcv)} == {self.to_val(rcv)})" if False else f"lua_eq({self.to_val(lcv)}, {self.to_val(rcv)})"
            else:
                code = f"lua_eq({self.to_val(lcv)}, {self.to_val(rcv)})"
            if op == "~=":
                code = f"(!{code})"
            return CVal(code, BOOL)
        if op in ("<", ">", "<=", ">="):
            a, b = lcv, rcv
            if op == ">":
                a, b, cmp = rcv, lcv, "<"
            elif op == ">=":
                a, b, cmp = rcv, lcv, "<="
            else:
                cmp = op
            if a.ty.kind == "int" and b.ty.kind == "int":
                return CVal(f"(({a.code}) {cmp} ({b.code}))", BOOL)
            if is_num(a.ty) and is_num(b.ty):
                return CVal(f"({self.to_num(a)} {cmp} {self.to_num(b)})", BOOL)
            if a.ty == STR and b.ty == STR:
                return CVal(f"({a.code}->s {cmp} {b.code}->s)", BOOL)
            fn = "lua_lt" if cmp == "<" else "lua_le"
            return CVal(f"{fn}({self.to_val(a)}, {self.to_val(b)})", BOOL)

        if op == "..":
            sa, sb = self.to_str(lcv), self.to_str(rcv)
            return CVal(f"lua_concat({sa}, {sb})", STR)

        # arithmetic
        if rt.kind == "int" and is_num(lcv.ty) and is_num(rcv.ty) and lcv.ty.kind == "int" and rcv.ty.kind == "int":
            a, b = lcv.code, rcv.code
            if op == "+":
                return CVal(f"((int64_t)((uint64_t)({a}) + (uint64_t)({b})))", INT)
            if op == "-":
                return CVal(f"(({a}) - ({b}))", INT)
            if op == "*":
                return CVal(f"(({a}) * ({b}))", INT)
            if op == "//":
                return CVal(f"lua_idiv_i({a}, {b})", INT)
            if op == "%":
                return CVal(f"lua_mod_i({a}, {b})", INT)
            if op == "&":
                return CVal(f"(({a}) & ({b}))", INT)
            if op == "|":
                return CVal(f"(({a}) | ({b}))", INT)
            if op == "~":
                return CVal(f"(({a}) ^ ({b}))", INT)
            if op == "<<":
                return CVal(f"(({a}) << ({b}))", INT)
            if op == ">>":
                return CVal(f"(({a}) >> ({b}))", INT)
        if rt.kind == "num" and is_num(lcv.ty) and is_num(rcv.ty):
            a, b = self.to_num(lcv), self.to_num(rcv)
            if op == "+":
                return CVal(f"(({a}) + ({b}))", NUM)
            if op == "-":
                return CVal(f"(({a}) - ({b}))", NUM)
            if op == "*":
                return CVal(f"(({a}) * ({b}))", NUM)
            if op == "/":
                return CVal(f"(({a}) / ({b}))", NUM)
            if op == "^":
                return CVal(f"std::pow({a}, {b})", NUM)
            if op == "//":
                return CVal(f"std::floor(({a}) / ({b}))", NUM)
            if op == "%":
                return CVal(f"lua_mod_num({a}, {b})", NUM)
        # dynamic fallbacks
        av, bv = self.to_val(lcv), self.to_val(rcv)
        fmap = {"+": "v_add", "-": "v_sub", "*": "v_mul", "/": "v_div", "//": "v_idiv", "%": "v_mod",
                "^": "v_pow", "&": "v_band", "|": "v_bor", "~": "v_bxor", "<<": "v_shl", ">>": "v_shr"}
        if op in fmap:
            if op in ("&", "|", "~", "<<", ">>"):
                return CVal(f"val_int(to_integer({fmap[op]}({av}, {bv})))", INT if rt.kind == "int" else DYN)
            return CVal(f"{fmap[op]}({av}, {bv})", rt if rt.kind in ("int", "num", "dyn") else DYN)
        return CVal("val_nil()", DYN)

    def emit_unop(self, node: A.UnOp) -> CVal:
        cv = self.expr(node.operand)
        if node.op == "not":
            return CVal(f"(!to_cond({cv.code}))", BOOL)
        if node.op == "-":
            if cv.ty.kind == "int":
                return CVal(f"(-({cv.code}))", INT)
            if cv.ty.kind == "num":
                return CVal(f"(-({self.to_num(cv)}))", NUM)
            if cv.ty.kind == "dyn":
                return CVal(f"v_neg({self.to_val(cv)})", DYN)
            return CVal(f"v_neg({self.to_val(cv)})", DYN)
        if node.op == "#":
            k = cv.ty.kind
            if k == "str":
                return CVal(f"((int64_t)({cv.code})->s.size())", INT)
            if k == "iarr":
                return CVal(f"((int64_t)iarr_len({cv.code}))", INT)
            if k == "darr":
                return CVal(f"((int64_t)darr_len({cv.code}))", INT)
            if k == "rarr":
                return CVal(f"((int64_t)rarr_len({cv.code}))", INT)
            if k in ("tab", "rec"):
                return CVal(f"as_int(lua_len_tab({cv.code}))", INT)
            return CVal(f"as_int(lua_len_value({self.to_val(cv)}))", INT)
        if node.op == "~":
            if cv.ty.kind == "int":
                return CVal(f"(~({cv.code}))", INT)
            return CVal(f"(~to_integer({self.to_val(cv)}))", INT)
        return CVal("val_nil()", DYN)

    # ---------------- calls ----------------
    def emit_args_vec(self, arg_nodes) -> str:
        """Evaluate call arguments into an ArgsVec, expanding a trailing
        vararg or multi-return call (Lua's last-argument rule)."""
        rv = self.tmp("_args")
        self.emit(f"ArgsVec {rv};")
        n = len(arg_nodes)
        for i, a in enumerate(arg_nodes):
            last = i == n - 1
            if last and isinstance(a, A.Vararg):
                self.emit(f"{rv}.insert({rv}.end(), _va.begin(), _va.end());")
            elif last and isinstance(a, (A.Call, A.MethodCall)):
                mv = self.emit_call_values(a)
                if mv.vec_code is not None:
                    self.emit(f"{rv}.insert({rv}.end(), {mv.vec_code}.begin(), {mv.vec_code}.end());")
                else:
                    for it in mv.items:
                        self.emit(f"{rv}.push_back({self.to_val(it)});")
            else:
                cv = self.expr(a)
                self.emit(f"{rv}.push_back({self.to_val(cv)});")
        return rv

    def emit_call_values(self, node) -> MultiVals:
        if isinstance(node, A.MethodCall):
            if getattr(node, "builtin_path", None):
                args = [self.expr(node.obj)] + [self.expr(a) for a in node.args]
                return self.emit_builtin_values(node.builtin_path, args, node)
            # dynamic method call
            ot = self.expr(node.obj)
            otv = self.to_val(ot)
            otmp = self.tmp("_obj")
            self.emit(f"Value {otmp} = {otv};")
            key = self.strlit(node.name)
            fncode = f"dyn_get({otmp}, val_str({key}))"
            argc = [otmp] + [self.to_val(self.expr(a)) for a in node.args]
            rv = self.tmp("_r")
            self.emit(f"ArgsVec {rv} = call_value({fncode}, ArgsVec{{{', '.join(argc)}}});")
            return MultiVals(vec_code=rv)

        ft = node.func.ty
        if ft.kind == "func":
            fid = ft.arg
            fn = self.res.funcs[fid]
            parts = []
            for i, p in enumerate(fn.params):
                pty = p.ty if p.ty is not None else DYN
                if pty.kind == "unknown":
                    pty = DYN
                if i < len(node.args):
                    cv = self.expr(node.args[i], pty)
                    parts.append(self.conv(cv, pty))
                else:
                    parts.append(self.from_dyn("val_nil()", pty) if pty.kind != "dyn" else "val_nil()")
            extra = node.args[len(fn.params):]
            extpc = []
            expand_vararg = bool(extra and isinstance(extra[-1], A.Vararg))
            if fn.vararg and expand_vararg:
                ev = self.tmp("_vaargs")
                self.emit(f"ArgsVec {ev};")
                for a in extra[:-1]:
                    cv = self.expr(a)
                    self.emit(f"{ev}.push_back({self.to_val(cv)});")
                self.emit(f"{ev}.insert({ev}.end(), _va.begin(), _va.end());")
                parts.append(ev)
            else:
                for a in extra:
                    cv = self.expr(a)
                    extpc.append(self.to_val(cv))
                if extra and not fn.vararg:
                    for e in extpc:
                        self.emit(f"(void)({e});")
                if fn.vararg:
                    parts.append(f"ArgsVec{{{', '.join(extpc)}}}")
            # A target with no captured variables never dereferences its
            # environment, so avoid loading/checking the closure each call.
            # An immutable local function calling itself can reuse the current
            # environment pointer directly without boxing checks.
            self_recursive = False
            if isinstance(node.func, A.Name):
                fsym = getattr(node.func, "sym", None)
                if fsym is not None and fsym.ty is not None and fsym.ty.kind == "func" and fsym.ty.arg == fid and fsym not in self.assigned_syms:
                    if fid == self.cur.id:
                        self_recursive = True
            if self_recursive:
                env = "up"
            elif not fn.free_symbols and isinstance(node.func, A.Name):
                env = "nullptr"
            else:
                fcv = self.expr(node.func)
                env = f"((Up{fid}*)(({fcv.code})->env))"
            call_expr = f"fn{fid}({env}" + (", " + ", ".join(parts) if parts else "") + ")"
            if fid in self._dyn_ret_ids:
                rv = self.tmp("_dv")
                self.emit(f"ArgsVec {rv} = {call_expr};")
                return MultiVals(vec_code=rv)
            nret = fn.return_count if not fn.is_main else 0
            if nret <= 1:
                rt = (fn.return_types[0] if fn.return_types else NIL)
                if rt.kind == "unknown":
                    rt = DYN
                if nret == 0:
                    # Calling main is not supported as a value.
                    rt = NIL
                return MultiVals(items=[CVal(call_expr, rt)])
            rv = self.tmp("_rt")
            self.emit(f"auto {rv} = {call_expr};")
            items = []
            for i in range(nret):
                rt = fn.return_types[i] if i < len(fn.return_types) else NIL
                if rt.kind == "unknown":
                    rt = DYN
                items.append(CVal(f"{rv}.r{i}", rt))
            return MultiVals(items=items)

        if ft.kind == "native":
            path = ft.arg
            if any(isinstance(a, A.Vararg) for a in node.args) or (node.args and isinstance(node.args[-1], (A.Call, A.MethodCall))):
                av = self.emit_args_vec(node.args)
                rv = self.tmp("_br")
                self.emit(f"ArgsVec {rv} = call_builtin_vec(\"{path}\", {av});")
                return MultiVals(vec_code=rv)
            args = [self.expr(a) for a in node.args]
            return self.emit_builtin_values(path, args, node)

        # dynamic call
        fcv = self.expr(node.func)
        if any(isinstance(a, A.Vararg) for a in node.args) or (node.args and isinstance(node.args[-1], (A.Call, A.MethodCall))):
            av = self.emit_args_vec(node.args)
            rv = self.tmp("_r")
            self.emit(f"ArgsVec {rv} = call_value({self.to_val(fcv)}, {av});")
            return MultiVals(vec_code=rv)
        argc = [self.to_val(self.expr(a)) for a in node.args]
        rv = self.tmp("_r")
        self.emit(f"ArgsVec {rv} = call_value({self.to_val(fcv)}, ArgsVec{{{', '.join(argc)}}});")
        return MultiVals(vec_code=rv)

    # ---------------- builtins ----------------
    def _arg(self, args: List[CVal], i: int) -> CVal:
        return args[i] if i < len(args) else CVal("val_nil()", DYN)

    def _builtin_numarg(self, args: List[CVal], i: int) -> str:
        return self.to_num(self._arg(args, i))

    def _builtin_intarg(self, args: List[CVal], i: int) -> str:
        return self.to_int(self._arg(args, i))

    def _builtin_strarg(self, args: List[CVal], i: int) -> str:
        return self.to_str(self._arg(args, i))

    def _builtin_tabarg(self, args: List[CVal], i: int) -> str:
        cv = self._arg(args, i)
        if cv.ty.kind in ("tab", "rec"):
            return cv.code
        return f"as_table({self.to_val(cv)})"

    def emit_builtin_values(self, path: str, args: List[CVal], node) -> MultiVals:
        # Multi-result builtins and iterators use the fully conformant dynamic path.
        if path in MULTI_BUILTINS or (isinstance(node, A.Call) and len(getattr(node, "ret_types", [])) > 1):
            vals = [self.to_val(a) for a in args]
            rv = self.tmp("_br")
            self.emit(f"ArgsVec {rv} = call_builtin_vec(\"{path}\", ArgsVec{{{', '.join(vals)}}});")
            return MultiVals(vec_code=rv)
        cv = self.emit_builtin_single(path, args, node)
        return MultiVals(items=[cv])

    def emit_builtin_single(self, path: str, args: List[CVal], node) -> CVal:
        rt: LT = getattr(node, "ty", DYN)
        if rt.kind == "unknown":
            rt = DYN
        mod, _, name = path.rpartition(".")
        if mod == "math":
            numeric_std = {
                "sqrt": "std::sqrt", "sin": "std::sin", "cos": "std::cos", "tan": "std::tan",
                "asin": "std::asin", "acos": "std::acos", "atan": "std::atan", "exp": "std::exp",
                "log": "std::log", "log10": "std::log10", "sinh": "std::sinh", "cosh": "std::cosh",
                "tanh": "std::tanh", "log2": "std::log2", "log1p": "std::log1p",
                "expm1": "std::expm1", "cbrt": "std::cbrt",
            }
            if name in numeric_std:
                a = self._arg(args, 0)
                if a.ty.kind == "int":
                    x = f"(double)({a.code})"
                else:
                    x = self._builtin_numarg(args, 0)
                return CVal(f"{numeric_std[name]}({x})", NUM)
            if name in ("floor", "ceil"):
                a = self._arg(args, 0)
                if a.ty.kind == "int":
                    return CVal(a.code, INT)
                return CVal(f"((int64_t)std::{name}({self._builtin_numarg(args, 0)}))", INT)
            if name == "abs":
                a = self._arg(args, 0)
                if rt.kind == "int":
                    return CVal(f"std::llabs({self._builtin_intarg(args, 0)})", INT)
                if rt.kind == "num":
                    return CVal(f"std::fabs({self._builtin_numarg(args, 0)})", NUM)
            if name == "pow":
                return CVal(f"std::pow({self._builtin_numarg(args, 0)}, {self._builtin_numarg(args, 1)})", NUM)
            if name == "fmod":
                return CVal(f"std::fmod({self._builtin_numarg(args, 0)}, {self._builtin_numarg(args, 1)})", NUM)
            if name == "atan2":
                return CVal(f"std::atan2({self._builtin_numarg(args, 0)}, {self._builtin_numarg(args, 1)})", NUM)
            if name == "mod" and len(args) >= 2:
                a, b = self._arg(args, 0), self._arg(args, 1)
                if rt.kind == "int":
                    return CVal(f"lua_mod_i({self.to_int(a)}, {self.to_int(b)})", INT)
                return CVal(f"lua_mod_num({self.to_num(a)}, {self.to_num(b)})", NUM)
        if path == "string.format":
            fmt = self._builtin_strarg(args, 0)
            rest = ", ".join(self.to_val(a) for a in args[1:])
            return CVal(f"lua_format({fmt}, {{{rest}}})", STR)
        if path == "string.char":
            if len(args) == 1:
                return CVal(f"lua_char({self._builtin_intarg(args, 0)})", STR)
            vals = ", ".join(self.to_val(a) for a in args)
            return CVal(f"as_str(call_builtin1(\"string.char\", ArgsVec{{{vals}}}))", STR)
        if path == "string.sub":
            s = self._builtin_strarg(args, 0)
            i = self._builtin_intarg(args, 1)
            j = self._builtin_intarg(args, 2) if len(args) > 2 else "INT64_C(-1)"
            return CVal(f"lua_str_sub({s}, {i}, {j})", STR)
        if path == "string.rep":
            return CVal(f"lua_str_rep({self._builtin_strarg(args, 0)}, {self._builtin_intarg(args, 1)})", STR)
        if path == "string.upper":
            return CVal(f"lua_str_upper({self._builtin_strarg(args, 0)})", STR)
        if path == "string.lower":
            return CVal(f"lua_str_lower({self._builtin_strarg(args, 0)})", STR)
        if path == "string.reverse":
            return CVal(f"lua_str_reverse({self._builtin_strarg(args, 0)})", STR)
        if path == "string.len":
            return CVal(f"((int64_t)({self._builtin_strarg(args, 0)})->s.size())", INT)
        if path == "string.byte":
            return CVal(f"lua_str_byte({self._builtin_strarg(args, 0)}, {self._builtin_intarg(args, 1) if len(args) > 1 else 'INT64_C(1)'})", INT)
        if path == "table.concat":
            t = self._builtin_tabarg(args, 0)
            sep = self._builtin_strarg(args, 1) if len(args) > 1 else 'lua_const_str("", 0)'
            i = self._builtin_intarg(args, 2) if len(args) > 2 else "INT64_C(1)"
            j = self._builtin_intarg(args, 3) if len(args) > 3 else f"((int64_t)({t})->narr)"
            return CVal(f"new_str(lua_table_concat({t}, {sep}, {i}, {j}))", STR)
        if path == "io.write":
            if len(args) == 1 and args[0].ty.kind == "str":
                return CVal(f"(lua_io_write_str({args[0].code}), Nil{{}})", NIL)
            vals = ", ".join(self.to_val(a) for a in args)
            return CVal(f"(lua_io_write({{{vals}}}), Nil{{}})", NIL)
        if path == "print":
            vals = ", ".join(self.to_val(a) for a in args)
            return CVal(f"(lua_print({{{vals}}}), Nil{{}})", NIL)
        if path == "tonumber":
            a = self._arg(args, 0)
            if len(args) <= 1:
                return CVal(f"lua_tonumber_value({self.to_val(a)})", DYN)
            return CVal(f"call_builtin1(\"tonumber\", ArgsVec{{{self.to_val(a)}, {self.to_val(self._arg(args, 1))}}})", DYN)
        if path == "tostring":
            return CVal(f"new_str(lua_tostring_v({self.to_val(self._arg(args, 0))}))", STR)
        if path == "type":
            return CVal(f"as_str(call_builtin1(\"type\", ArgsVec{{{self.to_val(self._arg(args, 0))}}}))", STR)
        if path == "rawequal":
            return CVal(f"lua_eq({self.to_val(self._arg(args, 0))}, {self.to_val(self._arg(args, 1))})", BOOL)
        if path == "rawget":
            t = self._builtin_tabarg(args, 0)
            k = self.to_val(self._arg(args, 1))
            return CVal(f"table_raw_get({t}, {k})", DYN)
        if path == "rawlen":
            a = self._arg(args, 0)
            if a.ty.kind == "str":
                return CVal(f"((int64_t)({a.code})->s.size())", INT)
            if a.ty.kind in ("tab", "rec"):
                return CVal(f"as_int(lua_len_tab({a.code}))", INT)
            return CVal(f"as_int(lua_len_value({self.to_val(a)}))", INT)
        if path == "getmetatable":
            t = self._builtin_tabarg(args, 0)
            return CVal(f"(({t})->meta ? val_tab(({t})->meta) : val_nil())", DYN)
        if path == "collectgarbage":
            return CVal("INT64_C(0)", INT) if rt.kind == "int" else CVal("val_int(0)", DYN)
        # Generic fallback through the runtime builtin registry.
        vals = ", ".join(self.to_val(a) for a in args)
        one = f"call_builtin1(\"{path}\", ArgsVec{{{vals}}})"
        if rt.kind == "dyn":
            return CVal(one, DYN)
        if rt.kind == "nil":
            return CVal(f"({one}, Nil{{}})", NIL)
        return CVal(self.from_dyn(one, rt), rt)

    # ---------------- assignment / declarations ----------------
    def emit_rhs(self, exprs: List[A.Node], count: int, expected: Optional[List[LT]] = None) -> List[CVal]:
        out: List[CVal] = []
        if not exprs:
            return out
        for i, e in enumerate(exprs):
            last = i == len(exprs) - 1
            exp = None
            if expected is not None and len(out) < len(expected):
                exp = expected[len(out)]
            if last and isinstance(e, (A.Call, A.MethodCall)):
                mv = self.emit_call_values(e)
                need = count - len(out)
                for j in range(need):
                    out.append(mv.get(j))
                break
            if last and isinstance(e, A.Vararg):
                need = count - len(out)
                for j in range(need):
                    out.append(CVal(f"(_va.size() > {j} ? _va[{j}] : val_nil())", DYN))
                break
            cv = self.expr(e, exp if len(out) < count else None)
            if len(out) < count:
                out.append(cv)
            else:
                # Extra RHS expressions are still evaluated for side effects.
                self.emit(f"(void)({self.to_val(cv)});")
        return out

    def assign_var(self, sym: Symbol, cv: CVal):
        ty = sym.ty or DYN
        if sym.kind == "global":
            self.emit(f"g{sym.id} = {self.conv(cv, ty)};")
            return
        if sym.kind == "builtin":
            raise RuntimeError(f"cannot assign builtin {sym.name}")
        if sym.captured:
            cell = f"v{sym.id}_cell" if sym.func is self.cur else f"up->u{sym.id}"
            self.emit(f"(*{cell}) = to_value({self.conv(cv, ty)});")
        else:
            self.emit(f"v{sym.id} = {self.conv(cv, ty)};")

    def emit_index_set(self, base: A.Node, key: A.Node, vcv: CVal):
        # Evaluate base and key first.
        bcv = self.expr(base)
        kcv = self.expr(key)
        key_name = key.value if isinstance(key, A.String) else None
        self.emit_index_set_cv(bcv, kcv, key_name, vcv)

    def emit_index_set_cv(self, bcv: CVal, kcv: CVal, key_name, vcv: CVal):
        bt = bcv.ty
        kt = kcv.ty
        if bt.kind == "iarr":
            self.emit(f"iarr_set({bcv.code}, {self.to_int(kcv)}, {self.conv(vcv, INT)});")
            return
        if bt.kind == "darr":
            self.emit(f"darr_set({bcv.code}, {self.to_int(kcv)}, {self.conv(vcv, NUM)});")
            return
        if bt.kind == "rarr":
            self.emit(f"rarr_set({bcv.code}, {self.to_int(kcv)}, {self.conv(vcv, LT('rec', bt.arg))});")
            return
        if bt.kind == "rec":
            if key_name is not None:
                sh = self.ts.shapes[bt.arg]
                ft = sh.fields.get(key_name, DYN)
                if ft.kind == "unknown":
                    ft = DYN
                try:
                    slot = sh.keys.index(key_name)
                except ValueError:
                    slot = -1
                if slot >= 0:
                    if ft.kind == "num":
                        self.emit(f"rec_set_num_slot({bcv.code}, {slot}, {self.conv(vcv, NUM)});")
                    elif ft.kind == "int":
                        self.emit(f"rec_set_int_slot({bcv.code}, {slot}, {self.conv(vcv, INT)});")
                    else:
                        self.emit(f"rec_set_val_slot({bcv.code}, {slot}, {self.conv(vcv, ft) if ft.kind != 'dyn' else self.to_val(vcv)});")
                    return
                c = self.field_cache()
                k = self.key(key_name)
                self.emit(f"field_set_val({bcv.code}, {k}, {self.to_val(vcv)}, {c});")
                return
            self.emit(f"dyn_set({self.to_val(bcv)}, {self.to_val(kcv)}, {self.to_val(vcv)});")
            return
        if bt.kind == "tab":
            if kt.kind in ("int", "num"):
                self.emit(f"table_seti_raw({bcv.code}, {self.to_int(kcv)}, {self.to_val(vcv)});")
                return
            self.emit(f"dyn_set({self.to_val(bcv)}, {self.to_val(kcv)}, {self.to_val(vcv)});")
            return
        self.emit(f"dyn_set({self.to_val(bcv)}, {self.to_val(kcv)}, {self.to_val(vcv)});")

    def _match_two_pointer_repeat(self, node):
        body = getattr(node, "body", None)
        stmts = getattr(body, "body", []) if body is not None else []
        if len(stmts) != 3:
            return None
        sw, inc, dec = stmts
        if not (isinstance(sw, A.Assign) and len(sw.targets) == 2 and len(sw.exprs) == 2):
            return None
        t0, t1 = sw.targets
        r0, r1 = sw.exprs
        if not all(isinstance(x, A.Index) for x in (t0, t1, r0, r1)):
            return None
        if not (isinstance(t0.base, A.Name) and isinstance(t1.base, A.Name) and isinstance(r0.base, A.Name) and isinstance(r1.base, A.Name)):
            return None
        bsym = getattr(t0.base, "sym", None)
        if bsym is None or bsym is not getattr(t1.base, "sym", None) or bsym is not getattr(r0.base, "sym", None) or bsym is not getattr(r1.base, "sym", None):
            return None
        if bsym.ty is None or bsym.ty.kind not in ("iarr", "darr", "rarr") or bsym.captured or bsym in self.assigned_syms:
            return None
        if not all(isinstance(x.key, A.Name) for x in (t0, t1, r0, r1)):
            return None
        a = getattr(t0.key, "sym", None); b = getattr(t1.key, "sym", None)
        if a is None or b is None or a is b:
            return None
        if not (getattr(r0.key, "sym", None) is b and getattr(r1.key, "sym", None) is a):
            return None
        if a.ty is None or b.ty is None or a.ty.kind != "int" or b.ty.kind != "int" or a.captured or b.captured:
            return None
        def step_assign(st, sym, sign):
            if not (isinstance(st, A.Assign) and len(st.targets) == 1 and len(st.exprs) == 1):
                return None
            tgt, ex = st.targets[0], st.exprs[0]
            if not (isinstance(tgt, A.Name) and getattr(tgt, "sym", None) is sym):
                return None
            if not (isinstance(ex, A.BinOp) and isinstance(ex.left, A.Name) and getattr(ex.left, "sym", None) is sym):
                return None
            if not isinstance(ex.right, A.Number) or not isinstance(ex.right.value, int):
                return None
            k = ex.right.value
            if sign > 0 and ex.op == "+" and k >= 1:
                return ex.op, k
            if sign < 0 and ex.op == "-" and k >= 1:
                return ex.op, k
            return None
        if step_assign(inc, a, 1) is None or step_assign(dec, b, -1) is None:
            return None
        cond = node.cond
        if not (isinstance(cond, A.BinOp) and isinstance(cond.left, A.Name) and isinstance(cond.right, A.Name)):
            return None
        ls, rs = getattr(cond.left, "sym", None), getattr(cond.right, "sym", None)
        if not ((ls is a and rs is b and cond.op in (">=", ">")) or (ls is b and rs is a and cond.op in ("<=", "<"))):
            return None
        return bsym, a, b

    def _simple_loop_fast_accesses(self, body):
        stmts = getattr(body, "body", []) or []
        if not stmts:
            return {}
        found = {}
        def expr_pure(e):
            if isinstance(e, (A.Number, A.String, A.Bool, A.Nil, A.Name)): return True
            if isinstance(e, A.Paren): return expr_pure(e.expr)
            if isinstance(e, A.UnOp): return expr_pure(e.operand)
            if isinstance(e, A.BinOp): return expr_pure(e.left) and expr_pure(e.right)
            return False
        def walk(node, in_first):
            if node is None: return True
            if isinstance(node, (list, tuple)):
                return all(walk(x, in_first) for x in node)
            if not hasattr(node, "__dataclass_fields__"):
                return True
            if isinstance(node, A.FunctionExpr):
                return True
            if isinstance(node, A.Index):
                base, key = node.base, node.key
                if isinstance(base, A.Name) and isinstance(key, A.Name):
                    bsym = getattr(base, "sym", None)
                    ksym = getattr(key, "sym", None)
                    bt = bsym.ty if bsym is not None else None
                    if (bsym is not None and ksym is not None and bt is not None
                            and bt.kind in ("iarr", "darr", "rarr")
                            and bsym.kind in ("local", "param") and not bsym.captured and bsym not in self.assigned_syms):
                        if not in_first:
                            return False
                        if not expr_pure(key):
                            return False
                        found[(bsym, ksym)] = bt
                        return True
                return walk(node.base, in_first) and walk(node.key, in_first)
            for k in node.__dataclass_fields__:
                if k in ("sym", "syms", "info", "func"):
                    continue
                if not walk(getattr(node, k, None), in_first):
                    return False
            return True
        if not walk(stmts[0], True):
            return {}
        for st in stmts[1:]:
            ok = True
            # Any later array access could observe modified indices/variables.
            def has_index(n):
                nonlocal ok
                if not ok or n is None: return
                if isinstance(n, (list, tuple)):
                    for x in n: has_index(x)
                    return
                if not hasattr(n, "__dataclass_fields__"): return
                if isinstance(n, A.Index):
                    bt = getattr(n.base, "ty", None)
                    if bt is not None and bt.kind in ("iarr", "darr", "rarr"):
                        ok = False; return
                for kk in n.__dataclass_fields__:
                    if kk in ("sym", "syms", "info", "func"): continue
                    has_index(getattr(n, kk, None))
            has_index(st)
            if not ok:
                return {}
        return found

    # ---------------- statements ----------------
    def _parallel_for_body_ok(self, node: A.NumericFor, sym) -> bool:
        """Check that a top-level numeric loop body is safe to execute in
        parallel: only reads shared state, writes freshly declared locals,
        allocates nothing from the arena, and emits output via io.write."""
        allowed_native = {
            "io.write", "string.char", "math.sqrt", "math.abs", "math.floor",
            "math.ceil", "math.sin", "math.cos", "math.tan", "math.exp",
            "math.log", "math.min", "math.max", "math.atan", "math.asin",
            "math.acos",
        }
        declared = set()
        def collect_decl(n):
            if isinstance(n, (list, tuple)):
                for x in n: collect_decl(x)
                return
            if not isinstance(n, A.Node):
                return
            if isinstance(n, A.Local):
                for sm in n.syms: declared.add(sm.id)
            elif isinstance(n, A.NumericFor):
                declared.add(n.sym.id)
            for v in vars(n).values():
                if isinstance(v, (A.Node, list, tuple)): collect_decl(v)
        for st in node.body.body:
            collect_decl(st)
        declared.discard(sym.id)

        def check(n, loop_depth=0) -> bool:
            if isinstance(n, (list, tuple)):
                return all(check(x, loop_depth) for x in n)
            if not isinstance(n, A.Node):
                return True
            if isinstance(n, (A.Table, A.FunctionExpr, A.FunctionDecl, A.LocalFunction, A.MethodCall, A.GenericFor, A.Return, A.Vararg, A.String)):
                return False
            if isinstance(n, A.Break):
                return loop_depth > 0
            if isinstance(n, A.Assign):
                for t in n.targets:
                    if not isinstance(t, A.Name):
                        return False
                    sm = getattr(t, "sym", None)
                    if sm is None or sm.id not in declared or getattr(sm, "captured", False) or getattr(sm, "kind", "") == "global":
                        return False
                return all(check(e, loop_depth) for e in n.exprs)
            if isinstance(n, (A.CallStmt,)):
                return check(n.call, loop_depth)
            if isinstance(n, A.Call):
                if not isinstance(n.func, A.Name):
                    return False
                fsym = getattr(n.func, "sym", None)
                fty = getattr(fsym, "ty", None) if fsym is not None else None
                if fty is None or fty.kind != "native":
                    return False
                path = getattr(fty, "arg", "") or ""
                if isinstance(path, LT):
                    path = getattr(path, "name", "") or ""
                if path not in allowed_native:
                    return False
                return all(check(a, loop_depth) for a in n.args)
            if isinstance(n, A.NumericFor):
                return check(n.start, loop_depth) and check(n.stop, loop_depth) and check(n.step, loop_depth) and check(n.body, loop_depth + 1)
            if isinstance(n, (A.While, A.Repeat)):
                return check(n.cond, loop_depth) and check(n.body, loop_depth + 1)
            if isinstance(n, A.Do):
                return check(n.body, loop_depth)
            if isinstance(n, A.If):
                return (all(check(c, loop_depth) and check(b, loop_depth) for c, b in n.clauses)
                        and (n.orelse is None or check(n.orelse, loop_depth)))
            if isinstance(n, A.Block):
                return check(n.body, loop_depth)
            if isinstance(n, A.Local):
                return all(check(e, loop_depth) for e in n.exprs)
            if isinstance(n, A.NumericFor):
                return False
            # Name/Number/Bool/Nil/UnOp/BinOp/Paren/Index: reads only.
            if isinstance(n, (A.Name, A.Number, A.Bool, A.Nil, A.UnOp, A.BinOp, A.Paren, A.Index)):
                if isinstance(n, A.Index):
                    return check(n.base, loop_depth) and check(n.key, loop_depth)
                if isinstance(n, A.BinOp):
                    return check(n.left, loop_depth) and check(n.right, loop_depth)
                if isinstance(n, A.UnOp):
                    return check(n.operand, loop_depth)
                if isinstance(n, A.Paren):
                    return check(n.expr, loop_depth)
                return True
            return False
        return all(check(st) for st in node.body.body)

    def stmt(self, node: A.Node):
        if isinstance(node, A.Local):
            expected = [s.ty or DYN for s in node.syms]
            vals = self.emit_rhs(node.exprs, len(node.syms), expected)
            for i, sym in enumerate(node.syms):
                ty = sym.ty or DYN
                cv = vals[i] if i < len(vals) else CVal("Nil{}", NIL)
                if sym.captured:
                    t = self.tmp("_init")
                    self.emit(f"Value {t} = {self.to_val(self._as_value_for_assign(cv, ty))};")
                    self.emit(f"Value* v{sym.id}_cell = arena().make<Value>({t});")
                else:
                    valcode = self.conv(cv, ty) if not (isinstance(cv, CVal) and cv.ty.kind == "nil" and ty.kind == "dyn") else "val_nil()"
                    self.emit(f"{ctype(ty)} v{sym.id} = {valcode};")
            return
        if isinstance(node, A.LocalFunction):
            fid = node.func.info.id
            sym = node.sym
            ty = LT("func", fid)
            self.assign_symbol_decl_function(sym, fid)
            return
        if isinstance(node, A.FunctionDecl):
            fid = node.func.info.id
            cl = CVal(self.make_closure(fid), LT("func", fid))
            if isinstance(node.target, A.Name):
                self.assign_var(node.target.sym, cl)
            else:
                self.emit_index_set(node.target.base, node.target.key, cl)
            return
        if isinstance(node, A.Assign):
            # Two-element swap on the same typed array: one combined bounds
            # guard instead of four independent get/set checks.
            if len(node.targets) == 2 and len(node.exprs) == 2 and all(isinstance(x, A.Index) for x in node.targets + node.exprs):
                ta, tb = node.targets; ra, rb = node.exprs
                def ksig(k):
                    if isinstance(k, A.Name):
                        return ("n", getattr(k, "sym", None) or k.name)
                    if isinstance(k, A.Number):
                        return ("c", k.value)
                    return None
                s0, s1 = ksig(ta.key), ksig(tb.key)
                bs = getattr(ta.base, "sym", None) if isinstance(ta.base, A.Name) else None
                if (s0 is not None and s1 is not None and s0 != s1
                        and ksig(ra.key) == s1 and ksig(rb.key) == s0
                        and bs is not None and all(isinstance(x.base, A.Name) and getattr(x.base, "sym", None) is bs for x in (tb, ra, rb))
                        and bs.ty is not None and bs.ty.kind in ("iarr", "darr", "rarr")
                        and not bs.captured and bs not in self.assigned_syms):
                    bcv = self.expr(ta.base)
                    kacv = self.expr(ta.key); kbcv = self.expr(tb.key)
                    fn = {"iarr": "iarr_swap", "darr": "darr_swap", "rarr": "rarr_swap"}[bs.ty.kind]
                    self.emit(f"{fn}({bcv.code}, {self.to_int(kacv)}, {self.to_int(kbcv)});")
                    return
            has_index = any(isinstance(t, A.Index) for t in node.targets)
            expected = []
            for t in node.targets:
                if isinstance(t, A.Name):
                    expected.append(t.sym.ty or DYN)
                else:
                    expected.append(None)
            exp = expected if all(e is not None for e in expected) else None
            vals = self.emit_rhs(node.exprs, len(node.targets), exp)
            if len(node.targets) > 1 or has_index:
                # Lua assignment is parallel: evaluate all RHS values and all
                # LHS index components before performing any store.
                bound = []
                for i in range(len(node.targets)):
                    cv = vals[i] if i < len(vals) else CVal("Nil{}", NIL)
                    t = self.bind_temp(cv, "_rhs")
                    bound.append(CVal(t, cv.ty))
                lhss = []
                for t in node.targets:
                    if isinstance(t, A.Index):
                        ftm = self._fast_match(t.base, t.key)
                        bcv = self.expr(t.base)
                        if ftm is not None:
                            kcv = self.expr(t.key)
                            kt = self.bind_temp(CVal(self.to_int(kcv), INT), "_fk")
                            bt = bcv.code
                            lhss.append(("fastidx", CVal(bt, bcv.ty), CVal(kt, INT), ftm.kind))
                            continue
                        bt = self.bind_temp(bcv, "_lb")
                        if isinstance(t.key, A.String):
                            # A literal field name has no side effects and the
                            # typed record fast path does not need its Str*;
                            # avoid calling lua_const_str in hot loops.
                            kcv = CVal(self.strlit(t.key.value), STR)
                            kt = kcv.code
                            key_name = t.key.value
                        else:
                            kcv = self.expr(t.key)
                            kt = self.bind_temp(kcv, "_lk")
                            key_name = None
                        lhss.append(("idx", CVal(bt, bcv.ty), CVal(kt, kcv.ty), key_name))
                    else:
                        lhss.append(("name", t))
                for i, t in enumerate(node.targets):
                    cv = bound[i]
                    if isinstance(t, A.Name):
                        self.assign_var(t.sym, cv)
                    elif isinstance(t, A.Index):
                        info = lhss[i]
                        if info[0] == "fastidx":
                            _, bcv, kcv, akind = info
                            elem_ty = {"iarr": INT, "darr": NUM, "rarr": (TAB if bcv.ty.arg == "tab" else LT("rec", bcv.ty.arg))}[akind]
                            self.emit(f"(({bcv.code})->data[({kcv.code}) - 1] = {self.conv(cv, elem_ty)});")
                        else:
                            _, bcv, kcv, key_name = info
                            self.emit_index_set_cv(bcv, kcv, key_name, cv)
                return
            for i, t in enumerate(node.targets):
                cv = vals[i] if i < len(vals) else CVal("Nil{}", NIL)
                if isinstance(t, A.Name):
                    self.assign_var(t.sym, cv)
            return
        if isinstance(node, A.CallStmt):
            cv = self.expr(node.call)
            self.emit(f"(void)({self.to_val(cv)});")
            return
        if isinstance(node, A.Do):
            for st in node.body.body:
                self.stmt(st)
            return
        if isinstance(node, A.If):
            for idx, (cond, blk) in enumerate(node.clauses):
                ccv = self.expr(cond)
                kw = "if" if idx == 0 else "else if"
                self.emit(f"{kw} ({self.cond(ccv)}) {{")
                self.indent += 1
                for st in blk.body:
                    self.stmt(st)
                self.indent -= 1
                self.emit("}")
            if node.orelse is not None:
                self.emit("else {") if False else None
                # Rewrite the last closing brace into an else block by
                # emitting a standalone block for the else body.
                self.emit("else {")
                self.indent += 1
                for st in node.orelse.body:
                    self.stmt(st)
                self.indent -= 1
                self.emit("}")
            return
        if isinstance(node, A.While):
            ccv = self.expr(node.cond)
            self.emit(f"while ({self.cond(ccv)}) {{")
            self.indent += 1
            self.in_loop += 1
            for st in node.body.body:
                self.stmt(st)
            self.in_loop -= 1
            self.indent -= 1
            self.emit("}")
            return
        if isinstance(node, A.Repeat):
            tp = self._match_two_pointer_repeat(node)
            if tp is not None:
                bsym, asym, bsym2 = tp
                bnode = A.Name(bsym.name); bnode.sym = bsym
                bcode = self.read_var(bnode).code
                an = self.tmp("_tp_a"); bn = self.tmp("_tp_b")
                av, bv = self.tmp("_tpv_a"), self.tmp("_tpv_b")
                self.emit(f"int64_t {an} = v{asym.id}, {bn} = v{bsym2.id};")
                self.emit(f"if ((uint64_t)({an} - 1) < (uint64_t)(({bcode})->len) && (uint64_t)({bn} - 1) < (uint64_t)(({bcode})->len)) {{")
                self.indent += 1
                self.emit("while (true) {")
                self.indent += 1
                self.in_loop += 1
                ect = {"iarr": "int64_t", "darr": "double", "rarr": "Table*"}[bsym.ty.kind]
                self.emit(f"{ect} {av} = ({bcode})->data[{an} - 1];")
                self.emit(f"{ect} {bv} = ({bcode})->data[{bn} - 1];")
                self.emit(f"({bcode})->data[{an} - 1] = {bv};")
                self.emit(f"({bcode})->data[{bn} - 1] = {av};")
                self.emit(f"{an} += INT64_C(1); {bn} -= INT64_C(1);")
                cmp = getattr(node.cond, "op", ">=")
                ls = getattr(node.cond.left, "sym", None)
                lx, rx = (an, bn) if ls is asym else (bn, an)
                self.emit(f"if ({lx} {cmp} {rx}) break;")
                self.in_loop -= 1
                self.indent -= 1
                self.emit("}")
                self.emit(f"v{asym.id} = {an}; v{bsym2.id} = {bn};")
                self.indent -= 1
                self.emit("} else {")
                self.indent += 1
                self.emit("while (true) {")
                self.indent += 1
                self.in_loop += 1
                for st in node.body.body:
                    self.stmt(st)
                self.in_loop -= 1
                ccv = self.expr(node.cond)
                self.emit(f"if ({self.cond(ccv)}) break;")
                self.indent -= 1
                self.emit("}")
                self.indent -= 1
                self.emit("}")
                return
            fast_accesses = self._simple_loop_fast_accesses(node.body)
            def emit_repeat_once(fast):
                self.emit("while (true) {")
                self.indent += 1
                self.in_loop += 1
                pushed = []
                if fast:
                    for (bsym, ksym), bty in fast_accesses.items():
                        self.fast_index.append((bsym, ksym, bty)); pushed.append(1)
                for st in node.body.body:
                    self.stmt(st)
                if pushed:
                    del self.fast_index[-len(pushed):]
                self.in_loop -= 1
                ccv = self.expr(node.cond)
                self.emit(f"if ({self.cond(ccv)}) break;")
                self.indent -= 1
                self.emit("}")
            if fast_accesses:
                guards = []
                # Cache base/key expressions in simple locals when keys are names.
                for (bsym, ksym), bty in fast_accesses.items():
                    bnode = A.Name(bsym.name); bnode.sym = bsym
                    bcode = self.read_var(bnode).code
                    kcode = f"v{ksym.id}"
                    guards.append(f"((uint64_t)((int64_t)({kcode}) - 1) < (uint64_t)(({bcode})->len))")
                self.emit(f"if ({' && '.join(guards)}) {{")
                self.indent += 1
                emit_repeat_once(True)
                self.indent -= 1
                self.emit("} else {")
                self.indent += 1
                emit_repeat_once(False)
                self.indent -= 1
                self.emit("}")
            else:
                emit_repeat_once(False)
            return
        if isinstance(node, A.NumericFor):
            st = self.expr(node.start)
            sp = self.expr(node.stop)
            stp = self.expr(node.step) if node.step is not None else CVal("INT64_C(1)", INT)
            is_int_loop = bool(getattr(node, "index_is_int", False))
            sym = node.sym
            var_ty = sym.ty or DYN
            start_c = self.tmp("_start")
            lim = self.tmp("_lim")
            stp_c = self.tmp("_step")
            fast_arrays = self._collect_fast_arrays(node.body, sym) if is_int_loop and var_ty.kind == "int" else []
            hoist_call = self._first_stmt_hoistable(node.body, sym)
            hoists = []
            if hoist_call is not None:
                hty = getattr(hoist_call, "ty", DYN)
                if hty is None or hty.kind == "unknown":
                    hty = DYN
                hv = self.tmp("_hoist")
                hb = self.tmp("_has")
                self.emit(f"{ctype(hty)} {hv} = {default_code(hty) if hty.kind != 'dyn' else 'val_nil()'};")
                self.emit(f"bool {hb} = false;")
                hoists.append((hoist_call, hv, hb, hty))
            def emit_one_loop(fast):
                idx = self.tmp("_idx")
                if fast:
                    self.emit(f"for (int64_t {idx} = {start_c}; ({stp_c} > 0 ? {idx} <= {lim} : {idx} >= {lim}); {idx} += {stp_c}) {{")
                else:
                    self.emit(f"for (int64_t {idx} = {start_c}; ({stp_c} > 0 ? {idx} <= {lim} : {idx} >= {lim}); {idx} += {stp_c}) {{")
                self.indent += 1
                if var_ty.kind == "int":
                    self.emit(f"int64_t v{sym.id} = {idx};")
                elif var_ty.kind == "num":
                    self.emit(f"double v{sym.id} = (double){idx};")
                else:
                    self.emit(f"Value v{sym.id} = val_int({idx});")
                self.in_loop += 1
                pushed = 0
                if fast:
                    for bsym, (bty, mn, mx) in fast_arrays:
                        self.fast_index.append((bsym, sym, bty)); pushed += 1
                # Lazy loop-invariant call hoist: evaluated on the first
                # iteration only, so zero-trip loops keep their semantics.
                hkeys = []
                for hcall, hv, hb, hty in hoists:
                    saved = {k: self.hoist_sub.pop(k) for k in list(self.hoist_sub) if k == id(hcall)}
                    hcv = self.expr(hcall)
                    for k, v in saved.items(): self.hoist_sub[k] = v
                    self.emit(f"if (!{hb}) {{ {hv} = {self.conv(hcv, hty)}; {hb} = true; }}")
                    self.hoist_sub[id(hcall)] = CVal(hv, hty); hkeys.append(id(hcall))
                for stm in node.body.body:
                    self.stmt(stm)
                for k in hkeys:
                    self.hoist_sub.pop(k, None)
                if pushed:
                    del self.fast_index[-pushed:]
                self.in_loop -= 1
                self.indent -= 1
                self.emit("}")
            if is_int_loop:
                self.emit(f"int64_t {start_c} = {self.to_int(st)};")
                self.emit(f"int64_t {lim} = {self.to_int(sp)};")
                self.emit(f"int64_t {stp_c} = {self.to_int(stp)};")
                # Parallelize independent top-level numeric loops in main.
                # Iterations capture io.write output and flush it in order.
                if (self.cur.is_main and self.in_loop == 0 and var_ty.kind in ("int", "num")
                        and getattr(node, "sym", None) is not None
                        and self._parallel_for_body_ok(node, node.sym)):
                    self.used_openmp = True
                    pb = self.tmp("_pbuflist"); pc = self.tmp("_pcount"); pi = self.tmp("_pbi"); px = self.tmp("_pidx")
                    self.emit(f"if (({stp_c} > 0 ? {start_c} <= {lim} : {start_c} >= {lim})) {{")
                    self.indent += 1
                    self.emit(f"int64_t {pc} = ({lim} - {start_c}) / {stp_c} + 1;")
                    self.emit(f"for (int64_t _ci = 0; _ci < 256; ++_ci) lua_char(_ci);")
                    self.emit(f"std::vector<std::string> {pb}((size_t){pc});")
                    self.emit("#pragma omp parallel for schedule(static)")
                    self.emit(f"for (int64_t {pi} = 0; {pi} < {pc}; ++{pi}) {{")
                    self.indent += 1
                    self.emit(f"int64_t {px} = {start_c} + {pi} * {stp_c};")
                    self.emit(f"t_capture = &{pb}[(size_t){pi}];")
                    sym = node.sym
                    if var_ty.kind == "int":
                        self.emit(f"int64_t v{sym.id} = {px};")
                    elif var_ty.kind == "num":
                        self.emit(f"double v{sym.id} = (double){px};")
                    else:
                        self.emit(f"Value v{sym.id} = val_int({px});")
                    self.in_loop += 1
                    for stm in node.body.body:
                        self.stmt(stm)
                    self.in_loop -= 1
                    self.emit("t_capture = nullptr;")
                    self.indent -= 1
                    self.emit("}")
                    self.emit(f"for (int64_t {pi} = 0; {pi} < {pc}; ++{pi}) {{")
                    self.emit(f"  std::fwrite({pb}[(size_t){pi}].data(), 1, {pb}[(size_t){pi}].size(), stdout);")
                    self.emit("}")
                    self.indent -= 1
                    self.emit("}")
                    return
                if fast_arrays:
                    guards = []
                    for bsym, (bty, mn, mx) in fast_arrays:
                        bnode = A.Name(bsym.name); bnode.sym = bsym
                        bcode = self.read_var(bnode).code
                        lo_expr = f"({lim} + ({mn}))" if False else f"({lim}{'+' if mn >= 0 else '-'}{abs(mn)})"
                        hi_expr = f"({start_c}{'+' if mx >= 0 else '-'}{abs(mx)})"
                        guards.append(f"({stp_c} > 0 ? (({start_c}{'+' if mn >= 0 else '-'}{abs(mn)}) >= 1 && ({lim}{'+' if mx >= 0 else '-'}{abs(mx)}) <= (int64_t)({bcode})->len) : (({lim}{'+' if mn >= 0 else '-'}{abs(mn)}) >= 1 && ({start_c}{'+' if mx >= 0 else '-'}{abs(mx)}) <= (int64_t)({bcode})->len))")
                    self.emit(f"if ({' && '.join(guards)}) {{")
                    self.indent += 1
                    emit_one_loop(True)
                    self.indent -= 1
                    self.emit("} else {")
                    self.indent += 1
                    emit_one_loop(False)
                    self.indent -= 1
                    self.emit("}")
                else:
                    emit_one_loop(False)
            else:
                idx = self.tmp("_idx")
                self.emit(f"double {start_c} = {self.to_num(st)};")
                self.emit(f"double {lim} = {self.to_num(sp)};")
                self.emit(f"double {stp_c} = {self.to_num(stp)};")
                self.emit(f"for (double {idx} = {start_c}; ({stp_c} > 0.0 ? {idx} <= {lim} : {idx} >= {lim}); {idx} += {stp_c}) {{")
                self.indent += 1
                if var_ty.kind == "int":
                    self.emit(f"int64_t v{sym.id} = (int64_t){idx};")
                elif var_ty.kind == "num":
                    self.emit(f"double v{sym.id} = {idx};")
                else:
                    self.emit(f"Value v{sym.id} = val_num({idx});")
                self.in_loop += 1
                for stm in node.body.body:
                    self.stmt(stm)
                self.in_loop -= 1
                self.indent -= 1
                self.emit("}")
            return
        if isinstance(node, A.GenericFor):
            self.stmt_generic_for(node)
            return
        if isinstance(node, A.Return):
            if self.cur.is_main:
                # evaluate return expressions for side effects
                if node.exprs:
                    vals = self.emit_rhs(node.exprs, len(node.exprs))
                    for v in vals:
                        self.emit(f"(void)({self.to_val(v)});")
                self.emit("return;")
                return
            if self.cur.id in self._dyn_ret_ids:
                av = self.emit_args_vec(node.exprs)
                self.emit(f"return {av};")
                return
            nret = self.cur.return_count
            if nret <= 1:
                rt = self.cur.return_types[0] if self.cur.return_types else NIL
                if rt.kind == "unknown":
                    rt = DYN
                vals = self.emit_rhs(node.exprs, 1, [rt])
                if vals:
                    valcode = self.conv(vals[0], rt)
                else:
                    valcode = default_code(rt) if rt.kind == "nil" else (self.from_dyn("val_nil()", rt) if rt.kind != "dyn" else "val_nil()")
                self.emit(f"return {valcode};")
                return
            vals = self.emit_rhs(node.exprs, nret, [self.cur.return_types[i] for i in range(nret)])
            rv = self.tmp("_ret")
            self.emit(f"Ret{self.cur.id} {rv}{{}};")
            for i in range(nret):
                rt = self.cur.return_types[i]
                if i < len(vals):
                    self.emit(f"{rv}.r{i} = {self.conv(vals[i], rt)};")
                else:
                    self.emit(f"{rv}.r{i} = {default_code(rt)};")
            self.emit(f"return {rv};")
            return
        if isinstance(node, A.Break):
            self.emit("break;")
            return
        if isinstance(node, A.Block):
            for st in node.body:
                self.stmt(st)
            return
        raise RuntimeError(f"codegen: unhandled statement {type(node).__name__}")

    def _as_value_for_assign(self, cv: CVal, ty: LT) -> CVal:
        return CVal(self.conv(cv, ty), ty)

    def assign_symbol_decl_function(self, sym: Symbol, fid: int):
        clcode = self.make_closure(fid)
        if sym.kind == "global":
            self.emit(f"g{sym.id} = {clcode};")
            return
        if sym.captured:
            self.emit(f"Value* v{sym.id}_cell = nullptr;")
            self.emit(f"v{sym.id}_cell = arena().make<Value>(val_nil());")
            self.emit(f"(*v{sym.id}_cell) = val_func({clcode});")
        else:
            self.emit(f"Closure* v{sym.id} = {clcode};")

    def stmt_generic_for(self, node: A.GenericFor):
        it = self.tmp("_it")
        # Fast path: pairs(t) / ipairs(t)
        exprs = node.exprs
        if len(exprs) == 1 and isinstance(exprs[0], A.Call) and getattr(exprs[0], "builtin_path", None) in ("pairs", "ipairs"):
            call = exprs[0]
            path = call.builtin_path
            if len(call.args) >= 1:
                acv = self.expr(call.args[0])
            else:
                acv = CVal("val_nil()", DYN)
            ip = "true" if path == "ipairs" else "false"
            self.emit(f"IterState {it} = iter_pairs({self.to_val(acv)}, {ip});")
        else:
            vals = self.emit_rhs(exprs, 3)
            init = [self.to_val(vals[i]) if i < len(vals) else "val_nil()" for i in range(3)]
            self.emit(f"IterState {it} = iter_begin({{{', '.join(init)}}});")
        self.emit("while (true) {")
        self.indent += 1
        rv = self.tmp("_gv")
        self.emit(f"ArgsVec {rv} = call_value({it}.f, ArgsVec{{{it}.s, {it}.ctrl}});")
        self.emit(f"if ({rv}.empty() || {rv}[0].tag == TAG_NIL) break;")
        self.emit(f"{it}.ctrl = {rv}[0];")
        for i, sym in enumerate(node.syms):
            ty = sym.ty or DYN
            access = f"({rv}.size() > {i} ? {rv}[{i}] : val_nil())"
            self.emit(f"{ctype(ty)} v{sym.id} = {self.from_dyn(access, ty)};")
        self.in_loop += 1
        for st in node.body.body:
            self.stmt(st)
        self.in_loop -= 1
        self.indent -= 1
        self.emit("}")
    # ---------------- function / program generation ----------------
    def gen_function_body(self, fn: FuncInfo) -> List[str]:
        self.cur = fn
        self.lines = []
        self.indent = 1
        self.emitted_caches = set()
        body = fn.node.body if fn.is_main else fn.node.body.body
        if fn.is_main:
            body = fn.node.body  # Chunk.body is a list
        # parameters
        for p in fn.params:
            ty = p.ty if p.ty is not None else DYN
            if ty.kind == "unknown":
                ty = DYN
            pname = f"_p{p.id}"
            if p.captured:
                self.emit(f"Value* v{p.id}_cell = arena().make<Value>(to_value({self.conv(CVal(pname, ty), ty)}));")
            else:
                self.emit(f"{ctype(ty)} v{p.id} = {pname};")
        for st in body:
            self.stmt(st)
        if not fn.is_main:
            rt = fn.return_types[0] if fn.return_types else NIL
            if fn.id in self._dyn_ret_ids:
                self.emit("return ArgsVec{};")
            elif fn.return_count > 1:
                rv = self.tmp("_fallback")
                self.emit(f"Ret{fn.id} {rv}{{}};")
                self.emit(f"return {rv};")
            else:
                if rt.kind in ("unknown",):
                    rt = DYN
                self.emit(f"return {default_code(rt)};")
        return self.lines

    def _compute_float_funcs(self):
        funcs = self.res.funcs
        by_id = {f.id: f for f in funcs}
        float_ids = set()
        calls = {f.id: set() for f in funcs}
        def scan(n, fid):
            if isinstance(n, (list, tuple)):
                for x in n: scan(x, fid)
                return
            if not isinstance(n, A.Node):
                return
            ty = getattr(n, "ty", None)
            if ty is not None and ty.kind == "num" and isinstance(n, (A.BinOp, A.UnOp, A.Call, A.Number)):
                float_ids.add(fid)
            if isinstance(n, A.Call) and isinstance(n.func, A.Name):
                sym = getattr(n.func, "sym", None)
                fty = getattr(sym, "ty", None) if sym is not None else None
                if fty is not None and fty.kind == "func":
                    calls[fid].add(fty.arg)
                elif sym is None or getattr(sym, "kind", "") not in ("local", "global", "builtin"):
                    # Unknown/dynamic callee: be conservative and treat as float.
                    float_ids.add(fid)
            elif isinstance(n, (A.MethodCall,)) or (isinstance(n, A.Call) and not isinstance(n.func, A.Name)):
                float_ids.add(fid)
            for v in vars(n).values():
                if isinstance(v, (A.Node, list, tuple)): scan(v, fid)
        for f in funcs:
            scan(f.node.body, f.id)
        changed = True
        while changed:
            changed = False
            for fid in list(by_id):
                if fid in float_ids: continue
                if any(c in float_ids for c in calls[fid]):
                    float_ids.add(fid); changed = True
        return float_ids

    def _int_only_function(self, fn: FuncInfo) -> bool:
        return fn.id not in self._float_fn_ids

    @staticmethod
    def _has_float_compare(fn: FuncInfo) -> bool:
        def walk(n) -> bool:
            if isinstance(n, (list, tuple)):
                return any(walk(x) for x in n)
            if not isinstance(n, A.Node):
                return False
            if isinstance(n, A.BinOp) and n.op in ("==", "~=", "<", "<=", ">", ">="):
                for side in (n.left, n.right):
                    ty = getattr(side, "ty", None)
                    if ty is not None and ty.kind == "num" and not isinstance(side, A.Number) or (ty is not None and ty.kind == "num" and isinstance(side, A.Number) and float(side.value) != int(side.value)):
                        return True
            return any(walk(v) for v in vars(n).values() if isinstance(v, (A.Node, list, tuple)))
        return walk(fn.node.body)

    def func_signature(self, fn: FuncInfo, with_body: bool = False) -> str:
        if fn.is_main:
            return f"static void fn{fn.id}(Up{fn.id}* up, const ArgsVec& _va)"
        if fn.id in self._dyn_ret_ids:
            rt = "ArgsVec"
        elif fn.return_count > 1:
            rt = f"Ret{fn.id}"
        else:
            r = fn.return_types[0] if fn.return_types else NIL
            if r.kind == "unknown":
                r = DYN
            rt = ctype(r)
        args = [f"Up{fn.id}* up"]
        for p in fn.params:
            ty = p.ty if p.ty is not None else DYN
            if ty.kind == "unknown":
                ty = DYN
            args.append(f"{ctype(ty)} _p{p.id}")
        if fn.vararg:
            args.append("ArgsVec _va")
        attr = "AERO_NO_VEC " if self._int_only_function(fn) else ""
        return f"{attr}static {rt} fn{fn.id}({', '.join(args)})"

    def gen_trampoline(self, fn: FuncInfo) -> List[str]:
        out: List[str] = []
        ind = "  "
        fid = fn.id
        out.append(f"static ArgsVec tramp_{fid}(void* envp, const ArgsVec& args) {{")
        out.append(f"{ind}Up{fid}* up = (Up{fid}*)envp;")
        out.append(f"{ind}(void)up;")
        callargs = ["up"]
        for i, p in enumerate(fn.params):
            ty = p.ty if p.ty is not None else DYN
            if ty.kind == "unknown":
                ty = DYN
            acc = f"(args.size() > {i} ? args[{i}] : val_nil())"
            if ty.kind == "dyn":
                callargs.append(acc)
            else:
                callargs.append(self.from_dyn(acc, ty))
        if fn.vararg:
            out.append(f"{ind}ArgsVec _va;")
            out.append(f"{ind}if (args.size() > {len(fn.params)}) _va.assign(args.begin() + {len(fn.params)}, args.end());")
            callargs.append("_va")
        call = f"fn{fid}({', '.join(callargs)})"
        if fid in self._dyn_ret_ids:
            out.append(f"{ind}return {call};")
            out.append("}")
            return out
        out.append(f"{ind}ArgsVec out;")
        if fn.return_count > 1:
            out.append(f"{ind}Ret{fid} r = {call};")
            for i in range(fn.return_count):
                out.append(f"{ind}out.push_back(to_value(r.r{i}));")
        else:
            out.append(f"{ind}auto r = {call};")
            out.append(f"{ind}out.push_back(to_value(r));")
        out.append(f"{ind}return out;")
        out.append("}")
        return out

    def generate(self) -> str:
        res = self.res
        funcs = res.funcs
        # Register every shape key up front so key constants precede helpers.
        for sh in self.ts.shapes:
            for name in sh.keys:
                self.key(name)
        bodies: Dict[int, List[str]] = {}
        for fn in sorted(funcs, key=lambda f: f.id):
            if fn.is_main:
                bodies[fn.id] = self.gen_function_body(fn)
            else:
                bodies[fn.id] = self.gen_function_body(fn)

        out: List[str] = []
        out.append("// Generated by Aerolite (aero). Do not edit by hand.")
        out.append('#include "runtime.hpp"')
        out.append("#include <limits>")
        out.append("#include <cmath>")
        out.append("#include <cstdio>")
        out.append("#include <cstdlib>")
        out.append("#include <cstring>")
        out.append("using namespace aero;")
        out.append("")
        # Marker consumed by the CLI: allow FMA contraction only when the
        # program has no floating-point control-flow decisions.
        if not any(self._has_float_compare(fn) for fn in funcs):
            out.append("// AERO_FP_CONTRACT_FAST")
        if self.used_openmp:
            out.append("// AERO_OPENMP")
        out.append("static Table* g_arg = nullptr;")
        for i, name in enumerate(self.key_order):
            out.append(f"static const uint32_t K{i} = lua_key_id({c_bytes(name)});")
        # globals
        for s in res.symbols:
            if s.kind == "global":
                ty = s.ty if s.ty is not None else DYN
                out.append(f"static {ctype(ty)} g{s.id}{{}};")
        out.append("")
        # upvalue structs
        for fn in funcs:
            if fn.is_main:
                out.append("struct Up0 { void* dummy = nullptr; };")
                continue
            fields = " ".join(f"Value* u{s.id} = nullptr;" for s in fn.free_symbols)
            out.append(f"struct Up{fn.id} {{ {fields} }};")
        out.append("")
        # return structs
        for fn in funcs:
            if fn.is_main or fn.return_count <= 1:
                continue
            out.append(f"struct Ret{fn.id} {{")
            for i in range(fn.return_count):
                rt = fn.return_types[i]
                if rt.kind == "unknown":
                    rt = DYN
                out.append(f"  {ctype(rt)} r{i}{{}};")
            out.append("};")
        out.append("")
        # canonical record shapes and constructors
        for sh in self.ts.shapes:
            s = f"static Shape* rec_shape_{sh.id}() {{"
            out.append(s)
            out.append(f"  static Shape* shape = nullptr;")
            out.append(f"  if (!shape) {{")
            out.append(f"    Shape* p = nullptr;")
            for name in sh.keys:
                out.append(f"    p = shape_intern(p, {self.key(name)});")
            out.append(f"    shape = p;")
            out.append(f"  }}")
            out.append(f"  return shape;")
            out.append("}")
            out.append(f"static Table* make_rec_{sh.id}() {{")
            out.append(f"  Table* t = new_table();")
            out.append(f"  t->shape = rec_shape_{sh.id}();")
            out.append(f"  t->nslots = {len(sh.keys)};")
            if sh.keys:
                out.append(f"  t->slots = (Value*)arena().alloc(sizeof(Value) * {len(sh.keys)}, alignof(Value));")
                out.append(f"  for (uint32_t i = 0; i < {len(sh.keys)}; ++i) t->slots[i] = val_nil();")
            out.append(f"  return t;")
            out.append("}")
            out.append("")
        # trampoline forward declarations
        for fn in funcs:
            if fn.is_main:
                continue
            out.append(f"static ArgsVec tramp_{fn.id}(void* envp, const ArgsVec& args);")
        # function forward declarations
        for fn in funcs:
            out.append(self.func_signature(fn) + ";")
        out.append("")
        # closure constructors
        for fn in funcs:
            if fn.is_main:
                continue
            params = ", ".join(f"Value* u{s.id}" for s in fn.free_symbols)
            out.append(f"static Closure* make_closure_{fn.id}({params}) {{")
            if fn.free_symbols:
                out.append(f"  Up{fn.id}* u = arena().make<Up{fn.id}>();")
                for s in fn.free_symbols:
                    out.append(f"  u->u{s.id} = u{s.id};")
                out.append("  Closure* c = arena().make<Closure>();")
                out.append(f"  c->fn = &tramp_{fn.id};")
                out.append("  c->env = u;")
                out.append("  return c;")
            else:
                out.append("  Closure* c = arena().make<Closure>();")
                out.append(f"  c->fn = &tramp_{fn.id};")
                out.append("  c->env = nullptr;")
                out.append("  return c;")
            out.append("}")
        out.append("")
        # function definitions
        for fn in funcs:
            out.append(self.func_signature(fn) + " {")
            out.extend(bodies[fn.id])
            out.append("}")
            out.append("")
        # trampolines
        for fn in funcs:
            if fn.is_main:
                continue
            out.extend(self.gen_trampoline(fn))
            out.append("")
        # entry point
        out.append("int main(int argc, char** argv) {")
        out.append("  try {")
        out.append("    g_arg = make_arg_table(argc, argv);")
        out.append("    fn0(nullptr, ArgsVec{});")
        out.append("    std::fflush(stdout);")
        out.append("    return 0;")
        out.append("  } catch (const LuaError& e) {")
        out.append('    std::fflush(stdout);')
        out.append('    std::fprintf(stderr, "aero: %s\\n", e.what());')
        out.append("    return 1;")
        out.append("  } catch (const std::exception& e) {")
        out.append('    std::fflush(stdout);')
        out.append('    std::fprintf(stderr, "aero: %s\\n", e.what());')
        out.append("    return 1;")
        out.append("  }")
        out.append("}")
        return "\n".join(out) + "\n"


def generate_cpp(res: Resolver, ts: TypeSystem) -> str:
    return CodeGen(res, ts).generate()
