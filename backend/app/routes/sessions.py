from __future__ import annotations

from typing import Annotated

from fastapi import APIRouter, Body, Depends, Header, status
from fastapi.responses import PlainTextResponse, StreamingResponse

from app.dependencies import SessionsDep, StreamsDep
from app.rate_limit import limit_writes
from models.analysis import StartAnalysisRequest
from models.discovery import (
    DiscoveryNudgeRequest,
    StartPaperRequest,
    StartTopicRequest,
    UpdateApprovedPapersRequest,
)
from models.events import CreateSessionResponse
from models.session import SessionSnapshot
from models.survey import StartSurveyRequest, SurveyRevisionRequest

router = APIRouter(tags=["sessions"], dependencies=[Depends(limit_writes)])

SSE_HEADERS = {
    "Cache-Control": "no-cache",
    "Connection": "keep-alive",
    "X-Accel-Buffering": "no",
}


@router.post(
    "/sessions",
    response_model=CreateSessionResponse,
    status_code=status.HTTP_201_CREATED,
)
async def create_session(sessions: SessionsDep) -> CreateSessionResponse:
    snapshot = await sessions.create_session()
    return CreateSessionResponse(session_id=snapshot.session_id)


@router.get("/sessions/{session_id}", response_model=SessionSnapshot)
async def get_session(session_id: str, sessions: SessionsDep) -> SessionSnapshot:
    return await sessions.get_session_snapshot(session_id)


@router.get("/sessions/{session_id}/stream")
async def stream_session(
    session_id: str,
    sessions: SessionsDep,
    streams: StreamsDep,
    last_event_id: Annotated[str | None, Header(alias="Last-Event-ID")] = None,
) -> StreamingResponse:
    await sessions.get_session_snapshot(session_id)
    try:
        resume_after = int(last_event_id) if last_event_id else None
    except ValueError:
        resume_after = None
    return StreamingResponse(
        streams.stream(session_id, resume_after),
        media_type="text/event-stream",
        headers=SSE_HEADERS,
    )


@router.post("/sessions/{session_id}/topic", response_model=SessionSnapshot)
async def start_topic(
    session_id: str, payload: StartTopicRequest, sessions: SessionsDep
) -> SessionSnapshot:
    return await sessions.start_topic_interpretation(session_id, payload.topic)


@router.post("/sessions/{session_id}/paper", response_model=SessionSnapshot)
async def start_paper(
    session_id: str, payload: StartPaperRequest, sessions: SessionsDep
) -> SessionSnapshot:
    return await sessions.start_from_paper(session_id, payload.paper)


@router.post("/sessions/{session_id}/discovery/confirm", response_model=SessionSnapshot)
async def confirm_topic(session_id: str, sessions: SessionsDep) -> SessionSnapshot:
    return await sessions.confirm_topic_interpretation(session_id)


@router.put(
    "/sessions/{session_id}/discovery/approved-papers", response_model=SessionSnapshot
)
async def update_approved_papers(
    session_id: str, payload: UpdateApprovedPapersRequest, sessions: SessionsDep
) -> SessionSnapshot:
    return await sessions.update_approved_papers(session_id, payload.paper_ids)


@router.post("/sessions/{session_id}/discovery/nudge", response_model=SessionSnapshot)
async def discovery_nudge(
    session_id: str, payload: DiscoveryNudgeRequest, sessions: SessionsDep
) -> SessionSnapshot:
    return await sessions.apply_discovery_nudge(session_id, payload.text)


@router.post("/sessions/{session_id}/analysis/start", response_model=SessionSnapshot)
async def start_analysis(
    session_id: str, payload: StartAnalysisRequest, sessions: SessionsDep
) -> SessionSnapshot:
    return await sessions.start_analysis(session_id, payload.paper_ids)


@router.post("/sessions/{session_id}/survey/start", response_model=SessionSnapshot)
async def start_survey(
    session_id: str,
    sessions: SessionsDep,
    payload: Annotated[StartSurveyRequest | None, Body()] = None,
) -> SessionSnapshot:
    request = payload or StartSurveyRequest()
    return await sessions.start_survey(
        session_id, brief=request.brief, skip=request.skip
    )


@router.post("/sessions/{session_id}/survey/revise", response_model=SessionSnapshot)
async def revise_survey(
    session_id: str, payload: SurveyRevisionRequest, sessions: SessionsDep
) -> SessionSnapshot:
    return await sessions.revise_survey(session_id, payload)


@router.post("/sessions/{session_id}/survey/approve", response_model=SessionSnapshot)
async def approve_survey(session_id: str, sessions: SessionsDep) -> SessionSnapshot:
    return await sessions.approve_survey(session_id)


@router.get("/sessions/{session_id}/survey.md", response_class=PlainTextResponse)
async def get_survey_markdown(
    session_id: str, sessions: SessionsDep
) -> PlainTextResponse:
    markdown = await sessions.get_survey_markdown(session_id)
    return PlainTextResponse(markdown, media_type="text/markdown; charset=utf-8")
