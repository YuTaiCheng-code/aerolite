from typing import Dict, List, Optional, Set
from . import ast as A

# Global names provided by the runtime. Modules are resolved lazily by Index.
GLOBAL_BUILTINS = {
    "print", "tonumber", "tostring", "type", "assert", "error", "pcall",
    "xpcall", "pairs", "ipairs", "next", "select", "unpack", "rawget",
    "rawset", "rawequal", "rawlen", "getmetatable", "setmetatable",
    "collectgarbage", "math", "string", "table", "io", "os", "_G", "_VERSION",
}
STRING_METHODS = {"byte", "char", "find", "format", "gsub", "len", "lower", "match", "rep", "reverse", "sub", "upper"}
MATH_FUNCS = {"sqrt", "sin", "cos", "tan", "asin", "acos", "atan", "exp", "log", "log10", "sinh", "cosh", "tanh", "log2", "log1p", "expm1", "cbrt", "floor", "ceil", "abs", "pow", "fmod", "atan2", "min", "max", "mod", "modf", "random", "randomseed", "tointeger", "type"}
TABLE_FUNCS = {"concat", "insert", "remove", "sort", "unpack", "pack"}
IO_FUNCS = {"write", "read", "flush", "lines", "open", "close"}
OS_FUNCS = {"clock", "time", "date", "difftime", "getenv", "exit"}
STRING_FUNCS = STRING_METHODS


class Symbol:
    def __init__(self, sid: int, name: str, kind: str, func: "FuncInfo"):
        self.id = sid
        self.name = name
        self.kind = kind  # local / param / loop / global / builtin
        self.func = func
        self.captured = False
        self.is_global = kind == "global"
        self.builtin_path: Optional[str] = None
        self.ty = None
        self.init: Optional[A.Node] = None
        self.cpp = f"v{sid}"

    def __repr__(self):
        return f"Sym({self.id},{self.name},{self.kind})"


class FuncInfo:
    def __init__(self, fid: int, node: A.Node, parent: Optional["FuncInfo"], hint: str, is_main=False):
        self.id = fid
        self.node = node
        self.parent = parent
        self.name_hint = hint
        self.is_main = is_main
        self.params: List[Symbol] = []
        self.locals: List[Symbol] = []
        self.free_symbols: List[Symbol] = []
        self.nested: List["FuncInfo"] = []
        self.vararg = False
        self.uses_vararg = False
        self.return_types: list = []
        self.return_count = 1 if not is_main else 0
        self.cpp = f"fn{fid}"
        self.env_struct = f"Up{fid}"

    def add_free(self, sym: Symbol):
        if sym not in self.free_symbols:
            self.free_symbols.append(sym)

    def __repr__(self):
        return f"Func({self.id},{self.name_hint})"


