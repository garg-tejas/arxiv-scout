import type { SessionSnapshot } from "../api/client";

/** The parts of the finished survey that still have open review issues. */
export function partsWithOpenIssues(snapshot: SessionSnapshot): string[] {
  const review = snapshot.final_survey_document?.framing_review;
  return [
    ...(review?.introduction_issues.length ? ["Introduction"] : []),
    ...snapshot.survey_sections.filter((section) => !section.accepted).map((section) => section.title),
    ...(review?.conclusion_issues.length ? ["Conclusion"] : []),
  ];
}
