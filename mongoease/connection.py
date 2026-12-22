"""One shared connection for all models.

Nothing connects at import time: a library must not guess the server or the
database name, and importing a model should never open sockets.
"""

from __future__ import annotations

from typing import Any

from pymongo import MongoClient
from pymongo.database import Database

from .exceptions import NotConnectedError

_client: MongoClient | None = None
_database: Database | None = None
_owns_client = False


def connect(
    db_name: str,
    uri: str = "mongodb://localhost:27017",
    *,
    client: MongoClient | None = None,
    **client_options: Any,
) -> Database:
    """Select the database that every model will use.

    Args:
        db_name: Database name.
        uri: MongoDB connection string. Ignored when ``client`` is given.
        client: An existing client to reuse (you remain responsible for closing it).
        **client_options: Passed to ``MongoClient``.
    """
    global _client, _database, _owns_client

    disconnect()
    _owns_client = client is None
    if client is None:
        client_options.setdefault("tz_aware", True)
        client = MongoClient(uri, **client_options)
    _client = client
    _database = client[db_name]
    return _database


def disconnect() -> None:
    """Forget the connection, closing the client if connect() created it."""
    global _client, _database, _owns_client

    if _client is not None and _owns_client:
        _client.close()
    _client = _database = None
    _owns_client = False


def get_database() -> Database:
    if _database is None:
        raise NotConnectedError("call mongoease.connect(db_name) first")
    return _database
