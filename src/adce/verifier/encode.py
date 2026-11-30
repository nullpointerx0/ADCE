# Flow: the verifier translates policy SQL before checking it with Z3.
# Reads: parsed expressions and column information passed by the verifier.
# Writes: no PostgreSQL or MongoDB data; it constructs solver expressions in memory.
# Security: unknown SQL and SQL NULL cannot quietly become permission.
# Demo: The verifier.
"""SQL meaning, in SMT, for the expressions ``sqlexpr`` parses.

A ``World`` holds the symbols one proof talks about: the evaluation instant
``t``, the declared purpose, one governed row, and the consent tables as
uninterpreted sorts whose columns are functions. ``encode`` turns a parsed
policy expression into a pair ``(T, F)``: the conditions under which SQL
evaluates it to TRUE and to FALSE. Neither holding is SQL's NULL. A policy
admits a row exactly when its expression is TRUE.

Modelling choices, each stated because the proof is only as good as them:

- Times are integers, seconds. ``clock_timestamp()`` is the evaluation
  instant ``t`` (DECISIONS.md D7); every call in one evaluation is the same
  ``t``, although PostgreSQL's calls differ by microseconds. ``now()`` and
  ``transaction_timestamp()`` are a separate instant ``t_tx <= t``, so a
  policy that reads them is not the policy the specification describes.
- Identifiers (uuid) are an uninterpreted sort compared only for equality.
  Codes and text are strings. ``artefact_status`` is an enumeration.
- A column is NULL only if the catalog says it is nullable. The purpose
  setting is NULL when never declared and '' after a transaction-local
  setting ends; both are modelled (NULL as a flag, '' as a string).
- ``NULLIF``, ``COALESCE`` and a cast of text to an integer are modelled for the staleness bound
  (F1). The cast reads the digits (``str.to_int``). A text that is not a non-negative integer within
  32 bits is an *error* in PostgreSQL (the statement raises and returns nothing), not a NULL, so the
  encoder collects the conditions under which evaluation raises and the whole expression is then
  neither TRUE nor FALSE. That is exact where the raising operand is evaluated first, as the
  staleness conjunct is, and conservative elsewhere. (A negative integer is read as an error here; in
  PostgreSQL it is a valid number that no age is below, so it admits nothing either way.)
- Anything outside these cases raises ``Unsupported``, which the verifier
  reports as a failure rather than guessing a meaning.
"""

from dataclasses import dataclass, field

import z3

from adce.verifier import sqlexpr as q


class Unsupported(ValueError):
    """The expression uses SQL this encoder gives no meaning to.

    Viva: Signals that a SQL expression or type has no supported solver meaning. The verifier treats
    it as UNKNOWN rather than guessing."""


SECONDS = {"weeks": 604800, "days": 86400, "hours": 3600, "mins": 60, "secs": 1}
STATUS_VALUES = ("ACTIVE", "WITHDRAWN", "EXPIRED", "SUPERSEDED")
CONSENT_TABLES = ("consent_artefact", "artefact_purpose", "artefact_category",
                  "consent_artefact_history", "artefact_purpose_history", "artefact_category_history")

# The catalog types a policy may compare, and the sort each becomes.
TIME_TYPES = {"timestamp with time zone", "timestamp without time zone", "date"}
INT_TYPES = {"integer", "bigint", "smallint"}
REAL_TYPES = {"numeric", "double precision", "real"}
TEXT_TYPES = {"text", "character varying", "character"}


@dataclass
class Value:
    """Holds a solver expression, its NULL flag and its type. This in-memory value does not access a
    database."""
    expr: z3.ExprRef
    null: z3.BoolRef
    kind: str  # "time", "int", "real", "text", "id", "status", "bool"


_STATUS: list = []


def _status_sort():
    # Z3 refuses to declare an enumeration twice in one context, so the
    # artefact_status sort is declared once and shared by every proof.
    if not _STATUS:
        sort, values = z3.EnumSort("Status", STATUS_VALUES)
        _STATUS.extend([sort, dict(zip(STATUS_VALUES, values))])
    return _STATUS[0], _STATUS[1]


