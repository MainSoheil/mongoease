"""mongoease: tiny typed MongoDB models built on PyMongo and dataclasses."""

from dataclasses import field

from bson import ObjectId
from pymongo import IndexModel
from pymongo.errors import DuplicateKeyError

from .connection import connect, disconnect, get_database
from .exceptions import (
    DocumentNotFound, MongoEaseError, NotConnectedError, QueryError, ValidationError,
)
from .model import Base
from .query import Query

__version__ = "0.1.0"

__all__ = [
    "Base", "Query", "connect", "disconnect", "get_database", "field",
    "ObjectId", "IndexModel", "DuplicateKeyError", "MongoEaseError",
    "NotConnectedError", "ValidationError", "QueryError", "DocumentNotFound",
]
