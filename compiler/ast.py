from dataclasses import dataclass, field
from typing import Any, List, Optional, Tuple


@dataclass
class Node:
    line: int = 0
    col: int = 0


# ---------------- statements ----------------
@dataclass
class Chunk(Node):
    body: List[Node] = field(default_factory=list)


@dataclass
class Block(Node):
    body: List[Node] = field(default_factory=list)


@dataclass
class Local(Node):
    names: List[str] = field(default_factory=list)
    exprs: List[Node] = field(default_factory=list)


@dataclass
class LocalFunction(Node):
    name: str = ""
    func: Optional[Node] = None


@dataclass
class Assign(Node):
    targets: List[Node] = field(default_factory=list)
    exprs: List[Node] = field(default_factory=list)


@dataclass
class CallStmt(Node):
    call: Optional[Node] = None


@dataclass
class Do(Node):
    body: Optional[Block] = None


@dataclass
class While(Node):
    cond: Optional[Node] = None
    body: Optional[Block] = None


@dataclass
class Repeat(Node):
    body: Optional[Block] = None
    cond: Optional[Node] = None


@dataclass
class If(Node):
    clauses: List[Tuple[Node, Block]] = field(default_factory=list)
    orelse: Optional[Block] = None


@dataclass
class NumericFor(Node):
    var: str = ""
    start: Optional[Node] = None
    stop: Optional[Node] = None
    step: Optional[Node] = None
    body: Optional[Block] = None


@dataclass
class GenericFor(Node):
    names: List[str] = field(default_factory=list)
    exprs: List[Node] = field(default_factory=list)
    body: Optional[Block] = None


@dataclass
class FunctionDecl(Node):
    target: Optional[Node] = None  # Name or Index chain
    func: Optional[Node] = None


@dataclass
class Return(Node):
    exprs: List[Node] = field(default_factory=list)


@dataclass
class Break(Node):
    pass


# ---------------- expressions ----------------
@dataclass
class Expr(Node):
    pass


@dataclass
class Nil(Expr):
    pass


@dataclass
class Bool(Expr):
    value: bool = False


@dataclass
class Number(Expr):
    value: Any = 0


@dataclass
class String(Expr):
    value: str = ""


@dataclass
class Vararg(Expr):
    pass


@dataclass
class Name(Expr):
    name: str = ""


@dataclass
class Index(Expr):
    base: Node = None
    key: Node = None


@dataclass
class Call(Expr):
    func: Node = None
    args: List[Node] = field(default_factory=list)


@dataclass
class MethodCall(Expr):
    obj: Node = None
    name: str = ""
    args: List[Node] = field(default_factory=list)


@dataclass
class FunctionExpr(Expr):
    params: List[str] = field(default_factory=list)
    vararg: bool = False
    body: Optional[Block] = None
    name_hint: str = ""


@dataclass
class Table(Expr):
    # each item: ("pos", None, expr) | ("named", name, expr) | ("key", key_expr, value_expr)
    fields: List[Tuple[str, Any, Node]] = field(default_factory=list)


@dataclass
class BinOp(Expr):
    op: str = ""
    left: Node = None
    right: Node = None


@dataclass
class UnOp(Expr):
    op: str = ""
    operand: Node = None


@dataclass
class Paren(Expr):
    expr: Node = None


@dataclass
class TableField:
    pass