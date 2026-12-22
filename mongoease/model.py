"""The Base model."""

from __future__ import annotations

import inspect
import json
from dataclasses import dataclass, field, fields
from datetime import datetime, timezone
from functools import wraps
from typing import Any, ClassVar, Iterable, Mapping, Self, Sequence, dataclass_transform

from bson import ObjectId
from pymongo import IndexModel, ReturnDocument
from pymongo.collection import Collection
from pymongo.errors import BulkWriteError, DuplicateKeyError
from pymongo.results import UpdateResult

from .connection import get_database
from .exceptions import DocumentNotFound, QueryError, ValidationError
from .query import Query
from .types import from_bson, matches, to_bson, type_hints

# Set by the library; callers may query these but never assign them in updates.
_PROTECTED = frozenset({"_id", "created_at", "updated_at"})


def _utcnow() -> datetime:
    # BSON keeps milliseconds only. Truncating here keeps the object in memory
    # equal to what a later read returns.
    now = datetime.now(timezone.utc)
    return now.replace(microsecond=now.microsecond // 1000 * 1000)


@dataclass_transform(field_specifiers=(field,))
@dataclass
class Base:
    """Base class for MongoDB models.

    Subclasses become dataclasses with runtime type validation::

        class Product(Base, collection="products"):
            name: str
            price: int

    Class arguments:
        collection: Collection name. Defaults to the class name.
        indexes: ``pymongo.IndexModel`` objects, created by ensure_indexes().

    In query methods, keyword arguments always match values literally. A dict
    passed as the first argument is a raw MongoDB query and may use operators,
    so never build one from unchecked user input.
    """

    _collection_name: ClassVar[str]
    _indexes: ClassVar[tuple[IndexModel, ...]] = ()

    _id: ObjectId | None = field(default=None, init=False)
    created_at: datetime = field(default_factory=_utcnow, init=False)
    updated_at: datetime = field(default_factory=_utcnow, init=False)

    def __init_subclass__(
        cls,
        *,
        collection: str | None = None,
        indexes: Sequence[IndexModel] = (),
        **kwargs: Any,
    ) -> None:
        super().__init_subclass__(**kwargs)

        # dataclass() would silently use an inherited method as the default
        # value of a field with the same name, so reject such names loudly.
        clashes = sorted(_RESERVED & inspect.get_annotations(cls).keys())
        if clashes:
            raise TypeError(f"{cls.__name__}: reserved field name(s): {', '.join(clashes)}")

        dataclass(cls, repr=False)
        cls._collection_name = collection or cls.__name__
        if indexes:
            cls._indexes = tuple(indexes)

        original_init = cls.__init__

        @wraps(original_init)
        def validated_init(self, *args, **kw):
            original_init(self, *args, **kw)
            # A child's super().__init__() runs before the child has all of its
            # fields, so only the outermost class validates.
            if type(self) is cls:
                self.validate()

        cls.__init__ = validated_init  # type: ignore[method-assign]

    # ------------------------------------------------------------------
    # Internal helpers
    # ------------------------------------------------------------------

    @classmethod
    def _field_names(cls) -> set[str]:
        return {f.name for f in fields(cls)}

    @classmethod
    def _require_field(cls, name: str) -> None:
        if name not in cls._field_names():
            raise QueryError(f"{cls.__name__} has no field {name!r}")

    @classmethod
    def _require_writable(cls, name: str) -> None:
        cls._require_field(name)
        if name in _PROTECTED:
            raise QueryError(f"{name!r} is managed automatically")

    @classmethod
    def _check_type(cls, name: str, value: Any) -> None:
        hint = type_hints(cls)[name]
        if not matches(value, hint):
            # The value itself is left out: it may be a password or a token.
            expected = getattr(hint, "__name__", None) if isinstance(hint, type) else hint
            raise ValidationError(
                f"{cls.__name__}.{name} must be {expected}, got {type(value).__name__}"
            )

    @classmethod
    def _check_query(cls, query: Mapping[str, Any]) -> None:
        if not isinstance(query, Mapping):
            raise QueryError("a query must be a dict")
        for key, value in query.items():
            if key in ("$and", "$or", "$nor"):
                for part in value:
                    cls._check_query(part)
            elif key == "$where":
                raise QueryError("$where runs JavaScript on the server and is not allowed")
            elif not key.startswith("$"):
                cls._require_field(key.split(".", 1)[0])

    @staticmethod
    def _as_object_id(value: Any) -> Any:
        # Web frameworks hand ids over as strings.
        if isinstance(value, str) and ObjectId.is_valid(value):
            return ObjectId(value)
        return value

    @classmethod
    def _filter(cls, query: Mapping[str, Any] | None, filters: dict[str, Any]) -> dict:
        clauses = []
        if query is not None:
            cls._check_query(query)
            if query:
                clauses.append(to_bson(dict(query)))
        if filters:
            literal = {}
            for name, value in filters.items():
                cls._require_field(name)
                if name == "_id":
                    value = cls._as_object_id(value)
                # $eq compares a dict such as {"$ne": None} as plain data, so
                # request input cannot smuggle in a query operator.
                literal[name] = {"$eq": to_bson(value)}
            clauses.append(literal)
        if not clauses:
            return {}
        return clauses[0] if len(clauses) == 1 else {"$and": clauses}

    @classmethod
    def _update_document(cls, changes: dict[str, Any]) -> dict[str, Any]:
        if not changes:
            raise QueryError("no fields provided to update")
        for name, value in changes.items():
            cls._require_writable(name)
            cls._check_type(name, value)
        return {**to_bson(changes), "updated_at": _utcnow()}

    def _to_document(self) -> dict[str, Any]:
        return {f.name: to_bson(getattr(self, f.name)) for f in fields(self) if f.name != "_id"}

    @classmethod
    def _from_document(cls, document: Mapping[str, Any]) -> Self:
        hints = type_hints(cls)
        init_values: dict[str, Any] = {}
        other_values: dict[str, Any] = {}
        try:
            # Unknown keys are ignored (and left untouched in the database).
            for f in fields(cls):
                if f.name in document:
                    target = init_values if f.init else other_values
                    target[f.name] = from_bson(document[f.name], hints[f.name])
            instance = cls(**init_values)
            for name, value in other_values.items():
                setattr(instance, name, value)
            instance.validate()
        except (TypeError, ValueError) as error:
            raise ValidationError(
                f"{cls.__name__} document {document.get('_id')} does not match the model: {error}"
            ) from error
        return instance

    def _require_saved(self) -> None:
        if self._id is None:
            raise QueryError(f"this {type(self).__name__} has not been saved")

    def _missing(self) -> DocumentNotFound:
        return DocumentNotFound(f"{type(self).__name__} {self._id} no longer exists")

    # ------------------------------------------------------------------
    # Collection
    # ------------------------------------------------------------------

    @classmethod
    def get_collection(cls) -> Collection:
        """The PyMongo collection, for anything mongoease does not cover."""
        return get_database()[cls._collection_name]

    @classmethod
    def ensure_indexes(cls) -> list[str]:
        """Create the declared indexes. Safe to call on every startup."""
        if not cls._indexes:
            return []
        return cls.get_collection().create_indexes(list(cls._indexes))

    # ------------------------------------------------------------------
    # Create
    # ------------------------------------------------------------------

    def validate(self) -> None:
        """Check every field against its annotation."""
        for f in fields(self):
            self._check_type(f.name, getattr(self, f.name))

    def save(self) -> ObjectId:
        """Insert a new object, or write all fields of an existing one."""
        self.validate()  # attributes may have been reassigned since __init__
        self.updated_at = _utcnow()
        document = self._to_document()

        if self._id is None:
            self._id = self.get_collection().insert_one(document).inserted_id
        else:
            result = self.get_collection().update_one({"_id": self._id}, {"$set": document})
            if result.matched_count == 0:
                raise self._missing()
        return self._id

    @classmethod
    def create(cls, *args: Any, **kwargs: Any) -> Self:
        """Construct and save in one step."""
        instance = cls(*args, **kwargs)
        instance.save()
        return instance

    @classmethod
    def insert_many(cls, items: Iterable[Self]) -> list[Self]:
        """Insert unsaved objects in one round trip, setting their _id."""
        items = list(items)
        if not items:
            return []
        now = _utcnow()
        documents = []
        for item in items:
            if type(item) is not cls:
                raise ValidationError(f"expected {cls.__name__}, got {type(item).__name__}")
            if item._id is not None:
                raise QueryError("insert_many only accepts unsaved objects")
            item.validate()
            documents.append({**item._to_document(), "updated_at": now, "_id": ObjectId()})

        def mark_saved(count: int) -> None:
            for item, document in zip(items[:count], documents):
                item._id, item.updated_at = document["_id"], now

        try:
            cls.get_collection().insert_many(documents)
        except BulkWriteError as error:
            # An ordered insert stops at the first failure; earlier ones exist.
            mark_saved(error.details["nInserted"])
            raise
        mark_saved(len(items))
        return items

    @classmethod
    def get_or_create(
        cls, *, defaults: Mapping[str, Any] | None = None, **filters: Any
    ) -> tuple[Self, bool]:
        """Return ``(object, created)``.

        Only a unique index on the filtered fields makes this safe when several
        processes call it at once.
        """
        if not filters:
            raise QueryError("get_or_create needs at least one filter")
        found = cls.find(**filters)
        if found is not None:
            return found, False
        instance = cls(**filters, **(defaults or {}))
        try:
            instance.save()
        except DuplicateKeyError:
            found = cls.find(**filters)
            if found is None:  # the clash was on some other unique field
                raise
            return found, False
        return instance, True

    # ------------------------------------------------------------------
    # Read
    # ------------------------------------------------------------------

    @classmethod
    def find(cls, query: Mapping[str, Any] | None = None, /, **filters: Any) -> Self | None:
        """Return the first match, or None."""
        document = cls.get_collection().find_one(cls._filter(query, filters))
        return None if document is None else cls._from_document(document)

    @classmethod
    def get(cls, query: Mapping[str, Any] | None = None, /, **filters: Any) -> Self:
        """Like find(), but raise DocumentNotFound when nothing matches."""
        found = cls.find(query, **filters)
        if found is None:
            raise DocumentNotFound(f"no {cls.__name__} matches the query")
        return found

    @classmethod
    def find_by_id(cls, object_id: ObjectId | str) -> Self | None:
        """Return the object with this id; an invalid id gives None."""
        return cls.find(_id=object_id)

    @classmethod
    def find_all(cls, query: Mapping[str, Any] | None = None, /, **filters: Any) -> Query[Self]:
        """Return a lazy Query supporting sort(), skip(), limit() and page()."""
        return Query(cls, cls._filter(query, filters))

    @classmethod
    def count_documents(cls, query: Mapping[str, Any] | None = None, /, **filters: Any) -> int:
        return cls.get_collection().count_documents(cls._filter(query, filters))

    @classmethod
    def exists(cls, query: Mapping[str, Any] | None = None, /, **filters: Any) -> bool:
        match = cls._filter(query, filters)
        return cls.get_collection().find_one(match, {"_id": 1}) is not None

    @classmethod
    def aggregate(cls, pipeline: Sequence[Mapping[str, Any]]) -> list[dict]:
        """Run a raw aggregation pipeline. Results are plain dicts."""
        return list(cls.get_collection().aggregate(list(pipeline)))

    # ------------------------------------------------------------------
    # Update
    # ------------------------------------------------------------------

    def update(self, **changes: Any) -> UpdateResult:
        """Write only the given fields of this saved object."""
        self._require_saved()
        document = self._update_document(changes)
        result = self.get_collection().update_one({"_id": self._id}, {"$set": document})
        if result.matched_count == 0:
            raise self._missing()
        for name, value in changes.items():
            setattr(self, name, value)
        self.updated_at = document["updated_at"]
        return result

    def increment(self, **amounts: int | float) -> None:
        """Add to numeric fields atomically: ``product.increment(stock=-1)``."""
        self._require_saved()
        if not amounts:
            raise QueryError("no fields provided to increment")
        for name, amount in amounts.items():
            self._require_writable(name)
            if not isinstance(amount, (int, float)) or isinstance(amount, bool):
                raise ValidationError(f"the amount for {name!r} must be a number")
            self._check_type(name, amount)

        document = self.get_collection().find_one_and_update(
            {"_id": self._id},
            {"$inc": amounts, "$set": {"updated_at": _utcnow()}},
            return_document=ReturnDocument.AFTER,
        )
        if document is None:
            raise self._missing()
        hints = type_hints(type(self))
        for name in (*amounts, "updated_at"):
            setattr(self, name, from_bson(document[name], hints[name]))

    @classmethod
    def update_one(cls, query: Mapping[str, Any], /, **changes: Any) -> UpdateResult:
        """Update one match without loading it."""
        if not query:
            raise QueryError("the query cannot be empty")
        match = cls._filter(query, {})
        document = cls._update_document(changes)
        result = cls.get_collection().update_one(match, {"$set": document})
        if result.matched_count == 0:
            raise DocumentNotFound(f"no {cls.__name__} matches the query")
        return result

    @classmethod
    def update_many(cls, query: Mapping[str, Any], /, **changes: Any) -> UpdateResult:
        """Update every match. An explicit {} updates the whole collection."""
        if query is None:
            raise QueryError("pass a query; use {} to update everything")
        match = cls._filter(query, {})
        document = cls._update_document(changes)
        return cls.get_collection().update_many(match, {"$set": document})

    def refresh(self) -> Self:
        """Reload this object from the database."""
        self._require_saved()
        fresh = type(self).find(_id=self._id)
        if fresh is None:
            raise self._missing()
        self.__dict__.update(fresh.__dict__)
        return self

    # ------------------------------------------------------------------
    # Delete
    # ------------------------------------------------------------------

    def delete(self) -> None:
        """Delete this object. Saving it again inserts a new document."""
        self._require_saved()
        if self.get_collection().delete_one({"_id": self._id}).deleted_count == 0:
            raise self._missing()
        self._id = None

    @classmethod
    def _delete_filter(cls, query: Mapping[str, Any] | None, filters: dict) -> dict:
        match = cls._filter(query, filters)
        # A forgotten argument must never wipe data.
        if not match:
            raise QueryError("refusing to delete without a filter; use delete_all()")
        return match

    @classmethod
    def delete_one(cls, query: Mapping[str, Any] | None = None, /, **filters: Any) -> bool:
        """Delete the first match. Return True if something was deleted."""
        match = cls._delete_filter(query, filters)
        return cls.get_collection().delete_one(match).deleted_count == 1

    @classmethod
    def delete_many(cls, query: Mapping[str, Any] | None = None, /, **filters: Any) -> int:
        """Delete every match. Return how many were deleted."""
        match = cls._delete_filter(query, filters)
        return cls.get_collection().delete_many(match).deleted_count

    @classmethod
    def delete_all(cls) -> int:
        """Delete every document in the collection (indexes are kept)."""
        return cls.get_collection().delete_many({}).deleted_count

    # ------------------------------------------------------------------
    # Migrations
    # ------------------------------------------------------------------

    @classmethod
    def migrate_add_fields(cls, **defaults: Any) -> dict[str, UpdateResult]:
        """Add new model fields to documents that lack them."""
        if not defaults:
            raise QueryError("no fields provided for migration")
        # Validate everything before modifying anything.
        for name, value in defaults.items():
            cls._require_writable(name)
            cls._check_type(name, value)
        now = _utcnow()
        return {
            name: cls.get_collection().update_many(
                {name: {"$exists": False}},
                {"$set": {name: to_bson(value), "updated_at": now}},
            )
            for name, value in defaults.items()
        }

    @classmethod
    def migrate_remove_fields(cls, *names: str) -> UpdateResult:
        """Drop stored fields that you have already removed from the model."""
        if not names:
            raise QueryError("no fields provided for migration")
        for name in names:
            if name in cls._field_names():
                raise QueryError(f"remove {name!r} from the model before deleting its data")
        return cls.get_collection().update_many(
            {"$or": [{name: {"$exists": True}} for name in names]},
            {"$unset": {name: "" for name in names}, "$set": {"updated_at": _utcnow()}},
        )

    @classmethod
    def migrate_rename_field(cls, old: str, new: str) -> UpdateResult:
        """Rename a stored field after renaming it on the model."""
        if old in cls._field_names():
            raise QueryError(f"{old!r} is still a field of {cls.__name__}")
        if new == "_id":
            raise QueryError("cannot rename to _id")
        cls._require_field(new)
        return cls.get_collection().update_many(
            {old: {"$exists": True}, new: {"$exists": False}},
            {"$rename": {old: new}},
        )

    # ------------------------------------------------------------------
    # Output
    # ------------------------------------------------------------------

    def to_dict(self, *, exclude: Iterable[str] = ()) -> dict[str, Any]:
        """Return the fields as a dict, without the names in ``exclude``."""
        excluded = set(exclude)
        for name in excluded:
            self._require_field(name)  # a typo must not leak a secret field
        document = {"_id": self._id, **self._to_document()}
        return {k: v for k, v in document.items() if k not in excluded}

    def to_json(self, *, exclude: Iterable[str] = ()) -> str:
        """Like to_dict(), with ObjectId and datetime written as strings."""
        def encode(value):
            if isinstance(value, ObjectId):
                return str(value)
            if isinstance(value, datetime):
                return value.isoformat()
            raise TypeError(f"{type(value).__name__} is not JSON serializable")

        return json.dumps(self.to_dict(exclude=exclude), default=encode)

    def __repr__(self) -> str:
        lines = [f"{type(self).__name__}("]
        for f in fields(self):
            value = getattr(self, f.name)
            if isinstance(value, datetime):
                value = value.isoformat(timespec="seconds")
            elif isinstance(value, ObjectId):
                value = str(value)
            lines.append(f"    {f.name}={value!r},")
        lines.append(")")
        return "\n".join(lines)


_RESERVED = frozenset(n for n in vars(Base) if not n.startswith("__")) | _PROTECTED