class Resolver:
    def __init__(self):
        self.symbols: List[Symbol] = []
        self.funcs: List[FuncInfo] = []
        self.globals: Dict[str, Symbol] = {}
        self.builtins: Dict[str, Symbol] = {}
        self.scopes: List[Dict[str, Symbol]] = []
        self.cur: Optional[FuncInfo] = None
        self._inited_globals()

    def _inited_globals(self):
        for name in sorted(GLOBAL_BUILTINS):
            f = FuncInfo(-1, None, None, name)  # owner marker only, not in funcs
            s = self.new_symbol(name, "builtin", f)
            s.builtin_path = name
            self.builtins[name] = s

    def new_symbol(self, name: str, kind: str, func: FuncInfo) -> Symbol:
        s = Symbol(len(self.symbols), name, kind, func)
        self.symbols.append(s)
        if func is not None and func.id >= 0:
            func.locals.append(s)
        return s

    def override_builtin(self, name: str) -> Symbol:
        if name in self.builtins:
            del self.builtins[name]
        return self.global_symbol(name)

    def global_symbol(self, name: str) -> Symbol:
        if name in self.builtins:
            return self.builtins[name]
        s = self.globals.get(name)
        if s is None:
            dummy = FuncInfo(-1, None, None, "<global>")
            s = self.new_symbol(name, "global", dummy)
            self.globals[name] = s
        return s

    def declare(self, name: str, kind: str) -> Symbol:
        s = self.new_symbol(name, kind, self.cur)
        self.scopes[-1][name] = s
        return s

    def lookup(self, name: str) -> Optional[Symbol]:
        for sc in reversed(self.scopes):
            if name in sc:
                return sc[name]
        return self.builtins.get(name) or self.globals.get(name)

    def resolve_var(self, name: str) -> Symbol:
        s = self.lookup(name)
        if s is None:
            s = self.global_symbol(name)
        return s

    def use_symbol(self, sym: Symbol, f: Optional[FuncInfo] = None) -> None:
        f = f or self.cur
        owner = sym.func
        if sym.kind == "builtin" or sym.kind == "global":
            return
        if f is owner:
            return
        sym.captured = True
        # Forward this upvalue through every intervening function.
        step = f
        while step is not None and step is not owner:
            step.add_free(sym)
            step = step.parent

    def push_scope(self):
        self.scopes.append({})

    def pop_scope(self):
        self.scopes.pop()

    def resolve_program(self, chunk: A.Chunk) -> FuncInfo:
        main = FuncInfo(0, chunk, None, "main", is_main=True)
        main.vararg = True
        self.funcs.append(main)
        self.cur = main
        self.scopes = [{}]
        # `arg` is supplied by the runtime and behaves like a normal table.
        arg = self.builtins.get("arg")
        if arg is None:
            arg = self.new_symbol("arg", "builtin", FuncInfo(-1, None, None, "arg"))
            arg.builtin_path = "arg"
            self.builtins["arg"] = arg
        for st in chunk.body:
            self.resolve_stmt(st)
        self.cur = None
        return main

    def resolve_stmt(self, node: A.Node) -> None:
        if isinstance(node, A.Local):
            for e in node.exprs:
                self.resolve_expr(e)
            syms = []
            for name in node.names:
                s = self.declare(name, "local")
                syms.append(s)
            node.syms = syms
        elif isinstance(node, A.LocalFunction):
            s = self.declare(node.name, "local")
            node.sym = s
            # The body sees `s`, so resolve the function after declaration.
            self.resolve_function(node.func)
        elif isinstance(node, A.FunctionDecl):
            tgt = node.target
            if isinstance(tgt, A.Name):
                sym = self.resolve_var(tgt.name)
                tgt.sym = sym
                if sym.kind == "builtin":
                    # defining a global with a builtin name replaces it
                    sym = self.override_builtin(tgt.name)
                    tgt.sym = sym
                node.sym = sym
            else:
                self.resolve_index_parts(tgt)
            self.resolve_function(node.func)
        elif isinstance(node, A.Assign):
            for e in node.exprs:
                self.resolve_expr(e)
            for t in node.targets:
                if isinstance(t, A.Name):
                    sym = self.resolve_var(t.name)
                    if sym.kind == "builtin":
                        sym = self.override_builtin(t.name)
                    t.sym = sym
                    self.use_symbol(sym)
                elif isinstance(t, A.Index):
                    self.resolve_index_parts(t)
                else:
                    raise RuntimeError(f"{node.line}: invalid assignment target")
        elif isinstance(node, A.CallStmt):
            self.resolve_expr(node.call)
        elif isinstance(node, A.Do):
            self.resolve_block(node.body)
        elif isinstance(node, A.While):
            self.resolve_expr(node.cond)
            self.resolve_block(node.body)
        elif isinstance(node, A.Repeat):
            self.push_scope()
            for st in node.body.body:
                self.resolve_stmt(st)
            self.resolve_expr(node.cond)
            self.pop_scope()
        elif isinstance(node, A.If):
            for cond, blk in node.clauses:
                self.resolve_expr(cond)
                self.resolve_block(blk)
            if node.orelse is not None:
                self.resolve_block(node.orelse)
        elif isinstance(node, A.NumericFor):
            self.resolve_expr(node.start)
            self.resolve_expr(node.stop)
            if node.step is not None:
                self.resolve_expr(node.step)
            self.push_scope()
            s = self.declare(node.var, "loop")
            node.sym = s
            for st in node.body.body:
                self.resolve_stmt(st)
            self.pop_scope()
        elif isinstance(node, A.GenericFor):
            for e in node.exprs:
                self.resolve_expr(e)
            self.push_scope()
            syms = [self.declare(n, "loop") for n in node.names]
            node.syms = syms
            for st in node.body.body:
                self.resolve_stmt(st)
            self.pop_scope()
        elif isinstance(node, A.Return):
            for e in node.exprs:
                self.resolve_expr(e)
            if node.exprs and not isinstance(node.exprs[-1], (A.Call, A.MethodCall, A.Vararg)):
                node.expand_last = False
            else:
                node.expand_last = bool(node.exprs)
        elif isinstance(node, A.Break):
            pass
        elif isinstance(node, A.Block):
            self.resolve_block(node)
        else:
            raise RuntimeError(f"unhandled statement {type(node).__name__}")

    def resolve_block(self, block: A.Block):
        self.push_scope()
        for st in block.body:
            self.resolve_stmt(st)
        self.pop_scope()

    def resolve_index_parts(self, node: A.Index):
        self.resolve_expr(node.base)
        self.resolve_expr(node.key)

    def resolve_function(self, fn: A.FunctionExpr) -> FuncInfo:
        parent = self.cur
        info = FuncInfo(len(self.funcs), fn, parent, fn.name_hint)
        info.vararg = fn.vararg
        fn.info = info
        self.funcs.append(info)
        if parent is not None:
            parent.nested.append(info)
        saved_scopes = self.scopes
        saved_cur = self.cur
        self.cur = info
        # Keep enclosing scopes visible for lexical lookup/upvalue capture,
        # but push a fresh scope so this function's locals never leak outward.
        self.scopes = saved_scopes + [{}]
        for p in fn.params:
            s = self.declare(p, "param")
            info.params.append(s)
            fn.param_syms = getattr(fn, "param_syms", []) + [s]
        # Function body shares the scope containing parameters in Lua, but
        # adding an extra block scope is observationally equivalent for locals.
        self.resolve_block(fn.body)
        self.scopes = saved_scopes
        self.cur = saved_cur
        return info

    def resolve_expr(self, node: A.Node) -> None:
        if isinstance(node, (A.Nil, A.Bool, A.Number, A.String)):
            return
        if isinstance(node, A.Name):
            s = self.resolve_var(node.name)
            node.sym = s
            self.use_symbol(s)
            return
        if isinstance(node, A.Vararg):
            f = self.cur
            if not f.vararg:
                raise RuntimeError(f"{node.line}: cannot use '...' outside a vararg function")
            f.uses_vararg = True
            node.func = f
            return
        if isinstance(node, A.Index):
            self.resolve_expr(node.base)
            self.resolve_expr(node.key)
            # special handling for module fields is done by the type system
            return
        if isinstance(node, A.Call):
            self.resolve_expr(node.func)
            for a in node.args:
                self.resolve_expr(a)
            return
        if isinstance(node, A.MethodCall):
            self.resolve_expr(node.obj)
            for a in node.args:
                self.resolve_expr(a)
            return
        if isinstance(node, A.FunctionExpr):
            self.resolve_function(node)
            return
        if isinstance(node, A.Table):
            for kind, key, val in node.fields:
                if kind == "key":
                    self.resolve_expr(key)
                self.resolve_expr(val)
            return
        if isinstance(node, A.BinOp):
            self.resolve_expr(node.left)
            self.resolve_expr(node.right)
            return
        if isinstance(node, A.UnOp):
            self.resolve_expr(node.operand)
            return
        if isinstance(node, A.Paren):
            self.resolve_expr(node.expr)
            return
        raise RuntimeError(f"unhandled expression {type(node).__name__}")


def resolve(chunk: A.Chunk):
    r = Resolver()
    r.resolve_program(chunk)
    return r