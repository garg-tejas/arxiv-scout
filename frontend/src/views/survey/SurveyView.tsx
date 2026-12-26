import { type ChangeEvent, lazy, Suspense, useEffect, useMemo, useState } from "react";

import { SessionSnapshot, SurveyBrief } from "../../api/client";
import { readable } from "../../lib/labels";
import { partsWithOpenIssues } from "../../lib/review";

// Only needed once there is text to show, so the first paint does not wait for the Markdown parser.
const LazyMarkdown = lazy(() => import("../../components/Markdown").then((module) => ({ default: module.Markdown })));

function Markdown({ text }: { text: string }) {
  return (
    <Suspense fallback={<p className="helper-copy">Loading text…</p>}>
      <LazyMarkdown text={text} />
    </Suspense>
  );
}

function OpenIssues({ label, issues }: { label: string; issues: string[] }) {
  if (issues.length === 0) return null;
  return (
    <details className="source-citations" open>
      <summary>{label} / {issues.length}</summary>
      <ul>
        {issues.map((issue, index) => (
          <li key={index}>{issue}</li>
        ))}
      </ul>
    </details>
  );
}

interface SurveyViewProps {
  snapshot: SessionSnapshot;
  busy: boolean;
  /** Set when the Markdown is available locally, so it can be saved while other actions are disabled. */
  canDownload?: boolean;
  onStartSurvey: (payload: { skip?: boolean; brief?: SurveyBrief | null }) => Promise<void>;
  onReviseSurvey: (revisions: Array<{ section_id: string; feedback: string }>) => Promise<void>;
  onApproveSurvey: () => Promise<void>;
  onDownloadMarkdown: () => Promise<void>;
}

function parseCommaSeparated(value: string): string[] {
  return value
    .split(",")
    .map((item) => item.trim())
    .filter(Boolean);
}

