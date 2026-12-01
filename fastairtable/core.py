"Schema-aware async Python client for Airtable built on `fastspec`."
# - order: 1
# - title: Core API

import base64, mimetypes
from collections.abc import Iterable, Mapping
from typing import Literal

from fastcore.meta import delegates
from fastcore.utils import *
from fastspec.oapi import OpenAPIClient
from pyskills import allow

from .formula import Expr, combine_formulas
from .spec import BASE_URL, CONTENT_URL, airtable_spec

__all__ = ['AirtableClient', 'Base', 'Table', 'airtable_client', 'normalize_sort', 'unwrap_value', 'flatten_record']

_BATCH_SIZE = 10
_COMPUTED_TYPES = {'formula', 'rollup', 'count', 'multipleLookupValues', 'lookup',
    'createdTime', 'lastModifiedTime', 'createdBy', 'lastModifiedBy', 'autoNumber', 'button', 'aiText'}
_LOOKUP_TYPES = {'multipleLookupValues', 'lookup', 'rollup', 'formula'}

def _as_payload(rows): return [r if set(r) == {'fields'} else {'fields': dict(r)} for r in listify(rows)]
def _md_cell(s) -> str: return ' '.join(str(s).split()).replace('|', r'\|')


def normalize_sort(sort: str | Iterable[str | Mapping] | None) -> list[dict] | None:
    "Convert shorthand sort specs such as `['Name', '-Date']` to Airtable `sort` dicts."
    if not sort: return None
    return [dict(o) if isinstance(o, Mapping) else
        ({'field': o[1:], 'direction': 'desc'} if o.startswith('-') else {'field': o, 'direction': 'asc'}) for o in listify(sort)]


def unwrap_value(val, field_type: str = None, mode: Literal['single', 'strict', 'all', False] = 'single', field_name: str = ''):
    "Unwrap 1-element lookup arrays to scalars while preserving multi-element lists."
    if not isinstance(val, (list, L)): return val
    if not mode or (mode != 'all' and field_type is not None and field_type not in _LOOKUP_TYPES): return list(val)
    if not val: return None
    if len(val) == 1: return val[0]
    if mode == 'strict':
        lbl = f' for field {field_name!r}' if field_name else ''
        raise ValueError(f'Expected at most 1 value{lbl}, got {len(val)}: {val!r}')
    return list(val)


def flatten_record(rec: Mapping, cols: Iterable[str] = None, field_types: Mapping[str, str] = None,
    unwrap: Literal['single', 'strict', 'all', False] = 'single', resolved: Mapping[str, dict] = None) -> AttrDict:
    "Flatten an Airtable record envelope into an `AttrDict` with `None`-filled blank fields."
    flds, ftypes = rec.get('fields') or {}, field_types or {}
    out = AttrDict()
    for k in dict.fromkeys([*(cols or ()), *flds]):
        v = flds.get(k)
        if resolved and k in resolved and isinstance(v, (list, L)): v = [resolved[k].get(x, x) for x in v]
        out[f'{k}_' if k in ('id', 'createdTime') else k] = unwrap_value(v, ftypes.get(k), mode=unwrap, field_name=k)
    out['id'] = rec['id']
    if 'createdTime' in rec: out['createdTime'] = rec['createdTime']
    return out


