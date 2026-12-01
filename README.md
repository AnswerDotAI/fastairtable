# fastairtable

Schema-aware async Python client and PySkill for Airtable built on [`fastspec`](https://github.com/AnswerDotAI/fastspec).

## Install

```sh
pip install fastairtable
```

## Quick Start

```python
from datetime import date
from fastairtable import airtable_client, F

at = airtable_client()                # reads AIRTABLE_API_KEY
base = await at.base("My Base")       # or await at.base() using AIRTABLE_BASE_ID

# Inspect tables, fields, and select choices
base.tables
base["Clients"].choices("Plan")

# Query flat records with safe lookup unwrapping and Pythonic filters
projects = await base["Projects"].records(
    where=dict(
        created_at__gte=date(2026, 10, 1),
        category="Fixed",
        status__ne="Canceled",
    ),
    sort=["-created_at"],
)

# Load a DataFrame with guaranteed columns even when empty
clients = await base["Clients"].df(
    fields=["name", "Plan", "external_id"],
    index="name",
)

# Upsert by natural key without fetching rec... IDs first
await base["Clients"].upsert(
    {"name": "Acme Corp", "external_id": "ext_123"},
    key="name",
)
```