export function SurveyView({
  snapshot,
  busy,
  canDownload = false,
  onStartSurvey,
  onReviseSurvey,
  onApproveSurvey,
  onDownloadMarkdown,
}: SurveyViewProps) {
  const [angle, setAngle] = useState("");
  const [audience, setAudience] = useState("");
  const [emphasis, setEmphasis] = useState("");
  const [comparisons, setComparisons] = useState("");
  const [revisionInputs, setRevisionInputs] = useState<Record<string, string>>({});

  useEffect(() => {
    setAngle(snapshot.survey_brief?.angle ?? "");
    setAudience(snapshot.survey_brief?.audience ?? "");
    setEmphasis((snapshot.survey_brief?.emphasis ?? []).join(", "));
    setComparisons((snapshot.survey_brief?.comparisons ?? []).join(", "));
    // Every refresh builds a new object; only a changed brief may replace edits.
  }, [JSON.stringify(snapshot.survey_brief)]);

  const canOpenBrief = snapshot.allowed_actions.includes("start_survey");
  const canGenerate =
    canOpenBrief ||
    snapshot.allowed_actions.includes("submit_survey_brief") ||
    snapshot.allowed_actions.includes("skip_survey_brief");
  const canReviseSurvey = snapshot.allowed_actions.includes("revise_survey_sections");
  const canApproveSurvey = snapshot.allowed_actions.includes("approve_final_survey");

  const manuscript = snapshot.final_survey_document;
  const framing = manuscript?.framing_review;
  const framingPassed = framing && !framing.introduction_issues.length && !framing.conclusion_issues.length;
  const flagged = partsWithOpenIssues(snapshot);
  const [confirmingApproval, setConfirmingApproval] = useState(false);
  // The question is about the text on screen; a new text or a finished approval drops it.
  useEffect(() => setConfirmingApproval(false), [manuscript?.markdown, canApproveSurvey]);

  const revisionCount = useMemo(() => {
    return Object.values(revisionInputs).filter((value) => value.trim().length > 0).length;
  }, [revisionInputs]);

  async function handleGenerateWithBrief() {
    const brief: SurveyBrief = {
      angle: angle.trim() || null,
      audience: audience.trim() || null,
      emphasis: parseCommaSeparated(emphasis),
      comparisons: parseCommaSeparated(comparisons),
    };
    await onStartSurvey({ brief });
  }

  async function handleOpenBriefCheckpoint() {
    await onStartSurvey({});
  }

  async function handleSkipBrief() {
    await onStartSurvey({ skip: true });
  }

  async function handleSubmitRevisions() {
    const revisions = Object.entries(revisionInputs)
      .map(([section_id, feedback]) => ({ section_id, feedback: feedback.trim() }))
      .filter((item) => item.feedback.length > 0);
    if (revisions.length === 0) return;
    await onReviseSurvey(revisions);
    setRevisionInputs({});
  }

  return (
    <div className="panel-stack">

      {/* Survey brief */}
      <section className="action-panel">
        <div className="panel-header">
          <h3>Survey Brief</h3>
          <span className="helper-copy">
            brief {snapshot.survey_brief ? "ready" : "pending"} &nbsp;·&nbsp;
            clusters {snapshot.theme_clusters.length}
          </span>
        </div>
        <div className="brief-grid">
          <div>
            <label className="field-label" htmlFor="survey-angle">Survey angle</label>
            <input
              id="survey-angle"
              className="text-input"
              value={angle}
              onChange={(event: ChangeEvent<HTMLInputElement>) => setAngle(event.target.value)}
              placeholder="Example: comparing transformer-based methods for vision tasks"
              disabled={busy}
            />
          </div>
          <div>
            <label className="field-label" htmlFor="survey-audience">Audience</label>
            <input
              id="survey-audience"
              className="text-input"
              value={audience}
              onChange={(event: ChangeEvent<HTMLInputElement>) => setAudience(event.target.value)}
              placeholder="Example: researchers planning a benchmark comparison"
              disabled={busy}
            />
          </div>
        </div>
        <label className="field-label" htmlFor="survey-emphasis">Emphasis</label>
        <input
          id="survey-emphasis"
          className="text-input"
          value={emphasis}
          onChange={(event: ChangeEvent<HTMLInputElement>) => setEmphasis(event.target.value)}
          placeholder="Comma-separated emphasis points"
          disabled={busy}
        />
        <label className="field-label" htmlFor="survey-comparisons">Comparisons of interest</label>
        <textarea
          id="survey-comparisons"
          className="text-input"
          rows={3}
          value={comparisons}
          onChange={(event: ChangeEvent<HTMLTextAreaElement>) => setComparisons(event.target.value)}
          placeholder="Comma-separated comparisons, method lineages, or evaluation angles"
          disabled={busy}
        />
        <div className="action-row">
          <button className="primary-button" type="button" onClick={handleOpenBriefCheckpoint} disabled={busy || !canOpenBrief}>
            Open Brief Checkpoint
          </button>
          <button className="primary-button" type="button" onClick={handleGenerateWithBrief} disabled={busy || !canGenerate}>
            Generate With Brief
          </button>
          <button className="secondary-button" type="button" onClick={handleSkipBrief} disabled={busy || !canGenerate}>
            Skip Brief
          </button>
        </div>
      </section>

      {/* Summary tiles */}
      <div className="survey-summary-grid">
        <article className="summary-tile">
          <span className="stat-label">Sections</span>
          <strong>{snapshot.survey_sections.length}</strong>
        </article>
        <article className="summary-tile">
          <span className="stat-label">Clusters</span>
          <strong>{snapshot.theme_clusters.length}</strong>
        </article>
        <article className="summary-tile">
          <span className="stat-label">Manuscript</span>
          <strong>{snapshot.final_survey_document ? "Ready" : "—"}</strong>
        </article>
        <article className="summary-tile">
          <span className="stat-label">Status</span>
          <strong>{readable(snapshot.status)}</strong>
        </article>
      </div>

      {/* Theme clusters */}
      {snapshot.theme_clusters.length > 0 && (
        <section className="action-panel">
          <div className="panel-header">
            <h3>Theme Clusters</h3>
            <span className="helper-copy">{snapshot.theme_clusters.length} clusters</span>
          </div>
          <div className="cluster-grid">
            {snapshot.theme_clusters.map((cluster) => (
              <article className="cluster-card" key={cluster.cluster_id}>
                <h4>{cluster.title}</h4>
                <p>{cluster.description}</p>
                <span className="helper-copy">{cluster.paper_ids.length} paper(s)</span>
              </article>
            ))}
          </div>
        </section>
      )}

      {/* Survey sections */}
      {snapshot.survey_sections.length > 0 && (
        <section className="action-panel">
          <div className="panel-header">
            <h3>Survey Sections</h3>
            <span className="helper-copy">{snapshot.survey_sections.length} drafted</span>
          </div>
          <div className="survey-section-list">
            {snapshot.survey_sections.map((section) => (
              <article className="survey-section-card" key={section.section_id}>
                <div className="panel-header">
                  <div>
                    <h4>{section.title}</h4>
                    <p className="paper-meta">
                      revision {section.revision_count} &nbsp;·&nbsp; {section.accepted ? "passed review" : "needs attention"}
                    </p>
                  </div>
                  <span className="helper-copy">{section.paper_ids.length} paper(s)</span>
                </div>
                <OpenIssues label="Open review issues" issues={section.open_issues ?? []} />
                {/* Once assembled, the manuscript below holds every section; keep the draft folded away. */}
                <details className="section-draft" open={!snapshot.final_survey_document}>
                  <summary>Read section draft</summary>
                  <Markdown text={section.content_markdown.replace(/^\s*## .*\n+/, "")} />
                </details>
                <label className="field-label" htmlFor={`revision-${section.section_id}`}>
                  Revision note
                </label>
                <textarea
                  id={`revision-${section.section_id}`}
                  className="text-input"
                  rows={3}
                  value={revisionInputs[section.section_id] ?? ""}
                  onChange={(event: ChangeEvent<HTMLTextAreaElement>) =>
                    setRevisionInputs((current: Record<string, string>) => ({
                      ...current,
                      [section.section_id]: event.target.value,
                    }))
                  }
                  placeholder="Example: compare the datasets more directly in this section"
                  disabled={busy || !canReviseSurvey}
                />
              </article>
            ))}
          </div>
          <div className="action-row">
            <button
              className="primary-button"
              type="button"
              onClick={handleSubmitRevisions}
              disabled={busy || !canReviseSurvey || revisionCount === 0}
            >
              Submit Section Revisions
            </button>
            <span className="helper-copy">{revisionCount} section(s) queued</span>
          </div>
        </section>
      )}

      {/* Final survey */}
      {manuscript && (
        <section className="action-panel">
          <div className="panel-header">
            <h3>Final Survey</h3>
            <span className="helper-copy">
              {manuscript.sections.length} section(s)
            </span>
          </div>
          <p className="paper-meta">
            Introduction and conclusion / {!framing ? "not reviewed" : `revision ${framing.revision_count} / ${framingPassed ? "passed review" : "needs attention"}`}
          </p>
          <OpenIssues label="Open issues in the introduction" issues={framing?.introduction_issues ?? []} />
          <OpenIssues label="Open issues in the conclusion" issues={framing?.conclusion_issues ?? []} />
          <div className="action-row">
            <button className="primary-button" type="button" onClick={flagged.length ? () => setConfirmingApproval(true) : onApproveSurvey} disabled={busy || !canApproveSurvey || confirmingApproval}>
              Approve Final Survey
            </button>
            <button className="secondary-button" type="button" onClick={onDownloadMarkdown} disabled={busy && !canDownload}>
              Download Markdown
            </button>
          </div>
          {confirmingApproval && (
            <div className="approval-warning" role="alert">
              <p><strong>Did not pass automated review ({flagged.length}): {flagged.join("; ")}.</strong></p>
              <p>The survey text and the downloaded Markdown mark {flagged.length === 1 ? "this part" : "these parts"} with the open issues. An approved survey can no longer be revised. To fix something first, send a revision note for a section; that also rewrites the introduction and conclusion.</p>
              <div className="action-row">
                <button className="primary-button" type="button" onClick={onApproveSurvey} disabled={busy}>
                  Approve With Open Issues
                </button>
                <button className="secondary-button" type="button" onClick={() => setConfirmingApproval(false)} disabled={busy}>
                  Keep Reviewing
                </button>
              </div>
            </div>
          )}
          <article className="survey-document">
            {/* Stored surveys carry the raw quality values in their comparison table. */}
            <Markdown text={manuscript.markdown.replace(/\| (full_text|abstract_only) \|/g, (_, value) => `| ${readable(value)} |`)} />
          </article>
        </section>
      )}
    </div>
  );
}
