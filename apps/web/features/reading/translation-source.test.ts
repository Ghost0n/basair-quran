import { describe, expect, it } from "vitest";

import { translationSourceText } from "./translation-source";

describe("translationSourceText", () => {
  it("names QuranEnc.com and the published version", () => {
    expect(translationSourceText({ source: "quranenc", version: "1.1.2" })).toBe("المصدر: QuranEnc.com · الإصدار 1.1.2");
  });

  it("leaves out what it does not know", () => {
    expect(translationSourceText({ source: "tanzil", version: "" })).toBe("المصدر: Tanzil.net");
    expect(translationSourceText({})).toBe("");
  });
});
