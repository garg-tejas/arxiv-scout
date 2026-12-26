from __future__ import annotations

from pydantic import BaseModel, Field, field_validator

from models.enums import ReviewVerdict

MAX_BRIEF_CHARS = 4000


class SurveyBrief(BaseModel):
    angle: str | None = None
    audience: str | None = None
    emphasis: list[str] = Field(default_factory=list)
    comparisons: list[str] = Field(default_factory=list)


class StartSurveyRequest(BaseModel):
    skip: bool = False
    brief: SurveyBrief | None = None

    @field_validator("brief")
    @classmethod
    def _bound_brief(cls, brief: SurveyBrief | None) -> SurveyBrief | None:
        # Limited here, not on SurveyBrief, so model-written briefs are unaffected.
        if brief and len(brief.model_dump_json()) > MAX_BRIEF_CHARS:
            raise ValueError(f"Survey brief exceeds {MAX_BRIEF_CHARS} characters.")
        return brief


class ThemeCluster(BaseModel):
    cluster_id: str
    title: str
    description: str
    paper_ids: list[str] = Field(default_factory=list)


class ThemeClusterBatch(BaseModel):
    clusters: list[ThemeCluster] = Field(default_factory=list)


class SurveySection(BaseModel):
    section_id: str
    title: str
    content_markdown: str
    paper_ids: list[str] = Field(default_factory=list)
    revision_count: int = 0
    accepted: bool = False
    # What the reviewer or the citation check still objects to; empty when accepted.
    open_issues: list[str] = Field(default_factory=list)


class SurveySectionDraft(BaseModel):
    title: str
    content_markdown: str


class SectionReviewResult(BaseModel):
    verdict: ReviewVerdict
    feedback: str
    unsupported_claims: list[str] = Field(default_factory=list)


class SurveyAssemblyDraft(BaseModel):
    introduction: str | None = None
    conclusion: str | None = None


class FramingReviewResult(BaseModel):
    """Problems found in the introduction and the conclusion; empty lists accept."""

    introduction_issues: list[str]
    conclusion_issues: list[str]


class FramingReview(FramingReviewResult):
    """What the review of the final introduction and conclusion still objects to."""

    revision_count: int = 0


class SurveyDocument(BaseModel):
    title: str = "ArXiv Literature Scout Survey"
    introduction: str | None = None
    sections: list[SurveySection] = Field(default_factory=list)
    conclusion: str | None = None
    # None means the introduction and conclusion were never reviewed.
    framing_review: FramingReview | None = None
    references: list[str] = Field(default_factory=list)
    markdown: str = ""


class SurveyRevisionRequestItem(BaseModel):
    section_id: str = Field(max_length=200)
    feedback: str = Field(max_length=2000)


class SurveyRevisionRequest(BaseModel):
    revisions: list[SurveyRevisionRequestItem] = Field(
        default_factory=list, max_length=12
    )
