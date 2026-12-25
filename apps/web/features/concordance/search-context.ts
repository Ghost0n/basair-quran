import type { LegacySearchResponse, ResearchAgentResponse, SearchMode, SearchVerse } from "@q-basair/shared";

/**
 * «سياق البحث»: a research answer's own Quran searches, opened on the search
 * page. Every ayah those searches find in the whole Quran is listed — the same
 * deterministic Quran search run again (`/api/search`, unpaginated), no model
 * involved. It lists the ayahs holding the answer's terms, not every ayah on
 * the topic.
 *
 * The context travels in the URL (`/?mode=search&ctx=…`) so the page survives
 * a reload, the reader's back and a shared link.
 */

export type SearchContextTerm = { mode: SearchMode; query: string };

export type SearchContext = {
  /** The question asked in the research chat (shortened), for the page heading. */
  question: string;
  /** The answer's searches that found ayahs, in the answer's order. */
  terms: SearchContextTerm[];
  /** The ayahs the answer rests on (marked «في الجواب» in the list). */
  kept: number[];
  mushaf: number;
};

/** One ayah of the list: which terms found it, and the words each one matched. */
export type ContextVerse = SearchVerse & {
  /** Indexes into `SearchContext.terms`, ascending. */
  terms: number[];
  /** The matched word positions, per term index. */
  termHighlights: Record<number, number[]>;
};

export const MAX_CONTEXT_TERMS = 12;
export const MAX_CONTEXT_KEPT = 20;
export const MAX_CONTEXT_QUESTION = 280;
const MAX_TERM_QUERY = 100;
const VERSION = 1;

/**
 * The context of one research answer, or null when it ran no search that
 * found an ayah (nothing to list). Searches repeated by the answer count once.
 */
export function searchContextFromAnswer(question: string, response: ResearchAgentResponse): SearchContext | null {
  const seen = new Set<string>();
  const terms: SearchContextTerm[] = [];
  for (const search of response.searches ?? []) {
    const query = search.query?.trim() ?? "";
    if (!query || !(search.result_count > 0) || query.length > MAX_TERM_QUERY) continue;
    if (search.mode !== "root" && search.mode !== "exact") continue;
    const key = `${search.mode}:${query}`;
    if (seen.has(key)) continue;
    seen.add(key);
    terms.push({ mode: search.mode, query });
    if (terms.length >= MAX_CONTEXT_TERMS) break;
  }
  if (!terms.length) return null;
  return {
    question: shortenQuestion(question),
    terms,
    kept: (response.ayahs ?? []).map((ayah) => ayah.ayah_id).filter((id) => Number.isInteger(id) && id > 0).slice(0, MAX_CONTEXT_KEPT),
    mushaf: response.ayahs?.[0]?.mushaf_id || 1,
  };
}

function shortenQuestion(question: string): string {
  const flat = question.replace(/\s+/g, " ").trim();
  return flat.length > MAX_CONTEXT_QUESTION ? `${flat.slice(0, MAX_CONTEXT_QUESTION - 1).trimEnd()}…` : flat;
}

