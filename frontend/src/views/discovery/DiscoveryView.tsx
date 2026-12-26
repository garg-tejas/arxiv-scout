import { type FormEvent, useEffect, useState } from "react";

import { SessionSnapshot } from "../../api/client";
import { paperSourceUrl } from "../../components/PaperEvidenceCard";
import { readable } from "../../lib/labels";

interface DiscoveryViewProps {
  snapshot: SessionSnapshot;
  connected: boolean;
  busy: boolean;
  onStartTopic: (topic: string) => Promise<void>;
  onStartPaper: (paper: string) => Promise<void>;
  onConfirmTopic: () => Promise<void>;
  onUpdateApprovedPapers: (paperIds: string[]) => Promise<void>;
  onNudgeDiscovery: (text: string) => Promise<void>;
}

export function DiscoveryView({
  snapshot,
  connected,
  busy,
  onStartTopic,
  onStartPaper,
  onConfirmTopic,
  onUpdateApprovedPapers,
  onNudgeDiscovery,
}: DiscoveryViewProps) {
  const seed = snapshot.seed_paper ?? null;
  const seedId = seed?.arxiv_id ?? "";
  const topic = seed ? "" : snapshot.topic ?? "";
  const [startFrom, setStartFrom] = useState<"topic" | "paper">(seed ? "paper" : "topic");
  const [topicInput, setTopicInput] = useState(topic);
  const [paperInput, setPaperInput] = useState(seedId);
  const [nudgeText, setNudgeText] = useState("");
  const [selectedPaperIds, setSelectedPaperIds] = useState<string[]>(snapshot.approved_papers);

  useEffect(() => {
    if (!topic && !seedId) return;
    setStartFrom(seedId ? "paper" : "topic");
    setTopicInput(topic);
    setPaperInput(seedId);
  }, [topic, seedId]);

  // Every refresh builds new arrays; only changed ids may replace unsaved ticks.
  const paperIdsKey = JSON.stringify([
    snapshot.approved_papers,
    snapshot.latest_shortlist.map((paper) => paper.paper_id),
  ]);
  useEffect(() => {
    setSelectedPaperIds(snapshot.approved_papers);
  }, [paperIdsKey]);

  const approvedPapers = snapshot.approved_paper_details;
  const canConfirmTopic = snapshot.allowed_actions.includes("confirm_topic");
  const canUpdateApprovedPapers = snapshot.allowed_actions.includes("update_approved_papers");
  const canNudgeDiscovery = snapshot.allowed_actions.includes("nudge_discovery");

  async function handleStartSubmit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    if (startFrom === "paper") {
      if (paperInput.trim()) await onStartPaper(paperInput.trim());
      return;
    }
    const normalizedTopic = topicInput.trim();
    if (!normalizedTopic) return;
    await onStartTopic(normalizedTopic);
  }

  async function handleApprovedSubmit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    await onUpdateApprovedPapers(selectedPaperIds);
  }

  async function handleNudgeSubmit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    const normalizedText = nudgeText.trim();
    if (!normalizedText) return;
    await onNudgeDiscovery(normalizedText);
    setNudgeText("");
  }

  function togglePaper(paperId: string) {
    setSelectedPaperIds((current) =>
      current.includes(paperId)
        ? current.filter((value) => value !== paperId)
        : [...current, paperId],
    );
  }

  const titles = new Map(
    [...snapshot.latest_shortlist, ...approvedPapers].map((paper) => [paper.paper_id, paper.title]),
  );

  return (
    <div className="panel-stack">

      {/* Starting point: a topic or one paper */}
      <form className="action-panel" onSubmit={handleStartSubmit}>
        <div className="panel-header">
          <h3>Starting Point</h3>
          {connected ? <span className={`status-chip status-${snapshot.status}`}>{readable(snapshot.status)}</span> : null}
        </div>
        <fieldset className="start-choice" disabled={connected && busy}>
          <legend className="field-label">Start from</legend>
          <label><input type="radio" name="start-from" checked={startFrom === "topic"} onChange={() => setStartFrom("topic")} /> A topic</label>
          <label><input type="radio" name="start-from" checked={startFrom === "paper"} onChange={() => setStartFrom("paper")} /> An arXiv paper</label>
        </fieldset>
        {startFrom === "topic" ? <>
          <label className="field-label" htmlFor="topic-input">
            Research topic
          </label>
          <textarea
            id="topic-input"
            className="text-input"
            rows={3}
            value={topicInput}
            onChange={(event) => setTopicInput(event.target.value)}
            placeholder="Example: retrieval-augmented generation for scientific literature review"
            disabled={connected && busy}
          />
        </> : <>
          <label className="field-label" htmlFor="paper-input">
            arXiv link or ID
          </label>
          <input
            id="paper-input"
            className="text-input"
            value={paperInput}
            onChange={(event) => setPaperInput(event.target.value)}
            placeholder="Example: https://arxiv.org/abs/2305.18290"
            aria-describedby="paper-help"
            autoComplete="off"
            spellCheck={false}
            disabled={connected && busy}
          />
          <p className="helper-copy" id="paper-help">The candidates are arXiv papers it cites and arXiv papers that cite it. A nudge ranks those again; it does not search wider.</p>
        </>}
        <div className="action-row">
          <button className="primary-button" type="submit" disabled={busy || (startFrom === "topic" ? topicInput.trim().length < 3 : !paperInput.trim())}>
            {startFrom === "paper" ? "Look Up Paper" : topic ? "Reinterpret Topic" : "Start Discovery"}
          </button>
          {connected ? <span className="helper-copy">Checkpoint: {readable(snapshot.current_checkpoint)}</span> : null}
        </div>
      </form>

      {/* Paper the session starts from */}
      {seed && (
        <section className="action-panel">
          <div className="panel-header">
            <h3>Starting Paper</h3>
            {canConfirmTopic && (
              <button className="primary-button" type="button" onClick={onConfirmTopic} disabled={busy}>
                Confirm and Fetch
              </button>
            )}
          </div>
          <p className="inline-note"><strong>{seed.title}</strong></p>
          <p className="paper-meta">{seed.year ?? "Year not recorded"} / {seed.citation_count === null ? "Citation count not recorded" : `${seed.citation_count} citations`} / {seed.authors.map((author) => author.name).slice(0, 4).join(", ") || "Authors not recorded"}{seed.authors.length > 4 ? " et al." : ""}</p>
          <details className="source-citations"><summary>Read abstract</summary><p>{seed.abstract || "No abstract available."}</p></details>
          {paperSourceUrl(seed) ? <a href={paperSourceUrl(seed)!} target="_blank" rel="noreferrer">Inspect arXiv source ↗</a> : null}
        </section>
      )}

      {/* Interpreted topic */}
      {snapshot.search_interpretation && (
        <section className="action-panel">
          <div className="panel-header">
            <h3>Interpreted Topic</h3>
            {canConfirmTopic && (
              <button className="primary-button" type="button" onClick={onConfirmTopic} disabled={busy}>
                Confirm and Fetch
              </button>
            )}
          </div>
          <p className="inline-note">
            Normalized topic: <strong>{snapshot.search_interpretation.normalized_topic}</strong>
          </p>
          <div className="angle-grid">
            {snapshot.search_interpretation.search_angles.map((angle) => (
              <div className="angle-card" key={angle}>{angle}</div>
            ))}
          </div>
        </section>
      )}

      {/* Curated shortlist */}
      {snapshot.latest_shortlist.length > 0 && (
        <section className="action-panel">
          <div className="panel-header">
            <h3>Curated Shortlist</h3>
            <span className="helper-copy">{snapshot.latest_shortlist.length} papers shortlisted</span>
          </div>
          <form onSubmit={handleApprovedSubmit}>
            <div className="paper-grid">
              {snapshot.latest_shortlist.map((paper) => {
                const isSelected = selectedPaperIds.includes(paper.paper_id);
                return (
                  <article className={`paper-card ${isSelected ? "paper-card-selected" : ""}`} key={paper.paper_id}>
                    <div className="paper-card-top"><input type="checkbox" checked={isSelected} onChange={() => togglePaper(paper.paper_id)} disabled={busy} aria-labelledby={`paper-title-${paper.paper_id}`} /><div>{paper.paper_id === seed?.paper_id ? <span className="quality-badge quality-badge-full">Starting paper</span> : null}<h4 id={`paper-title-${paper.paper_id}`}>{paper.title}</h4><p className="paper-meta">{paper.year ?? "Year not recorded"} / {paper.citation_count === null ? "Citation count not recorded" : `${paper.citation_count} citations`}</p><p className="paper-meta">{paper.authors.map(author => author.name).slice(0, 4).join(", ") || "Authors not recorded"}{paper.authors.length > 4 ? " et al." : ""}</p></div></div>
                    <p className="paper-rationale">{paper.rationale ?? "No selection rationale recorded."}</p>
                    <details className="paper-abstract"><summary>Read abstract</summary><p>{paper.abstract || "No abstract available."}</p></details>
                    {paperSourceUrl(paper) ? <a href={paperSourceUrl(paper)!} target="_blank" rel="noreferrer" className="paper-source-link">Inspect arXiv source ↗</a> : null}
                  </article>
                );
              })}
            </div>
            <div className="action-row">
              <button className="primary-button" type="submit" disabled={busy || !canUpdateApprovedPapers}>
                Save Approved Papers
              </button>
              <span className="helper-copy">{selectedPaperIds.length} selected</span>
            </div>
          </form>
        </section>
      )}

      {/* Preliminary method table */}
      {snapshot.preliminary_method_table.length > 0 && (
        <section className="action-panel">
          <div className="panel-header">
            <h3>Preliminary Method Table</h3>
          </div>
          <div className="table-wrap">
            <table className="data-table">
              <thead>
                <tr>
                  <th>Paper</th>
                  <th>Model</th>
                  <th>Dataset</th>
                  <th>Metrics</th>
                  <th>Benchmarks</th>
                </tr>
              </thead>
              <tbody>
                {snapshot.preliminary_method_table.map((row) => (
                  <tr key={row.paper_id}>
                    <td>{titles.get(row.paper_id) ?? "Untitled paper"}</td>
                    <td>{row.model_type ?? "Unknown"}</td>
                    <td>{row.dataset ?? "Unknown"}</td>
                    <td>{row.metrics.length ? row.metrics.join(", ") : "None found"}</td>
                    <td>{row.benchmarks.length ? row.benchmarks.join(", ") : "None found"}</td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        </section>
      )}

      {/* Steering memory and approvals mean nothing until a session has loaded. */}
      {connected && <>
      <section className="action-panel">
        <div className="panel-header">
          <h3>Steering Memory</h3>
          <span className="helper-copy">
            include {snapshot.steering_preferences.include.length} &nbsp;·&nbsp;
            exclude {snapshot.steering_preferences.exclude.length} &nbsp;·&nbsp;
            emphasize {snapshot.steering_preferences.emphasize.length}
          </span>
        </div>
        <div className="token-group">
          {snapshot.steering_preferences.include.map((value) => (
            <span className="token include-token" key={`include-${value}`}>+ {value}</span>
          ))}
          {snapshot.steering_preferences.exclude.map((value) => (
            <span className="token exclude-token" key={`exclude-${value}`}>− {value}</span>
          ))}
          {snapshot.steering_preferences.emphasize.map((value) => (
            <span className="token emphasize-token" key={`emphasize-${value}`}>↑ {value}</span>
          ))}
          {snapshot.steering_preferences.include.length === 0 &&
            snapshot.steering_preferences.exclude.length === 0 &&
            snapshot.steering_preferences.emphasize.length === 0 && (
              <span className="helper-copy">No steering nudges applied yet.</span>
          )}
        </div>
        <form onSubmit={handleNudgeSubmit}>
          <label className="field-label" htmlFor="nudge-input">
            Discovery nudge
          </label>
          <textarea
            id="nudge-input"
            className="text-input"
            rows={3}
            value={nudgeText}
            onChange={(event) => setNudgeText(event.target.value)}
            placeholder="Example: focus on benchmark-heavy papers and exclude survey-only works"
            disabled={busy}
          />
          <div className="action-row">
            <button
              className="primary-button"
              type="submit"
              disabled={busy || !canNudgeDiscovery || nudgeText.trim().length < 3}
            >
              Apply Nudge
            </button>
          </div>
        </form>
      </section>

      {/* Approved papers */}
      <section className="action-panel">
        <div className="panel-header">
          <h3>Approved Papers</h3>
          <span className="helper-copy">{approvedPapers.length} retained</span>
        </div>
        {approvedPapers.length > 0 ? (
          <ul className="approved-list">
            {approvedPapers.map((paper) => (
              <li key={paper.paper_id}>
                <strong>{paper.title}</strong>
                <span>{paper.year ?? "Unknown year"}</span>
              </li>
            ))}
          </ul>
        ) : (
          <p className="helper-copy">No papers approved yet.</p>
        )}
      </section>
      </>}
    </div>
  );
}
