from datetime import date, datetime, timedelta, timezone
import pytest

from fastspec.spec import SpecParser
from fastairtable import (
    F, airtable_client, airtable_spec, combine_formulas, flatten_record,
    normalize_sort, unwrap_value, where_formula,
)


def test_field_and_literal_escaping():
    assert str(F('category (from Project)') == "O'Brien & Co") == r"{category (from Project)}='O\'Brien & Co'"
    assert str(F('weird}name') == 'a\nb') == r"{weird\}name}='a\nb'"
    assert str(F('active') == True) == '{active}=TRUE()'
    assert str(F('active') == False) == '{active}=FALSE()'
    assert str(F('rate') == 1) == '{rate}=1'
    assert str(F('notes') == None) == '{notes}=BLANK()'
    assert str(F('d') >= date(2026, 10, 1)) == "{d}>=DATETIME_PARSE('2026-10-01')"
    dt = datetime(2026, 10, 1, 8, 30, tzinfo=timezone(timedelta(hours=-4)))
    assert str(F('ts') < dt) == "{ts}<DATETIME_PARSE('2026-10-01T12:30:00.000Z')"


def test_expr_combinators_and_helpers():
    dt = F('due_date (override)').or_else(F('Created Time'))
    assert str(dt) == 'IF({due_date (override)}, {due_date (override)}, {Created Time})'
    expr = (dt >= '2026-10-01') & (dt < '2026-11-01') & ~F('Archived Flag')
    assert str(expr) == "AND(AND(IF({due_date (override)}, {due_date (override)}, {Created Time})>='2026-10-01', IF({due_date (override)}, {due_date (override)}, {Created Time})<'2026-11-01'), NOT({Archived Flag}))"
    assert str(F('status').in_(['Active', 'Trial'])) == "OR({status}='Active', {status}='Trial')"
    assert str(F('status').in_([])) == 'FALSE()'
    assert str(F('name').contains('Acme')) == "FIND('Acme', {name})>0"
    assert str(F('name').contains('acme', case=False)) == "FIND(LOWER('acme'), LOWER({name}))>0"
    assert str(F('rate').is_blank()) == "({rate}&'')=''"


def test_where_formula_and_combine():
    fml = where_formula(dict(
        category='Standard',
        status__ne='Canceled',
        created_at__gte=date(2026, 10, 1),
        created_at__lt=date(2026, 11, 1),
        notes__blank=False,
        foo__unknown='keep_full_name',
    ))
    assert fml == (
        "AND({category}='Standard', {status}!='Canceled', "
        "{created_at}>=DATETIME_PARSE('2026-10-01'), {created_at}<DATETIME_PARSE('2026-11-01'), "
        "NOT(({notes}&'')=''), {foo__unknown}='keep_full_name')"
    )
    assert where_formula({}) == ''
    assert where_formula(F('a') == 1) == '{a}=1'
    assert combine_formulas(dict(a=1), F('b') > 2, '', None, {}) == 'AND({a}=1, {b}>2)'
    with pytest.raises(TypeError, match='chained'):
        _ = date(2026, 10, 1) <= F('Date') < date(2026, 11, 1)
    with pytest.raises(TypeError, match='and/or/not'):
        _ = (F('status') == 'Active') and (F('rate') > 100)


def test_normalize_sort():
    assert normalize_sort(None) is None
    assert normalize_sort('Name') == [{'field': 'Name', 'direction': 'asc'}]
    assert normalize_sort(['Name', '-Date', {'field': 'Amount', 'direction': 'desc'}]) == [
        {'field': 'Name', 'direction': 'asc'},
        {'field': 'Date', 'direction': 'desc'},
        {'field': 'Amount', 'direction': 'desc'},
    ]


def test_unwrap_and_flatten_record():
    ftypes = {
        'owner_name': 'multipleLookupValues',
        'amounts': 'multipleLookupValues',
        'tags': 'multipleSelects',
        'owner_links': 'multipleRecordLinks',
        'notes': 'singleLineText',
    }
    rec = {
        'id': 'rec123',
        'createdTime': '2026-10-01T00:00:00.000Z',
        'fields': {
            'owner_name': ['Acme Corp'],
            'amounts': [100, 250],
            'tags': ['Priority'],
            'owner_links': ['recO1'],
        },
    }
    from fastcore.xtras import dict2obj
    for src in (rec, dict2obj(rec)):
        row = flatten_record(src, cols=['owner_name', 'amounts', 'tags', 'owner_links', 'notes'],
                             field_types=ftypes, unwrap='single', resolved={'owner_links': {'recO1': 'Acme Corp'}})
        assert row.id == 'rec123'
        assert row.owner_name == 'Acme Corp'
        assert row.amounts == [100, 250] and isinstance(row.amounts, list)
        assert row.tags == ['Priority'] and isinstance(row.tags, list)
        assert row.owner_links == ['Acme Corp']
        assert row.notes is None

    with pytest.raises(ValueError, match='amounts'):
        flatten_record(rec, cols=['amounts'], field_types=ftypes, unwrap='strict')

    assert unwrap_value(['Priority'], 'multipleSelects', mode='all') == 'Priority'
    assert unwrap_value([], 'multipleLookupValues', mode='single') is None
    assert unwrap_value(['Acme'], 'multipleLookupValues', mode=False) == ['Acme']