@dataclass
class World:
    """The symbols of one proof. ``columns`` maps a table name to its catalog
    columns, ``{name: (data_type, nullable)}``; it must include the governed
    table and the three consent tables a policy reads.

    Viva: Holds the symbols and column metadata for one proof. It models rows and settings in memory
    and does not read or write a database."""

    table: str  # governed table name, e.g. "txn"
    columns: dict
    t: z3.ArithRef = field(init=False)
    t_tx: z3.ArithRef = field(init=False)
    purpose: z3.SeqRef = field(init=False)
    purpose_null: z3.BoolRef = field(init=False)

    def __post_init__(self):
        self.Id = z3.DeclareSort("Id")
        self.Status, self.status = _status_sort()
        self.sorts = {name: z3.DeclareSort(name) for name in CONSENT_TABLES}
        self.t, self.t_tx = z3.Int("t"), z3.Int("t_tx")
        self.purpose = z3.String("purpose")
        self.purpose_null = z3.Bool("purpose_is_null")
        self._functions: dict = {}
        self._row: dict = {}
        self._settings: dict = {}

    # --- sorts and symbols
    def kind_of(self, table: str, column: str) -> str:
        """Take a table and column and return its supported model type. Raise Unsupported if the
        catalog type or column cannot be modeled. It reads supplied metadata only."""
        if column not in self.columns.get(table, {}):
            raise Unsupported(f"no column {table}.{column}")
        data_type = self.columns[table][column][0]
        if data_type == "uuid":
            return "id"
        if data_type in TIME_TYPES:
            return "time"
        if data_type in INT_TYPES:
            return "int"
        if data_type in REAL_TYPES:
            return "real"
        if data_type in TEXT_TYPES or data_type == "character":
            return "text"
        if data_type == "boolean":
            return "bool"
        if data_type == "USER-DEFINED" and column == "status" and table in ("consent_artefact", "consent_artefact_history"):
            return "status"
        raise Unsupported(f"column {table}.{column} has unsupported type {data_type}")

    def sort_of(self, kind: str):
        """Take a model type and return its Z3 sort. An unknown type raises KeyError; no database is
        accessed."""
        return {"id": self.Id, "time": z3.IntSort(), "int": z3.IntSort(), "real": z3.RealSort(),
                "text": z3.StringSort(), "bool": z3.BoolSort(), "status": self.Status}[kind]

    def nullable(self, table: str, column: str) -> bool:
        """Take a table and column and return whether supplied metadata marks it nullable. It reads in-
        memory metadata only."""
        return self.columns[table][column][1]

    def field(self, table: str, column: str):
        """The function giving ``column`` of a row of consent table ``table``.

        Viva: Take a consent table and column and return cached solver functions and type. Nullable
        columns also get a NULL function. It changes only the in-memory proof model."""
        key = (table, column)
        if key not in self._functions:
            kind = self.kind_of(table, column)
            value = z3.Function(f"{table}.{column}", self.sorts[table], self.sort_of(kind))
            null = (z3.Function(f"{table}.{column}.is_null", self.sorts[table], z3.BoolSort())
                    if self.nullable(table, column) else None)
            self._functions[key] = (value, null, kind)
        return self._functions[key]

    def row(self, column: str) -> Value:
        """The governed row's ``column``, a constant of this proof.

        Viva: Take a governed column and return its cached symbolic Value. It creates solver symbols
        in memory, not database rows."""
        if column not in self._row:
            kind = self.kind_of(self.table, column)
            value = z3.Const(f"r.{column}", self.sort_of(kind))
            null = (z3.Bool(f"r.{column}.is_null") if self.nullable(self.table, column)
                    else z3.BoolVal(False))
            self._row[column] = Value(value, null, kind)
        return self._row[column]

    def setting(self, name: str) -> Value:
        """Take a setting name and return a symbolic value and NULL flag. It models a session setting
        without reading or writing PostgreSQL."""
        if name == "app.purpose":
            return Value(self.purpose, self.purpose_null, "text")
        if name not in self._settings:
            self._settings[name] = Value(z3.String(f"setting:{name}"),
                                         z3.Bool(f"setting:{name}.is_null"), "text")
        return self._settings[name]

    def row_columns(self) -> dict:
        """Return a copy of the symbolic governed-row columns already created. It changes no database."""
        return dict(self._row)


