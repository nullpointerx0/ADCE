"""A parser for the policy expressions PostgreSQL stores.

The verifier proves what the database actually enforces, so it reads each
policy back from ``pg_policy`` with ``pg_get_expr`` and parses that text, not
the text the installer sent (POLICY_COMPILER.md section 8, gate decision of
2026-11-20). PostgreSQL normalises an expression when it stores it: it adds
parentheses and casts, and splits a join into ``FROM (a JOIN b ON (...))``.
The grammar here covers that normalised form for the expressions a policy may
contain; anything outside it is a ``ParseError``, which the verifier reports
as a failure rather than guessing.

The result is a small tree of frozen dataclasses (``Expr``). Nothing here
knows about consent: the SMT encoder gives the tree its meaning.
"""

import re
from dataclasses import dataclass


class ParseError(ValueError):
    """The text is outside the supported grammar."""


# ---------------------------------------------------------------- the tree

@dataclass(frozen=True)
class Column:
    alias: str | None  # table name or alias as written, e.g. "txn" or "a"; None if unqualified
    name: str


@dataclass(frozen=True)
class Literal:
    value: object  # str, int, float, bool or None
    type: str | None  # the cast PostgreSQL attached, e.g. "text", or None


@dataclass(frozen=True)
class Call:
    name: str  # lower case, schema stripped: "clock_timestamp"
    args: tuple  # positional arguments, Expr
    named: tuple = ()  # (name, Expr) pairs, e.g. (("days", ...),)


@dataclass(frozen=True)
class Cast:
    expr: object
    type: str


@dataclass(frozen=True)
class Binary:
    op: str  # one of = <> < <= > >= + - * /
    left: object
    right: object


@dataclass(frozen=True)
class BoolOp:
    op: str  # "AND" or "OR"
    args: tuple


@dataclass(frozen=True)
class Not:
    arg: object


@dataclass(frozen=True)
class IsNull:
    arg: object
    negated: bool  # IS NOT NULL


@dataclass(frozen=True)
class Table:
    schema: str
    name: str
    alias: str


@dataclass(frozen=True)
class Join:
    left: object  # Table or Join
    right: Table
    on: object


@dataclass(frozen=True)
class Exists:
    source: object  # Table or Join
    where: object | None


# ---------------------------------------------------------------- tokens

_TOKEN = re.compile(
    r"""
    (?P<ws>\s+)
  | (?P<string>'(?:[^']|'')*')
  | (?P<number>\d+(?:\.\d+)?)
  | (?P<op>=>|::|<>|!=|<=|>=|[=<>+\-*/(),.])
  | (?P<ident>"(?:[^"]|"")*"|[A-Za-z_][A-Za-z0-9_$]*)
    """,
    re.VERBOSE,
)

KEYWORDS = {"select", "from", "where", "join", "inner", "on", "and", "or", "not",
            "exists", "is", "null", "true", "false", "as"}
# Multi-word type names PostgreSQL writes in casts.
MULTIWORD_TYPES = (
    ("timestamp", "with", "time", "zone"),
    ("timestamp", "without", "time", "zone"),
    ("double", "precision"),
    ("character", "varying"),
)


def _tokenise(text: str) -> list[tuple[str, str]]:
    tokens, pos = [], 0
    while pos < len(text):
        m = _TOKEN.match(text, pos)
        if not m:
            raise ParseError(f"unexpected character {text[pos]!r} at {pos}")
        pos = m.end()
        kind = m.lastgroup
        if kind == "ws":
            continue
        value = m.group(kind)
        if kind == "ident":
            if value.startswith('"'):
                value = value[1:-1].replace('""', '"')
            elif value.lower() in KEYWORDS:
                kind, value = "kw", value.lower()
            else:
                value = value.lower()
        tokens.append((kind, value))
    tokens.append(("end", ""))
    return tokens


