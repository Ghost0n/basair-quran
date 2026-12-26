import { describe, expect, it } from "vitest";

import type { ResearchAgentResponse } from "@q-basair/shared";

import { answerAsText, APP_ANSWER_LABEL } from "./message-text";

const response = {
  answer: "تذكر الآية الصبر.",
  ayahs: [{ text: "يَٰٓأَيُّهَا ٱلَّذِينَ ءَامَنُواْ ٱسۡتَعِينُواْ بِٱلصَّبۡرِ", surah: "البقرة", ayah: 153 }],
} as unknown as ResearchAgentResponse;

describe("answerAsText", () => {
  it("keeps the answer, then the quoted ayahs, then who wrote the answer", () => {
    const text = answerAsText(response, "", (ayah) => `${ayah.surah} ${ayah.ayah}`, APP_ANSWER_LABEL);
    expect(text.split("\n\n")).toEqual([
      "تذكر الآية الصبر.",
      "﴿يَٰٓأَيُّهَا ٱلَّذِينَ ءَامَنُواْ ٱسۡتَعِينُواْ بِٱلصَّبۡرِ﴾ [البقرة 153]",
      `— ${APP_ANSWER_LABEL}`,
    ]);
  });

  it("adds no attribution to an empty answer", () => {
    expect(answerAsText(undefined, "", () => "", APP_ANSWER_LABEL)).toBe("");
  });
});