# Keep true and false separate so SQL UNKNOWN is not mistaken for either answer.
def encode(expr, world: World) -> tuple[z3.BoolRef, z3.BoolRef]:
    """``(T, F)`` for a boolean expression evaluated against one governed row.

    Viva: Take a parsed expression and proof world and return solver conditions for SQL TRUE and
    FALSE. Unsupported SQL can raise Unsupported; neither condition means UNKNOWN. It does not
    modify a database."""
    encoder = _Encoder(world)
    true, false = encoder.boolean(expr, scope={})
    if encoder.errors:
        raises = z3.Or(*encoder.errors)
        return z3.And(true, z3.Not(raises)), z3.And(false, z3.Not(raises))
    return true, false


class _Encoder:
    def __init__(self, world: World):
        self.w = world
        self.fresh = 0
        self.errors: list = []  # conditions under which evaluation raises (see the module docstring)

    # --- booleans in three-valued logic
    def boolean(self, e, scope):
        if isinstance(e, q.BoolOp):
            parts = [self.boolean(a, scope) for a in e.args]
            if e.op == "AND":
                return z3.And(*[p[0] for p in parts]), z3.Or(*[p[1] for p in parts])
            return z3.Or(*[p[0] for p in parts]), z3.And(*[p[1] for p in parts])
        if isinstance(e, q.Not):
            t, f = self.boolean(e.arg, scope)
            return f, t
        if isinstance(e, q.Exists):
            return self.exists(e, scope)
        if isinstance(e, q.IsNull):
            v = self.value(e.arg, scope)
            return (z3.Not(v.null), v.null) if e.negated else (v.null, z3.Not(v.null))
        if isinstance(e, q.Binary) and e.op in ("=", "<>", "<", "<=", ">", ">="):
            left, right = self.value(e.left, scope), self.value(e.right, scope)
            # An untyped string literal takes the type of what it is compared
            # with, as in SQL: 'ACTIVE' against a status is a status.
            left = self.adopt(left, right, e.left)
            right = self.adopt(right, left, e.right)
            a, b = self.coerce(left, right)
            cmp = {"=": a == b, "<>": a != b, "<": a < b, "<=": a <= b,
                   ">": a > b, ">=": a >= b}[e.op] if left.kind not in ("id", "status", "text", "bool") \
                else self.equality(e.op, a, b)
            known = z3.Not(z3.Or(left.null, right.null))
            return z3.And(known, cmp), z3.And(known, z3.Not(cmp))
        if isinstance(e, q.Literal) and isinstance(e.value, bool):
            return z3.BoolVal(e.value), z3.BoolVal(not e.value)
        if isinstance(e, (q.Column, q.Cast)):
            v = self.value(e, scope)
            if v.kind != "bool":
                raise Unsupported(f"{e} is not boolean")
            return z3.And(z3.Not(v.null), v.expr), z3.And(z3.Not(v.null), z3.Not(v.expr))
        raise Unsupported(f"no boolean meaning for {type(e).__name__}")

    def adopt(self, v: Value, other: Value, node) -> Value:
        if (isinstance(node, q.Literal) and node.type is None and isinstance(node.value, str)
                and other.kind == "status"):
            return self.literal(q.Literal(node.value, "consent.artefact_status"))
        return v

    @staticmethod
    def equality(op, a, b):
        if op == "=":
            return a == b
        if op == "<>":
            return a != b
        raise Unsupported(f"ordering comparison {op} on an unordered type")

    def exists(self, e: q.Exists, scope):
        bound, conditions = [], []
        inner = dict(scope)

        def bind(source):
            if isinstance(source, q.Table):
                if source.schema != "consent" or source.name not in CONSENT_TABLES:
                    raise Unsupported(f"subquery over {source.schema}.{source.name}")
                self.fresh += 1
                var = z3.Const(f"{source.alias}#{self.fresh}", self.w.sorts[source.name])
                bound.append(var)
                inner[source.alias] = (source.name, var)
            else:
                bind(source.left)
                bind(source.right)
                conditions.append(self.boolean(source.on, inner)[0])

        bind(e.source)
        if e.where is not None:
            conditions.append(self.boolean(e.where, inner)[0])
        body = z3.And(*conditions) if conditions else z3.BoolVal(True)
        found = z3.Exists(bound, body)
        return found, z3.Not(found)

    # --- scalar values
    def value(self, e, scope) -> Value:
        if isinstance(e, q.Column) and e.alias is None:
            return self.value(q.Column(self.resolve(e.name, scope), e.name), scope)
        if isinstance(e, q.Column):
            if e.alias in scope:
                table, var = scope[e.alias]
                fn, null_fn, kind = self.w.field(table, e.name)
                return Value(fn(var), null_fn(var) if null_fn is not None else z3.BoolVal(False), kind)
            if e.alias == self.w.table:
                return self.w.row(e.name)
            raise Unsupported(f"column of unknown table {e.alias}.{e.name}")
        if isinstance(e, q.Literal):
            return self.literal(e)
        if isinstance(e, q.Cast):
            return self.cast(self.value(e.expr, scope), e.type)
        if isinstance(e, q.Call):
            return self.call(e, scope)
        if isinstance(e, q.Binary) and e.op in ("+", "-", "*", "/"):
            left, right = self.value(e.left, scope), self.value(e.right, scope)
            a, b = self.coerce(left, right)
            result = {"+": a + b, "-": a - b, "*": a * b, "/": a / b}[e.op]
            kind = left.kind if left.kind == right.kind else (
                "time" if "time" in (left.kind, right.kind) else "real")
            return Value(result, z3.Or(left.null, right.null), kind)
        raise Unsupported(f"no value meaning for {e}")

    def resolve(self, column: str, scope) -> str:
        """The alias an unqualified column belongs to: the one table in scope
        that has it. Ambiguity is refused rather than guessed."""
        owners = [alias for alias, (table, _) in scope.items()
                  if column in self.w.columns.get(table, {})]
        if column in self.w.columns.get(self.w.table, {}):
            owners.append(self.w.table)
        if len(owners) != 1:
            raise Unsupported(f"unqualified column {column!r} matches {len(owners)} tables in scope")
        return owners[0]

    def literal(self, e: q.Literal) -> Value:
        no = z3.BoolVal(False)
        if e.value is None:
            return Value(z3.FreshConst(z3.IntSort(), "null"), z3.BoolVal(True), "int")
        if e.type == "consent.artefact_status":
            if e.value not in self.w.status:
                raise Unsupported(f"no artefact_status {e.value!r}")
            return Value(self.w.status[e.value], no, "status")
        if e.type in (None, "text", "character varying") and isinstance(e.value, str):
            return Value(z3.StringVal(e.value), no, "text")
        if e.type == "interval" and isinstance(e.value, str):
            return Value(z3.IntVal(_interval_seconds(e.value)), no, "time")
        if isinstance(e.value, bool):
            return Value(z3.BoolVal(e.value), no, "bool")
        if isinstance(e.value, int) and e.type in (None, *INT_TYPES):
            return Value(z3.IntVal(e.value), no, "int")
        if isinstance(e.value, (int, float)) or e.type in REAL_TYPES:
            return Value(z3.RealVal(str(e.value)), no, "real")
        raise Unsupported(f"literal {e.value!r} of type {e.type}")

    def cast(self, v: Value, type_name: str) -> Value:
        if type_name in INT_TYPES and v.kind == "text":
            n = z3.StrToInt(v.expr)
            largest = {"smallint": 32767, "bigint": 9223372036854775807}.get(type_name, 2147483647)
            ok = z3.And(n >= 0, n <= largest)
            self.errors.append(z3.And(z3.Not(v.null), z3.Not(ok)))
            return Value(n, v.null, "int")
        if type_name in INT_TYPES and v.kind == "int":
            return v
        if type_name in REAL_TYPES and v.kind in ("int", "real"):
            return Value(z3.ToReal(v.expr) if v.kind == "int" else v.expr, v.null, "real")
        if type_name in TEXT_TYPES and v.kind == "text":
            return v
        raise Unsupported(f"cast of {v.kind} to {type_name}")

    def call(self, e: q.Call, scope) -> Value:
        no = z3.BoolVal(False)
        if e.name == "clock_timestamp" and not e.args:
            return Value(self.w.t, no, "time")
        if e.name in ("now", "transaction_timestamp", "statement_timestamp") and not e.args:
            return Value(self.w.t_tx, no, "time")
        if e.name == "current_setting":
            name = e.args[0] if e.args else None
            if not (isinstance(name, q.Literal) and isinstance(name.value, str)):
                raise Unsupported("current_setting of a computed name")
            missing_ok = len(e.args) > 1 and isinstance(e.args[1], q.Literal) and e.args[1].value is True
            if not missing_ok:
                raise Unsupported("current_setting without missing_ok raises when unset")
            return self.w.setting(name.value)
        if e.name == "to_timestamp" and len(e.args) == 1:
            v = self.value(e.args[0], scope)
            if v.kind == "real":
                v = Value(z3.ToInt(v.expr), v.null, "int")   # a whole number of seconds
            if v.kind != "int":
                raise Unsupported(f"to_timestamp of {v.kind}")
            return Value(v.expr, v.null, "time")
        if e.name == "nullif" and len(e.args) == 2:
            a, b = self.value(e.args[0], scope), self.value(e.args[1], scope)
            if a.kind != b.kind:
                raise Unsupported(f"nullif of {a.kind} and {b.kind}")
            same = z3.And(z3.Not(a.null), z3.Not(b.null), a.expr == b.expr)
            return Value(a.expr, z3.Or(a.null, same), a.kind)
        if e.name == "coalesce" and len(e.args) == 2:
            a, b = self.value(e.args[0], scope), self.value(e.args[1], scope)
            if a.kind != b.kind:
                raise Unsupported(f"coalesce of {a.kind} and {b.kind}")
            return Value(z3.If(a.null, b.expr, a.expr), z3.And(a.null, b.null), a.kind)
        if e.name == "make_interval" and not e.args:
            total, null = z3.IntVal(0), z3.BoolVal(False)
            for unit, arg in e.named:
                if unit not in SECONDS:
                    raise Unsupported(f"make_interval unit {unit}")
                v = self.value(arg, scope)
                if unit == "secs" and v.kind == "real":
                    # secs is a double precision parameter; the policy's seconds are whole numbers.
                    v = Value(z3.ToInt(v.expr), v.null, "int")
                if v.kind != "int":
                    raise Unsupported(f"make_interval({unit} => {v.kind})")
                total, null = total + v.expr * SECONDS[unit], z3.Or(null, v.null)
            return Value(total, null, "time")
        raise Unsupported(f"function {e.name}")

    @staticmethod
    def coerce(a: Value, b: Value):
        numeric = {"int", "real", "time"}
        if a.kind in numeric and b.kind in numeric:
            if "real" in (a.kind, b.kind):
                return (z3.ToReal(a.expr) if a.kind != "real" else a.expr,
                        z3.ToReal(b.expr) if b.kind != "real" else b.expr)
            if {a.kind, b.kind} == {"time", "int"}:
                raise Unsupported("a time compared with a plain integer")
            return a.expr, b.expr
        if a.kind != b.kind:
            raise Unsupported(f"comparison of {a.kind} with {b.kind}")
        return a.expr, b.expr


def _interval_seconds(text: str) -> int:
    parts = text.split()
    if len(parts) != 2 or not parts[0].lstrip("-").isdigit():
        raise Unsupported(f"interval literal {text!r}")
    unit = parts[1].rstrip("s") + "s"
    unit = {"days": "days", "hours": "hours", "weeks": "weeks", "minutes": "mins",
            "mins": "mins", "seconds": "secs", "secs": "secs"}.get(unit)
    if unit is None:
        raise Unsupported(f"interval unit in {text!r}")
    return int(parts[0]) * SECONDS[unit]
