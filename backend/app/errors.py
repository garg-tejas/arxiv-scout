from __future__ import annotations

from fastapi import FastAPI, Request, status
from fastapi.responses import JSONResponse

from persistence.usage_store import BudgetExceededError
from workflows.errors import (
    SessionExecutionError,
    SessionNotFoundError,
    SessionTransitionError,
)

_STATUS_BY_ERROR = {
    SessionNotFoundError: status.HTTP_404_NOT_FOUND,
    SessionTransitionError: status.HTTP_409_CONFLICT,
    SessionExecutionError: status.HTTP_502_BAD_GATEWAY,
    BudgetExceededError: status.HTTP_429_TOO_MANY_REQUESTS,
}


def register_error_handlers(app: FastAPI) -> None:
    for error_type, status_code in _STATUS_BY_ERROR.items():

        async def handle(
            _: Request, exc: Exception, status_code: int = status_code
        ) -> JSONResponse:
            return JSONResponse({"detail": str(exc)}, status_code=status_code)

        app.add_exception_handler(error_type, handle)
