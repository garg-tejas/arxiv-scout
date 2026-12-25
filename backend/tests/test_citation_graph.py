import unittest

from models.analysis import PaperAnalysis
from models.enums import CitationEdgeType, EvidenceLevel
from models.papers import CuratedPaper
from services.artifact_service import ArtifactService
from services.citation_graph_service import assemble_graph, has_method_overlap
from services.survey_service import _edge_payload


def paper(paper_id: str, year: int) -> CuratedPaper:
    return CuratedPaper(paper_id=paper_id, title=f"Title {paper_id}", year=year)


def analysis(paper_id: str, *, datasets=(), methodology=()) -> PaperAnalysis:
    return PaperAnalysis(
        paper_id=paper_id, datasets=list(datasets), methodology=list(methodology)
    )


def ref(paper_id: str, citations: int = 1) -> dict:
    return {
        "paperId": paper_id,
        "title": f"Context {paper_id}",
        "citationCount": citations,
    }


def edges(graph, relation):
    return {
        (e.source, e.target, e.evidence_level)
        for e in graph.edges
        if e.relation == relation
    }


class DirectExtensionTests(unittest.TestCase):
    def build(self, *, newer_cites_older=True, **analyses):
        newer, older = paper("new", 2022), paper("old", 2020)
        contexts = {
            "new": {"references": [ref("old")] if newer_cites_older else []},
            "old": {"references": [] if newer_cites_older else [ref("new")]},
        }
        return assemble_graph(
            [newer, older],
            [
                analyses.get("new", analysis("new")),
                analyses.get("old", analysis("old")),
            ],
            contexts,
        )

    def test_citer_extends_cited_when_they_share_a_dataset(self):
        graph = self.build(
            new=analysis("new", datasets=["Cora"]),
            old=analysis("old", datasets=["cora"]),
        )
        self.assertEqual(
            edges(graph, CitationEdgeType.EXTENDS),
            {("new", "old", EvidenceLevel.DIRECT)},
        )
        self.assertEqual(
            edges(graph, CitationEdgeType.CITES), {("new", "old", EvidenceLevel.DIRECT)}
        )

    def test_a_citation_listed_only_by_the_cited_paper_still_extends(self):
        cora = {"datasets": ["cora"]}
        graph = assemble_graph(
            [paper("new", 2022), paper("old", 2020)],
            [analysis("new", **cora), analysis("old", **cora)],
            {"new": {}, "old": {"citations": [ref("new")]}},
        )
        self.assertEqual(
            edges(graph, CitationEdgeType.EXTENDS),
            {("new", "old", EvidenceLevel.DIRECT)},
        )

    def test_unrelated_papers_that_cite_each_other_do_not_extend(self):
        graph = self.build(
            new=analysis("new", datasets=["a"], methodology=["graph attention"]),
            old=analysis("old", datasets=["b"], methodology=["image segmentation"]),
        )
        self.assertEqual(edges(graph, CitationEdgeType.EXTENDS), set())

    def test_an_older_paper_never_extends_a_newer_one(self):
        graph = self.build(
            newer_cites_older=False,
            new=analysis("new", datasets=["cora"]),
            old=analysis("old", datasets=["cora"]),
        )
        self.assertEqual(edges(graph, CitationEdgeType.EXTENDS), set())

    def test_three_shared_method_terms_count_as_overlap_but_one_does_not(self):
        first = analysis("a", methodology=["Sparse attention over graph neighborhoods"])
        close = analysis("b", methodology=["sparse graph attention with neighborhoods"])
        far = analysis("c", methodology=["graph pooling"])
        self.assertTrue(has_method_overlap(first, close))
        self.assertFalse(has_method_overlap(first, far))
        self.assertFalse(has_method_overlap(first, None))


