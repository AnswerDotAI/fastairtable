import asyncio, os, uuid
from datetime import date
import httpx2, pytest
from fastcore.basics import gt, in_
import fastcore.test as ft
from fasttransport.errors import APIError

from fastairtable import F, airtable_client

pytestmark = pytest.mark.slow
_CLIENTS_TBL, _PROJECTS_TBL = 'fastairtable_clients', 'fastairtable_projects'


def _creds():
    key, bid = os.getenv('AIRTABLE_TEST_API_KEY'), os.getenv('AIRTABLE_TEST_BASE_ID')
    if not key or not bid: pytest.skip('Set AIRTABLE_TEST_API_KEY and AIRTABLE_TEST_BASE_ID to run live tests')
    return key, bid


def _has_perm_err(e):
    "True when `PermissionError` appears in `e`, its cause/context chain, or any nested `BaseExceptionGroup`."
    if isinstance(e, PermissionError): return True
    if isinstance(e, BaseExceptionGroup) and any(_has_perm_err(sub) for sub in e.exceptions): return True
    nxt = e.__cause__ or e.__context__
    return _has_perm_err(nxt) if nxt else False


async def _ensure_schema(base):
    if _CLIENTS_TBL not in base.tables:
        await base.create_table(_CLIENTS_TBL, [
            {'name': 'client_name', 'type': 'singleLineText'},
            {'name': 'status', 'type': 'singleSelect', 'options': {'choices': [{'name': 'Active'}, {'name': 'Trial'}, {'name': 'Canceled'}]}},
            {'name': 'tags', 'type': 'multipleSelects', 'options': {'choices': [{'name': 'VIP'}, {'name': 'Annual'}]}},
            {'name': 'rate', 'type': 'number', 'options': {'precision': 2}},
            {'name': 'start_date', 'type': 'date', 'options': {'dateFormat': {'name': 'iso'}}},
            {'name': 'external_id', 'type': 'singleLineText'},
        ])
    clients = base[_CLIENTS_TBL]
    if 'external_id' not in clients.field_names:
        await base.cli.meta.create_field(base.id, clients.id, name='external_id', type='singleLineText')
        clients = (await base.refresh())[_CLIENTS_TBL]
    if _PROJECTS_TBL not in base.tables:
        await base.create_table(_PROJECTS_TBL, [
            {'name': 'project_name', 'type': 'singleLineText'},
            {'name': 'client', 'type': 'multipleRecordLinks', 'options': {'linkedTableId': clients.id}},
            {'name': 'amount', 'type': 'number', 'options': {'precision': 2}},
            {'name': 'status', 'type': 'singleSelect', 'options': {'choices': [{'name': 'Open'}, {'name': 'Canceled'}]}},
            {'name': 'due_date', 'type': 'date', 'options': {'dateFormat': {'name': 'iso'}}},
            {'name': 'override_date', 'type': 'date', 'options': {'dateFormat': {'name': 'iso'}}},
        ])
    projects = base[_PROJECTS_TBL]
    for dfld in ('due_date', 'override_date'):
        if dfld not in projects.field_names:
            await base.cli.meta.create_field(base.id, projects.id, name=dfld, type='date', options={'dateFormat': {'name': 'iso'}})
            projects = (await base.refresh())[_PROJECTS_TBL]
    if 'client_name_lookup' not in projects.field_names:
        await base.cli.meta.create_field(
            base.id, projects.id, name='client_name_lookup', type='multipleLookupValues',
            options={'recordLinkFieldId': projects.field('client').id, 'fieldIdInLinkedTable': clients.field('client_name').id},
        )
        await base.refresh()
    return base[_CLIENTS_TBL], base[_PROJECTS_TBL]


