import json
import os
import uuid
from dataclasses import dataclass
from datetime import timezone
from enum import Enum

import pytest

import mongoease as me

URI = os.environ.get("MONGODB_URI", "mongodb://localhost:27017")


class Color(Enum):
    RED = "red"
    BLUE = "blue"


@dataclass
class Spec:
    weight: float
    color: Color


class Product(me.Base, collection="products"):
    name: str
    price: int
    brand: str
    tags: list[str] = me.field(default_factory=list)
    spec: Spec | None = None


class User(me.Base, indexes=[me.IndexModel("email", unique=True)]):
    username: str
    email: str


@pytest.fixture(autouse=True)
def database():
    name = f"mongoease_test_{uuid.uuid4().hex[:8]}"
    db = me.connect(name, URI, serverSelectionTimeoutMS=3000)
    yield db
    # reconnect, because a test may have closed the client
    me.connect(name, URI).client.drop_database(name)
    me.disconnect()


@pytest.fixture
def phones():
    return Product.insert_many([
        Product("iPhone", 1000, "Apple"),
        Product("Pixel", 800, "Google"),
        Product("iPad", 600, "Apple"),
    ])


def test_save_and_load_round_trip():
    product = Product("iPhone", 1000, "Apple", ["new"], Spec(170, Color.BLUE))
    product.save()
    loaded = Product.find_by_id(str(product._id))
    assert loaded == product
    assert loaded.spec.color is Color.BLUE
    assert loaded.created_at.tzinfo is not None
    assert loaded.created_at.utcoffset() == timezone.utc.utcoffset(None)


def test_save_updates_instead_of_inserting_twice():
    product = Product.create("iPhone", 1000, "Apple")
    product.price = 900
    product.save()
    assert Product.count_documents() == 1
    assert Product.get(name="iPhone").price == 900


@pytest.mark.parametrize("price", ["1000", True, 10.5, None])
def test_wrong_type_is_rejected(price):
    with pytest.raises(me.ValidationError):
        Product("iPhone", price, "Apple")


def test_nested_types_are_checked():
    with pytest.raises(me.ValidationError):
        Product("a", 1, "b", tags=[1])
    with pytest.raises(me.ValidationError):
        Product("a", 1, "b", spec=Spec("heavy", Color.RED))


def test_save_revalidates_reassigned_attributes():
    product = Product("iPhone", 1000, "Apple")
    product.price = "cheap"
    with pytest.raises(me.ValidationError):
        product.save()
    assert Product.count_documents() == 0


def test_reserved_field_names():
    with pytest.raises(TypeError, match="reserved"):
        class Bad(me.Base):
            update: str


def test_query_sort_page_and_count(phones):
    cheapest_first = Product.find_all(brand="Apple").sort("price")
    assert [p.name for p in cheapest_first] == ["iPad", "iPhone"]
    assert Product.find_all().sort("-price").first().name == "iPhone"
    assert [p.name for p in Product.find_all().page(2, per_page=2)] == ["iPad"]
    assert Product.find_all().skip(1).count() == 2
    assert Product.count_documents({"price": {"$gt": 700}}) == 2
    assert Product.exists(brand="Google")
    assert Product.find(name="Nokia") is None
    with pytest.raises(me.DocumentNotFound):
        Product.get(name="Nokia")


def test_keyword_filters_block_operator_injection():
    User.create("admin", "admin@example.com")
    assert User.find(username={"$ne": None}) is None
    assert User.delete_many(username={"$ne": None}) == 0


@pytest.mark.parametrize("query", [{"nme": "x"}, {"$or": [{"nme": "x"}]}, {"$where": "true"}])
def test_bad_queries(query):
    with pytest.raises(me.QueryError):
        Product.find(query)


def test_updates(phones):
    iphone = phones[0]
    iphone.update(price=950)
    assert Product.get(_id=iphone._id).price == 950
    Product.update_one({"name": "Pixel"}, price=700)
    assert Product.update_many({"brand": "Apple"}, brand="APPLE").modified_count == 2
    assert iphone.refresh().brand == "APPLE"
    with pytest.raises(me.QueryError):
        iphone.update(created_at=iphone.created_at)
    with pytest.raises(me.QueryError):
        Product.update_many(None, price=1)
    with pytest.raises(me.DocumentNotFound):
        Product.update_one({"name": "Nokia"}, price=1)


def test_increment():
    product = Product.create("iPhone", 1000, "Apple")
    product.increment(price=-100)
    assert product.price == 900 == product.refresh().price
    with pytest.raises(me.ValidationError):
        product.increment(price=0.5)


def test_deletes(phones):
    iphone = phones[0]
    iphone.delete()
    assert iphone._id is None
    assert Product.delete_one(name="Pixel") is True
    assert Product.delete_one(name="Pixel") is False
    assert Product.delete_many(brand="Apple") == 1
    iphone.save()  # a deleted object can be inserted again
    assert Product.delete_all() == 1


@pytest.mark.parametrize("args", [(), ({},)])
def test_delete_without_filter_is_refused(phones, args):
    for method in (Product.delete_one, Product.delete_many):
        with pytest.raises(me.QueryError):
            method(*args)
    assert Product.count_documents() == 3


def test_indexes_and_get_or_create():
    assert User.ensure_indexes() == ["email_1"]
    first, created = User.get_or_create(email="a@x.com", defaults={"username": "a"})
    second, created_again = User.get_or_create(email="a@x.com", defaults={"username": "b"})
    assert (created, created_again) == (True, False)
    assert first._id == second._id
    with pytest.raises(me.DuplicateKeyError):
        User.create("other", "a@x.com")


def test_insert_many_partial_failure():
    User.ensure_indexes()
    users = [User("a", "a@x.com"), User("b", "a@x.com")]
    with pytest.raises(Exception, match="duplicate key"):
        User.insert_many(users)
    assert users[0]._id is not None and users[1]._id is None


def test_migrations(database):
    database.products.insert_one({"name": "old", "price": 1, "junk": 1})
    Product.migrate_add_fields(brand="Unknown")
    Product.migrate_remove_fields("junk")
    stored = database.products.find_one()
    assert stored["brand"] == "Unknown" and "junk" not in stored
    with pytest.raises(me.QueryError):
        Product.migrate_remove_fields("name")


def test_rename_field(database):
    database.User.insert_one({"name": "ali", "email": "a@x.com"})
    User.migrate_rename_field("name", "username")
    assert User.get(email="a@x.com").username == "ali"


def test_bad_stored_data_names_the_document(database):
    database.products.insert_one({"name": "broken", "price": "free", "brand": "x"})
    with pytest.raises(me.ValidationError, match="does not match"):
        Product.find(name="broken")


def test_to_json_can_exclude_fields():
    user = User.create("a", "a@x.com")
    data = json.loads(user.to_json(exclude=["email"]))
    assert data["_id"] == str(user._id) and "email" not in data
    with pytest.raises(me.QueryError):
        user.to_dict(exclude=["emial"])


def test_not_connected():
    me.disconnect()
    with pytest.raises(me.NotConnectedError):
        Product.find()
