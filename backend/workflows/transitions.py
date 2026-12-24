"""State changes for a session snapshot. Pure: no I/O, no clock beyond the snapshot."""

from __future__ import annotations

from collections.abc import Iterable

from models.analysis import AnalysisSummary
from models.discovery import SteeringPreferences
from models.enums import (
    AllowedAction,
    ArtifactStatusValue,
    ArtifactType,
    CheckpointType,
    PhaseType,
    SessionStatus,
)
from models.session import PendingInterrupt, ResumePoint, SessionSnapshot
from models.survey import SurveySummary
from workflows.errors import SessionTransitionError

DISCOVERY_ARTIFACTS = (
    ArtifactType.SEARCH_INTERPRETATION,
    ArtifactType.SHORTLIST,
    ArtifactType.PRELIMINARY_METHOD_TABLE,
)
ANALYSIS_ARTIFACTS = (
    ArtifactType.PAPER_ANALYSIS,
    ArtifactType.CITATION_GRAPH,
    ArtifactType.METHOD_COMPARISON_TABLE,
)
SURVEY_ARTIFACTS = (
    ArtifactType.SURVEY_BRIEF,
    ArtifactType.THEME_CLUSTERS,
    ArtifactType.SURVEY_SECTION,
    ArtifactType.FINAL_SURVEY_MARKDOWN,
)
ARTIFACTS_BY_PHASE = {
    PhaseType.DISCOVERY: DISCOVERY_ARTIFACTS,
    PhaseType.ANALYSIS: ANALYSIS_ARTIFACTS,
    PhaseType.SURVEY: SURVEY_ARTIFACTS,
}

TOPIC_CONFIRMATION_MESSAGE = (
    "Confirm the interpreted topic and search angles before paper fetch."
)
SHORTLIST_REVIEW_MESSAGE = (
    "Review the curated shortlist, replace the approved-paper set, or steer "
    "discovery with a nudge."
)
SURVEY_BRIEF_MESSAGE = "Provide a survey brief or skip to synthesize one automatically."
SURVEY_REVIEW_MESSAGE = (
    "Review the assembled survey or request targeted section revisions."
)

SHORTLIST_ACTIONS = (
    AllowedAction.UPDATE_APPROVED_PAPERS,
    AllowedAction.NUDGE_DISCOVERY,
    AllowedAction.START_ANALYSIS,
)
SURVEY_BRIEF_ACTIONS = (
    AllowedAction.SUBMIT_SURVEY_BRIEF,
    AllowedAction.SKIP_SURVEY_BRIEF,
)
SURVEY_REVIEW_ACTIONS = (
    # Regenerating from a new brief replaces the survey under review.
    *SURVEY_BRIEF_ACTIONS,
    AllowedAction.REVISE_SURVEY_SECTIONS,
    AllowedAction.APPROVE_FINAL_SURVEY,
)


def set_artifacts(
    snapshot: SessionSnapshot,
    artifacts: Iterable[ArtifactType],
    status: ArtifactStatusValue,
) -> None:
    for artifact in artifacts:
        snapshot.artifact_status[artifact.value] = status


def begin(
    snapshot: SessionSnapshot,
    phase: PhaseType,
    *,
    pending: Iterable[ArtifactType] = (),
) -> None:
    """Mark an operation as running, remembering where to return if it fails."""
    snapshot.resume_point = ResumePoint(
        phase=snapshot.current_phase,
        checkpoint=snapshot.current_checkpoint,
        pending_interrupt=snapshot.pending_interrupt,
        allowed_actions=list(snapshot.allowed_actions),
        artifact_status=dict(snapshot.artifact_status),
    )
    snapshot.status = SessionStatus.RUNNING
    snapshot.current_phase = phase
    snapshot.current_checkpoint = CheckpointType.NONE
    snapshot.pending_interrupt = None
    snapshot.allowed_actions = []
    set_artifacts(snapshot, pending, ArtifactStatusValue.PENDING)


