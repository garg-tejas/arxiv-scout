import { useEffect, useState } from "react";

import { EXAMPLES, loadExample, SavedExample } from "./examples";
import { WorkspaceShell } from "./components/WorkspaceShell";
import { AnalysisView } from "./views/analysis/AnalysisView";
import { DiscoveryView } from "./views/discovery/DiscoveryView";
import { SurveyView } from "./views/survey/SurveyView";

// Every action that would call the server is disabled; this is never reached.
const unavailable = async () => {};

function downloadMarkdown(markdown: string, name: string) {
  const url = URL.createObjectURL(new Blob([markdown], { type: "text/markdown;charset=utf-8" }));
  const anchor = document.createElement("a");
  anchor.href = url;
  anchor.download = `${name}-survey.md`;
  document.body.appendChild(anchor);
  anchor.click();
  anchor.remove();
  window.setTimeout(() => URL.revokeObjectURL(url), 1000);
}

/** A finished session bundled with the frontend, shown read-only without a server. */
export function ExampleApp({ slug }: { slug: string }) {
  const current = EXAMPLES.find((example) => example.slug === slug) ?? EXAMPLES[0];
  const [example, setExample] = useState<SavedExample | null>(null);
  const [failed, setFailed] = useState(false);

  useEffect(() => {
    loadExample(current.slug).then(setExample, () => setFailed(true));
  }, [current.slug]);

  if (!example) {
    return <p className="example-loading" role="status">{failed ? "The saved example could not be loaded. Reload the page to try again." : "Loading the saved example…"}</p>;
  }

  const { snapshot, cuts, generatedOn } = example;
  const sections = snapshot.survey_sections;
  const unaccepted = sections.filter((section) => !section.accepted).length;

  const notice = <div className="checkpoint-banner example-notice">
    <span className="meta-label">Saved example / read-only</span>
    <p>A session generated on {generatedOn} and stored with this page. Nothing here contacts the server or a model. The top-ranked papers were approved automatically.</p>
    <p><strong>{unaccepted} of {sections.length} survey sections did not pass automated review.</strong> Their open issues are listed under Survey manuscript and marked in the downloaded Markdown.{snapshot.final_survey_document?.framing_review ? null : " The introduction and conclusion were not reviewed."}</p>
    {cuts.length > 0 && <details className="source-citations">
      <summary>Statements removed by a script after review / {cuts.length}</summary>
      <p>Review verdicts were not rerun, so an open issue may quote a sentence listed here.</p>
      <ul>{cuts.map((cut) => <li key={cut.removed}><q>{cut.removed}</q><br />Reason: {cut.why}</li>)}</ul>
    </details>}
    <nav className="example-links" aria-label="Saved examples">
      {EXAMPLES.map((other) => <a key={other.slug} href={`/examples/${other.slug}`} aria-current={other === current ? "page" : undefined}>{other.name}</a>)}
      <a href="/">Back to the live workspace</a>
    </nav>
  </div>;

  return <WorkspaceShell
    snapshot={snapshot}
    sessionId={null}
    savedOn={generatedOn}
    notice={notice}
    busy={false}
    errorMessage={null}
    streamEvents={[]}
    discovery={<DiscoveryView
      snapshot={snapshot}
      connected
      busy
      onStartTopic={unavailable}
      onStartPaper={unavailable}
      onConfirmTopic={unavailable}
      onUpdateApprovedPapers={unavailable}
      onNudgeDiscovery={unavailable}
    />}
    analysis={<AnalysisView snapshot={snapshot} busy onStartAnalysis={unavailable} />}
    survey={<SurveyView
      snapshot={snapshot}
      busy
      canDownload
      onStartSurvey={unavailable}
      onReviseSurvey={unavailable}
      onApproveSurvey={unavailable}
      onDownloadMarkdown={async () => downloadMarkdown(snapshot.final_survey_document?.markdown ?? "", current.slug)}
    />}
  />;
}
