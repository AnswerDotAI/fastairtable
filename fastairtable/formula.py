"Composable Airtable formula expressions (`F`) and dictionary filters (`where_formula`)."
# - order: 2
# - title: Formulas

from collections.abc import Mapping
from datetime import date, datetime, timezone
import operator as _op

__all__ = ['Expr', 'F', 'where_formula', 'combine_formulas']


def _escape_field(name: str) -> str:
    esc = str(name).replace('\\', '\\\\').replace('}', r'\}')
    return '{' + esc + '}'


def _lit(val) -> str:
    if isinstance(val, Expr): return str(val)
    if val is None: return 'BLANK()'
    if isinstance(val, bool): return 'TRUE()' if val else 'FALSE()'
    if isinstance(val, (int, float)): return str(val)
    if isinstance(val, datetime):
        s = val.astimezone(timezone.utc).strftime('%Y-%m-%dT%H:%M:%S.%f')[:-3] + 'Z' if val.tzinfo else val.isoformat()
        return f"DATETIME_PARSE('{s}')"
    if isinstance(val, date): return f"DATETIME_PARSE('{val.isoformat()}')"
    s = str(val).replace('\\', '\\\\').replace("'", r"\'").replace('\n', r'\n').replace('\r', r'\r').replace('\t', r'\t')
    return f"'{s}'"


def _join(fn: str, parts: list[str]) -> str:
    parts = [p for p in parts if p]
    if not parts: return ''
    return parts[0] if len(parts) == 1 else f"{fn}({', '.join(parts)})"


class Expr:
    "Composable Airtable formula expression supporting `&`, `|`, `~`, and comparison operators."
    def __init__(self, src: str): self.src = src
    def __str__(self) -> str: return self.src
    def __repr__(self) -> str: return f'Expr({self.src!r})'
    def __bool__(self): raise TypeError('Use &, |, ~ to combine Expr, not and/or/not or chained comparisons')

    def __eq__(self, other) -> 'Expr': return Expr(f'{self.src}={_lit(other)}')
    def __ne__(self, other) -> 'Expr': return Expr(f'{self.src}!={_lit(other)}')
    def __lt__(self, other) -> 'Expr': return Expr(f'{self.src}<{_lit(other)}')
    def __le__(self, other) -> 'Expr': return Expr(f'{self.src}<={_lit(other)}')
    def __gt__(self, other) -> 'Expr': return Expr(f'{self.src}>{_lit(other)}')
    def __ge__(self, other) -> 'Expr': return Expr(f'{self.src}>={_lit(other)}')

    def __and__(self, other) -> 'Expr': return Expr(f'AND({self.src}, {other})')
    def __or__(self, other) -> 'Expr': return Expr(f'OR({self.src}, {other})')
    def __invert__(self) -> 'Expr': return Expr(f'NOT({self.src})')

    def is_blank(self) -> 'Expr':
        "True when the field is genuinely empty (`({f}&'')=''`, differing from Airtable's `{f}=BLANK()`, which also matches numeric `0`)."
        return Expr(f"({self.src}&'')=''")

    def contains(self, sub: str, *, case: bool = True) -> 'Expr':
        "True when `sub` appears inside the field's text value."
        if case: return Expr(f'FIND({_lit(sub)}, {self.src})>0')
        return Expr(f'FIND(LOWER({_lit(sub)}), LOWER({self.src}))>0')

    def in_(self, values) -> 'Expr':
        "True when the field equals any item in `values`."
        vals = list(values)
        if not vals: return Expr('FALSE()')
        return Expr(_join('OR', [f'{self.src}={_lit(v)}' for v in vals]))

    def or_else(self, fallback) -> 'Expr':
        "Return this value when truthy, otherwise `fallback` (`IF(a, a, fallback)`)."
        fb = _lit(fallback)
        return Expr(f'IF({self.src}, {self.src}, {fb})')


def F(name: str) -> Expr:
    "Reference an Airtable field (escaping spaces and punctuation)."
    return Expr(_escape_field(name))


_OP_FNS = {'eq': _op.eq, 'ne': _op.ne, 'lt': _op.lt, 'lte': _op.le, 'gt': _op.gt, 'gte': _op.ge, 'in': Expr.in_,
    'contains': Expr.contains, 'icontains': lambda f, v: f.contains(v, case=False), 'blank': lambda f, v: f.is_blank() if v else ~f.is_blank()}


def where_formula(where: str | Expr | Mapping | None) -> str:
    """Compile `where` into an Airtable `filterByFormula` string.

    Dict keys accept `__op` suffixes (`eq`, `ne`, `lt`, `lte`, `gt`, `gte`, `in`, `contains`, `icontains`, `blank`); unknown `__` suffixes stay part of the field name. `__blank` emits `({field}&'')=''` rather than Airtable's `{field}=BLANK()` so numeric `0` is not treated as blank.
    """
    if where is None: return ''
    if isinstance(where, (str, Expr)): return str(where)
    if not where: return ''
    parts = []
    for k, v in where.items():
        fld, op = k, 'eq'
        if '__' in k:
            head, tail = k.rsplit('__', 1)
            if tail in _OP_FNS: fld, op = head, tail
        parts.append(str(_OP_FNS[op](F(fld), v)))
    return _join('AND', parts)


def combine_formulas(*parts) -> str:
    "Combine non-empty formula strings, `Expr`s, or `where` dicts with `AND(...)`."
    return _join('AND', [where_formula(p) for p in parts if p is not None])