def require_action(snapshot: SessionSnapshot, *actions: AllowedAction) -> None:
    """Reject a request unless the session currently offers one of the actions."""
    if snapshot.status == SessionStatus.RUNNING:
        raise SessionTransitionError("Session is already running a step.")
    if not any(action in snapshot.allowed_actions for action in actions):
        offered = ", ".join(snapshot.allowed_actions) or "none"
        raise SessionTransitionError(
            f"Not allowed now: {actions[0].value}. Available actions: {offered}."
        )


def wait_for_input(
    snapshot: SessionSnapshot,
    *,
    phase: PhaseType,
    checkpoint: CheckpointType,
    message: str,
    actions: Iterable[AllowedAction],
) -> None:
    actions = list(actions)
    snapshot.status = SessionStatus.WAITING_FOR_INPUT
    snapshot.current_phase = phase
    snapshot.current_checkpoint = checkpoint
    snapshot.pending_interrupt = PendingInterrupt(
        checkpoint=checkpoint, message=message, expected_action_types=actions
    )
    snapshot.allowed_actions = actions
    snapshot.resume_point = None


def settle(
    snapshot: SessionSnapshot,
    *,
    phase: PhaseType,
    status: SessionStatus,
    actions: Iterable[AllowedAction],
) -> None:
    """Finish an operation that leaves no checkpoint to answer."""
    snapshot.status = status
    snapshot.current_phase = phase
    snapshot.current_checkpoint = CheckpointType.NONE
    snapshot.pending_interrupt = None
    snapshot.allowed_actions = list(actions)
    snapshot.resume_point = None


def fail(snapshot: SessionSnapshot) -> None:
    """Return to the point before the failed operation, flagged as an error."""
    resume = snapshot.resume_point or ResumePoint()
    snapshot.status = SessionStatus.ERROR
    snapshot.current_checkpoint = resume.checkpoint
    snapshot.pending_interrupt = resume.pending_interrupt
    snapshot.allowed_actions = list(resume.allowed_actions)
    snapshot.resume_point = None
    if (
        snapshot.current_phase == PhaseType.SURVEY
        and snapshot.final_survey_document is None
        and snapshot.analysis_summary.completed
    ):
        snapshot.current_checkpoint = CheckpointType.NONE
        snapshot.pending_interrupt = None
        snapshot.allowed_actions = [AllowedAction.START_SURVEY]
    # Steps replace results only when they succeed, so what was ready still is.
    failed = {a.value for a in ARTIFACTS_BY_PHASE.get(snapshot.current_phase, ())}
    for name, status in snapshot.artifact_status.items():
        if status != ArtifactStatusValue.PENDING:
            continue
        if resume.artifact_status.get(name) == ArtifactStatusValue.READY:
            snapshot.artifact_status[name] = ArtifactStatusValue.READY
        elif name in failed:
            snapshot.artifact_status[name] = ArtifactStatusValue.FAILED
    # A failed new topic leaves a later phase's work in place, so stay on it.
    if snapshot.current_phase == PhaseType.DISCOVERY and resume.phase != PhaseType.NONE:
        snapshot.current_phase = resume.phase


def reset_survey(snapshot: SessionSnapshot) -> None:
    snapshot.survey_brief = None
    snapshot.theme_clusters = []
    snapshot.survey_sections = []
    snapshot.final_survey_document = None
    snapshot.survey_summary = SurveySummary()


def reset_analysis(snapshot: SessionSnapshot) -> None:
    snapshot.paper_analyses = []
    snapshot.method_comparison_table = []
    snapshot.citation_graph = None
    snapshot.analysis_summary = AnalysisSummary()
    reset_survey(snapshot)


def reset_discovery(snapshot: SessionSnapshot, topic: str) -> None:
    snapshot.topic = topic
    snapshot.search_interpretation = None
    snapshot.steering_preferences = SteeringPreferences()
    snapshot.approved_papers = []
    snapshot.approved_paper_details = []
    snapshot.latest_shortlist = []
    snapshot.preliminary_method_table = []
    reset_analysis(snapshot)
