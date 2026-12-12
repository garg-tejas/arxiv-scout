"""Print Mermaid diagrams of the analysis and survey LangGraph pipelines."""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from graph.analysis import AnalysisPipeline  # noqa: E402
from graph.survey import SurveyPipeline  # noqa: E402


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--graph", choices=("all", "analysis", "survey"), default="all")
    args = parser.parse_args()

    # Compiling a graph does not call its services, so none are needed here.
    pipelines = {
        "analysis": AnalysisPipeline(
            analysis_service=None,
            citation_graph_service=None,
            artifact_service=None,
            stream_service=None,
        ),
        "survey": SurveyPipeline(survey_service=None, stream_service=None),
    }
    for name, pipeline in pipelines.items():
        if args.graph in ("all", name):
            print(f"## {name}\n\n```mermaid")
            print(pipeline.graph.get_graph().draw_mermaid().rstrip())
            print("```\n")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