class Table:
    "Schema-aware Airtable table bound to an immutable `tbl...` ID."
    def __init__(self, base: 'Base', schema: Mapping):
        self.base, self.schema = base, dict2obj(schema)
        self.id, self.name, self.fields = self.schema.id, self.schema.name, L(self.schema.get('fields') or [])
        self._by_name, self._by_id = {f.name: f for f in self.fields}, {f.id: f for f in self.fields}
        self._ftypes = {f.name: f.type for f in self.fields}

    def __repr__(self) -> str: return f'Table({self.name!r}, id={self.id!r}, fields={len(self.fields)})'
    @property
    def field_names(self) -> L: return self.fields.attrgot('name')
    @property
    def writable_fields(self) -> L: return self.fields.filter(lambda f: f.type not in _COMPUTED_TYPES).attrgot('name')
    @property
    def computed_fields(self) -> L: return self.fields.filter(lambda f: f.type in _COMPUTED_TYPES).attrgot('name')
    @property
    def primary_field(self) -> str:
        pf = self._by_id.get(self.schema.get('primaryFieldId')) or first(self.fields)
        return pf.name if pf else ''
    @property
    def linked_tables(self) -> dict[str, str]:
        return {f.name: tid for f in self.fields
            if f.type == 'multipleRecordLinks' and (tid := nested_idx(f, 'options', 'linkedTableId'))}

    def field(self, name_or_id: str) -> AttrDict:
        "Return field schema by exact field name or `fld...` ID."
        f = self._by_name.get(name_or_id) or self._by_id.get(name_or_id)
        if f is None: raise KeyError(f'Unknown field {name_or_id!r} in {self.name!r}. Available: {list(self.field_names)}')
        return f

    def choices(self, field_name: str) -> L:
        "Return valid option names for a `singleSelect` or `multipleSelects` field."
        return L(nested_idx(self.field(field_name), 'options', 'choices') or []).itemgot('name')

    def _repr_markdown_(self) -> str:
        rows = [f'### `{self.name}` (`{self.id}`)', '', '| Field | Type | Access | Details |', '|---|---|---|---|']
        for f in self.fields:
            acc, opts = ('computed' if f.type in _COMPUTED_TYPES else 'writable'), (f.get('options') or {})
            if ch := opts.get('choices'): det = ', '.join(L(ch[:6]).itemgot('name')) + (f' … (+{len(ch) - 6} more)' if len(ch) > 6 else '')
            elif tid := opts.get('linkedTableId'):
                lt = self.base._by_id.get(tid)
                det = f'→ `{lt.name}`' if lt else f'`{tid}`'
            else: det = f.get('description') or ''
            rows.append(f'| `{_md_cell(f.name)}` | `{f.type}` | {acc} | {_md_cell(det)} |')
        return '\n'.join(rows)

    def _col_key(self, f: str, by_id: bool = False) -> str:
        fld = self._by_id.get(f) or self._by_name.get(f)
        return (fld.id if by_id else fld.name) if fld else f

    async def _resolve_links(self, raw_recs: list, cols: list[str], by_id: bool = False) -> dict[str, dict]:
        links = {self._col_key(k, by_id): tid for k, tid in self.linked_tables.items() if self._col_key(k, by_id) in cols}
        if not links: return {}
        ids_by_tbl = {}
        for rec in raw_recs:
            for col, tid in links.items():
                vals = nested_idx(rec, 'fields', col)
                if isinstance(vals, (list, L)): ids_by_tbl.setdefault(tid, set()).update(v for v in vals if isinstance(v, str))
        fetched = {}
        for tid, rids in ids_by_tbl.items():
            if not rids or tid not in self.base._by_id: continue
            lt = self.base._by_id[tid]
            pf, rmap = lt.primary_field, {}
            for grp in chunked(sorted(rids), 50):
                fml = 'OR(' + ', '.join(f"RECORD_ID()='{rid}'" for rid in grp) + ')'
                for r in await lt.records(fields=[pf], formula=fml, raw=True): rmap[r['id']] = (r.get('fields') or {}).get(pf, r['id'])
            fetched[tid] = rmap
        return {col: fetched.get(tid, {}) for col, tid in links.items()}

    async def records(
        self,
        fields: str | Iterable[str] = None, # Field name(s) (or `fld...` IDs, translated to names unless `returnFieldsByFieldId=True`)
        where: str | Expr | Mapping = None, # Dict filter (`field__op`) or `Expr`
        formula: str | Expr = None, # Additional Airtable formula combined via `AND`
        sort: str | Iterable[str | Mapping] = None, # Field names (prefix `-` for desc) or Airtable sort dicts
        view: str = None, # Airtable view name or ID
        max_records: int = None, # Maximum total records to fetch across pages
        page_size: int = 100, # Records per page (1-100)
        unwrap: Literal['single', 'strict', 'all', False] = 'single', # Lookup unwrap mode ('single', 'strict', 'all', or False)
        resolve_links: bool = False, # Batch-resolve linked `rec...` IDs to primary field values
        raw: bool = False, # Return raw Airtable record dicts
        **kwargs,
    ) -> L:
        "Fetch all matching records across pages as flat `AttrDict` rows."
        fcols = None if fields is None else listify(fields)
        body = {k: v for k, v in dict(fields=fcols, filterByFormula=combine_formulas(where, formula) or None,
            maxRecords=max_records, pageSize=page_size, sort=normalize_sort(sort), view=view, **kwargs).items() if v is not None}
        raw_recs, offset = [], None
        while True:
            if offset: body['offset'] = offset
            resp = await self.base.cli.records.list(self.base.id, self.id, **body)
            raw_recs.extend(resp.get('records') or [])
            offset = resp.get('offset')
            if not offset or (max_records is not None and len(raw_recs) >= max_records): break
        if max_records is not None: raw_recs = raw_recs[:max_records]
        if raw: return L(raw_recs)
        by_id = bool(kwargs.get('returnFieldsByFieldId'))
        cols = [self._col_key(f, by_id) for f in fcols] if fcols is not None else (list(self.fields.attrgot('id')) if by_id else list(self.field_names))
        ftypes = {f.id: f.type for f in self.fields} if by_id else self._ftypes
        resolved = await self._resolve_links(raw_recs, cols, by_id) if resolve_links else None
        return L(flatten_record(r, cols, ftypes, unwrap, resolved) for r in raw_recs)

    async def find(self, where=None, formula=None, fields=None, unwrap='single', resolve_links=False, **eq) -> AttrDict | None:
        "Return the first matching flat record, or `None` when no record matches."
        return first(await self.records(fields=fields, formula=combine_formulas(where, eq or None, formula),
            max_records=1, page_size=1, unwrap=unwrap, resolve_links=resolve_links))

    @delegates(records, but=['raw'])
    async def df(self, fields=None, index: str = None, include_id: bool = True, **kwargs):
        "Fetch records into a `pandas.DataFrame` with guaranteed columns even when empty."
        if 'raw' in kwargs: raise TypeError('df() does not support raw=True; use records(raw=True)')
        import pandas as pd
        by_id = bool(kwargs.get('returnFieldsByFieldId'))
        fcols = (list(self.fields.attrgot('id')) if by_id else list(self.field_names)) if fields is None else [self._col_key(f, by_id) for f in listify(fields)]
        rows = await self.records(fields=fields, **kwargs)
        dcols = [f'{c}_' if c in ('id', 'createdTime') else c for c in fcols]
        cols = (['id'] + dcols) if include_id else dcols
        df = pd.DataFrame([{c: r.get(c) for c in cols} for r in rows], columns=cols)
        return df.set_index(index) if index else df

    def _flat(self, recs: list) -> L: return L(flatten_record(r, list(self.field_names), self._ftypes) for r in recs)

    async def _batch(self, op, payload: list[dict], **kw) -> L:
        out = []
        for grp in chunked(payload, _BATCH_SIZE): out.extend((await op(self.base.id, self.id, records=grp, **kw)).get('records') or [])
        return self._flat(out)

    async def create(self, rows: Mapping | Iterable[Mapping], *, typecast: bool = False):
        "Create one record (dict) or many records (iterable of dicts), auto-chunked by 10."
        single = isinstance(rows, Mapping)
        res = await self._batch(self.base.cli.records.create, _as_payload(rows), typecast=typecast)
        return res[0] if single else res

    async def update(self, record_id_or_rows: str | Mapping | Iterable[Mapping], fields: Mapping = None, *, replace: bool = False, typecast: bool = False):
        "Update one record (by ID or row dict) or a batch of records (auto-chunked by 10)."
        if isinstance(record_id_or_rows, str):
            op = self.base.cli.records.replace if replace else self.base.cli.records.update
            return self._flat([await op(self.base.id, self.id, record_id_or_rows, fields=dict(fields or {}), typecast=typecast)])[0]
        single = isinstance(record_id_or_rows, Mapping)
        op = self.base.cli.records.batch_replace if replace else self.base.cli.records.batch_update
        payload = [dict(r) if 'fields' in r and set(r) <= {'id', 'fields'} else
            {'id': r['id'], 'fields': {k: v for k, v in r.items() if k not in ('id', 'createdTime')}} for r in listify(record_id_or_rows)]
        res = await self._batch(op, payload, typecast=typecast)
        return res[0] if single else res

    async def upsert(self, rows: Mapping | Iterable[Mapping], key: str | Iterable[str], *, replace: bool = False, typecast: bool = False):
        "Insert or update records by 1-3 writable natural key(s) (`performUpsert.fieldsToMergeOn`), auto-chunked by 10."
        single, keys = isinstance(rows, Mapping), listify(key)
        op = self.base.cli.records.batch_replace if replace else self.base.cli.records.batch_update
        res = await self._batch(op, _as_payload(rows), performUpsert={'fieldsToMergeOn': keys}, typecast=typecast)
        return res[0] if single else res

    async def delete(self, record_ids: str | Iterable[str]) -> L:
        "Delete one record ID or a list of record IDs (auto-chunked by 10)."
        deleted = L()
        for grp in chunked(listify(record_ids), _BATCH_SIZE):
            resp = await self.base.cli.records.batch_delete(self.base.id, self.id, records=grp)
            deleted.extend(r['id'] for r in (resp.get('records') or []) if r.get('deleted', True))
        return deleted

    async def upload_attachment(self, record_id: str, field: str, content: bytes | Path, filename: str = None, content_type: str = None):
        "Upload a file (<= 5 MB) to an attachment field via `content.airtable.com`."
        if isinstance(content, Path): filename, content = filename or content.name, content.read_bytes()
        if not filename: raise ValueError('filename is required when content is bytes')
        ctype = content_type or mimetypes.guess_type(filename)[0] or 'application/octet-stream'
        url = f'{CONTENT_URL}/v0/{self.base.id}/{record_id}/{self.field(field).id}/uploadAttachment'
        body = dict(contentType=ctype, filename=filename, file=base64.b64encode(content).decode('ascii'))
        return dict2obj(await self.base.cli.transport.request('POST', url, json=body))


