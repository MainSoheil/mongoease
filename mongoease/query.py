"""Lazy, chainable result set returned by Model.find_all()."""

from __future__ import annotations

from dataclasses import dataclass, replace
from typing import TYPE_CHECKING, Any, Generic, Iterator, TypeVar

from pymongo import ASCENDING, DESCENDING

if TYPE_CHECKING:
    from .model import Base

T = TypeVar("T", bound="Base")


# Sorting and paging are methods, not keyword arguments of find_all(), so that
# models remain free to have fields called "sort", "skip" or "limit".
@dataclass(frozen=True)
class Query(Generic[T]):
    """Nothing is sent to MongoDB until the query is iterated."""

    model: type[T]
    filter: dict
    ordering: tuple[tuple[str, int], ...] = ()
    offset: int = 0
    maximum: int = 0  # 0 means "no limit", as in MongoDB

    def sort(self, *keys: str) -> Query[T]:
        """Sort by field names; prefix a name with "-" for descending."""
        ordering = []
        for key in keys:
            name = key.removeprefix("-")
            self.model._require_field(name.split(".", 1)[0])
            ordering.append((name, DESCENDING if key.startswith("-") else ASCENDING))
        return replace(self, ordering=tuple(ordering))

    def skip(self, count: int) -> Query[T]:
        if count < 0:
            raise ValueError("skip cannot be negative")
        return replace(self, offset=count)

    def limit(self, count: int) -> Query[T]:
        if count < 0:
            raise ValueError("limit cannot be negative")
        return replace(self, maximum=count)

    def page(self, number: int, per_page: int = 20) -> Query[T]:
        """Return page ``number``, counting from 1."""
        if number < 1 or per_page < 1:
            raise ValueError("number and per_page must be at least 1")
        ordering = self.ordering or (("_id", ASCENDING),)  # stable page boundaries
        return replace(self, ordering=ordering, offset=(number - 1) * per_page, maximum=per_page)

    def __iter__(self) -> Iterator[T]:
        cursor = self.model.get_collection().find(
            self.filter,
            skip=self.offset,
            limit=self.maximum,
            sort=list(self.ordering) or None,
        )
        for document in cursor:
            yield self.model._from_document(document)

    def all(self) -> list[T]:
        return list(self)

    def first(self) -> T | None:
        return next(iter(self.limit(1)), None)

    def count(self) -> int:
        options: dict[str, Any] = {}
        if self.offset:
            options["skip"] = self.offset
        if self.maximum:
            options["limit"] = self.maximum
        return self.model.get_collection().count_documents(self.filter, **options)
