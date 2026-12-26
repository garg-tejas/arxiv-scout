from __future__ import annotations

from datetime import datetime

from pydantic import BaseModel, Field

from models.analysis import AnalysisSummary, MethodComparisonRow, PaperAnalysis
from models.citation import CitationGraph
from models.clock import utc_now
from models.discovery import SteeringPreferences
from models.enums import (
    AllowedAction,
    ArtifactStatusValue,
    CheckpointType,
    PhaseType,
    SessionStatus,
)
from models.papers import CuratedPaper, MethodExtractionRow, PaperMetadata
from models.survey import (
    SurveyBrief,
    SurveyDocument,
    SurveySection,
    ThemeCluster,
)


class PendingInterrupt(BaseModel):
    checkpoint: CheckpointType
    message: str
    expected_action_types: list[AllowedAction] = Field(default_factory=list)


class ResumePoint(BaseModel):
    """Where the session returns to if the running operation fails or is interrupted."""

    phase: PhaseType = PhaseType.NONE
    checkpoint: CheckpointType = CheckpointType.NONE
    pending_interrupt: PendingInterrupt | None = None
    allowed_actions: list[AllowedAction] = Field(default_factory=list)
    artifact_status: dict[str, ArtifactStatusValue] = Field(default_factory=dict)


class SearchInterpretation(BaseModel):
    normalized_topic: str | None = None
    search_angles: list[str] = Field(default_factory=list)


class SessionSnapshot(BaseModel):
    session_id: str
    status: SessionStatus = SessionStatus.IDLE
    current_phase: PhaseType = PhaseType.NONE
    current_checkpoint: CheckpointType = CheckpointType.NONE
    pending_interrupt: PendingInterrupt | None = None
    allowed_actions: list[AllowedAction] = Field(default_factory=list)
    resume_point: ResumePoint | None = None
    # The seed paper's title when the session started from a paper.
    topic: str | None = None
    seed_paper: PaperMetadata | None = None
    search_interpretation: SearchInterpretation | None = None
    steering_preferences: SteeringPreferences = Field(
        default_factory=SteeringPreferences
    )
    # Most papers one analysis run accepts; set from the settings on every load.
    analysis_paper_cap: int = 0
    approved_papers: list[str] = Field(default_factory=list)
    approved_paper_details: list[CuratedPaper] = Field(default_factory=list)
    latest_shortlist: list[CuratedPaper] = Field(default_factory=list)
    preliminary_method_table: list[MethodExtractionRow] = Field(default_factory=list)
    paper_analyses: list[PaperAnalysis] = Field(default_factory=list)
    method_comparison_table: list[MethodComparisonRow] = Field(default_factory=list)
    citation_graph: CitationGraph | None = None
    analysis_summary: AnalysisSummary = Field(default_factory=AnalysisSummary)
    survey_brief: SurveyBrief | None = None
    theme_clusters: list[ThemeCluster] = Field(default_factory=list)
    survey_sections: list[SurveySection] = Field(default_factory=list)
    final_survey_document: SurveyDocument | None = None
    artifact_status: dict[str, ArtifactStatusValue] = Field(default_factory=dict)
    last_updated_at: datetime = Field(default_factory=utc_now)
