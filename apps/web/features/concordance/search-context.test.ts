import { describe, expect, it, vi } from "vitest";

import type { LegacySearchResponse, ResearchAgentResponse, SearchVerse } from "@q-basair/shared";

import {
  contextSurahCounts,
  contextTermCounts,
  decodeSearchContext,
  encodeSearchContext,
  filterContextVerses,
  loadContextVerses,
  MAX_CONTEXT_QUESTION,
  MAX_CONTEXT_TERMS,
  mergeContextVerses,
  searchContextFromAnswer,
  visibleHighlights,
  type SearchContext,
} from "./search-context";

const verse = (id: number, surah: number, highlights: number[] = [], globalIndex = id): SearchVerse => ({
  ayah_id: id,
  mushaf_id: 1,
  surah: `سورة ${surah}`,
  surah_id: surah,
  ayah: id,
  text: `ayah ${id}`,
  global_index: globalIndex,
  highlights,
});

const answer = (overrides: Partial<ResearchAgentResponse> = {}): ResearchAgentResponse => ({
  status: "answered",
  mode: "strict",
  answer: "…",
  related_terms: [],
  searches: [
    { mode: "root", query: "صبر", result_count: 93 },
    { mode: "root", query: "بلو", result_count: 35 },
  ],
  ayahs: [{ ...verse(155, 2), matched_terms: ["صبر"] }],
  ...overrides,
});

const legacy = (verses: SearchVerse[]): LegacySearchResponse => ({
  found: verses.length > 0,
  results: verses.length
    ? [{ root: "x", total_occurrences: verses.length, total_verses: verses.length, verses, search_type: "root" }]
    : [],
});

describe("search context from a research answer", () => {
  it("keeps the searches that found ayahs, once each, with the cited ayahs and the mushaf", () => {
    const context = searchContextFromAnswer(
      "  كيف يتحدث القرآن\nعن الصبر؟ ",
      answer({
        searches: [
          { mode: "root", query: "صبر", result_count: 93 },
          { mode: "exact", query: "الصابرين", result_count: 0 },
          { mode: "root", query: " صبر ", result_count: 93 },
          { mode: "exact", query: "", result_count: 4 },
          { mode: "root", query: "بلو", result_count: 35 },
        ],
        ayahs: [
          { ...verse(155, 2), mushaf_id: 3, matched_terms: [] },
          { ...verse(186, 3), mushaf_id: 3, matched_terms: [] },
        ],
      }),
    );
    expect(context).toEqual({
      question: "كيف يتحدث القرآن عن الصبر؟",
      terms: [
        { mode: "root", query: "صبر" },
        { mode: "root", query: "بلو" },
      ],
      kept: [155, 186],
      mushaf: 3,
    });
  });

  it("is null when no search found an ayah (nothing to list)", () => {
    expect(searchContextFromAnswer("?", answer({ searches: [{ mode: "root", query: "صبر", result_count: 0 }] }))).toBeNull();
    expect(searchContextFromAnswer("?", answer({ searches: [] }))).toBeNull();
  });

  it("caps the terms and shortens a long question", () => {
    const searches = Array.from({ length: 20 }, (_, i) => ({ mode: "exact" as const, query: `لفظ${i}`, result_count: 1 }));
    const context = searchContextFromAnswer("س".repeat(1000), answer({ searches }));
    expect(context?.terms).toHaveLength(MAX_CONTEXT_TERMS);
    expect(context?.question.length).toBe(MAX_CONTEXT_QUESTION);
    expect(context?.question.endsWith("…")).toBe(true);
  });
});

describe("search context in the URL", () => {
  const context: SearchContext = {
    question: "كيف يتحدث القرآن عن الصبر عند الابتلاء؟",
    terms: [
      { mode: "root", query: "صبر" },
      { mode: "exact", query: "الصابرين" },
    ],
    kept: [155, 186],
    mushaf: 1,
  };

  it("round-trips, URL-safe", () => {
    const raw = encodeSearchContext(context);
    expect(raw).toMatch(/^[A-Za-z0-9_-]+$/);
    expect(decodeSearchContext(raw)).toEqual(context);
    expect(decodeSearchContext(new URLSearchParams(`ctx=${raw}`).get("ctx"))).toEqual(context);
  });

  it("rejects what is not a context", () => {
    expect(decodeSearchContext(null)).toBeNull();
    expect(decodeSearchContext("")).toBeNull();
    expect(decodeSearchContext("not base64 !")).toBeNull();
    const encode = (value: unknown) => Buffer.from(JSON.stringify(value), "utf8").toString("base64url");
    expect(decodeSearchContext(encode({ v: 2, t: [["root", "صبر"]] }))).toBeNull();
    expect(decodeSearchContext(encode({ v: 1, t: [] }))).toBeNull();
    expect(decodeSearchContext(encode({ v: 1, t: [["tafssir", "x"]] }))).toBeNull();
    expect(decodeSearchContext(encode({ v: 1, t: [["root", 3]] }))).toBeNull();
  });

  it("drops bad cited ids and an out-of-range mushaf", () => {
    const raw = encodeSearchContext({ ...context, kept: [1, -2, 3.5, 4] as number[], mushaf: 500 });
    expect(decodeSearchContext(raw)).toMatchObject({ kept: [1, 4], mushaf: 1 });
  });
});

