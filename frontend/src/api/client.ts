export type SessionStatus = "idle" | "running" | "waiting_for_input" | "completed" | "error";
export type PhaseType = "discovery" | "analysis" | "survey" | "none";
export type AllowedAction =
  | "confirm_topic"
  | "update_approved_papers"
  | "nudge_discovery"
  | "start_analysis"
  | "select_analysis_papers"
  | "start_survey"
  | "submit_survey_brief"
  | "skip_survey_brief"
  | "revise_survey_sections"
  | "approve_final_survey"
  | "download_survey_markdown";
export type CheckpointType =
  | "topic_confirmation"
  | "shortlist_review"
  | "analysis_selection"
  | "survey_brief"
  | "survey_review"
  | "none";
export type StreamEventType =
  | "phase_started"
  | "node_update"
  | "interrupt"
  | "artifact_ready"
  | "error"
  | "phase_completed";
export type ArtifactType =
  | "search_interpretation"
  | "shortlist"
  | "preliminary_method_table"
  | "paper_analysis"
  | "citation_graph"
  | "method_comparison_table"
  | "survey_brief"
  | "theme_clusters"
  | "survey_section"
  | "final_survey_markdown";

export interface PendingInterrupt {
  checkpoint: CheckpointType;
  message: string;
  expected_action_types: AllowedAction[];
}

export interface SearchInterpretation {
  normalized_topic: string | null;
  search_angles: string[];
}

export interface SteeringPreferences {
  include: string[];
  exclude: string[];
  emphasize: string[];
}

export interface Author {
  name: string;
}

export interface PaperMetadata {
  paper_id: string;
  arxiv_id: string | null;
  title: string;
  abstract: string | null;
  authors: Author[];
  year: number | null;
  citation_count: number | null;
}

export interface CuratedPaper extends PaperMetadata {
  rationale: string | null;
  score: number | null;
}

export interface MethodExtractionRow {
  paper_id: string;
  model_type: string | null;
  dataset: string | null;
  metrics: string[];
  benchmarks: string[];
}

export interface PaperAnalysis {
  source_coverage?: {
    source_kind: "fetched_text" | "title_abstract";
    selection?: "complete" | "section_budget" | "head" | null;
    source_characters: number;
    provided_characters: number;
    truncated: boolean;
    source_sha256: string;
    provided_sha256: string;
  } | null;
  paper_id: string;
  analysis_quality: "full_text" | "abstract_only";
  core_claim: string | null;
  methodology: string[];
  datasets: string[];
  metrics: string[];
  benchmarks: string[];
  limitations: string[];
  explicit_citations: string[];
  evidence?: { supports: string; quote: string }[];
  rejected_quotes?: number;
  ungrounded_terms?: string[];
}

export interface MethodComparisonRow {
  paper_id: string;
  title: string;
  analysis_quality: "full_text" | "abstract_only";
  model_type: string | null;
  core_claim: string | null;
  methodology_summary: string | null;
  datasets: string[];
  metrics: string[];
  benchmarks: string[];
  primary_limitation: string | null;
}

export interface CitationNode {
  node_id: string;
  title: string;
  role: "seed" | "context";
  paper_id: string | null;
}

export interface CitationEdge {
  edge_id: string;
  source: string;
  target: string;
  relation: "cites" | "cited_by" | "shared_foundation" | "extends";
  evidence_level: "direct" | "inferred";
}

export interface LineagePath {
  node_ids: string[];
  edge_ids: string[];
  evidence_level: "direct" | "inferred";
  summary: string;
}

export interface CitationGraph {
  seed_nodes: CitationNode[];
  context_nodes: CitationNode[];
  edges: CitationEdge[];
  lineage_paths: LineagePath[];
  narrative_summary: string | null;
}

export interface AnalysisSummary {
  selected_paper_ids: string[];
  completed: boolean;
  degraded_paper_ids: string[];
  failed_paper_ids: string[];
  retained_context_node_count: number;
  lineage_path_count: number;
  citation_graph_summary: string | null;
}

export interface SurveyBrief {
  angle: string | null;
  audience: string | null;
  emphasis: string[];
  comparisons: string[];
}

export interface ThemeCluster {
  cluster_id: string;
  title: string;
  description: string;
  paper_ids: string[];
}

export interface SurveySection {
  section_id: string;
  title: string;
  content_markdown: string;
  paper_ids: string[];
  revision_count: number;
  accepted: boolean;
  open_issues?: string[];
}

export interface FramingReview {
  introduction_issues: string[];
  conclusion_issues: string[];
  revision_count: number;
}

export interface SurveyDocument {
  title: string;
  introduction: string | null;
  sections: SurveySection[];
  conclusion: string | null;
  /** Missing when the introduction and conclusion were never reviewed. */
  framing_review?: FramingReview | null;
  references: string[];
  markdown: string;
}

