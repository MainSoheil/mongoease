"""Exceptions raised by mongoease.

Each one also inherits from the closest built-in exception, so code that
already does ``except ValueError`` or ``except LookupError`` keeps working.
"""


class MongoEaseError(Exception):
    """Base class for every mongoease error."""


class NotConnectedError(MongoEaseError, RuntimeError):
    """A database operation ran before connect()."""


class ValidationError(MongoEaseError, TypeError):
    """A value does not match the type declared on the model."""


class QueryError(MongoEaseError, ValueError):
    """A query or update is unsafe or names an unknown field."""


class DocumentNotFound(MongoEaseError, LookupError):
    """The document the operation needs does not exist."""
