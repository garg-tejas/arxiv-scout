import { useEffect, useState, type ReactNode } from "react";
import type { SessionSnapshot, StreamEvent } from "../api/client";

type WorkspacePhase = "discovery" | "analysis" | "survey";
interface WorkspaceShellProps {
  snapshot: SessionSnapshot;
  sessionId: string | null;
  busy: boolean;
  errorMessage: string | null;
  streamEvents: StreamEvent[];
  onRetryConnection?: () => void;
  discovery: ReactNode;
  analysis: ReactNode;
  survey: ReactNode;
  preview?: boolean;
}
const phases = [
  { id: "discovery", number: "01", name: "Paper index", description: "Define the question. Curate the sources." },
  { id: "analysis", number: "02", name: "Evidence & methods", description: "Read claims against their available inputs." },
  { id: "survey", number: "03", name: "Survey manuscript", description: "Synthesize, revise, and approve." },
] as const;
const readable = (value: string) => value.replace(/_/g, " ");

export function WorkspaceShell({ snapshot, sessionId, busy, errorMessage, streamEvents, onRetryConnection, discovery, analysis, survey, preview = false }: WorkspaceShellProps) {
  const [activePhase, setActivePhase] = useState<WorkspacePhase>(snapshot.current_phase === "none" ? "discovery" : snapshot.current_phase);
  useEffect(() => {
    if (snapshot.current_phase !== "none") setActivePhase(snapshot.current_phase);
  }, [snapshot.current_phase]);
  const active = phases.find(phase => phase.id === activePhase)!;
  const counts = { discovery: snapshot.approved_papers.length, analysis: snapshot.paper_analyses.length, survey: snapshot.survey_sections.length };
  return <div className="scout-shell">
    <a className="skip-link" href="#workspace-content">Skip to workspace</a>
    <header className="scout-topbar"><a href="/" className="scout-brand"><span className="scout-mark" aria-hidden="true">a/</span><span>ArXiv Scout<span className="scout-brand-caption">Literature research workspace</span></span></a><div className="topbar-session"><span className="meta-label">{preview ? "Component preview" : sessionId ? "Session connected" : busy ? "Connecting" : "Session unavailable"}</span>{sessionId ? <code title={sessionId}>{sessionId.slice(0, 12)}</code> : null}</div></header>
    <aside className="scout-rail">
      <p className="meta-label">Research dossier</p>
      <p className="rail-topic">{snapshot.topic || "A question worth investigating."}</p>
      <nav aria-label="Research workspace">
        {phases.map(phase => <button key={phase.id} type="button" className="phase-nav" aria-current={activePhase === phase.id ? "page" : undefined} onClick={() => setActivePhase(phase.id)}><span className="phase-nav-number">{phase.number}</span><span><strong>{phase.name}</strong><small>{phase.id === "discovery" ? "approved papers" : phase.id === "analysis" ? "paper analyses" : "draft sections"} / {counts[phase.id]}</small></span></button>)}
      </nav>
      <div className="rail-checkpoint"><p className="meta-label">Current checkpoint</p><strong>{readable(snapshot.current_checkpoint)}</strong><p>{snapshot.pending_interrupt ? "Your review is needed before the next step." : busy ? "A session action is in progress." : "Research advances through explicit review steps."}</p></div>
      <p className="rail-footnote">Sources first.<br />Human judgment throughout.</p>
    </aside>
    <main id="workspace-content" className="scout-content">
      {preview ? <p role="note" className="preview-banner">Development-only component preview. All papers, excerpts, counts, and analysis below are synthetic fixtures. No research, provider, or backend requests run here.</p> : null}
      <header className="workspace-heading"><div><p className="meta-label">Research / {active.number}</p><h1>{active.name}</h1><p>{active.description}</p></div><span role="status" className={`status-chip status-${snapshot.status}`}>{busy ? "Action in progress" : readable(snapshot.status)}</span></header>
      {errorMessage ? <div role="alert" className="error-banner workspace-error"><p>{errorMessage}</p>{!sessionId && onRetryConnection ? <button type="button" className="secondary-button" onClick={onRetryConnection} disabled={busy}>Retry connection</button> : null}</div> : null}
      {snapshot.pending_interrupt ? <div className="checkpoint-banner" role="status"><span className="meta-label">Review checkpoint</span><p>{snapshot.pending_interrupt.message}</p><button className="text-button" type="button" onClick={() => setActivePhase(snapshot.current_phase === "none" ? "discovery" : snapshot.current_phase)}>Go to current review</button></div> : null}
      <div className="workspace-session-line"><span>Checkpoint / <strong>{readable(snapshot.current_checkpoint)}</strong></span><span>Last update / {new Date(snapshot.last_updated_at).toLocaleTimeString([], { hour: "2-digit", minute: "2-digit" })}</span></div>
      <section aria-label="Paper index" hidden={activePhase !== "discovery"}>{discovery}</section>
      <section aria-label="Evidence and methods" hidden={activePhase !== "analysis"}>{analysis}</section>
      <section aria-label="Survey manuscript" hidden={activePhase !== "survey"}>{survey}</section>
      <details className="stream-section"><summary className="stream-section-header">Session activity / {streamEvents.length} recent events</summary>{streamEvents.length ? <div className="event-list">{streamEvents.map(event => <article className="event-card" key={`${event.id ?? "event"}-${event.occurred_at}`}><time className="event-meta">{new Date(event.occurred_at).toLocaleTimeString()}</time><div><strong className="event-type-label">{readable(event.event_type)}</strong><p>{event.message || "No message recorded."}</p></div></article>)}</div> : <p className="helper-copy">No events have been received for this session.</p>}</details>
    </main>
  </div>;
}
