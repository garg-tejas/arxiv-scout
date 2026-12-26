import { useEffect, useRef, useState } from "react";

import {
  ApiError,
  approveSurvey,
  confirmTopic,
  createSession,
  getSession,
  getSurveyMarkdown,
  nudgeDiscovery,
  SessionSnapshot,
  startSurvey,
  startAnalysis,
  startPaper,
  startTopic,
  StreamEvent,
  updateApprovedPapers,
  reviseSurvey,
} from "./api/client";
import { SessionStream } from "./lib/sse";
import { AnalysisView } from "./views/analysis/AnalysisView";
import { DiscoveryView } from "./views/discovery/DiscoveryView";
import { SurveyView } from "./views/survey/SurveyView";
import { WorkspaceShell } from "./components/WorkspaceShell";
import { placeholderSnapshot } from "./lib/emptySnapshot";

const SESSION_STORAGE_KEY = "arxiv-scout-session-id";
const STREAM_ERROR = "Live updates are paused: the connection to the research server dropped. Reconnecting.";

async function openSession(): Promise<{ sessionId: string; snapshot: SessionSnapshot }> {
  const stored = window.localStorage.getItem(SESSION_STORAGE_KEY);
  if (stored) {
    try {
      return { sessionId: stored, snapshot: await getSession(stored) };
    } catch (error) {
      // An expired or unknown session starts a fresh one; other failures surface.
      if (!(error instanceof ApiError && error.status === 404)) throw error;
    }
  }
  const created = await createSession();
  window.localStorage.setItem(SESSION_STORAGE_KEY, created.session_id);
  return { sessionId: created.session_id, snapshot: await getSession(created.session_id) };
}

// Snapshots can arrive out of order (action response vs. stream refresh); keep the newest.
function newest(current: SessionSnapshot, next: SessionSnapshot): SessionSnapshot {
  if (current.session_id !== next.session_id) return next;
  return Date.parse(next.last_updated_at) >= Date.parse(current.last_updated_at) ? next : current;
}

export function App() {
  const [snapshot, setSnapshot] = useState<SessionSnapshot>(placeholderSnapshot);
  const [sessionId, setSessionId] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);
  const [errorMessage, setErrorMessage] = useState<string | null>(null);
  const [streamEvents, setStreamEvents] = useState<StreamEvent[]>([]);
  const [bootstrapAttempt, setBootstrapAttempt] = useState(0);
  const bootstrapPromise = useRef<Promise<{ sessionId: string; snapshot: SessionSnapshot }> | null>(null);

  useEffect(() => {
    let cancelled = false;

    async function bootstrapSession() {
      try {
        setBusy(true);
        setErrorMessage(null);
        // React StrictMode may subscribe twice; reuse one session-creation request.
        bootstrapPromise.current ??= openSession();
        const result = await bootstrapPromise.current;
        if (!cancelled) {
          setSessionId(result.sessionId);
          setSnapshot(result.snapshot);
        }
      } catch (error) {
        if (!cancelled) {
          setErrorMessage(error instanceof Error ? error.message : "Failed to bootstrap session.");
        }
      } finally {
        if (!cancelled) {
          setBusy(false);
        }
      }
    }

    void bootstrapSession();
    return () => {
      cancelled = true;
    };
  }, [bootstrapAttempt]);

  useEffect(() => {
    if (!sessionId) {
      return undefined;
    }

    const stream = new SessionStream();

    const handleStreamEvent = async (event: StreamEvent) => {
      setStreamEvents((current: StreamEvent[]) => [event, ...current].slice(0, 10));
      try {
        const nextSnapshot = await getSession(sessionId);
        setSnapshot((current) => newest(current, nextSnapshot));
      } catch (error) {
        setErrorMessage(error instanceof Error ? error.message : "Failed to refresh session snapshot.");
      }
    };
    const clearStreamError = () => setErrorMessage((current) => (current === STREAM_ERROR ? null : current));

    stream.connect(
      sessionId,
      (event) => {
        clearStreamError();
        return handleStreamEvent(event);
      },
      () => setErrorMessage(STREAM_ERROR),
      clearStreamError,
    );

    return () => {
      stream.disconnect();
    };
  }, [sessionId]);

  async function runSessionAction(action: () => Promise<SessionSnapshot>) {
    try {
      setBusy(true);
      setErrorMessage(null);
      const nextSnapshot = await action();
      setSnapshot((current) => newest(current, nextSnapshot));
    } catch (error) {
      setErrorMessage(error instanceof Error ? error.message : "Request failed.");
      if (sessionId) {
        // A failed step still changes server state (it returns to its checkpoint).
        void getSession(sessionId)
          .then((latest) => setSnapshot((current) => newest(current, latest)))
          .catch(() => undefined);
      }
    } finally {
      setBusy(false);
    }
  }

  return <WorkspaceShell
    snapshot={snapshot}
    sessionId={sessionId}
    busy={busy}
    errorMessage={errorMessage}
    streamEvents={streamEvents}
    onRetryConnection={() => { bootstrapPromise.current = null; setBootstrapAttempt(attempt => attempt + 1); }}
    discovery={<DiscoveryView
            snapshot={snapshot}
            connected={sessionId !== null}
            busy={busy || !sessionId}
            onStartTopic={async (topic) => {
              if (!sessionId) return;
              await runSessionAction(() => startTopic(sessionId, topic));
            }}
            onStartPaper={async (paper) => {
              if (!sessionId) return;
              await runSessionAction(() => startPaper(sessionId, paper));
            }}
            onConfirmTopic={async () => {
              if (!sessionId) return;
              await runSessionAction(() => confirmTopic(sessionId));
            }}
            onUpdateApprovedPapers={async (paperIds) => {
              if (!sessionId) return;
              await runSessionAction(() => updateApprovedPapers(sessionId, paperIds));
            }}
            onNudgeDiscovery={async (text) => {
              if (!sessionId) return;
              await runSessionAction(() => nudgeDiscovery(sessionId, text));
            }}
          />}
    analysis={<AnalysisView
            snapshot={snapshot}
            busy={busy || !sessionId}
            onStartAnalysis={async (paperIds) => {
              if (!sessionId) return;
              await runSessionAction(() => startAnalysis(sessionId, paperIds));
            }}
          />}
    survey={<SurveyView
            snapshot={snapshot}
            busy={busy || !sessionId}
            onStartSurvey={async (payload) => {
              if (!sessionId) return;
              await runSessionAction(() => startSurvey(sessionId, payload));
            }}
            onReviseSurvey={async (revisions) => {
              if (!sessionId) return;
              await runSessionAction(() => reviseSurvey(sessionId, revisions));
            }}
            onApproveSurvey={async () => {
              if (!sessionId) return;
              await runSessionAction(() => approveSurvey(sessionId));
            }}
            onDownloadMarkdown={async () => {
              if (!sessionId) return;
              try {
                setBusy(true);
                setErrorMessage(null);
                const markdown = await getSurveyMarkdown(sessionId);
                const blob = new Blob([markdown], { type: "text/markdown;charset=utf-8" });
                const url = URL.createObjectURL(blob);
                const anchor = document.createElement("a");
                anchor.href = url;
                anchor.download = "arxiv-literature-scout-survey.md";
                document.body.appendChild(anchor);
                anchor.click();
                anchor.remove();
                window.setTimeout(() => URL.revokeObjectURL(url), 1000);
              } catch (error) {
                setErrorMessage(error instanceof Error ? error.message : "Markdown download failed.");
              } finally {
                setBusy(false);
              }
            }}
          />}
  />;
}