describe("merging the terms' verses", () => {
  it("lists each ayah once, in mushaf order, with every term that found it and its words per term", () => {
    const merged = mergeContextVerses([
      [verse(30, 3, [2]), verse(10, 2, [5])],
      [verse(10, 2, [1, 5]), verse(20, 2, [7])],
      [verse(10, 2, [9])],
    ]);
    expect(merged.map((v) => v.ayah_id)).toEqual([10, 20, 30]);
    expect(merged[0].terms).toEqual([0, 1, 2]);
    expect(merged[0].highlights).toEqual([1, 5, 9]);
    expect(merged[0].termHighlights).toEqual({ 0: [5], 1: [1, 5], 2: [9] });
    expect(merged[1].terms).toEqual([1]);
  });

  it("joins two roots of one term", () => {
    const merged = mergeContextVerses([[verse(1, 1, [2]), verse(1, 1, [4])]]);
    expect(merged).toHaveLength(1);
    expect(merged[0].termHighlights[0]).toEqual([2, 4]);
  });

  it("highlights only the words of the terms shown", () => {
    const [entry] = mergeContextVerses([[verse(1, 1, [2])], [verse(1, 1, [6])]]);
    expect(visibleHighlights(entry, new Set([0, 1]))).toEqual([2, 6]);
    expect(visibleHighlights(entry, new Set([1]))).toEqual([6]);
  });

  it("filters by term, by the answer's ayahs and by surah, and counts per surah and per term", () => {
    const merged = mergeContextVerses([
      [verse(1, 2), verse(2, 2), verse(3, 5)],
      [verse(3, 5), verse(4, 7)],
    ]);
    const kept = new Set([2]);
    const all = new Set([0, 1]);
    expect(filterContextVerses(merged, { enabled: all, onlyNew: false, kept, surah: null }).map((v) => v.ayah_id)).toEqual([1, 2, 3, 4]);
    expect(filterContextVerses(merged, { enabled: new Set([1]), onlyNew: false, kept, surah: null }).map((v) => v.ayah_id)).toEqual([3, 4]);
    expect(filterContextVerses(merged, { enabled: all, onlyNew: true, kept, surah: null }).map((v) => v.ayah_id)).toEqual([1, 3, 4]);
    expect(filterContextVerses(merged, { enabled: all, onlyNew: false, kept, surah: 2 }).map((v) => v.ayah_id)).toEqual([1, 2]);
    const spread = contextSurahCounts(merged);
    expect(spread).toHaveLength(114);
    expect([spread[1], spread[4], spread[6]]).toEqual([2, 1, 1]);
    expect(contextTermCounts(merged, 2)).toEqual([3, 2]);
  });
});

describe("loading a context", () => {
  const context: SearchContext = {
    question: "?",
    terms: [
      { mode: "root", query: "صبر" },
      { mode: "exact", query: "الصابرين" },
    ],
    kept: [],
    mushaf: 2,
  };

  it("runs every term's unpaginated Quran search in the context's mushaf", async () => {
    const searchAll = vi.fn(async (query: string) => legacy(query === "صبر" ? [verse(1, 1, [1]), verse(2, 1)] : [verse(2, 1, [3])]));
    const loaded = await loadContextVerses(searchAll, context);
    expect(searchAll.mock.calls).toEqual([
      ["صبر", "root", 2],
      ["الصابرين", "exact", 2],
    ]);
    expect(loaded.failed).toEqual([]);
    expect(loaded.verses.map((v) => [v.ayah_id, v.terms])).toEqual([
      [1, [0]],
      [2, [0, 1]],
    ]);
  });

  it("lists what it can when one search fails, and fails only when all do", async () => {
    const partial = await loadContextVerses(async (query) => {
      if (query === "صبر") throw new Error("down");
      return legacy([verse(5, 2)]);
    }, context);
    expect(partial.failed).toEqual([0]);
    expect(partial.verses.map((v) => v.ayah_id)).toEqual([5]);
    await expect(loadContextVerses(async () => Promise.reject(new Error("down")), context)).rejects.toThrow();
  });

  it("treats a search with no result as an empty list, not a failure", async () => {
    const loaded = await loadContextVerses(async () => legacy([]), context);
    expect(loaded).toEqual({ verses: [], failed: [] });
  });
});