export interface SessionSnapshot {
  session_id: string;
  status: SessionStatus;
  current_phase: PhaseType;
  current_checkpoint: CheckpointType;
  pending_interrupt: PendingInterrupt | null;
  allowed_actions: AllowedAction[];
  /** The title of `seed_paper` when the session started from a paper. */
  topic: string | null;
  seed_paper?: PaperMetadata | null;
  search_interpretation: SearchInterpretation | null;
  steering_preferences: SteeringPreferences;
  analysis_paper_cap: number;
  approved_papers: string[];
  approved_paper_details: CuratedPaper[];
  latest_shortlist: CuratedPaper[];
  preliminary_method_table: MethodExtractionRow[];
  paper_analyses: PaperAnalysis[];
  method_comparison_table: MethodComparisonRow[];
  citation_graph: CitationGraph | null;
  analysis_summary: AnalysisSummary;
  survey_brief: SurveyBrief | null;
  theme_clusters: ThemeCluster[];
  survey_sections: SurveySection[];
  final_survey_document: SurveyDocument | null;
  artifact_status: Record<string, "pending" | "ready" | "failed">;
  last_updated_at: string;
}

export interface CreateSessionResponse {
  session_id: string;
}

export interface StreamEvent {
  id: number | null;
  session_id: string;
  event_type: StreamEventType;
  phase: PhaseType;
  checkpoint: CheckpointType;
  artifact_type: ArtifactType | null;
  message: string | null;
  data: Record<string, unknown>;
  occurred_at: string;
}

export const API_BASE = import.meta.env.VITE_API_BASE_URL ?? "http://localhost:8000";

export class ApiError extends Error {
  constructor(
    message: string,
    readonly status: number,
  ) {
    super(message);
    this.name = "ApiError";
  }
}

// FastAPI reports failures as {"detail": "..."}; validation errors use a list.
async function readError(response: Response): Promise<ApiError> {
  let detail = `Request failed (${response.status})`;
  try {
    const body = await response.json();
    if (typeof body.detail === "string") {
      detail = body.detail;
    } else if (Array.isArray(body.detail) && body.detail[0]?.msg) {
      detail = body.detail[0].msg;
    }
  } catch {
    // The body was not JSON; keep the status-based message.
  }
  return new ApiError(detail, response.status);
}

const UNREACHABLE =
  "Cannot reach the research server. It may still be starting up; wait a moment and try again.";

async function send(url: string, init?: RequestInit): Promise<Response> {
  let response: Response;
  try {
    response = await fetch(url, init);
  } catch {
    throw new ApiError(UNREACHABLE, 0);
  }
  if (!response.ok) {
    const error = await readError(response);
    // A sleeping or restarting host answers with a gateway error and no explanation.
    const bare = [502, 503, 504].includes(response.status) && error.message.startsWith("Request failed");
    throw bare ? new ApiError(UNREACHABLE, response.status) : error;
  }
  return response;
}

async function request<T>(method: string, path: string, body?: unknown): Promise<T> {
  const response = await send(`${API_BASE}/sessions${path}`, {
    method,
    ...(body === undefined
      ? {}
      : { headers: { "Content-Type": "application/json" }, body: JSON.stringify(body) }),
  });
  return response.json();
}

export function createSession() {
  return request<CreateSessionResponse>("POST", "");
}

export function getSession(sessionId: string) {
  return request<SessionSnapshot>("GET", `/${sessionId}`);
}

export function startTopic(sessionId: string, topic: string) {
  return request<SessionSnapshot>("POST", `/${sessionId}/topic`, { topic });
}

export function startPaper(sessionId: string, paper: string) {
  return request<SessionSnapshot>("POST", `/${sessionId}/paper`, { paper });
}

export function confirmTopic(sessionId: string) {
  return request<SessionSnapshot>("POST", `/${sessionId}/discovery/confirm`);
}

export function updateApprovedPapers(sessionId: string, paperIds: string[]) {
  return request<SessionSnapshot>("PUT", `/${sessionId}/discovery/approved-papers`, {
    paper_ids: paperIds,
  });
}

export function nudgeDiscovery(sessionId: string, text: string) {
  return request<SessionSnapshot>("POST", `/${sessionId}/discovery/nudge`, { text });
}

export function startAnalysis(sessionId: string, paperIds: string[]) {
  return request<SessionSnapshot>("POST", `/${sessionId}/analysis/start`, {
    paper_ids: paperIds,
  });
}

export function startSurvey(
  sessionId: string,
  payload: { skip?: boolean; brief?: SurveyBrief | null },
) {
  return request<SessionSnapshot>("POST", `/${sessionId}/survey/start`, payload);
}

export function reviseSurvey(
  sessionId: string,
  revisions: Array<{ section_id: string; feedback: string }>,
) {
  return request<SessionSnapshot>("POST", `/${sessionId}/survey/revise`, { revisions });
}

export function approveSurvey(sessionId: string) {
  return request<SessionSnapshot>("POST", `/${sessionId}/survey/approve`);
}

export async function getSurveyMarkdown(sessionId: string): Promise<string> {
  const response = await send(`${API_BASE}/sessions/${sessionId}/survey.md`);
  return response.text();
}
