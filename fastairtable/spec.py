"""Compact `fastspec` specification for Airtable's fixed Web API endpoints."""
# - order: 3
# - title: Spec

from fastspec.spec import OpSpec, SpecParser

__all__ = ['BASE_URL', 'CONTENT_URL', 'airtable_spec']

BASE_URL, CONTENT_URL = 'https://api.airtable.com', 'https://content.airtable.com'

_LIST_PARAMS = dict(
    fields=(list, 'Field names or IDs to include'), filterByFormula=(str, 'Airtable formula filtering records'),
    maxRecords=(int, 'Max total records'), pageSize=(int, 'Records per page (1-100)'),
    sort=(list, 'List of {"field", "direction"} dicts'), view=(str, 'View name or ID'),
    cellFormat=(str, '"json" or "string"'), timeZone=(str, 'IANA timezone'), userLocale=(str, 'Locale string'),
    returnFieldsByFieldId=(bool, 'Key fields by fld... ID'), offset=(str, 'Pagination cursor'),
    recordMetadata=(list, 'Extra metadata, e.g. ["commentCount"]'),
)


def _op(group, name, verb, path, summary, route=(), query=None, body=None, req=()):
    q, b = query or {}, body or {}
    ptypes = {p: str for p in route} | {k: t for src in (q, b) for k, (t, _) in src.items()}
    pdocs = {k: d for src in (q, b) for k, (_, d) in src.items()}
    return OpSpec(group=group, name=name, path=path, verb=verb, summary=summary,
                  route_params=list(route), query_params=list(q), body_params=list(b),
                  required_params=list(dict.fromkeys([*route, *req])), param_types=ptypes, param_docs=pdocs)


