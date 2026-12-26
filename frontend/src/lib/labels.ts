const LABELS: Record<string, string> = {
  waiting_for_input: "Waiting for your review",
  full_text: "Fetched text",
  abstract_only: "Title + abstract",
  shared_foundation: "Shares a foundation with",
  cited_by: "Is cited by",
  extends: "Extends",
  cites: "Cites",
  none: "None",
};

/** Turns an API value such as "survey_review" into words for the screen. */
export function readable(value: string): string {
  const words = value.replace(/_/g, " ");
  return LABELS[value] ?? words.charAt(0).toUpperCase() + words.slice(1);
}
