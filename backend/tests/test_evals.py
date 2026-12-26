import unittest

from evals.arxiv_html import to_text
from evals.discovery_recall import score
from evals.source_coverage import compare, coverage
from evals.survey_report import report
from models.analysis import EvidenceQuote, PaperAnalysis
from models.session import SessionSnapshot
from models.survey import SurveySection
from services.analysis_source import normalize_source


class SourceCoverageEvalTests(unittest.TestCase):
    PAPER = "\n".join(
        [
            "# Title",
            "## Introduction",
            "a " * 500,
            "## Model",
            "b " * 5000,
            "## Results",
            "c " * 5000,
            "## Conclusion",
            "d " * 500,
        ]
    )

    def test_shares_are_measured_from_the_text_actually_provided(self):
        whole = coverage(self.PAPER, normalize_source(self.PAPER))
        self.assertEqual(set(whole.values()), {1.0})
        self.assertEqual(coverage(self.PAPER, "")["closing"], 0)

    def test_head_cut_misses_the_conclusion_and_the_budget_keeps_it(self):
        result = compare(
            {"p": self.PAPER, "short": "# T\n## A\nx\n## B\ny"}, limit=8000
        )
        self.assertEqual(result["papers_over_limit"], 1)
        closing = result["by_section_kind"]["closing"]
        self.assertEqual(closing["head_papers_with_any"], 0)
        self.assertEqual(closing["budget_mean_share"], 1.0)

    def test_html_becomes_headed_text_without_maths_or_navigation(self):
        html = (
            "<nav>menu</nav><article><h2>1 Intro</h2><p>Loss <math>x^2</math> is\n low."
            "</p></article><p>footer</p>"
        )
        self.assertEqual(to_text(html), "## 1 Intro\nLoss is low.")


class SurveyReportTests(unittest.TestCase):
    def test_report_counts_traceable_sentences_and_rejected_quotes(self):
        snapshot = SessionSnapshot(
            session_id="s",
            paper_analyses=[
                PaperAnalysis(
                    paper_id="p",
                    datasets=["Cora"],
                    ungrounded_terms=["ImageNet"],
                    evidence=[EvidenceQuote(supports="s", quote="q")],
                    rejected_quotes=3,
                )
            ],
            survey_sections=[
                SurveySection(
                    section_id="a",
                    title="A",
                    content_markdown="## A\n\nOne claim [P1]. An uncited claim.",
                    accepted=True,
                )
            ],
        )
        result = report(snapshot)
        self.assertEqual(result["quotes_found_in_source_share"], 0.25)
        self.assertEqual(result["terms_found_in_source_share"], 0.5)
        self.assertEqual(result["sentences_with_citation_share"], 0.5)
        self.assertEqual(result["sections_accepted"], 1)
        self.assertIsNone(result["introduction_and_conclusion_open_issues"])


class RecallTests(unittest.TestCase):
    def test_score_counts_overlap(self):
        result = score(["a", "b"], ["b", "c", "d", "e"])
        self.assertEqual((result["precision"], result["recall"]), (0.5, 0.25))
        self.assertIsNone(score([], [])["precision"])
