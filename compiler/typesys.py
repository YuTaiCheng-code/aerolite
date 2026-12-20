from dataclasses import dataclass
from typing import Any, Dict, List, Optional, Sequence, Tuple
from . import ast as A
from .resolver import Resolver, Symbol, FuncInfo, MATH_FUNCS, TABLE_FUNCS, STRING_FUNCS, IO_FUNCS, OS_FUNCS


@dataclass(frozen=True)
class LT:
    kind: str
    arg: Any = None

    def __repr__(self):
        return self.kind if self.arg is None else f"{self.kind}({self.arg})"


UNKNOWN = LT("unknown")
NIL = LT("nil")
BOOL = LT("bool")
INT = LT("int")
NUM = LT("num")
STR = LT("str")
TAB = LT("tab")
IARR = LT("iarr")
DARR = LT("darr")
DYN = LT("dyn")


def is_num(t: LT) -> bool:
    return t.kind in ("int", "num")


def is_integral_type(t: LT) -> bool:
    return t.kind in ("int",)


def join(a: LT, b: LT) -> LT:
    if a == b:
        return a
    if a.kind == "unknown":
        return b
    if b.kind == "unknown":
        return a
    if a.kind == "dyn" or b.kind == "dyn":
        return DYN
    if {a.kind, b.kind} == {"int", "num"}:
        return NUM
    if {a.kind, b.kind} == {"iarr", "darr"}:
        return DARR
    # Generic tables (TAB) are represented by Table*. Records are a table
    # refinement with known fields, so joining a record with TAB is safe.
    if a.kind == "tab" and b.kind in ("rec",):
        return TAB
    if b.kind == "tab" and a.kind in ("rec",):
        return TAB
    if a.kind == "rec" and b.kind == "rec":
        return a if a.arg == b.arg else TAB
    if a.kind == "rarr" and b.kind == "rarr":
        return a if a.arg == b.arg else DYN
    return DYN


class RShape:
    def __init__(self, sid: int, keys: Tuple[str, ...]):
        self.id = sid
        self.keys = keys
        self.fields: Dict[str, LT] = {k: UNKNOWN for k in keys}

    def __repr__(self):
        return f"RecShape({self.id},{self.keys})"


def join_many(ts: Sequence[LT]) -> LT:
    out = UNKNOWN
    for t in ts:
        out = join(out, t)
    return out


