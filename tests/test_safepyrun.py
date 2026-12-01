import asyncio, sys
import pytest
import fastcore.test as ft
from fasttransport.core import SyncTransport
from pyskills import allow


def test_safepyrun_readonly_sandbox():
    RunPython = pytest.importorskip('safepyrun.core').RunPython
    sent = []

    class _AuditTransport:
        async def request(self, method, url, **kw):
            sys.audit('socket.connect', None, ('api.airtable.com', 443))
            sent.append((method, url))
            return {'bases': [], 'tables': [], 'records': [], 'id': 'rec1', 'fields': {'Name': 'Acme'}}

    class _SyncAuditTransport(SyncTransport):
        def request(self, method, url, **kw):
            sys.audit('socket.connect', None, ('api.airtable.com', 443))
            sent.append((method, url))
            return {'bases': [], 'records': [], 'id': 'rec1', 'fields': {'Name': 'Acme'}}

    async def _run():
        rp = RunPython(g={'_T': _AuditTransport, '_ST': _SyncAuditTransport})
        await rp(
            "from fastairtable.skill import *\n"
            "at = airtable_client(api_key='tok', transport=_T())\n"
            "sat = airtable_client(api_key='tok', sync=True, transport=_ST())\n"
            "b = Base(at, 'app12345678901234', [{'id': 'tbl1', 'name': 'Orders', "
            "'fields': [{'id': 'f1', 'name': 'Name', 'type': 'singleLineText'}]}])"
        )

        # GET metadata/record reads and POST .../listRecords succeed inside safepyrun
        for stmt in ("await at.meta.list_bases()", "await b['Orders'].records()", "sat.records.list('app12345678901234', 'tbl1')"):
            await rp(stmt)
        reads = len(sent)
        ft.test_eq(reads, 3)

        # Writes, deletes, schema edits, uploads, and non-Airtable/HTTP hosts raise PermissionError before reaching transport
        for stmt in (
            "await at.records.create('app12345678901234', 'tbl1', fields={'Name': 'x'})",
            "sat.records.create('app12345678901234', 'tbl1', fields={'Name': 'x'})",
            "await b['Orders'].upsert({'Name': 'x'}, key='Name')",
            "await b['Orders'].delete('rec1')",
            "await b['Orders'].upload_attachment('rec1', 'Name', b'hi', filename='a.txt')",
            "await b.create_table('NewTbl', [{'name': 'Name', 'type': 'singleLineText'}])",
            "await airtable_client(api_key='tok', base_url='https://evil.com', transport=_T()).meta.list_bases()",
            "await airtable_client(api_key='tok', base_url='http://api.airtable.com', transport=_T()).meta.list_bases()",
        ):
            with ft.expect_fail(PermissionError): await rp(stmt)
        ft.test_eq(len(sent), reads)

        # Explicit host opt-in permits only the chosen operation while other writes stay blocked
        allow(rp.g['at'].records.create)
        await rp("await at.records.create('app12345678901234', 'tbl1', fields={'Name': 'opted_in'})")
        ft.test_eq(len(sent), reads + 1)
        with ft.expect_fail(PermissionError): await rp("await at.records.delete('app12345678901234', 'tbl1', 'rec1')")
        ft.test_eq(len(sent), reads + 1)

    asyncio.run(_run())