class ModelTypeTests(unittest.TestCase):
    def test_plural_and_singular_names_are_recognized(self):
        for text, expected in (
            ("We fine-tune LLMs", "large language model"),
            ("large language models", "large language model"),
            ("Stacked Transformers", "transformer"),
            ("GNNs", "graph neural network"),
            ("a linear probe", None),
        ):
            found = ArtifactService._infer_model_type(analysis("x", methodology=[text]))
            self.assertEqual(found, expected, text)


class InferredExtensionTests(unittest.TestCase):
    def test_bridge_through_a_context_paper_points_from_citer_to_cited(self):
        newer, older = paper("new", 2023), paper("old", 2020)
        contexts = {
            "new": {"references": [ref("bridge", citations=50)]},
            "old": {"citations": [ref("bridge", citations=50)]},
        }
        graph = assemble_graph(
            [newer, older],
            [
                analysis("new", datasets=["cora"]),
                analysis("old", datasets=["cora"]),
            ],
            contexts,
        )
        self.assertEqual(
            edges(graph, CitationEdgeType.EXTENDS),
            {("new", "old", EvidenceLevel.INFERRED)},
        )
        self.assertEqual([n.node_id for n in graph.context_nodes], ["bridge"])
        self.assertTrue(graph.lineage_paths)

    def test_context_paper_shared_by_two_seeds_becomes_a_shared_foundation(self):
        seeds = [paper("a", 2021), paper("b", 2022)]
        contexts = {
            "a": {"references": [ref("base")]},
            "b": {"references": [ref("base")]},
        }
        graph = assemble_graph(seeds, [analysis("a"), analysis("b")], contexts)
        self.assertEqual(
            edges(graph, CitationEdgeType.SHARED_FOUNDATION),
            {("a", "b", EvidenceLevel.INFERRED)},
        )

    def test_low_signal_single_seed_context_is_dropped(self):
        graph = assemble_graph(
            [paper("a", 2021)],
            [analysis("a")],
            {"a": {"references": [ref("minor", citations=2)]}},
        )
        self.assertEqual(graph.context_nodes, [])

    def test_clustering_prompt_gets_edges_between_seeds_only(self):
        seeds = [paper(f"s{i}", 2022) for i in range(8)]
        shared = [ref(f"c{i}") for i in range(40)]
        graph = assemble_graph(
            seeds,
            [analysis(s.paper_id) for s in seeds],
            {s.paper_id: {"references": shared} for s in seeds},
        )
        self.assertGreater(len(graph.edges), 300)
        self.assertEqual(len(_edge_payload(graph)), 28)

    def test_summary_does_not_claim_more_than_the_edges_show(self):
        a, b = paper("a", 2022), paper("b", 2022)
        graph = assemble_graph(
            [a, b],
            [analysis("a", datasets=["cora"]), analysis("b", datasets=["cora"])],
            {"a": {"references": [ref("b"), ref("famous", citations=900)]}},
        )
        self.assertIn("Title a cites Title b", graph.narrative_summary)
        self.assertNotIn("builds on", graph.narrative_summary)
        self.assertIn("famous", graph.narrative_summary)
        self.assertNotIn("multiple", graph.narrative_summary)

    def test_summary_names_the_papers_that_connect_several_seeds(self):
        graph = assemble_graph(
            [paper("a", 2022), paper("b", 2022)],
            [analysis("a"), analysis("b")],
            {
                "a": {"references": [ref("famous", citations=900), ref("shared")]},
                "b": {"references": [ref("shared")]},
            },
        )
        self.assertIn("connect multiple approved papers", graph.narrative_summary)
        self.assertNotIn("famous", graph.narrative_summary)

    def test_missing_context_for_a_seed_still_builds_a_graph(self):
        graph = assemble_graph(
            [paper("a", 2021), paper("b", 2022)],
            [analysis("a"), analysis("b")],
            {"a": {}, "b": {}},
        )
        self.assertEqual(len(graph.seed_nodes), 2)
        self.assertEqual(graph.edges, [])
        self.assertIn("No strong citation lineage", graph.narrative_summary)


if __name__ == "__main__":
    unittest.main()
