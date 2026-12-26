import type { SessionSnapshot } from "../api/client";

export interface SavedExample {
  snapshot: SessionSnapshot;
  generatedOn: string;
  /** Statements a script removed from the survey after it was reviewed. */
  cuts: { removed: string; why: string }[];
}

// Loaded on demand, so the live app does not download them.
export const EXAMPLES = [
  { slug: "speculative-decoding", name: "Speculative decoding", load: () => import("./speculative-decoding.json") },
  { slug: "dpo-alignment", name: "DPO vs. RLHF", load: () => import("./dpo-alignment.json") },
  { slug: "lora-finetuning", name: "LoRA fine-tuning", load: () => import("./lora-finetuning.json") },
];

export async function loadExample(slug: string): Promise<SavedExample> {
  const entry = EXAMPLES.find((example) => example.slug === slug) ?? EXAMPLES[0];
  const saved = (await entry.load()).default as unknown as SavedExample;
  const { snapshot } = saved;
  const document = snapshot.final_survey_document;
  return {
    ...saved,
    snapshot: {
      ...snapshot,
      final_survey_document: document && { ...document, sections: snapshot.survey_sections },
    },
  };
}
