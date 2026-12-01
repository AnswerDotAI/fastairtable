r"""Read, query, inspect schemas, and update Airtable bases, tables, records, comments, and webhooks from Python instead of hand-built HTTP calls or `pyairtable`.

### Workflow

- `at = airtable_client()` (`AIRTABLE_API_KEY`); `base = await at.base('My Base')` (or `await at.base()` via `AIRTABLE_BASE_ID`) resolves base name to `app...` and caches table/field schemas
- inspect before querying or writing: display `base` or `base['Table']` for types, writable vs computed flags, select choices, and linked tables (`tbl.fields` to search wide tables, `tbl.choices`, `tbl.writable_fields`, `tbl.computed_fields`); `await base.refresh()` reloads after schema edits
- `base['Table']` (or `base['tbl...']`) binds to the immutable `tbl...` ID for `records`, `find`, `df`, `create`, `update`, `upsert`, `delete`, and `upload_attachment`
- filtering: `where=dict(field__op=val)` (`doc(where_formula)`), `F('Field')` expressions (`&`, `|`, `~`, `.or_else()`, `.contains()`, `.in_()`, `.is_blank()`), or raw `formula=...`; `where=` and `formula=` combine via `AND`; `date`/`datetime` values compile to `DATETIME_PARSE` in UTC (use half-open `__gte=start, __lt=next_day` on `dateTime`/`createdTime` fields so same-day timestamps are not missed)
- raw `fastspec` endpoints (`at.meta`, `at.records`, `at.comments`, `at.webhooks`) live on the client instance: inspect live with `doc(at.records)` / `doc(at.records.list)`

### Lookup unwrapping (`unwrap=` on `records`/`df`)

Mode|Behavior
-|-
`'single'` (default)|unwraps 1-element lookup/rollup/formula lists to scalars; keeps `multipleSelects`, `multipleAttachments`, `multipleRecordLinks`, and >1 values as lists (columns with both single and multi links mix scalars and lists)
`'strict'`|same as `'single'`, but raises `ValueError` if a lookup/rollup/formula field has >1 value
`'all'`|unwraps any 1-element list regardless of field type
`False`|returns raw lists unchanged

### Gotchas

- `records()` auto-pages `POST .../listRecords` and fills omitted blank Airtable fields as `None`; `fields=` takes field names primarily (`fld...` IDs translate to names unless `returnFieldsByFieldId=True`); `df()` preserves columns on empty results (optional `pandas` dep)
- Airtable formula functions on blank fields evaluate to `#ERROR` and drop rows from enclosing `OR(...)` clauses unless guarded with `IF({f}, ...)`
- `is_blank()` and `__blank` compile to `({field}&'')=''` instead of Airtable's standard `{field}=BLANK()` so numeric `0` is not matched as blank
- user fields named `id` or `createdTime` flatten to `id_` / `createdTime_` so `row.id` always stays the Airtable `rec...` ID
- `upsert(rows, key=...)` updates by natural key (`performUpsert.fieldsToMergeOn`, 1–3 writable fields) without fetching `rec...` IDs; writes fail if `tbl.computed_fields` are included
- `create`, `update`, `upsert`, `delete` accept one item or an iterable and auto-chunk to Airtable's 10-record cap; `upload_attachment` caps at 5 MB (`content.airtable.com`)
- `resolve_links=True` batch-replaces linked `rec...` IDs with linked primary-field values
- Airtable caps requests at 5 req/s per base (30s HTTP 429 lockout); pass custom `transport=` when pacing or 429 retry is needed
- `sync=True` makes raw REST ops blocking while `Base`/`Table` helpers stay async
- sandbox (`safepyrun`): only read ops (`GET`/`HEAD` and `POST .../listRecords` against `api.airtable.com`) are allowed by default; write, delete, and upload methods raise `PermissionError` from `pyskills` (not a token scope error) unless explicitly opted in with `allow(...)`
- Airtable's API cannot delete bases, tables, or fields—only records; confirm before mutating live data
"""

from urllib.parse import urlparse

from fastspec.oapi import OpFunc, SyncOpFunc
from pyskills import AllowPolicy, allow

from . import AirtableClient, Base, Expr, F, Table, airtable_client, combine_formulas, where_formula


class _ReadOnlyAirtablePolicy(AllowPolicy):
    def __call__(self, obj, args, kwargs, data):
        u = urlparse(obj.base_url)
        if u.scheme != 'https' or u.hostname != 'api.airtable.com':
            raise PermissionError(f"Only https://api.airtable.com is allowed, not {obj.base_url!r}")
        verb = obj.verb.upper()
        if verb in ('GET', 'HEAD') or (verb == 'POST' and obj.path == '/v0/{base_id}/{table_id}/listRecords'): return
        raise PermissionError(f"Read-only Airtable sandbox blocks {verb} {obj.path}")


_ro = _ReadOnlyAirtablePolicy()
allow({OpFunc: [('__call__', _ro)], SyncOpFunc: [('__call__', _ro)]})

__all__ = ['airtable_client', 'AirtableClient', 'Base', 'Table', 'F', 'Expr', 'where_formula', 'combine_formulas']