/** The `ctx` URL value: base64url of a small versioned JSON. */
export function encodeSearchContext(context: SearchContext): string {
  const json = JSON.stringify({
    v: VERSION,
    q: context.question,
    t: context.terms.map((term) => [term.mode, term.query]),
    k: context.kept,
    m: context.mushaf,
  });
  const bytes = new TextEncoder().encode(json);
  let binary = "";
  for (const byte of bytes) binary += String.fromCharCode(byte);
  return btoa(binary).replace(/\+/g, "-").replace(/\//g, "_").replace(/=+$/, "");
}

/** The context in a `ctx` URL value, or null when it is missing or not one (a hand-edited link). */
export function decodeSearchContext(raw: string | null | undefined): SearchContext | null {
  if (!raw || raw.length > 8000) return null;
  try {
    const base64 = raw.replace(/-/g, "+").replace(/_/g, "/");
    const binary = atob(base64 + "=".repeat((4 - (base64.length % 4)) % 4));
    const bytes = Uint8Array.from(binary, (char) => char.charCodeAt(0));
    const data = JSON.parse(new TextDecoder("utf-8", { fatal: true }).decode(bytes)) as Record<string, unknown>;
    if (data?.v !== VERSION || !Array.isArray(data.t)) return null;
    const terms: SearchContextTerm[] = [];
    for (const entry of data.t.slice(0, MAX_CONTEXT_TERMS)) {
      if (!Array.isArray(entry)) return null;
      const [mode, query] = entry;
      if ((mode !== "root" && mode !== "exact") || typeof query !== "string") return null;
      const trimmed = query.trim();
      if (!trimmed || trimmed.length > MAX_TERM_QUERY) return null;
      terms.push({ mode, query: trimmed });
    }
    if (!terms.length) return null;
    const kept = Array.isArray(data.k)
      ? data.k.filter((id): id is number => Number.isInteger(id) && (id as number) > 0).slice(0, MAX_CONTEXT_KEPT)
      : [];
    const mushaf = Number.isInteger(data.m) && (data.m as number) >= 1 && (data.m as number) <= 99 ? (data.m as number) : 1;
    const question = typeof data.q === "string" ? shortenQuestion(data.q) : "";
    return { question, terms, kept, mushaf };
  } catch {
    return null;
  }
}

/**
 * One list from each term's verses: an ayah found by several terms (or by
 * several roots of one term) appears once, with every term that found it and
 * all their matched words; ordered as in the mushaf.
 */
export function mergeContextVerses(perTerm: readonly (readonly SearchVerse[])[]): ContextVerse[] {
  const byAyah = new Map<number, ContextVerse>();
  perTerm.forEach((verses, termIndex) => {
    for (const verse of verses) {
      let entry = byAyah.get(verse.ayah_id);
      if (!entry) {
        entry = { ...verse, highlights: [], terms: [], termHighlights: {} };
        byAyah.set(verse.ayah_id, entry);
      }
      if (!entry.terms.includes(termIndex)) entry.terms.push(termIndex);
      entry.termHighlights[termIndex] = unionSorted(entry.termHighlights[termIndex] ?? [], verse.highlights ?? []);
      entry.highlights = unionSorted(entry.highlights, verse.highlights ?? []);
    }
  });
  const merged = [...byAyah.values()];
  for (const entry of merged) entry.terms.sort((a, b) => a - b);
  return merged.sort((a, b) => a.global_index - b.global_index || a.ayah_id - b.ayah_id);
}

function unionSorted(a: readonly number[], b: readonly number[]): number[] {
  return [...new Set([...a, ...b])].sort((x, y) => x - y);
}

/** The words to highlight in a verse: those matched by the terms shown. */
export function visibleHighlights(verse: ContextVerse, enabled: ReadonlySet<number>): number[] {
  const words: number[] = [];
  for (const term of verse.terms) if (enabled.has(term)) words.push(...(verse.termHighlights[term] ?? []));
  return [...new Set(words)].sort((a, b) => a - b);
}

export type ContextFilter = {
  /** Term indexes shown; a verse shows when one of its terms is on. */
  enabled: ReadonlySet<number>;
  /** Only the ayahs the answer did not cite. */
  onlyNew: boolean;
  kept: ReadonlySet<number>;
  /** One surah (1–114), or null for all. */
  surah: number | null;
};

export function filterContextVerses(verses: readonly ContextVerse[], filter: ContextFilter): ContextVerse[] {
  return verses.filter(
    (verse) =>
      verse.terms.some((term) => filter.enabled.has(term)) &&
      !(filter.onlyNew && filter.kept.has(verse.ayah_id)) &&
      (filter.surah == null || verse.surah_id === filter.surah),
  );
}

/** How many ayahs each surah holds (index 0 = surah 1), for the spread ribbon. */
export function contextSurahCounts(verses: readonly ContextVerse[]): number[] {
  const counts = new Array<number>(114).fill(0);
  for (const verse of verses) if (verse.surah_id >= 1 && verse.surah_id <= 114) counts[verse.surah_id - 1] += 1;
  return counts;
}

/** How many ayahs each term found (index = term index). */
export function contextTermCounts(verses: readonly ContextVerse[], termCount: number): number[] {
  const counts = new Array<number>(termCount).fill(0);
  for (const verse of verses) for (const term of verse.terms) if (term < termCount) counts[term] += 1;
  return counts;
}

type SearchAll = (query: string, mode: SearchMode, mushaf: number) => Promise<LegacySearchResponse>;

export type LoadedContext = {
  verses: ContextVerse[];
  /** Terms whose search failed (their chip says so; the rest still lists). */
  failed: number[];
};

/** Runs every term's Quran search over the whole Quran. Throws only when all of them fail. */
export async function loadContextVerses(searchAll: SearchAll, context: SearchContext): Promise<LoadedContext> {
  const settled = await Promise.allSettled(context.terms.map((term) => searchAll(term.query, term.mode, context.mushaf)));
  const failed: number[] = [];
  const perTerm = settled.map((outcome, index) => {
    if (outcome.status === "rejected") {
      failed.push(index);
      return [];
    }
    return (outcome.value.results ?? []).flatMap((result) => result.verses ?? []);
  });
  if (failed.length === context.terms.length) throw new Error("search context: every search failed");
  return { verses: mergeContextVerses(perTerm), failed };
}