def airtable_spec() -> SpecParser:
    "Return a `SpecParser` covering Airtable's Web, Metadata, Comments, and Webhooks APIs."
    rt, rr = ('base_id', 'table_id'), ('base_id', 'table_id', 'record_id')
    ret_id = dict(returnFieldsByFieldId=(bool, 'Key returned fields by fld... ID'))
    wopt = dict(typecast=(bool, 'Auto-convert values to field types'), **ret_id)
    rbody = dict(records=(list, 'Up to 10 {"id"?, "fields": {...}} dicts'),
                 performUpsert=(dict, '{"fieldsToMergeOn": [field, ...]}'), **wopt)
    gopt = dict(cellFormat=(str, '"json" or "string"'), timeZone=(str, 'IANA timezone'), userLocale=(str, 'Locale'), **ret_id)
    ops = [
        _op('meta', 'whoami', 'GET', '/v0/meta/whoami', 'Authenticated user ID and scopes'),
        _op('meta', 'list_bases', 'GET', '/v0/meta/bases', 'List accessible bases', query=dict(offset=(str, 'Cursor'))),
        _op('meta', 'create_base', 'POST', '/v0/meta/bases', 'Create a base in a workspace',
            body=dict(name=(str, 'Base name'), workspaceId=(str, 'Workspace ID'), tables=(list, 'Initial tables')),
            req=('name', 'workspaceId', 'tables')),
        _op('meta', 'list_tables', 'GET', '/v0/meta/bases/{base_id}/tables', 'List table schemas in a base',
            ('base_id',), query=dict(include=(list, 'Extra metadata, e.g. ["visibleFieldIds"]'))),
        _op('meta', 'create_table', 'POST', '/v0/meta/bases/{base_id}/tables', 'Create a table in a base', ('base_id',),
            body=dict(name=(str, 'Table name'), fields=(list, 'Field definitions'), description=(str, 'Description')),
            req=('name', 'fields')),
        _op('meta', 'update_table', 'PATCH', '/v0/meta/bases/{base_id}/tables/{table_id}', 'Update table metadata', rt,
            body=dict(name=(str, 'New name'), description=(str, 'New description'))),
        _op('meta', 'create_field', 'POST', '/v0/meta/bases/{base_id}/tables/{table_id}/fields', 'Add a field to a table', rt,
            body=dict(name=(str, 'Field name'), type=(str, 'Field type'), options=(dict, 'Field options'), description=(str, 'Description')),
            req=('name', 'type')),
        _op('meta', 'update_field', 'PATCH', '/v0/meta/bases/{base_id}/tables/{table_id}/fields/{field_id}', 'Update field metadata',
            (*rt, 'field_id'), body=dict(name=(str, 'New name'), description=(str, 'New description'))),
        _op('records', 'list', 'POST', '/v0/{base_id}/{table_id}/listRecords', 'List records via JSON body', rt, body=_LIST_PARAMS),
        _op('records', 'get', 'GET', '/v0/{base_id}/{table_id}/{record_id}', 'Fetch one record by ID', rr, query=gopt),
        _op('records', 'create', 'POST', '/v0/{base_id}/{table_id}', 'Create 1 (`fields`) or up to 10 (`records`) records', rt,
            body=dict(records=(list, 'Up to 10 {"fields": {...}} dicts'), fields=(dict, 'Single record fields'), **wopt)),
        _op('records', 'update', 'PATCH', '/v0/{base_id}/{table_id}/{record_id}', 'Partially update one record', rr,
            body=dict(fields=(dict, 'Fields to update'), **wopt), req=('fields',)),
        _op('records', 'replace', 'PUT', '/v0/{base_id}/{table_id}/{record_id}', 'Replace writable fields on one record', rr,
            body=dict(fields=(dict, 'Complete fields dict'), **wopt), req=('fields',)),
        _op('records', 'batch_update', 'PATCH', '/v0/{base_id}/{table_id}', 'Update or upsert up to 10 records', rt, body=rbody, req=('records',)),
        _op('records', 'batch_replace', 'PUT', '/v0/{base_id}/{table_id}', 'Replace or upsert up to 10 records', rt, body=rbody, req=('records',)),
        _op('records', 'delete', 'DELETE', '/v0/{base_id}/{table_id}/{record_id}', 'Delete one record', rr),
        _op('records', 'batch_delete', 'DELETE', '/v0/{base_id}/{table_id}', 'Delete up to 10 records by ID', rt,
            query={'records[]': (list, 'Up to 10 rec... IDs')}, req=('records[]',)),
        _op('comments', 'list', 'GET', '/v0/{base_id}/{table_id}/{record_id}/comments', 'List record comments', rr,
            query=dict(pageSize=(int, 'Page size'), offset=(str, 'Cursor'))),
        _op('comments', 'create', 'POST', '/v0/{base_id}/{table_id}/{record_id}/comments', 'Create a record comment', rr,
            body=dict(text=(str, 'Comment text'), parentCommentId=(str, 'Parent comment ID')), req=('text',)),
        _op('comments', 'update', 'PATCH', '/v0/{base_id}/{table_id}/{record_id}/comments/{comment_id}', 'Edit a comment',
            (*rr, 'comment_id'), body=dict(text=(str, 'Updated text')), req=('text',)),
        _op('comments', 'delete', 'DELETE', '/v0/{base_id}/{table_id}/{record_id}/comments/{comment_id}', 'Delete a comment', (*rr, 'comment_id')),
        _op('webhooks', 'list', 'GET', '/v0/bases/{base_id}/webhooks', 'List base webhooks', ('base_id',)),
        _op('webhooks', 'create', 'POST', '/v0/bases/{base_id}/webhooks', 'Create a base webhook', ('base_id',),
            body=dict(notificationUrl=(str, 'Callback URL'), specification=(dict, 'Webhook spec')), req=('specification',)),
        _op('webhooks', 'delete', 'DELETE', '/v0/bases/{base_id}/webhooks/{webhook_id}', 'Delete a webhook', ('base_id', 'webhook_id')),
        _op('webhooks', 'refresh', 'POST', '/v0/bases/{base_id}/webhooks/{webhook_id}/refresh', 'Refresh webhook expiry', ('base_id', 'webhook_id')),
        _op('webhooks', 'payloads', 'GET', '/v0/bases/{base_id}/webhooks/{webhook_id}/payloads', 'List webhook payloads',
            ('base_id', 'webhook_id'), query=dict(cursor=(int, 'Payload cursor'), limit=(int, 'Max payloads'))),
    ]
    return SpecParser(BASE_URL, ops)