class Base:
    "Schema-aware Airtable base caching `/v0/meta/bases/{baseId}/tables`."
    def __init__(self, cli: 'AirtableClient', base_id: str, tables_schema: list, name: str = None):
        self.cli, self.id, self.name = cli, base_id, name or base_id
        self._load(tables_schema)

    def _load(self, tables_schema: list):
        self.schema = L(dict2obj(t) for t in tables_schema)
        self._tables = L(Table(self, t) for t in self.schema)
        self._by_name, self._by_id = {t.name: t for t in self._tables}, {t.id: t for t in self._tables}

    @property
    def tables(self) -> L: return self._tables.attrgot('name')
    def __repr__(self) -> str: return f'Base({self.name!r}, id={self.id!r}, tables={list(self.tables)})'

    def __getitem__(self, name_or_id: str) -> Table:
        t = self._by_name.get(name_or_id) or self._by_id.get(name_or_id)
        if t is None: raise KeyError(f'Unknown table {name_or_id!r} in {self.name!r}. Available: {list(self.tables)}')
        return t

    def _repr_markdown_(self) -> str:
        rows = [f'### Base `{self.name}` (`{self.id}`)', '', '| Table | ID | Fields |', '|---|---|---:|']
        rows.extend(f'| `{t.name}` | `{t.id}` | {len(t.fields)} |' for t in self._tables)
        return '\n'.join(rows)

    async def refresh(self) -> 'Base':
        "Reload cached table and field schemas from Airtable."
        self._load((await self.cli.meta.list_tables(self.id)).get('tables') or [])
        return self

    async def create_table(self, name: str, fields: list[dict], description: str = None) -> Table:
        "Create a table in this base, refresh cached schemas, and return the new `Table`."
        kw = merge(dict(name=name, fields=fields), {'description': description} if description is not None else {})
        created = await self.cli.meta.create_table(self.id, **kw)
        await self.refresh()
        return self[created['id']]