class TypeSystem:
    def __init__(self, res: Resolver):
        self.res = res
        self.shapes: List[RShape] = []
        self.shape_map: Dict[Tuple[str, ...], RShape] = {}
        self.changed = False
        self.max_iters = 200
        self.iters = 0

    # ------------ shape helpers ------------
    def shape_for(self, keys: Sequence[str]) -> RShape:
        key = tuple(sorted(set(keys)))
        sh = self.shape_map.get(key)
        if sh is None:
            sh = RShape(len(self.shapes), key)
            self.shapes.append(sh)
            self.shape_map[key] = sh
        return sh

    def shape(self, sid: int) -> RShape:
        return self.shapes[sid]

    # ------------ mutation helpers ------------
    def add_sym(self, sym: Symbol, t: LT):
        nt = join(sym.ty, t)
        if nt != sym.ty:
            sym.ty = nt
            self.changed = True

    def add_field(self, sid: int, name: str, t: LT):
        sh = self.shapes[sid]
        if name not in sh.fields:
            return
        nt = join(sh.fields[name], t)
        if nt != sh.fields[name]:
            sh.fields[name] = nt
            self.changed = True

    def apply_base(self, node: A.Node, req: LT):
        """Constrain the table expression `node` to be at least `req`."""
        while isinstance(node, A.Paren):
            node = node.expr
        if isinstance(node, A.Name) and getattr(node, "sym", None) is not None:
            sym = node.sym
            if sym.kind not in ("builtin", "global"):
                self.add_sym(sym, req)
            elif sym.kind == "global":
                self.add_sym(sym, req)
            return
        # Constraints on an Index node are represented as extra_ty; the
        # enclosing RArr field constraints are handled before this call.
        old = getattr(node, "extra_ty", UNKNOWN)
        nt = join(old, req)
        if nt != old:
            node.extra_ty = nt
            self.changed = True

    def base_of(self, node: A.Node) -> A.Node:
        while isinstance(node, A.Paren):
            node = node.expr
        return node

    def require_set(self, base: A.Node, key: A.Node, vt: LT):
        base = self.base_of(base)
        bt = getattr(base, "ty", UNKNOWN)
        kt = getattr(key, "ty", UNKNOWN)
        # Setting a named field of a record: constrain the shape's field type.
        owner = base
        if isinstance(owner, A.Index):
            obt = getattr(owner.base, "ty", UNKNOWN)
            okt = getattr(owner.key, "ty", UNKNOWN)
            if obt.kind == "rarr" and is_num(okt):
                rec_t = LT("rec", obt.arg)
            else:
                rec_t = obt
            if rec_t.kind == "rec" and isinstance(key, A.String):
                self.add_field(rec_t.arg, key.value, vt)
                return
        if bt.kind == "rec" and isinstance(owner, A.Index) and isinstance(key, A.String):
            if key.value in self.shapes[bt.arg].fields:
                self.add_field(bt.arg, key.value, vt)
                return

        if isinstance(key, A.String):
            if bt.kind in ("unknown", "rec"):
                # Unknown locals may become a record once the data-flow
                # iteration reaches their initializer; forcing TAB here would
                # permanently join rec(shape) with TAB and destroy field types.
                pass
            elif bt.kind == "tab" or bt.kind == "dyn":
                pass
            else:
                self.apply_base(base, DYN)
            return

        is_int_key = kt.kind == "int"
        is_num_key = kt.kind in ("int", "num")
        if kt.kind == "unknown" or vt.kind == "unknown":
            return
        if bt.kind == "unknown":
            if is_int_key and vt.kind == "int":
                req = IARR
            elif is_num_key and vt.kind == "num":
                req = DARR
            elif is_int_key and vt.kind == "int":
                req = IARR
            elif is_num_key and vt.kind == "rec":
                req = LT("rarr", vt.arg)
            else:
                req = TAB if not is_num_key else DYN
            # Key could be a number type variable that is not known yet.
            if kt.kind == "unknown":
                req = UNKNOWN
            if req != UNKNOWN:
                self.apply_base(base, req)
            return
        if bt.kind == "iarr":
            if kt.kind == "unknown" or vt.kind == "unknown":
                return
            if is_num_key and vt.kind == "int":
                return
            if is_num_key and vt.kind == "num":
                self.apply_base(base, DARR)
                return
            self.apply_base(base, DYN)
            return
        if bt.kind == "darr":
            if kt.kind == "unknown" or vt.kind == "unknown":
                return
            if is_num_key and vt.kind in ("int", "num"):
                return
            self.apply_base(base, DYN)
            return
        if bt.kind == "rarr":
            if kt.kind == "unknown" or vt.kind == "unknown":
                return
            if is_num_key and vt.kind == "rec" and vt.arg == bt.arg:
                return
            if is_num_key and vt.kind == "unknown":
                return
            self.apply_base(base, DYN)
            return
        if bt.kind in ("tab", "dyn"):
            return
        if bt.kind == "rec":
            # Mixed array/hash record -> ordinary table.
            self.apply_base(base, TAB)
            return
        self.apply_base(base, DYN)

    # ------------ expression type computation ------------
    def expr_type(self, node: A.Node) -> LT:
        t = self.compute_expr(node)
        extra = getattr(node, "extra_ty", UNKNOWN)
        t = join(t, extra)
        node.ty = t
        return t

    def compute_expr(self, node: A.Node) -> LT:
        if isinstance(node, A.Nil):
            return NIL
        if isinstance(node, A.Bool):
            return BOOL
        if isinstance(node, A.Number):
            return INT if isinstance(node.value, int) and not isinstance(node.value, bool) else NUM
        if isinstance(node, A.String):
            return STR
        if isinstance(node, A.Paren):
            return self.expr_type(node.expr)
        if isinstance(node, A.Vararg):
            return DYN
        if isinstance(node, A.Name):
            sym: Symbol = node.sym
            if sym.kind == "builtin":
                p = sym.builtin_path
                if p in ("math", "string", "table", "io", "os"):
                    return LT("module", p)
                if p in ("arg", "_G"):
                    return TAB
                if p == "_VERSION":
                    return STR
                return LT("native", p)
            return sym.ty if sym.ty is not None else UNKNOWN
        if isinstance(node, A.FunctionExpr):
            return LT("func", node.info.id)
        if isinstance(node, A.Index):
            bt = self.expr_type(node.base)
            kt = self.expr_type(node.key)
            if bt.kind == "module" and isinstance(node.key, A.String):
                mod, field = bt.arg, node.key.value
                allowed = {"math": MATH_FUNCS, "string": STRING_FUNCS, "table": TABLE_FUNCS, "io": IO_FUNCS, "os": OS_FUNCS}
                if field in allowed.get(mod, set()):
                    return LT("native", f"{mod}.{field}")
                return DYN
            if bt.kind == "unknown" or kt.kind == "unknown":
                return UNKNOWN
            if bt.kind == "iarr" and is_num(kt):
                return INT
            if bt.kind == "darr" and is_num(kt):
                return NUM
            if bt.kind == "rarr" and is_num(kt):
                return LT("rec", bt.arg)
            if bt.kind == "rec":
                if isinstance(node.key, A.String):
                    sh = self.shapes[bt.arg]
                    return sh.fields.get(node.key.value, DYN)
                return DYN
            return DYN
        if isinstance(node, A.Table):
            return self.table_type(node)
        if isinstance(node, A.UnOp):
            ot = self.expr_type(node.operand)
            if node.op == "not":
                return BOOL
            if node.op == "#":
                if ot.kind in ("str", "tab", "rec", "iarr", "darr", "rarr", "dyn"):
                    return INT
                return INT
            if node.op == "-":
                if ot.kind == "unknown":
                    return UNKNOWN
                if ot.kind == "int":
                    return INT
                if ot.kind in ("num", "dyn"):
                    return NUM if ot.kind == "num" else DYN
                return DYN
            if node.op == "~":
                return INT
            return DYN
        if isinstance(node, A.BinOp):
            return self.binop_type(node)
        if isinstance(node, A.Call):
            return self.call_type(node)
        if isinstance(node, A.MethodCall):
            return self.method_call_type(node)
        return DYN

    def table_type(self, node: A.Table) -> LT:
        if not node.fields:
            node.empty_table = True
            return UNKNOWN
        kinds = [f[0] for f in node.fields]
        # Pure named-field constructors are records.
        if all(k == "named" for k in kinds):
            sh = self.shape_for([f[1] for f in node.fields])
            node.shape_id = sh.id
            for _, name, val in node.fields:
                self.add_field(sh.id, name, self.expr_type(val))
            return LT("rec", sh.id)
        # Pure positional constructors may be dense arrays.
        if all(k == "pos" for k in kinds):
            et = join_many([self.expr_type(f[2]) for f in node.fields])
            if et.kind == "int":
                return IARR
            if et.kind == "num":
                return DARR
            if et.kind == "rec":
                return LT("rarr", et.arg)
            return TAB
        # Mixed constructors and computed-key constructors are generic tables.
        for k, key, val in node.fields:
            if k == "key":
                self.expr_type(key)
            self.expr_type(val)
        return TAB

    def binop_type(self, node: A.BinOp) -> LT:
        lt = self.expr_type(node.left)
        rt = self.expr_type(node.right)
        op = node.op
        if op in ("==", "~=", "<", ">", "<=", ">="):
            return BOOL
        if op == "and":
            # Values that are statically non-nil/false are always truthy.
            if lt.kind in ("int", "num", "str", "tab", "rec", "iarr", "darr", "rarr", "func", "native", "module"):
                return rt
            return join(lt, rt)
        if op == "or":
            # Boolean-conditioned ternary idiom: `(cond and A) or B`.
            # When cond is a boolean and both arms are always-truthy values
            # of compatible scalar types, this lowers to a native select.
            if isinstance(node.left, A.BinOp) and node.left.op == "and":
                andn = node.left
                cty = getattr(andn.left, "ty", UNKNOWN)
                aty = getattr(andn.right, "ty", UNKNOWN)
                if cty.kind == "bool" and is_num(aty) and is_num(rt):
                    return join(aty, rt)
                if cty.kind == "bool" and aty.kind == rt.kind and rt.kind in ("str", "tab", "rec"):
                    return rt
            # Peephole for the ubiquitous `tonumber(x) or default` idiom:
            # the nil arm is dropped and the result is numeric.
            if isinstance(node.left, A.Call) and self._is_builtin_call(node.left, "tonumber"):
                return join(NUM, rt)
            if lt.kind in ("int", "num", "str", "tab", "rec", "iarr", "darr", "rarr", "func", "native", "module"):
                return lt
            return join(lt, rt)
        if lt.kind == "dyn" or rt.kind == "dyn":
            return DYN
        if lt.kind == "unknown" or rt.kind == "unknown":
            return UNKNOWN
        if op == "..":
            if lt.kind in ("str", "int", "num") and rt.kind in ("str", "int", "num"):
                return STR
            return DYN
        if op == "/" or op == "^":
            if is_num(lt) and is_num(rt):
                return NUM
            return DYN
        if op in ("+", "-", "*"):
            if lt.kind == "int" and rt.kind == "int":
                return INT
            if is_num(lt) and is_num(rt):
                return NUM
            return DYN
        if op in ("//", "%"):
            if lt.kind == "int" and rt.kind == "int":
                return INT
            if is_num(lt) and is_num(rt):
                return NUM
            return DYN
        if op in ("&", "|", "~", "<<", ">>"):
            return INT if is_num(lt) and is_num(rt) else DYN
        return DYN

    def _is_builtin_call(self, node: A.Node, path: str) -> bool:
        if not isinstance(node, A.Call):
            return False
        f = node.func
        if isinstance(f, A.Name) and getattr(f, "sym", None) is not None and f.sym.builtin_path == path:
            return True
        if isinstance(f, A.Index) and getattr(f, "builtin_path", None) == path:
            return True
        return False

    def builtin_return(self, path: str, args: List[A.Node], node: A.Node) -> LT:
        ts = [getattr(a, "ty", UNKNOWN) for a in args]
        mod = path.split(".")[0] if "." in path else ""
        name = path.split(".")[-1]
        numeric = ("sqrt", "sin", "cos", "tan", "asin", "acos", "atan", "exp", "log", "log10", "sinh", "cosh", "tanh", "log2", "log1p", "expm1", "cbrt", "pow", "fmod", "atan2")
        if path.startswith("math."):
            if name in numeric:
                return NUM
            if name in ("floor", "ceil"):
                return INT
            if name == "abs":
                if ts and ts[0].kind == "int":
                    return INT
                if ts and ts[0].kind == "num":
                    return NUM
                if ts and ts[0].kind == "unknown":
                    return UNKNOWN
                return DYN
            if name in ("min", "max"):
                j = join_many(ts)
                if j.kind in ("int", "num", "unknown"):
                    return j
                return DYN
            if name == "mod":
                return INT if len(ts) > 1 and ts[0].kind == "int" and ts[1].kind == "int" else NUM
            if name == "tointeger":
                return DYN
            return DYN
        if path.startswith("string."):
            if name in ("format", "char", "sub", "rep", "upper", "lower", "reverse", "match"):
                return STR
            if name == "len":
                return INT
            if name in ("find", "byte"):
                return DYN
            return DYN
        if path.startswith("table."):
            if name == "concat":
                return STR
            return DYN
        if path.startswith("io."):
            return NIL
        if path.startswith("os."):
            if name == "clock":
                return NUM
            if name == "time":
                return INT
            return DYN
        if path == "tonumber":
            return DYN
        if path == "tostring" or path == "type":
            return STR
        if path == "assert":
            return ts[0] if ts else DYN
        if path == "rawlen":
            return INT
        if path == "rawequal":
            return BOOL
        if path == "setmetatable":
            return ts[0] if ts else DYN
        if path == "getmetatable":
            return DYN
        return DYN

    def call_type(self, node: A.Call) -> LT:
        ft = self.expr_type(node.func)
        arg_ts = [self.expr_type(a) for a in node.args]
        node.arg_types = arg_ts
        if ft.kind == "func":
            fid = ft.arg
            fn = self.res.funcs[fid]
            # Parameter constraints.
            n = len(node.args)
            for i, param in enumerate(fn.params):
                if i < n:
                    at = arg_ts[i]
                    # Recursive descent through a generic table (`tree[1]`)
                    # yields DYN, which would otherwise erase an already known
                    # table-shaped parameter type. Keep the table type: the
                    # call boundary inserts a checked as_table conversion.
                    argn = node.args[i]
                    skip_dyn = False
                    if at.kind == "dyn" and param.ty is not None and param.ty.kind in ("tab", "rec"):
                        if isinstance(argn, A.Index):
                            b = argn.base
                            while isinstance(b, A.Paren):
                                b = b.expr
                            if isinstance(b, A.Name) and getattr(b, "sym", None) in fn.params and getattr(b, "ty", UNKNOWN).kind == "tab":
                                skip_dyn = True
                    if not skip_dyn:
                        self.add_sym(param, at)
                    # Call constraints also flow backward for variable
                    # arguments when the two types unify without becoming
                    # dynamic (e.g. an empty table passed to an array param).
                    a = node.args[i]
                    while isinstance(a, A.Paren):
                        a = a.expr
                    if isinstance(a, A.Name):
                        back = join(arg_ts[i], param.ty)
                        if back.kind != "dyn":
                            self.add_sym(a.sym, back)
                else:
                    self.add_sym(param, NIL)
                # Multiple returns in the last argument may fill later params.
            # Extra args go to `...` when the callee is vararg; they do not
            # affect named parameters.
            rts = fn.return_types or [UNKNOWN]
            node.ret_types = list(rts)
            return rts[0] if rts else NIL
        if ft.kind == "native":
            path = ft.arg
            node.builtin_path = path
            # Builtins that mutate/iterate tables need a real Table rather
            # than a copied dense-array representation.
            if path in ("pairs", "ipairs", "next", "rawset", "setmetatable", "table.insert", "table.remove", "table.sort"):
                if node.args:
                    self.apply_base(node.args[0], TAB)
            rt = self.builtin_return(path, node.args, node)
            if path in ("pcall", "xpcall"):
                node.ret_types = [BOOL, DYN]
            elif path in ("select", "table.unpack", "unpack", "string.byte"):
                node.ret_types = [DYN] * 16
            elif path == "string.find":
                node.ret_types = [DYN, INT]
            elif path == "string.gsub":
                node.ret_types = [STR, INT]
            elif path == "math.modf":
                node.ret_types = [INT, NUM]
            elif path == "next":
                node.ret_types = [DYN, DYN]
            else:
                node.ret_types = [rt]
            return rt
        # Unknown/dynamic callee.
        node.ret_types = [DYN]
        return DYN

    def method_call_type(self, node: A.MethodCall) -> LT:
        ot = self.expr_type(node.obj)
        arg_ts = [self.expr_type(a) for a in node.args]
        if ot.kind == "str" and node.name in STRING_FUNCS:
            path = "string." + node.name
            node.builtin_path = path
            rt = self.builtin_return(path, [node.obj] + node.args, node)
            node.arg_types = [ot] + arg_ts
            if path == "string.find":
                node.ret_types = [DYN, INT]
            elif path == "string.gsub":
                node.ret_types = [STR, INT]
            elif path == "string.byte":
                node.ret_types = [DYN] * 16
            else:
                node.ret_types = [rt]
            return rt
        node.arg_types = arg_ts
        node.ret_types = [DYN]
        return DYN

    # ------------ statement propagation ------------
    def value_types_for_exprs(self, exprs: List[A.Node], f: FuncInfo) -> List[LT]:
        out: List[LT] = []
        for i, e in enumerate(exprs):
            t = self.expr_type(e)
            last = (i == len(exprs) - 1)
            if last and isinstance(e, A.Call):
                rts = getattr(e, "ret_types", [t])
                if len(rts) > 1:
                    out.extend(rts)
                    continue
            out.append(t)
        return out

    def propagate_block(self, block: A.Block, f: FuncInfo):
        for st in block.body:
            self.propagate_stmt(st, f)

    def propagate_stmt(self, node: A.Node, f: FuncInfo):
        if isinstance(node, A.Local):
            ts = self.value_types_for_exprs(node.exprs, f)
            for i, sym in enumerate(node.syms):
                if i < len(ts):
                    self.add_sym(sym, ts[i])
                    if i == 0 and isinstance(node.exprs[0], A.Table):
                        sym.init_table = node.exprs[0]
                else:
                    self.add_sym(sym, NIL)
        elif isinstance(node, A.LocalFunction):
            self.add_sym(node.sym, LT("func", node.func.info.id))
            self.propagate_block(node.func.body, node.func.info)
        elif isinstance(node, A.FunctionDecl):
            ft = LT("func", node.func.info.id)
            sym: Symbol = node.sym
            self.add_sym(sym, ft)
            self.propagate_expr(node.target)
            self.propagate_block(node.func.body, node.func.info)
        elif isinstance(node, A.Assign):
            ts = self.value_types_for_exprs(node.exprs, f)
            for i, tgt in enumerate(node.targets):
                vt = ts[i] if i < len(ts) else NIL
                if isinstance(tgt, A.Name):
                    self.add_sym(tgt.sym, vt)
                elif isinstance(tgt, A.Index):
                    self.expr_type(tgt.base)
                    self.expr_type(tgt.key)
                    self.require_set(tgt.base, tgt.key, vt)
        elif isinstance(node, A.CallStmt):
            self.expr_type(node.call)
        elif isinstance(node, A.Do):
            self.propagate_block(node.body, f)
        elif isinstance(node, A.While):
            self.expr_type(node.cond)
            self.propagate_block(node.body, f)
        elif isinstance(node, A.Repeat):
            self.propagate_block(node.body, f)
            self.expr_type(node.cond)
        elif isinstance(node, A.If):
            for cond, blk in node.clauses:
                self.expr_type(cond)
                self.propagate_block(blk, f)
            if node.orelse is not None:
                self.propagate_block(node.orelse, f)
        elif isinstance(node, A.NumericFor):
            st = self.expr_type(node.start)
            sp = self.expr_type(node.stop)
            stp = self.expr_type(node.step) if node.step is not None else INT
            node.start_ty, node.stop_ty, node.step_ty = st, sp, stp
            # Integer loop variable when start and step are integral.
            if st.kind == "int" and stp.kind == "int":
                self.add_sym(node.sym, INT)
                node.index_is_int = True
            elif is_num(st) and is_num(stp):
                self.add_sym(node.sym, NUM)
                node.index_is_int = False
            else:
                self.add_sym(node.sym, DYN)
                node.index_is_int = False
            self.propagate_block(node.body, f)
        elif isinstance(node, A.GenericFor):
            self.value_types_for_exprs(node.exprs, f)
            for s in node.syms:
                self.add_sym(s, DYN)
            self.propagate_block(node.body, f)
        elif isinstance(node, A.Return):
            ts = self.value_types_for_exprs(node.exprs, f)
            if f.is_main:
                return
            while len(f.return_types) < max(1, len(ts)):
                f.return_types.append(UNKNOWN)
            if not ts:
                ts = [NIL]
            if len(ts) > f.return_count:
                f.return_count = len(ts)
            for i, t in enumerate(ts):
                nt = join(f.return_types[i], t)
                if nt != f.return_types[i]:
                    f.return_types[i] = nt
                    self.changed = True
        elif isinstance(node, A.Break):
            pass
        elif isinstance(node, A.Block):
            self.propagate_block(node, f)
        else:
            raise RuntimeError(f"type propagation: unhandled stmt {type(node).__name__}")

    def propagate_expr(self, node: A.Node):
        if node is not None:
            self.expr_type(node)

    # ------------ driver ------------
    def run(self):
        res = self.res
        # Initialise non-main functions with one return slot.
        for f in res.funcs:
            if not f.is_main and not f.return_types:
                f.return_types = [UNKNOWN]
                f.return_count = 1
        for s in res.symbols:
            if s.ty is None:
                s.ty = UNKNOWN
        for it in range(self.max_iters):
            self.iters = it + 1
            self.changed = False
            for f in res.funcs:
                if f.is_main:
                    self.propagate_block(f.node, f)
                else:
                    self.propagate_block(f.node.body, f)
            if not self.changed:
                break
        else:
            raise RuntimeError("type inference did not converge")

        # Finalise unknown types to dynamic / nil.
        for s in res.symbols:
            if s.ty is None or s.ty.kind == "unknown":
                s.ty = DYN
        for sh in self.shapes:
            for k, v in list(sh.fields.items()):
                if v.kind == "unknown":
                    sh.fields[k] = DYN
        for f in res.funcs:
            if f.is_main:
                continue
            if not f.return_types:
                f.return_types = [NIL]
            for i, t in enumerate(f.return_types):
                if t.kind == "unknown":
                    f.return_types[i] = DYN
            f.return_count = max(1, len(f.return_types))
        self._finalise_node_types(res.funcs[0].node, None)
        for f in res.funcs[1:]:
            self._finalise_node_types(f.node.body, f)
        return self

    def _finalise_node_types(self, node: Any, f: Optional[FuncInfo]):
        """Replace lingering UNKNOWN on expressions with DYN (except empty table
        constructors, whose contextual codegen decides their representation)."""
        if isinstance(node, A.Table) and getattr(node, "empty_table", False):
            node.ty = UNKNOWN
        elif hasattr(node, "ty") and getattr(node, "ty").kind == "unknown":
            node.ty = DYN
        if isinstance(node, list):
            for x in node: self._finalise_node_types(x, f)
            return
        if not hasattr(node, "__dataclass_fields__"):
            return
        for name in node.__dataclass_fields__:
            if name in ("ty", "extra_ty", "start_ty", "stop_ty", "step_ty", "arg_types", "ret_types", "sym", "syms", "info", "func", "sym"):
                continue
            val = getattr(node, name, None)
            if isinstance(val, (list, tuple)):
                for x in val:
                    if isinstance(x, tuple):
                        for y in x: self._finalise_node_types(y, f)
                    else:
                        self._finalise_node_types(x, f)
            elif hasattr(val, "__dataclass_fields__"):
                self._finalise_node_types(val, f)


def infer_types(res: Resolver) -> TypeSystem:
    return TypeSystem(res).run()