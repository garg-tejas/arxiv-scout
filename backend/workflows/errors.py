from __future__ import annotations


class SessionError(Exception):
    """Base class for errors the API reports to clients."""


class SessionNotFoundError(SessionError):
    """The session does not exist or has expired."""


class SessionTransitionError(SessionError):
    """The requested action is not allowed in the session's current state."""


class SessionExecutionError(SessionError):
    """A step that calls an external service failed."""
