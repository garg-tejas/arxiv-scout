import { useEffect, useState, type ReactNode } from "react";
import type { SessionSnapshot, StreamEvent } from "../api/client";
import { readable } from "../lib/labels";

type WorkspacePhase = "discovery" | "analysis" | "survey";
interface WorkspaceShellProps {
  snapshot: SessionSnapshot;
  sessionId: string | null;
  busy: boolean;
  errorMessage: string | null;
  streamEvents: StreamEvent[];
  onRetryConnection?: () => void;
  /** Set for a saved example: there is no server session behind it. */
  savedOn?: string;
  notice?: ReactNode;
  discovery: ReactNode;
  analysis: ReactNode;
  survey: ReactNode;
}
const phases = [
  { id: "discovery", number: "01", name: "Paper index", description: "Define the question. Curate the sources." },
  { id: "analysis", number: "02", name: "Evidence & methods", description: "Read claims against their available inputs." },
  { id: "survey", number: "03", name: "Survey manuscript", description: "Synthesize, revise, and approve." },
] as const;

export function WorkspaceShell({ snapshot, sessionId, busy, errorMessage, streamEvents, onRetryConnection, savedOn, notice, discovery, analysis, survey }: WorkspaceShellProps) {
  const [activePhase, setActivePhase] = useState<WorkspacePhase>(snapshot.current_phase === "none" ? "discovery" : snapshot.current_phase);
  useEffect(() => {
    if (snapshot.current_phase !== "none") setActivePhase(snapshot.current_phase);
  }, [snapshot.current_phase]);
  const active = phases.find(phase => phase.id === activePhase)!;
  const counts = { discovery: snapshot.approved_papers.length, analysis: snapshot.paper_analyses.length, survey: snapshot.survey_sections.length };
  const saved = savedOn !== undefined;
  const live = sessionId !== null;
  // A saved example has content to show, the same as a connected session.
  const connected = live || saved;
  const failure = errorMessage
    ?? (snapshot.status === "error" ? "The last step failed. Your earlier work is kept; try the step again." : null);
  return <div className="scout-shell">
    <a className="skip-link" href="#workspace-content">Skip to workspace</a>
    <header className="scout-topbar"><a href="/" className="scout-brand"><span className="scout-mark" aria-hidden="true">a/</span><span>ArXiv Scout<span className="scout-brand-caption">Literature research workspace</span></span></a><div className="topbar-session"><span className="meta-label">{saved ? "Saved example" : live ? "Session connected" : busy ? "Connecting" : "Server unreachable"}</span>{sessionId ? <code title={sessionId}>{sessionId.slice(0, 12)}</code> : null}</div></header>
    <aside className="scout-rail">
      <p className="meta-label">Research dossier</p>
      <p className="rail-topic">{snapshot.topic || "A question worth investigating."}</p>
      <nav aria-label="Research workspace">
        {phases.map(phase => <button key={phase.id} type="button" className="phase-nav" aria-current={activePhase === phase.id ? "page" : undefined} onClick={() => setActivePhase(phase.id)}><span className="phase-nav-number">{phase.number}</span><span><strong>{phase.name}</strong><small>{phase.id === "discovery" ? "approved papers" : phase.id === "analysis" ? "paper analyses" : "draft sections"} / {counts[phase.id]}</small></span></button>)}
      </nav>
      <div className="rail-checkpoint"><p className="meta-label">Current checkpoint</p><strong>{readable(snapshot.current_checkpoint)}</strong><p>{saved ? "This example is read-only." : !connected ? "Waiting for the research server." : snapshot.pending_interrupt ? "Your review is needed before the next step." : busy ? "A session action is in progress." : "Research advances through explicit review steps."}</p></div>
      <p className="rail-footnote">Sources first.<br />Human judgment throughout.</p>
    </aside>
    <main id="workspace-content" className="scout-content">
      <header className="workspace-heading"><div><p className="meta-label">Research / {active.number}</p><h1>{active.name}</h1><p>{active.description}</p></div><span role="status" className={`status-chip status-${connected ? snapshot.status : busy ? "running" : "error"}`}>{saved ? "Read-only" : !connected ? (busy ? "Connecting" : "Offline") : busy ? "Action in progress" : readable(snapshot.status)}</span></header>
      {notice ?? <p className="example-offer">No server, key or credit needed to look around: <a href="/examples">Open a finished example</a></p>}
      {!connected && busy ? <div className="checkpoint-banner" role="status"><span className="meta-label">Connecting</span><p>Starting a session with the research server. A sleeping server can take up to a minute to wake. You can type your topic meanwhile.</p></div> : null}
      {failure ? <div role="alert" className="error-banner workspace-error"><p>{failure}</p>{!live && onRetryConnection ? <button type="button" className="secondary-button" onClick={onRetryConnection} disabled={busy}>Retry connection</button> : null}</div> : null}
      {snapshot.pending_interrupt ? <div className="checkpoint-banner" role="status"><span className="meta-label">Review checkpoint</span><p>{snapshot.pending_interrupt.message}</p><button className="text-button" type="button" onClick={() => setActivePhase(snapshot.current_phase === "none" ? "discovery" : snapshot.current_phase)}>Go to current review</button></div> : null}
      <div className="workspace-session-line" hidden={!connected}><span>Checkpoint / <strong>{readable(snapshot.current_checkpoint)}</strong></span><span>{saved ? `Saved / ${savedOn}` : `Last update / ${new Date(snapshot.last_updated_at).toLocaleTimeString([], { hour: "2-digit", minute: "2-digit" })}`}</span></div>
      <section aria-label="Paper index" hidden={activePhase !== "discovery"}>{discovery}</section>
      <section aria-label="Evidence and methods" hidden={!connected || activePhase !== "analysis"}>{analysis}</section>
      <section aria-label="Survey manuscript" hidden={!connected || activePhase !== "survey"}>{survey}</section>
      <details className="stream-section" hidden={!live}><summary className="stream-section-header">Session activity / {streamEvents.length} recent events</summary>{streamEvents.length ? <div className="event-list">{streamEvents.map(event => <article className="event-card" key={`${event.id ?? "event"}-${event.occurred_at}`}><time className="event-meta">{new Date(event.occurred_at).toLocaleTimeString()}</time><div><strong className="event-type-label">{readable(event.event_type)}</strong><p>{event.message || "No message recorded."}</p></div></article>)}</div> : <p className="helper-copy">No events have been received for this session.</p>}</details>
    </main>
  </div>;
}
