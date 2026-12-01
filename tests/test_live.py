import asyncio, os, uuid
from datetime import date
import pytest

from fastairtable import F, airtable_client

pytestmark = pytest.mark.slow

_CLIENTS_TBL = 'fastairtable_clients'
_PROJECTS_TBL = 'fastairtable_projects'


def _creds():
    key, bid = os.getenv('AIRTABLE_TEST_API_KEY'), os.getenv('AIRTABLE_TEST_BASE_ID')
    if not key or not bid: pytest.skip('Set AIRTABLE_TEST_API_KEY and AIRTABLE_TEST_BASE_ID to run live tests')
    return key, bid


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
        await base.refresh()
        clients = base[_CLIENTS_TBL]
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
            await base.refresh()
            projects = base[_PROJECTS_TBL]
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
        # Hard safety guard: refuse to write unless token is strictly scoped to AIRTABLE_TEST_BASE_ID
        assert {b.id for b in bases} == {bid}, f'Expected token scoped only to {bid}, got {[b.id for b in bases]}'
        base = await at.base(bases[0].name)
        assert base.id == bid

        clients, projects = await _ensure_schema(base)
        assert clients.choices('status') == ['Active', 'Trial', 'Canceled']
        assert 'client_name_lookup' in projects.computed_fields
        assert 'client_name_lookup' not in projects.writable_fields

        created_clients, created_projects = [], []
        try:
            # Batch create > 10 records to verify 10-record chunking and multi-page offset pagination
            c_rows = [
                {'client_name': f'{tag}_c{i:02d}', 'status': 'Active' if i < 10 else 'Canceled',
                 'tags': ['VIP'], 'rate': float(100 + i), 'start_date': f'2026-10-{i + 1:02d}'}
                for i in range(12)
            ]
            recs = await clients.create(c_rows)
            created_clients.extend(r.id for r in recs)
            assert len(recs) == 12
            assert recs[0].external_id is None
            assert recs[0].tags == ['VIP']

            # Natural-key upsert: update existing + insert new without fetching rec... IDs
            up = await clients.upsert([
                {'client_name': f'{tag}_c00', 'external_id': 'ext_updated'},
                {'client_name': f'{tag}_new', 'status': 'Trial', 'rate': 250.0, 'start_date': '2026-10-20'},
            ], key='client_name')
            created_clients.extend(r.id for r in up if r.id not in created_clients)
            c0 = await clients.find(client_name=f'{tag}_c00')
            assert c0 is not None and c0.external_id == 'ext_updated'
            u1 = await clients.update({'id': c0.id, 'external_id': 'ext_single_dict'})
            assert u1.id == c0.id and u1.external_id == 'ext_single_dict'
            u2 = await clients.update(c0.id, {'external_id': 'ext_updated'})
            assert u2.external_id == 'ext_updated'

            # Paginated query with where= dict filters and shorthand sort
            active = await clients.records(
                where=dict(client_name__contains=tag, status__ne='Canceled', start_date__gte=date(2026, 10, 5)),
                sort=['-rate'], page_size=4,
            )
            assert len(active) == 7
            assert active[0].rate > active[-1].rate

            # DataFrame with non-empty and empty queries preserving columns
            df = await clients.df(fields=['client_name', 'status', 'external_id'],
                                  where=dict(client_name=f'{tag}_c00'), index='client_name')
            assert list(df.columns) == ['id', 'status', 'external_id']
            assert df.loc[f'{tag}_c00', 'external_id'] == 'ext_updated'
            empty_df = await clients.df(fields=['client_name', 'external_id'], where=dict(client_name=f'{tag}_missing'))
            assert len(empty_df) == 0 and list(empty_df.columns) == ['id', 'client_name', 'external_id']

            # Field ID translation in df() + is_blank() excluding numeric 0
            fld_ext = clients.field('external_id').id
            df_by_id = await clients.df(fields=[fld_ext], where=dict(client_name=f'{tag}_c00'))
            assert list(df_by_id.columns) == ['id', 'external_id'] and df_by_id['external_id'].iloc[0] == 'ext_updated'
            zero_rec = await clients.create({'client_name': f'{tag}_zero', 'rate': 0.0})
            blank_rec = await clients.create({'client_name': f'{tag}_blank'})
            created_clients.extend([zero_rec.id, blank_rec.id])
            blank_rates = await clients.records(where=dict(client_name__contains=tag, rate__blank=True))
            assert [r.client_name for r in blank_rates] == [f'{tag}_blank']

            # Linked records + lookup unwrapping (single scalar vs preserved multi-element list) + resolve_links
            p_recs = await projects.create([
                {'project_name': f'{tag}_p1', 'client': [recs[0].id], 'amount': 500.0, 'status': 'Open', 'due_date': '2026-10-10'},
                {'project_name': f'{tag}_p2', 'client': [recs[0].id, recs[1].id], 'amount': 900.0, 'status': 'Open', 'due_date': '2026-10-02', 'override_date': '2026-10-15'},
            ])
            created_projects.extend(r.id for r in p_recs)

            eff_dt = F('override_date').or_else(F('due_date'))
            queried = await projects.records(
                where=dict(project_name__contains=tag),
                formula=eff_dt >= date(2026, 10, 12),
                resolve_links=True,
            )
            assert [r.project_name for r in queried] == [f'{tag}_p2']
            assert set(queried[0].client) == {f'{tag}_c00', f'{tag}_c01'}
            assert set(queried[0].client_name_lookup) == {f'{tag}_c00', f'{tag}_c01'}

            p1 = await projects.find(project_name=f'{tag}_p1', resolve_links=True)
            assert p1.client_name_lookup == f'{tag}_c00'
            assert p1.client == [f'{tag}_c00']

            with pytest.raises(ValueError, match='client_name_lookup'):
                await projects.records(where=dict(project_name=f'{tag}_p2'), unwrap='strict')
        finally:
            if created_projects: await projects.delete(created_projects)
            if created_clients: await clients.delete(created_clients)

        # Verify zero leaked records
        assert await projects.records(where=dict(project_name__contains=tag)) == []
        assert await clients.records(where=dict(client_name__contains=tag)) == []

    asyncio.run(_run())
