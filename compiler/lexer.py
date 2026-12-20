from dataclasses import dataclass
from typing import Any, List

KEYWORDS = {
    "and", "break", "do", "else", "elseif", "end", "false", "for", "function",
    "if", "in", "local", "nil", "not", "or", "repeat", "return", "then",
    "true", "until", "while",
}


@dataclass
class Token:
    kind: str
    value: Any
    line: int
    col: int


class LexError(Exception):
    pass


def _long_level(s: str, pos: int) -> int:
    if pos >= len(s) or s[pos] != "[":
        return -1
    j = pos + 1
    while j < len(s) and s[j] == "=":
        j += 1
    if j < len(s) and s[j] == "[":
        return j - pos - 1
    return -1


class Lexer:
    def __init__(self, src: str, filename: str = "<chunk>"):
        self.src = src
        self.n = len(src)
        self.i = 0
        self.line = 1
        self.col = 1
        self.filename = filename

    def error(self, msg: str) -> "LexError":
        return LexError(f"{self.filename}:{self.line}:{self.col}: {msg}")

    def advance(self, k: int = 1) -> None:
        for _ in range(k):
            if self.i < self.n:
                if self.src[self.i] == "\n":
                    self.line += 1
                    self.col = 1
                else:
                    self.col += 1
                self.i += 1

    def _long_string(self) -> str:
        start_line, start_col = self.line, self.col
        lvl = _long_level(self.src, self.i)
        self.advance(lvl + 2)
        if self.i < self.n and self.src[self.i] == "\n":
            self.advance()
        elif self.i < self.n and self.src[self.i] == "\r":
            self.advance()
            if self.i < self.n and self.src[self.i] == "\n":
                self.advance()
        start = self.i
        close = "]" + "=" * lvl + "]"
        idx = self.src.find(close, self.i)
        if idx < 0:
            raise LexError(f"{self.filename}:{start_line}:{start_col}: unfinished long string")
        content = self.src[start:idx]
        self.advance(idx - self.i + len(close))
        return content

    def _quoted_string(self) -> str:
        q = self.src[self.i]
        start_line, start_col = self.line, self.col
        self.advance()
        out: List[str] = []
        while self.i < self.n:
            c = self.src[self.i]
            if c == q:
                self.advance()
                return "".join(out)
            if c in "\r\n":
                raise LexError(f"{self.filename}:{start_line}:{start_col}: unfinished string")
            if c != "\\":
                out.append(c)
                self.advance()
                continue
            self.advance()
            if self.i >= self.n:
                break
            e = self.src[self.i]
            simple = {"a": "\a", "b": "\b", "f": "\f", "n": "\n", "r": "\r", "t": "\t", "v": "\v", "\\": "\\", '"': '"', "'": "'"}
            if e in simple:
                out.append(simple[e]); self.advance()
            elif e == "\n":
                out.append("\n"); self.advance()
            elif e == "\r":
                out.append("\n"); self.advance()
                if self.i < self.n and self.src[self.i] == "\n":
                    self.advance()
            elif e == "z":
                self.advance()
                while self.i < self.n and self.src[self.i].isspace():
                    self.advance()
            elif e == "x":
                self.advance()
                hx = self.src[self.i:self.i + 2]
                if len(hx) != 2 or any(ch not in "0123456789abcdefABCDEF" for ch in hx):
                    raise self.error("hexadecimal digit expected")
                out.append(chr(int(hx, 16))); self.advance(2)
            elif e.isdigit():
                j = self.i
                while j < self.n and j < self.i + 3 and self.src[j].isdigit():
                    j += 1
                v = int(self.src[self.i:j])
                if v > 255:
                    raise self.error("decimal escape too large")
                out.append(chr(v)); self.advance(j - self.i)
            elif e == "u" and self.i + 1 < self.n and self.src[self.i + 1] == "{":
                self.advance(2)
                j = self.i
                while j < self.n and self.src[j] != "}":
                    j += 1
                if j >= self.n:
                    raise self.error("unfinished unicode escape")
                hx = self.src[self.i:j]
                if not hx or any(ch not in "0123456789abcdefABCDEF" for ch in hx):
                    raise self.error("invalid unicode escape")
                cp = int(hx, 16)
                if cp > 0x10FFFF:
                    raise self.error("unicode value too large")
                out.append(chr(cp)); self.advance(j - self.i + 1)
            else:
                raise self.error(f"invalid escape sequence '\\{e}'")
        raise LexError(f"{self.filename}:{start_line}:{start_col}: unfinished string")

    def _number(self) -> Any:
        s = self.src
        start = self.i
        if s.startswith(("0x", "0X"), self.i):
            self.advance(2)
            had_digit = False
            while self.i < self.n and s[self.i] in "0123456789abcdefABCDEF":
                self.advance(); had_digit = True
            is_float = False
            if self.i < self.n and s[self.i] == ".":
                is_float = True; self.advance()
                while self.i < self.n and s[self.i] in "0123456789abcdefABCDEF":
                    self.advance(); had_digit = True
            if self.i < self.n and s[self.i] in "pP":
                is_float = True; self.advance()
                if self.i < self.n and s[self.i] in "+-":
                    self.advance()
                while self.i < self.n and s[self.i].isdigit():
                    self.advance()
            text = s[start:self.i]
            if not had_digit:
                raise self.error("malformed number")
            try:
                return float.fromhex(text) if is_float else int(text, 16)
            except ValueError:
                raise self.error("malformed number")
        while self.i < self.n and s[self.i].isdigit():
            self.advance()
        is_float = False
        if self.i < self.n and s[self.i] == "." and not s.startswith("..", self.i):
            is_float = True; self.advance()
            while self.i < self.n and s[self.i].isdigit():
                self.advance()
        if self.i < self.n and s[self.i] in "eE":
            is_float = True; self.advance()
            if self.i < self.n and s[self.i] in "+-":
                self.advance()
            j = self.i
            while self.i < self.n and s[self.i].isdigit():
                self.advance()
            if j == self.i:
                raise self.error("malformed number")
        text = s[start:self.i]
        try:
            return float(text) if is_float else int(text, 10)
        except ValueError:
            raise self.error("malformed number")

    def tokens(self) -> List[Token]:
        toks: List[Token] = []
        while self.i < self.n:
            c = self.src[self.i]
            if c in " \t\r\n\v\f":
                self.advance(); continue
            line, col = self.line, self.col
            if c == "-" and self.i + 1 < self.n and self.src[self.i + 1] == "-":
                self.advance(2)
                if _long_level(self.src, self.i) >= 0:
                    self._long_string()
                else:
                    while self.i < self.n and self.src[self.i] not in "\r\n":
                        self.advance()
                continue
            if c == "[" and _long_level(self.src, self.i) >= 0:
                val = self._long_string()
                toks.append(Token("STRING", val, line, col)); continue
            if c in "'\"":
                val = self._quoted_string()
                toks.append(Token("STRING", val, line, col)); continue
            if c.isdigit() or (c == "." and self.i + 1 < self.n and self.src[self.i + 1].isdigit()):
                val = self._number()
                toks.append(Token("NUMBER", val, line, col)); continue
            if c.isalpha() or c == "_":
                j = self.i
                while self.i < self.n and (self.src[self.i].isalnum() or self.src[self.i] == "_"):
                    self.advance()
                text = self.src[j:self.i]
                toks.append(Token(text if text in KEYWORDS else "NAME", text, line, col)); continue
            matched = None
            for op in ("...", "..", "==", "~=", "<=", ">=", "<<", ">>", "//", "::"):
                if self.src.startswith(op, self.i):
                    matched = op; break
            if matched:
                self.advance(len(matched)); toks.append(Token(matched, matched, line, col)); continue
            if c in "+-*/%^#&~|<>=(){}[];:,.":
                self.advance(); toks.append(Token(c, c, line, col)); continue
            raise self.error(f"unexpected character {c!r}")
        toks.append(Token("EOF", "", self.line, self.col))
        return toks


def lex(src: str, filename: str = "<chunk>") -> List[Token]:
    return Lexer(src, filename).tokens()