class _Parser:
    def __init__(self, text: str):
        self.tokens = _tokenise(text)
        self.i = 0

    # --- helpers
    def peek(self, offset: int = 0) -> tuple[str, str]:
        return self.tokens[min(self.i + offset, len(self.tokens) - 1)]

    def take(self) -> tuple[str, str]:
        tok = self.tokens[self.i]
        self.i += 1
        return tok

    def accept(self, kind: str, value: str | None = None) -> bool:
        k, v = self.peek()
        if k == kind and (value is None or v == value):
            self.i += 1
            return True
        return False

    def expect(self, kind: str, value: str | None = None) -> str:
        k, v = self.take()
        if k != kind or (value is not None and v != value):
            raise ParseError(f"expected {value or kind}, found {v or k!r}")
        return v

    # --- expressions, lowest precedence first
    def expression(self):
        return self.or_expr()

    def or_expr(self):
        args = [self.and_expr()]
        while self.accept("kw", "or"):
            args.append(self.and_expr())
        return args[0] if len(args) == 1 else BoolOp("OR", tuple(args))

    def and_expr(self):
        args = [self.not_expr()]
        while self.accept("kw", "and"):
            args.append(self.not_expr())
        return args[0] if len(args) == 1 else BoolOp("AND", tuple(args))

    def not_expr(self):
        if self.accept("kw", "not"):
            return Not(self.not_expr())
        return self.comparison()

    def comparison(self):
        left = self.additive()
        k, v = self.peek()
        if k == "op" and v in ("=", "<>", "!=", "<", "<=", ">", ">="):
            self.take()
            return Binary("<>" if v == "!=" else v, left, self.additive())
        if self.accept("kw", "is"):
            negated = self.accept("kw", "not")
            self.expect("kw", "null")
            return IsNull(left, negated)
        return left

    def additive(self):
        left = self.multiplicative()
        while self.peek()[0] == "op" and self.peek()[1] in ("+", "-"):
            op = self.take()[1]
            left = Binary(op, left, self.multiplicative())
        return left

    def multiplicative(self):
        left = self.postfix()
        while self.peek()[0] == "op" and self.peek()[1] in ("*", "/"):
            op = self.take()[1]
            left = Binary(op, left, self.postfix())
        return left

    def postfix(self):
        expr = self.primary()
        while self.accept("op", "::"):
            expr = self._attach_cast(expr, self.type_name())
        return expr

    @staticmethod
    def _attach_cast(expr, type_name):
        # A literal keeps its cast as its type; anything else becomes a Cast.
        if isinstance(expr, Literal) and expr.type is None:
            return Literal(expr.value, type_name)
        return Cast(expr, type_name)

    def type_name(self) -> str:
        for words in MULTIWORD_TYPES:
            if all(self.peek(n) in (("ident", w), ("kw", w)) for n, w in enumerate(words)):
                self.i += len(words)
                return " ".join(words)
        name = self.expect("ident")
        if self.accept("op", "."):
            name = f"{name}.{self.expect('ident')}"
        if self.accept("op", "("):  # numeric(14,2), character varying(64)
            while not self.accept("op", ")"):
                self.take()
        return name

    def primary(self):
        k, v = self.peek()
        if k == "op" and v == "(":
            self.take()
            if self.peek() == ("kw", "select"):
                raise ParseError("a scalar subquery is outside the supported grammar")
            inner = self.expression()
            self.expect("op", ")")
            return inner
        if k == "op" and v == "-" and self.peek(1)[0] == "number":
            self.take()
            return self._number(self.take()[1], negative=True)
        if k == "kw" and v == "exists":
            self.take()
            return self.exists()
        if k == "string":
            self.take()
            return Literal(v[1:-1].replace("''", "'"), None)
        if k == "number":
            self.take()
            return self._number(v)
        if k == "kw" and v in ("true", "false"):
            self.take()
            return Literal(v == "true", "boolean")
        if k == "kw" and v == "null":
            self.take()
            return Literal(None, None)
        if k == "ident":
            return self.identifier()
        raise ParseError(f"unexpected {v or k!r}")

    @staticmethod
    def _number(text: str, negative: bool = False) -> Literal:
        value = float(text) if "." in text else int(text)
        return Literal(-value if negative else value, None)

    def identifier(self):
        parts = [self.take()[1]]
        while self.accept("op", "."):
            parts.append(self.expect("ident"))
        if self.peek() == ("op", "("):
            return self.call(parts[-1])
        if len(parts) == 1:
            # PostgreSQL leaves a column unqualified when only one table is in
            # scope, as at the top level of a policy; the encoder resolves it.
            return Column(None, parts[0])
        if len(parts) == 2:
            return Column(parts[0], parts[1])
        if len(parts) == 3:  # schema.table.column
            return Column(parts[1], parts[2])
        raise ParseError(f"column reference {'.'.join(parts)!r}")

    def call(self, name: str):
        self.expect("op", "(")
        args, named = [], []
        if not self.accept("op", ")"):
            while True:
                if self.peek()[0] == "ident" and self.peek(1) == ("op", "=>"):
                    key = self.take()[1]
                    self.take()
                    named.append((key, self.expression()))
                else:
                    args.append(self.expression())
                if self.accept("op", ")"):
                    break
                self.expect("op", ",")
        return Call(name, tuple(args), tuple(named))

    def exists(self):
        self.expect("op", "(")
        self.expect("kw", "select")
        self.expect("number", "1")
        self.expect("kw", "from")
        source = self.from_item()
        where = None
        if self.accept("kw", "where"):
            where = self.expression()
        self.expect("op", ")")
        return Exists(source, where)

    def from_item(self):
        if self.accept("op", "("):
            item = self.from_item()
            self.expect("op", ")")
        else:
            item = self.table()
        while self.peek() in (("kw", "join"), ("kw", "inner")):
            self.accept("kw", "inner")
            self.expect("kw", "join")
            right = self.table()
            self.expect("kw", "on")
            item = Join(item, right, self.expression())
        return item

    def table(self) -> Table:
        schema = self.expect("ident")
        self.expect("op", ".")
        name = self.expect("ident")
        self.accept("kw", "as")
        alias = name
        if self.peek()[0] == "ident":
            alias = self.take()[1]
        return Table(schema, name, alias)


def parse(text: str):
    """Parse one policy expression as ``pg_get_expr`` prints it."""
    parser = _Parser(text)
    expr = parser.expression()
    if parser.peek()[0] != "end":
        raise ParseError(f"trailing input at {parser.peek()[1]!r}")
    return expr


def to_json(expr):
    """The tree as plain JSON, for the policy_version record."""
    if isinstance(expr, tuple):
        return [to_json(e) for e in expr]
    if hasattr(expr, "__dataclass_fields__"):
        return {"node": type(expr).__name__,
                **{name: to_json(getattr(expr, name)) for name in expr.__dataclass_fields__}}
    return expr
