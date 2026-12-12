import asyncio
import hashlib
import unittest

from services.analysis_source import prepare_analysis_source


class SourceCoverageTests(unittest.TestCase):
    def test_truncation_reports_actual_prompt_and_distinct_raw_source_hash(self):
        text, coverage = prepare_analysis_source(
            "  alpha\n beta gamma  ", "fetched_text", limit=10
        )
        self.assertEqual(text, "alpha beta")
        self.assertEqual(coverage["source_characters"], len("alpha beta gamma"))
        self.assertEqual(coverage["provided_characters"], len(text))
        self.assertTrue(coverage["truncated"])
        self.assertEqual(
            coverage["provided_sha256"], hashlib.sha256(text.encode()).hexdigest()
        )
        self.assertNotEqual(coverage["provided_sha256"], coverage["source_sha256"])

    def test_short_abstract_has_exact_input_coverage(self):
        text, coverage = prepare_analysis_source("Title. Abstract.", "title_abstract")
        self.assertEqual(text, "Title. Abstract.")
        self.assertFalse(coverage["truncated"])
        self.assertEqual(coverage["source_characters"], coverage["provided_characters"])

    def test_invalid_limits_and_kinds_fail(self):
        for limit in (0, -1, True, 0.5):
            with self.assertRaises(ValueError):
                prepare_analysis_source("text", "fetched_text", limit)
        with self.assertRaises(ValueError):
            prepare_analysis_source("text", "complete_verified_paper")

    def test_service_overrides_model_coverage_with_actual_input(self):
        from models.analysis import PaperAnalysis
        from models.papers import CuratedPaper
        from services.analysis_service import AnalysisService

        class NoFetch:
            async def fetch_paper(self, url):
                raise AssertionError("No source URL exists; do not fetch")

        class FakeRouter:
            async def generate_structured(self, **kwargs):
                return PaperAnalysis(paper_id="invented", core_claim="A fixture claim.")

        result = asyncio.run(
            AnalysisService(
                firecrawl_client=NoFetch(), llm_router=FakeRouter()
            ).analyze_paper(
                CuratedPaper(
                    paper_id="real", title="Fixture title", abstract="Fixture abstract"
                )
            )
        )
        self.assertEqual(result.paper_id, "real")
        self.assertEqual(result.source_coverage.source_kind, "title_abstract")
        self.assertEqual(
            result.model_dump()["source_coverage"]["source_kind"], "title_abstract"
        )

    def test_fetched_long_text_is_disclosed_as_a_capped_input(self):
        from models.analysis import PaperAnalysis
        from models.papers import CuratedPaper
        from services.analysis_service import AnalysisService

        class FakeFetch:
            async def fetch_paper(self, url):
                return {"markdown": "abstract introduction methods results " * 1000}

        class FakeRouter:
            async def generate_structured(self, **kwargs):
                self.prompt = kwargs["user_prompt"]
                return PaperAnalysis(paper_id="fixture")

        router = FakeRouter()
        result = asyncio.run(
            AnalysisService(
                firecrawl_client=FakeFetch(), llm_router=router
            ).analyze_paper(
                CuratedPaper(paper_id="fixture", arxiv_id="0000.0000", title="Fixture")
            )
        )
        self.assertTrue(result.source_coverage.truncated)
        self.assertEqual(result.source_coverage.source_kind, "fetched_text")
        self.assertLessEqual(result.source_coverage.provided_characters, 18000)
        self.assertGreater(
            result.source_coverage.source_characters,
            result.source_coverage.provided_characters,
        )

    def test_failed_fetch_falls_back_to_the_abstract(self):
        import httpx

        from models.analysis import PaperAnalysis
        from models.papers import CuratedPaper
        from services.analysis_service import AnalysisService

        class BrokenFetch:
            async def fetch_paper(self, url):
                raise httpx.ConnectError("unreachable")

        class FakeRouter:
            async def generate_structured(self, **kwargs):
                return PaperAnalysis(paper_id="fixture")

        service = AnalysisService(
            firecrawl_client=BrokenFetch(), llm_router=FakeRouter()
        )
        paper = CuratedPaper(paper_id="fixture", arxiv_id="0000.0000", title="Fixture")
        with self.assertLogs("services.analysis_service", "WARNING"):
            result = asyncio.run(service.analyze_paper(paper))
        self.assertEqual(result.source_coverage.source_kind, "title_abstract")

    def test_oversized_survey_inputs_are_rejected(self):
        from pydantic import ValidationError

        from models.survey import StartSurveyRequest, SurveyRevisionRequestItem

        with self.assertRaises(ValidationError):
            StartSurveyRequest(brief={"angle": "x" * 5000})
        with self.assertRaises(ValidationError):
            SurveyRevisionRequestItem(section_id="s", feedback="x" * 2001)


if __name__ == "__main__":
    unittest.main()
