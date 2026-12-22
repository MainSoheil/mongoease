# mongoease

Tiny typed MongoDB models built on PyMongo and dataclasses. No decorators, one dependency.

```bash
pip install mongoease
```
**PyPI:** https://pypi.org/project/mongoease/  
**GitHub:** https://github.com/MainSoheil/mongoease

## Quick start

```python
import mongoease as me

class Product(me.Base, collection="products", indexes=[me.IndexModel("name", unique=True)]):
    name: str
    price: int
    brand: str
    tags: list[str] = me.field(default_factory=list)

me.connect("shop", "mongodb://localhost:27017")
Product.ensure_indexes()

phone = Product.create("iPhone", 1000, "Apple")
phone.update(price=900)
phone.increment(price=-50)

for p in Product.find_all(brand="Apple").sort("-price").limit(10):
    print(p)

phone.delete()
```

`Base` adds `_id`, `created_at` and `updated_at` (UTC) to every model.

## API

| Task | Methods |
| --- | --- |
| Connect | `connect(db_name, uri)`, `disconnect()` |
| Create | `save()`, `create()`, `insert_many()`, `get_or_create()` |
| Read | `find()`, `get()`, `find_by_id()`, `find_all()`, `count_documents()`, `exists()`, `aggregate()` |
| Query results | `sort()`, `skip()`, `limit()`, `page()`, `first()`, `all()`, `count()` |
| Update | `update()`, `increment()`, `update_one()`, `update_many()`, `refresh()` |
| Delete | `delete()`, `delete_one()`, `delete_many()`, `delete_all()` |
| Schema | `ensure_indexes()`, `migrate_add_fields()`, `migrate_rename_field()`, `migrate_remove_fields()` |
| Output | `to_dict(exclude=...)`, `to_json(exclude=...)` |
| Escape hatch | `get_collection()` returns the PyMongo collection |

## Queries

Keyword arguments are **always literal values**. To use MongoDB operators, pass a dict first:

```python
Product.find(name=user_input)                       # safe with any input
Product.find_all({"price": {"$gte": 500}}, brand="Apple")
```

Dict queries are raw MongoDB. Never build one from unchecked input:
`Product.find({"name": request_data["name"]})` lets a client send `{"$ne": None}`.

Field names are checked, so a typo raises `QueryError` instead of matching nothing.
`delete_one` and `delete_many` refuse to run without a filter.

## Types

Values are checked when an object is created, saved, updated or loaded. Supported:
plain types, `X | None`, `list`, `dict`, `set`, `Literal`, `Enum`, and nested dataclasses.

```python
from dataclasses import dataclass

@dataclass
class Address:
    city: str

class User(me.Base):
    email: str
    address: Address | None = None
```

Use `me.field(default_factory=...)` for list and dict defaults.
Method names such as `update`, `find` or `delete` cannot be used as field names.

## Errors

All inherit from `MongoEaseError`.

| Error | Also a | Raised when |
| --- | --- | --- |
| `ValidationError` | `TypeError` | a value or stored document has the wrong type |
| `QueryError` | `ValueError` | unknown field, protected field or unsafe call |
| `DocumentNotFound` | `LookupError` | `get`, `update_one`, or saving or deleting a vanished document |
| `NotConnectedError` | `RuntimeError` | `connect()` was not called |

Unique index violations raise PyMongo's `DuplicateKeyError`, re-exported by mongoease.

## Changing a model

```python
Product.migrate_add_fields(stock=0)                 # new field
Product.migrate_rename_field("title", "name")       # after renaming on the model
Product.migrate_remove_fields("legacy_code")        # after removing from the model
```

Back up your data before running a migration.

## Limitations

Synchronous only, one database at a time, no transactions, no relations between models.
`save()` writes every field, so concurrent saves are last-write-wins; use `update()`
or `increment()` when that matters.

## Development

```bash
pip install -e ".[dev]"
docker run -d -p 27017:27017 mongo:8
pytest
```
