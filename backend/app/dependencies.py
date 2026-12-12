from __future__ import annotations

from typing import Annotated

from fastapi import Depends, Request

from app.container import Container
from services.session_service import SessionService
from services.stream_service import StreamService


def get_container(request: Request) -> Container:
    return request.app.state.container


ContainerDep = Annotated[Container, Depends(get_container)]


def get_sessions(container: ContainerDep) -> SessionService:
    return container.sessions


def get_streams(container: ContainerDep) -> StreamService:
    return container.streams


SessionsDep = Annotated[SessionService, Depends(get_sessions)]
StreamsDep = Annotated[StreamService, Depends(get_streams)]