def test_live_end_to_end():
    key, bid = _creds()
    tag = f'ft_{uuid.uuid4().hex[:8]}'

    async def _run():
        at = airtable_client(api_key=key)
        bases = await at.bases()
        # Refuse to write unless the token is strictly scoped to AIRTABLE_TEST_BASE_ID
        ft.test_eq({b.id for b in bases}, {bid})
        base = await at.base(bases[0].name)
        ft.test_eq(base.id, bid)

        clients, projects = await _ensure_schema(base)
        ft.test_eq(clients.choices('status'), ['Active', 'Trial', 'Canceled'])
        ft.test('client_name_lookup', projects.computed_fields, in_)

        created_clients, created_projects = [], []
        try:
            # Batch create > 10 rows (chunking), natural-key upsert, and single-dict update
            c_rows = [{'client_name': f'{tag}_c{i:02d}', 'status': 'Active' if i < 10 else 'Canceled',
                       'tags': ['VIP'], 'rate': float(100 + i), 'start_date': f'2026-10-{i + 1:02d}'} for i in range(12)]
            recs = await clients.create(c_rows)
            created_clients.extend(r.id for r in recs)
            ft.test_eq((len(recs), recs[0].tags), (12, ['VIP']))
            ft.test_is(recs[0].external_id, None)

            up = await clients.upsert([
                {'client_name': f'{tag}_c00', 'external_id': 'ext_updated'},
                {'client_name': f'{tag}_new', 'status': 'Trial', 'rate': 250.0, 'start_date': '2026-10-20'},
            ], key='client_name')
            created_clients.extend(r.id for r in up if r.id not in created_clients)
            c0 = await clients.find(client_name=f'{tag}_c00')
            ft.test_eq(c0.external_id, 'ext_updated')
            ft.test_eq((await clients.update({'id': c0.id, 'external_id': 'ext_single'})).external_id, 'ext_single')
            ft.test_eq((await clients.update(c0.id, {'external_id': 'ext_updated'})).external_id, 'ext_updated')

            # Paginated where= query, DataFrame column preservation, field-ID translation, and blank vs zero
            active = await clients.records(
                where=dict(client_name__contains=tag, status__ne='Canceled', start_date__gte=date(2026, 10, 5)),
                sort=['-rate'], page_size=4,
            )
            ft.test_eq(len(active), 7)
            ft.test(active[0].rate, active[-1].rate, gt)

            df = await clients.df(fields=['client_name', 'status', 'external_id'], where=dict(client_name=f'{tag}_c00'), index='client_name')
            ft.test_eq((list(df.columns), df.loc[f'{tag}_c00', 'external_id']), (['id', 'status', 'external_id'], 'ext_updated'))
            empty_df = await clients.df(fields=['client_name', 'external_id'], where=dict(client_name=f'{tag}_missing'))
            ft.test_eq((len(empty_df), list(empty_df.columns)), (0, ['id', 'client_name', 'external_id']))

            df_by_id = await clients.df(fields=[clients.field('external_id').id], where=dict(client_name=f'{tag}_c00'))
            ft.test_eq((list(df_by_id.columns), df_by_id['external_id'].iloc[0]), (['id', 'external_id'], 'ext_updated'))

            extra = await clients.create([{'client_name': f'{tag}_zero', 'rate': 0.0}, {'client_name': f'{tag}_blank'}])
            created_clients.extend(r.id for r in extra)
            ft.test_eq([r.client_name for r in await clients.records(where=dict(client_name__contains=tag, rate__blank=True))], [f'{tag}_blank'])

            # Linked records, lookup unwrapping (scalar vs preserved multi-list), strict mode, and resolve_links
            p_recs = await projects.create([
                {'project_name': f'{tag}_p1', 'client': [recs[0].id], 'amount': 500.0, 'status': 'Open', 'due_date': '2026-10-10'},
                {'project_name': f'{tag}_p2', 'client': [recs[0].id, recs[1].id], 'amount': 900.0, 'status': 'Open', 'due_date': '2026-10-02', 'override_date': '2026-10-15'},
            ])
            created_projects.extend(r.id for r in p_recs)

            queried = await projects.records(
                where=dict(project_name__contains=tag),
                formula=F('override_date').or_else(F('due_date')) >= date(2026, 10, 12),
                resolve_links=True,
            )
            ft.test_eq([r.project_name for r in queried], [f'{tag}_p2'])
            ft.test_eq((set(queried[0].client), set(queried[0].client_name_lookup)), ({f'{tag}_c00', f'{tag}_c01'}, {f'{tag}_c00', f'{tag}_c01'}))

            p1 = await projects.find(project_name=f'{tag}_p1', resolve_links=True)
            ft.test_eq((p1.client_name_lookup, p1.client), (f'{tag}_c00', [f'{tag}_c00']))
            with ft.expect_fail(ValueError, contains='client_name_lookup'):
                await projects.records(where=dict(project_name=f'{tag}_p2'), unwrap='strict')
        finally:
            if created_projects: await projects.delete(created_projects)
            if created_clients: await clients.delete(created_clients)

        ft.test_eq(await projects.records(where=dict(project_name__contains=tag)), [])
        ft.test_eq(await clients.records(where=dict(client_name__contains=tag)), [])

    asyncio.run(_run())


def test_live_safepyrun_readonly():
    RunPython = pytest.importorskip('safepyrun.core').RunPython
    key, bid = _creds()

    async def _run():
        rp = RunPython(g={'_key': key, '_bid': bid})
        await rp(
            "from fastairtable.skill import *\n"
            "at = airtable_client(api_key=_key)\n"
            "sat = airtable_client(api_key=_key, sync=True)\n"
            "bases = await at.bases()\n"
            "assert {b.id for b in bases} == {_bid}\n"
            "base = await at.base(_bid)\n"
            "tbl = base['fastairtable_clients']\n"
            "await tbl.records(max_records=1)\n"
            "await tbl.find(client_name='__nonexistent__')"
        )
        # Sync writes and single-IP bad hosts surface PermissionError directly
        for stmt in (
            "sat.records.create(_bid, tbl.id, fields={'client_name': 'should_fail'})",
            "await airtable_client(api_key='tok', base_url='https://evil.com').meta.list_bases()",
        ):
            with ft.expect_fail(PermissionError): await rp(stmt)

        # Async writes to multi-IP Airtable hosts are blocked at the socket; safepyrun._find_perm_err
        # does not yet recurse into anyio's ExceptionGroup, so they surface as APIError/ConnectError wrapping PermissionError.
        for stmt in (
            "await tbl.create({'client_name': 'should_fail'})",
            "await tbl.upsert({'client_name': 'should_fail'}, key='client_name')",
            "await tbl.delete('rec00000000000000')",
            "await tbl.upload_attachment('rec00000000000000', 'client_name', b'hi', filename='a.txt')",
            "await base.create_table('should_fail', [{'name': 'Name', 'type': 'singleLineText'}])",
        ):
            with pytest.raises((PermissionError, APIError, httpx2.ConnectError)) as ei: await rp(stmt)
            assert _has_perm_err(ei.value), f'Expected underlying PermissionError, got {ei.value!r}'

    asyncio.run(_run())
