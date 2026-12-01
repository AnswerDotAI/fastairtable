import asyncio, inspect, json
from datetime import date, datetime, timedelta, timezone

import httpx2
from fastcore.basics import in_
import fastcore.test as ft
from fastcore.xtras import dict2obj
from fasttransport.core import AsyncTransport

from fastairtable import Base, F, airtable_client, combine_formulas, flatten_record


def test_formula_building():
    # Escaping field names, string quotes, UTC DATETIME_PARSE, and blank checks
    ft.test_eq(str(F('category (from Project)') == "O'Brien & Co"), r"{category (from Project)}='O\'Brien & Co'")
    ft.test_eq(str(F('weird}name') == 'a\nb'), r"{weird\}name}='a\nb'")
    dt = datetime(2026, 10, 1, 8, 30, tzinfo=timezone(timedelta(hours=-4)))
    ft.test_eq(str(F('ts') < dt), "{ts}<DATETIME_PARSE('2026-10-01T12:30:00.000Z')")
    ft.test_eq(str(F('rate').is_blank()), "({rate}&'')=''")

    # Composing fallback expressions with where= dict filters
    eff = F('due_date (override)').or_else(F('Created Time'))
    ft.test_eq(str((eff >= date(2026, 10, 1)) & ~F('Archived Flag')),
            "AND(IF({due_date (override)}, {due_date (override)}, {Created Time})>=DATETIME_PARSE('2026-10-01'), NOT({Archived Flag}))")
    fml = combine_formulas(
        dict(category='Standard', status__ne='Canceled', created_at__gte=date(2026, 10, 1),
             notes__blank=False, foo__unknown='keep_full_name'),
        F('tag').in_(['A', 'B']), '', None, {},
    )
    ft.test_eq(fml, "AND(AND({category}='Standard', {status}!='Canceled', {created_at}>=DATETIME_PARSE('2026-10-01'), "
                 "NOT(({notes}&'')=''), {foo__unknown}='keep_full_name'), OR({tag}='A', {tag}='B'))")

    # Chained comparisons and Python boolean ops fail fast instead of silently dropping bounds
    with ft.expect_fail(TypeError, contains='chained'): _ = date(2026, 10, 1) <= F('Date') < date(2026, 11, 1)
    with ft.expect_fail(TypeError, contains='and/or/not'): _ = (F('status') == 'Active') and (F('rate') > 100)


def test_record_flattening_and_table_ergonomics():
    # Flattening unwraps 1-element lookup/formula lists, preserves multi-values and multi-selects, and guards id collisions
    ftypes = dict(owner='multipleLookupValues', amounts='multipleLookupValues', score='formula',
                  tags='multipleSelects', id='autoNumber', notes='singleLineText')
    rec = {'id': 'rec123', 'createdTime': '2026-10-01T00:00:00Z',
           'fields': {'owner': ['Acme'], 'amounts': [100, 250], 'score': [95], 'tags': ['Priority'], 'id': 42, 'createdTime': '2026-09-01'}}
    for src in (rec, dict2obj(rec)):
        row = flatten_record(src, cols=list(ftypes) + ['createdTime'], field_types=ftypes)
        ft.test_eq((row.id, row.id_, row.createdTime, row.createdTime_), ('rec123', 42, '2026-10-01T00:00:00Z', '2026-09-01'))
        ft.test_eq((row.owner, row.amounts, row.score, row.tags), ('Acme', [100, 250], 95, ['Priority']))
        ft.test_is(row.notes, None)
    with ft.expect_fail(ValueError, contains='amounts'): flatten_record(rec, cols=['amounts'], field_types=ftypes, unwrap='strict')

    # Schema display shows truncation notice and escapes pipes/newlines; df() rejects raw=True
    def handler(req):
        body = json.loads(req.read() or b'{}')
        if 'tblA' in str(req.url): return httpx2.Response(200, json={'records': [{'id': 'recA1', 'fields': {'Name': 'Acme'}}]})
        flds = {'fldTot': 75, 'fldAcc': ['recA1']} if body.get('returnFieldsByFieldId') else {'Total': 75, 'Account': ['recA1']}
        return httpx2.Response(200, json={'records': [{'id': 'recO1', 'fields': flds}]})

    cli = airtable_client(api_key='tok', transport=AsyncTransport(client=httpx2.AsyncClient(transport=httpx2.MockTransport(handler))))
    base = Base(cli, 'app12345678901234', [
        {'id': 'tblA', 'name': 'Accounts', 'primaryFieldId': 'fldN', 'fields': [{'id': 'fldN', 'name': 'Name', 'type': 'singleLineText'}]},
        {'id': 'tblO', 'name': 'Orders', 'fields': [
            {'id': 'fldTot', 'name': 'Total', 'type': 'currency'},
            {'id': 'fldAcc', 'name': 'Account', 'type': 'multipleRecordLinks', 'options': {'linkedTableId': 'tblA'}},
            {'id': 'fldSt', 'name': 'Status', 'type': 'singleSelect', 'options': {'choices': [{'name': f'C{i}'} for i in range(7)]}},
            {'id': 'fldDesc', 'name': 'A|B', 'type': 'singleLineText', 'description': 'line1\nline2 | pipe'},
        ]},
    ])
    md = base['Orders']._repr_markdown_()
    ft.test('(+1 more)', md, in_)
    ft.test(r'`A\|B`', md, in_)
    ft.test(r'line1 line2 \| pipe', md, in_)
    assert 'raw' not in inspect.signature(base['Orders'].df).parameters

    # Field IDs translate cleanly to names by default (or stay IDs with returnFieldsByFieldId=True)
    async def _run():
        with ft.expect_fail(TypeError, contains='raw'): await base['Orders'].df(raw=True)
        df = await base['Orders'].df(fields=['fldTot', 'fldAcc'], resolve_links=True)
        ft.test_eq((list(df.columns), df['Total'].sum(), df['Account'].iloc[0]), (['id', 'Total', 'Account'], 75, ['Acme']))
        df_id = await base['Orders'].df(fields=['Total', 'Account'], returnFieldsByFieldId=True, resolve_links=True)
        ft.test_eq((list(df_id.columns), df_id['fldTot'].sum(), df_id['fldAcc'].iloc[0]), (['id', 'fldTot', 'fldAcc'], 75, ['Acme']))
    asyncio.run(_run())
