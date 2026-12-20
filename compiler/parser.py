from typing import List, Optional, Tuple
from .lexer import Token, lex
from . import ast as A


class ParseError(Exception):
    pass


BLOCK_END = {"end", "else", "elseif", "until", "EOF"}

BIN_PREC = {
    "or": (1, 2),
    "and": (2, 3),
    "<": (3, 4), ">": (3, 4), "<=": (3, 4), ">=": (3, 4), "~=": (3, 4), "==": (3, 4),
    "|": (4, 5),
    "~": (5, 6),
    "&": (6, 7),
    "<<": (7, 8), ">>": (7, 8),
    "..": (8, 8),  # right associative
    "+": (9, 10), "-": (9, 10),
    "*": (10, 11), "/": (10, 11), "//": (10, 11), "%": (10, 11),
    "^": (12, 12),  # right associative
}
UNARY_PREC = 11


class Parser:
    def __init__(self, src: str, filename: str = "<chunk>"):
        self.filename = filename
        self.toks = lex(src, filename)
        self.p = 0

    def cur(self) -> Token:
        return self.toks[self.p]

    def peek(self, k: int = 1) -> Token:
        j = self.p + k
        return self.toks[j] if j < len(self.toks) else self.toks[-1]

    def error(self, msg: str, tok: Optional[Token] = None) -> ParseError:
        t = tok or self.cur()
        return ParseError(f"{self.filename}:{t.line}:{t.col}: {msg} (near {t.value!r})")

    def accept(self, kind: str) -> Optional[Token]:
        if self.cur().kind == kind:
            t = self.cur(); self.p += 1; return t
        return None

    def expect(self, kind: str) -> Token:
        t = self.cur()
        if t.kind != kind:
            raise self.error(f"'{kind}' expected")
        self.p += 1
        return t

    def expect_name(self) -> str:
        return self.expect("NAME").value

    # ---------------- blocks / statements ----------------
    def parse_chunk(self) -> A.Chunk:
        body = self.parse_block()
        self.expect("EOF")
        return A.Chunk(line=1, col=1, body=body.body)

    def parse_block(self) -> A.Block:
        start = self.cur()
        stmts = []
        while self.cur().kind not in BLOCK_END:
            if self.accept(";"):
                continue
            if self.cur().kind == "return":
                stmts.append(self.parse_return())
                self.accept(";")
                break
            stmts.append(self.parse_statement())
            self.accept(";")
        return A.Block(line=start.line, col=start.col, body=stmts)

    def parse_return(self) -> A.Return:
        t = self.expect("return")
        if self.cur().kind in BLOCK_END or self.cur().kind == ";":
            return A.Return(line=t.line, col=t.col, exprs=[])
        exprs = self.parse_exprlist()
        return A.Return(line=t.line, col=t.col, exprs=exprs)

    def parse_statement(self) -> A.Node:
        t = self.cur()
        k = t.kind
        if k == "local":
            return self.parse_local()
        if k == "function":
            return self.parse_function_decl()
        if k == "if":
            return self.parse_if()
        if k == "while":
            self.p += 1
            cond = self.parse_expr()
            self.expect("do")
            body = self.parse_block()
            self.expect("end")
            return A.While(line=t.line, col=t.col, cond=cond, body=body)
        if k == "do":
            self.p += 1
            body = self.parse_block()
            self.expect("end")
            return A.Do(line=t.line, col=t.col, body=body)
        if k == "repeat":
            self.p += 1
            body = self.parse_block()
            self.expect("until")
            cond = self.parse_expr()
            return A.Repeat(line=t.line, col=t.col, body=body, cond=cond)
        if k == "for":
            return self.parse_for()
        if k == "break":
            self.p += 1
            return A.Break(line=t.line, col=t.col)
        return self.parse_expr_statement()

    def parse_local(self) -> A.Node:
        t = self.expect("local")
        if self.accept("function"):
            name = self.expect_name()
            fn = self.parse_funcbody(f"local::{name}")
            return A.LocalFunction(line=t.line, col=t.col, name=name, func=fn)
        names = [self.expect_name()]
        self.skip_attribute()
        while self.accept(","):
            names.append(self.expect_name())
            self.skip_attribute()
        exprs: List[A.Node] = []
        if self.accept("="):
            exprs = self.parse_exprlist()
        return A.Local(line=t.line, col=t.col, names=names, exprs=exprs)

    def skip_attribute(self):
        if self.accept("<"):
            self.expect_name()
            self.expect(">")

    def parse_function_decl(self) -> A.FunctionDecl:
        t = self.expect("function")
        base_tok = self.expect("NAME")
        target: A.Node = A.Name(line=base_tok.line, col=base_tok.col, name=base_tok.value)
        hint = base_tok.value
        while self.accept("."):
            nt = self.expect("NAME")
            hint += "." + nt.value
            target = A.Index(line=nt.line, col=nt.col, base=target,
                             key=A.String(line=nt.line, col=nt.col, value=nt.value))
        method = False
        if self.accept(":"):
            nt = self.expect("NAME")
            hint += ":" + nt.value
            target = A.Index(line=nt.line, col=nt.col, base=target,
                             key=A.String(line=nt.line, col=nt.col, value=nt.value))
            method = True
        fn = self.parse_funcbody(hint)
        if method:
            fn.params.insert(0, "self")
        return A.FunctionDecl(line=t.line, col=t.col, target=target, func=fn)

    def parse_funcbody(self, hint: str) -> A.FunctionExpr:
        t = self.expect("(")
        params: List[str] = []
        vararg = False
        if not self.accept(")"):
            while True:
                if self.accept("..."):
                    vararg = True
                    self.expect(")")
                    break
                params.append(self.expect_name())
                if self.accept(")"):
                    break
                self.expect(",")
        body = self.parse_block()
        self.expect("end")
        return A.FunctionExpr(line=t.line, col=t.col, params=params, vararg=vararg, body=body, name_hint=hint)

    def parse_if(self) -> A.If:
        t = self.expect("if")
        clauses: List[Tuple[A.Node, A.Block]] = []
        cond = self.parse_expr()
        self.expect("then")
        clauses.append((cond, self.parse_block()))
        while self.accept("elseif"):
            cond = self.parse_expr()
            self.expect("then")
            clauses.append((cond, self.parse_block()))
        orelse = None
        if self.accept("else"):
            orelse = self.parse_block()
        self.expect("end")
        return A.If(line=t.line, col=t.col, clauses=clauses, orelse=orelse)

    def parse_for(self) -> A.Node:
        t = self.expect("for")
        first = self.expect_name()
        if self.accept("="):
            start = self.parse_expr()
            self.expect(",")
            stop = self.parse_expr()
            step = None
            if self.accept(","):
                step = self.parse_expr()
            self.expect("do")
            body = self.parse_block()
            self.expect("end")
            return A.NumericFor(line=t.line, col=t.col, var=first, start=start, stop=stop, step=step, body=body)
        names = [first]
        while self.accept(","):
            names.append(self.expect_name())
        self.expect("in")
        exprs = self.parse_exprlist()
        self.expect("do")
        body = self.parse_block()
        self.expect("end")
        return A.GenericFor(line=t.line, col=t.col, names=names, exprs=exprs, body=body)

    def parse_expr_statement(self) -> A.Node:
        t = self.cur()
        first = self.parse_prefixexp()
        if self.cur().kind in ("=", ","):
            targets = [first]
            while self.accept(","):
                targets.append(self.parse_prefixexp())
            for target in targets:
                if not isinstance(target, (A.Name, A.Index)):
                    raise self.error("assignment target expected")
            self.expect("=")
            exprs = self.parse_exprlist()
            return A.Assign(line=t.line, col=t.col, targets=targets, exprs=exprs)
        if not isinstance(first, (A.Call, A.MethodCall)):
            raise self.error("function call or assignment expected", t)
        return A.CallStmt(line=t.line, col=t.col, call=first)

    def parse_exprlist(self) -> List[A.Node]:
        out = [self.parse_expr()]
        while self.accept(","):
            out.append(self.parse_expr())
        return out

    # ---------------- expressions ----------------
    def parse_expr(self, min_bp: int = 0) -> A.Node:
        t = self.cur()
        if t.kind in ("not", "-", "#", "~"):
            self.p += 1
            operand = self.parse_expr(UNARY_PREC)
            lhs: A.Node = A.UnOp(line=t.line, col=t.col, op=t.kind, operand=operand)
        else:
            lhs = self.parse_simple()
        while True:
            op = self.cur().kind
            if op not in BIN_PREC:
                break
            lbp, rbp = BIN_PREC[op]
            if lbp < min_bp:
                break
            ot = self.cur(); self.p += 1
            rhs = self.parse_expr(rbp)
            lhs = A.BinOp(line=ot.line, col=ot.col, op=op, left=lhs, right=rhs)
        return lhs

    def parse_simple(self) -> A.Node:
        t = self.cur()
        k = t.kind
        if k == "nil":
            self.p += 1; return A.Nil(line=t.line, col=t.col)
        if k == "true":
            self.p += 1; return A.Bool(line=t.line, col=t.col, value=True)
        if k == "false":
            self.p += 1; return A.Bool(line=t.line, col=t.col, value=False)
        if k == "NUMBER":
            self.p += 1; return A.Number(line=t.line, col=t.col, value=t.value)
        if k == "STRING":
            self.p += 1; return A.String(line=t.line, col=t.col, value=t.value)
        if k == "...":
            self.p += 1; return A.Vararg(line=t.line, col=t.col)
        if k == "function":
            self.p += 1; return self.parse_funcbody("anonymous")
        if k == "{":
            return self.parse_table()
        if k in ("NAME", "("):
            return self.parse_prefixexp()
        raise self.error("expression expected")

    def parse_prefixexp(self) -> A.Node:
        t = self.cur()
        if t.kind == "NAME":
            self.p += 1
            node: A.Node = A.Name(line=t.line, col=t.col, name=t.value)
        elif t.kind == "(":
            self.p += 1
            inner = self.parse_expr()
            self.expect(")")
            node = A.Paren(line=t.line, col=t.col, expr=inner)
        else:
            raise self.error("unexpected symbol")
        while True:
            k = self.cur().kind
            if k == "[":
                bt = self.cur(); self.p += 1
                key = self.parse_expr()
                self.expect("]")
                node = A.Index(line=bt.line, col=bt.col, base=node, key=key)
            elif k == ".":
                bt = self.cur(); self.p += 1
                nt = self.cur(); self.expect("NAME")
                node = A.Index(line=bt.line, col=bt.col, base=node,
                               key=A.String(line=nt.line, col=nt.col, value=nt.value))
            elif k == ":":
                bt = self.cur(); self.p += 1
                nt = self.cur(); self.expect("NAME")
                args = self.parse_call_args()
                node = A.MethodCall(line=bt.line, col=bt.col, obj=node, name=nt.value, args=args)
            elif k in ("(", "{", "STRING"):
                bt = self.cur()
                args = self.parse_call_args()
                node = A.Call(line=bt.line, col=bt.col, func=node, args=args)
            else:
                break
        return node

    def parse_call_args(self) -> List[A.Node]:
        t = self.cur()
        if t.kind == "(":
            self.p += 1
            args: List[A.Node] = []
            if not self.accept(")"):
                args = self.parse_exprlist()
                self.expect(")")
            return args
        if t.kind == "{":
            return [self.parse_table()]
        if t.kind == "STRING":
            self.p += 1
            return [A.String(line=t.line, col=t.col, value=t.value)]
        raise self.error("function arguments expected")

    def parse_table(self) -> A.Table:
        t = self.expect("{")
        fields: List[Tuple[str, object, A.Node]] = []
        while self.cur().kind != "}":
            if self.accept("["):
                key = self.parse_expr()
                self.expect("]")
                self.expect("=")
                val = self.parse_expr()
                fields.append(("key", key, val))
            elif self.cur().kind == "NAME" and self.peek().kind == "=":
                nt = self.cur(); self.p += 2
                val = self.parse_expr()
                fields.append(("named", nt.value, val))
            else:
                fields.append(("pos", None, self.parse_expr()))
            if self.accept(",") or self.accept(";"):
                continue
            break
        self.expect("}")
        return A.Table(line=t.line, col=t.col, fields=fields)


def parse(src: str, filename: str = "<chunk>") -> A.Chunk:
    return Parser(src, filename).parse_chunk()