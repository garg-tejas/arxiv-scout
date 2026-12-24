import { WorkspaceShell } from "../components/WorkspaceShell";
import { DiscoveryView } from "../views/discovery/DiscoveryView";
import { AnalysisView } from "../views/analysis/AnalysisView";
import { SurveyView } from "../views/survey/SurveyView";
import { placeholderSnapshot } from "../lib/emptySnapshot";
import type { CuratedPaper, SessionSnapshot } from "../api/client";

const papers: CuratedPaper[] = [
  { paper_id: "fixture-paper-a", arxiv_id: null, title: "Illustrative study A: evaluating evidence selection", abstract: "Synthetic abstract for interface inspection. This example discusses comparing evidence selection strategies, without describing any actual publication or measured result.", authors: [{ name: "Synthetic author A" }], year: 2026, citation_count: null, rationale: "Illustrative shortlist rationale: selected to demonstrate the source-index reading layout.", score: null },
  { paper_id: "fixture-paper-b", arxiv_id: null, title: "Illustrative study B: context windows and question scope", abstract: "Synthetic abstract for interface inspection. Different question types may require different evidence scopes. No experiment has been run for this fixture.", authors: [{ name: "Synthetic author B" }], year: 2026, citation_count: null, rationale: "Illustrative rationale: offers a second source for comparison layout inspection.", score: null },
];
const snapshot: SessionSnapshot = {
  ...placeholderSnapshot,
  session_id: "synthetic-design-preview",
  status: "waiting_for_input",
  current_phase: "analysis",
  current_checkpoint: "analysis_selection",
  topic: "Illustrative dossier: evidence selection for research questions",
  approved_papers: papers.map(paper => paper.paper_id),
  approved_paper_details: papers,
  latest_shortlist: papers,
  paper_analyses: [
    { paper_id: papers[0].paper_id, analysis_quality: "full_text", core_claim: "This synthetic extraction shows how a claim sits alongside input coverage rather than hiding its source limitations.", methodology: ["Illustrative method description; not a real experiment."], datasets: [], metrics: [], benchmarks: [], limitations: ["Synthetic fixture only. No actual research result or performance claim."], explicit_citations: [], evidence: [{ supports: "core_claim", quote: "An illustrative sentence, not copied from a real paper." }], rejected_quotes: 1, ungrounded_terms: ["ExampleSet"], source_coverage: { source_kind: "fetched_text", selection: "section_budget", source_characters: 24000, provided_characters: 18000, truncated: true, source_sha256: "Illustrative UI field. No actual source fingerprint.", provided_sha256: "Illustrative UI field. No actual excerpt fingerprint." } },
    { paper_id: papers[1].paper_id, analysis_quality: "abstract_only", core_claim: "This second synthetic extraction illustrates a historical result with unknown exact input coverage.", methodology: [], datasets: [], metrics: [], benchmarks: [], limitations: ["The precise source input was not recorded in this example."], explicit_citations: [] },
  ],
  analysis_summary: { ...placeholderSnapshot.analysis_summary, selected_paper_ids: papers.map(paper => paper.paper_id), completed: true, degraded_paper_ids: [papers[1].paper_id] },
  theme_clusters: [{ cluster_id: "fixture-theme", title: "Illustrative synthesis theme", description: "Synthetic grouping to inspect the survey manuscript layout.", paper_ids: papers.map(paper => paper.paper_id) }],
  survey_sections: [{ section_id: "fixture-section", title: "Example manuscript section", content_markdown: "## Illustrative section\n\nThis text exists only to inspect the manuscript review interface. It is not a generated literature review and contains no research findings [P1].", paper_ids: papers.map(paper => paper.paper_id), revision_count: 2, accepted: false, open_issues: ["Never cites: P2."] }],
  survey_summary: { ...placeholderSnapshot.survey_summary, section_ids: ["fixture-section"], cluster_count: 1 },
  last_updated_at: "2026-10-25T06:00:00Z",
};
const noAction = async () => {};
export function DesignPreview() {
  return <WorkspaceShell snapshot={snapshot} sessionId="synthetic-design-preview" busy={false} errorMessage={null} streamEvents={[]} preview
    discovery={<DiscoveryView snapshot={snapshot} busy={false} errorMessage={null} onStartTopic={noAction} onConfirmTopic={noAction} onUpdateApprovedPapers={noAction} onNudgeDiscovery={noAction} />}
    analysis={<AnalysisView snapshot={snapshot} busy={false} errorMessage={null} onStartAnalysis={noAction} />}
    survey={<SurveyView snapshot={snapshot} busy={false} errorMessage={null} onStartSurvey={noAction} onReviseSurvey={noAction} onApproveSurvey={noAction} onDownloadMarkdown={noAction} />}
  />;
}