class AirtableClient(OpenAPIClient):
    "Airtable `OpenAPIClient` with schema-aware `bases()` and `base(name_or_id)` helpers."
    async def bases(self) -> L:
        "List all bases accessible to this token across pages."
        res, offset = L(), None
        while True:
            resp = await self.meta.list_bases(**({'offset': offset} if offset else {}))
            res.extend(resp.get('bases') or [])
            if not (offset := resp.get('offset')): break
        return res

    async def base(self, name_or_id: str = None) -> Base:
        "Open a `Base` by human name or `app...` ID (defaults to `AIRTABLE_BASE_ID`)."
        target = ifnone(name_or_id, os.getenv('AIRTABLE_BASE_ID'))
        if not target: raise ValueError('Pass a base name/ID or set AIRTABLE_BASE_ID')
        bid, bname = (target, None) if target.startswith('app') and len(target) >= 10 else (None, None)
        if not bid:
            blist = await self.bases()
            matches = blist.filter(lambda b: b.name == target)
            if not matches: raise KeyError(f'Unknown base {target!r}. Available: {list(blist.attrgot("name"))}')
            if len(matches) > 1: raise ValueError(f'Multiple bases named {target!r}: {list(matches.attrgot("id"))}')
            bid, bname = matches[0].id, matches[0].name
        return Base(self, bid, (await self.meta.list_tables(bid)).get('tables') or [], name=bname)


@allow
@delegates(OpenAPIClient)
def airtable_client(
    api_key: str = None, # Airtable Personal Access Token; defaults to `AIRTABLE_API_KEY`
    *, base_url: str = BASE_URL, # Airtable REST API host
    headers: dict = None, # Extra HTTP headers merged into every request
    **kwargs,
) -> AirtableClient:
    "Create an `AirtableClient` covering Airtable's Web API and schema-aware `Base`/`Table` helpers."
    key = ifnone(api_key, os.getenv('AIRTABLE_API_KEY'))
    hdrs = dict(headers or {})
    if key: hdrs.setdefault('Authorization', f'Bearer {key}')
    cli = AirtableClient(airtable_spec(), base_url=base_url, headers=hdrs, **kwargs)
    allow(cli)
    return cli