def test_spec_roundtrip_and_offline_client():
    sp = airtable_spec()
    sp2 = SpecParser.from_dict(sp.to_dict())
    assert len(sp2.ops) == len(sp.ops) >= 24
    cli = airtable_client(api_key='test-token')
    assert hasattr(cli.meta, 'list_tables')
    assert hasattr(cli.records, 'list')
    assert hasattr(cli.records, 'batch_delete')


def test_id_collision_formula_unwrap_repr_and_df_raw():
    import asyncio, inspect
    from fastairtable import Base
    row = flatten_record(
        {'id': 'rec999', 'createdTime': '2026-10-01T00:00:00Z', 'fields': {'id': 42, 'createdTime': '2026-09-01', 'score': [95]}},
        cols=['id', 'createdTime', 'score'], field_types={'id': 'autoNumber', 'score': 'formula'},
    )
    assert row.id == 'rec999' and row.id_ == 42
    assert row.createdTime == '2026-10-01T00:00:00Z' and row.createdTime_ == '2026-09-01'
    assert row.score == 95
    base = Base(airtable_client(api_key='test-token'), 'app12345678901234', [{
        'id': 'tbl1', 'name': 'Orders', 'fields': [
            {'id': 'f1', 'name': 'Status', 'type': 'singleSelect', 'options': {'choices': [{'name': f'C{i}'} for i in range(7)]}},
            {'id': 'f2', 'name': 'A|B', 'type': 'singleLineText', 'description': 'line1\nline2 | pipe'},
        ],
    }])
    md = base['Orders']._repr_markdown_()
    assert '(+1 more)' in md
    assert r'`A\|B`' in md and r'line1 line2 \| pipe' in md
    assert 'raw' not in inspect.signature(base['Orders'].df).parameters
    with pytest.raises(TypeError, match='raw'):
        asyncio.run(base['Orders'].df(raw=True))


def test_field_id_translation_in_records_df_and_links():
    import asyncio, json, httpx2
    from fastairtable import Base
    from fasttransport.core import AsyncTransport
    def handler(req):
        body = json.loads(req.read() or b'{}')
        if 'tblA' in str(req.url): return httpx2.Response(200, json={'records': [{'id': 'recA1', 'fields': {'Name': 'Acme'}}]})
        if body.get('returnFieldsByFieldId'):
            return httpx2.Response(200, json={'records': [{'id': 'recO1', 'fields': {'fldTot': 75, 'fldAcc': ['recA1']}}]})
        return httpx2.Response(200, json={'records': [{'id': 'recO1', 'fields': {'Total': 75, 'Account': ['recA1']}}]})
    cli = airtable_client(api_key='tok', transport=AsyncTransport(client=httpx2.AsyncClient(transport=httpx2.MockTransport(handler))))
    base = Base(cli, 'app12345678901234', [
        {'id': 'tblA', 'name': 'Accounts', 'primaryFieldId': 'fldN', 'fields': [{'id': 'fldN', 'name': 'Name', 'type': 'singleLineText'}]},
        {'id': 'tblO', 'name': 'Orders', 'fields': [
            {'id': 'fldTot', 'name': 'Total', 'type': 'currency'},
            {'id': 'fldAcc', 'name': 'Account', 'type': 'multipleRecordLinks', 'options': {'linkedTableId': 'tblA'}},
        ]},
    ])
    async def _run():
        recs = await base['Orders'].records(fields=['fldTot', 'fldAcc'], resolve_links=True)
        assert recs[0].Total == 75 and recs[0].Account == ['Acme']
        df = await base['Orders'].df(fields=['fldTot', 'fldAcc'], resolve_links=True)
        assert list(df.columns) == ['id', 'Total', 'Account'] and df['Total'].sum() == 75 and df['Account'].iloc[0] == ['Acme']
        df_id = await base['Orders'].df(fields=['Total', 'Account'], returnFieldsByFieldId=True, resolve_links=True)
        assert list(df_id.columns) == ['id', 'fldTot', 'fldAcc'] and df_id['fldTot'].sum() == 75 and df_id['fldAcc'].iloc[0] == ['Acme']
    asyncio.run(_run())
