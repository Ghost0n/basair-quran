// @vitest-environment happy-dom
import { act, useState } from "react";
import { createRoot, type Root } from "react-dom/client";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import type { SearchVerse } from "@q-basair/shared";

vi.mock("@/lib/preferences-context", () => ({ useNumerals: () => (value: number) => String(value) }));

import { mergeContextVerses, type SearchContext } from "./search-context";
import { SearchContextView } from "./search-context-view";
import { CONTEXT_PAGE, type ContextLoad, type ContextViewState } from "./use-search-context";

(globalThis as { IS_REACT_ACT_ENVIRONMENT?: boolean }).IS_REACT_ACT_ENVIRONMENT = true;

const verse = (id: number, surah: number, highlights: number[]): SearchVerse => ({
  ayah_id: id,
  mushaf_id: 1,
  surah: `سورة ${surah}`,
  surah_id: surah,
  ayah: id,
  text: `ayah ${id}`,
  global_index: id,
  highlights,
});

const context: SearchContext = {
  question: "كيف يتحدث القرآن عن الصبر عند الابتلاء؟",
  terms: [
    { mode: "root", query: "صبر" },
    { mode: "root", query: "بلو" },
  ],
  kept: [155],
  mushaf: 1,
};

// صبر: 45, 155 · بلو: 155, 400 (ayah 155 has both).
const load: ContextLoad = {
  status: "ready",
  result: {
    verses: mergeContextVerses([
      [verse(45, 2, [2]), verse(155, 2, [12])],
      [verse(155, 2, [1]), verse(400, 21, [5])],
    ]),
    failed: [],
  },
};

let root: Root;
let host: HTMLDivElement;
const onBackToChat = vi.fn();
const onPlainSearch = vi.fn();

function Harness({ initial }: { initial?: Partial<ContextViewState> }) {
  const [view, setView] = useState<ContextViewState>({ disabled: [], onlyNew: false, order: "mushaf", surah: null, shown: CONTEXT_PAGE, ...initial });
  return (
    <SearchContextView
      context={context}
      load={load}
      view={view}
      setView={(update) => setView(update)}
      retry={() => {}}
      renderRow={(row, resultKey, _index, extra) => (
        <div key={`${resultKey}:${row.ayah_id}`} className="row" data-ayah={row.ayah_id} data-hl={row.highlights.join(",")}>
          {extra}
        </div>
      )}
      onBackToChat={onBackToChat}
      onPlainSearch={onPlainSearch}
    />
  );
}

async function render(initial?: Partial<ContextViewState>) {
  await act(async () => {
    root.render(<Harness initial={initial} />);
  });
}

const rows = () => [...host.querySelectorAll<HTMLElement>(".row")].map((row) => Number(row.dataset.ayah));
const chip = (index: number) => host.querySelectorAll<HTMLButtonElement>(".qb-ctx-chip")[index];
const click = async (element: Element | null | undefined) => {
  await act(async () => {
    (element as HTMLElement).click();
  });
};

beforeEach(() => {
  host = document.createElement("div");
  document.body.appendChild(host);
  root = createRoot(host);
  onBackToChat.mockClear();
  onPlainSearch.mockClear();
});

afterEach(() => {
  act(() => root.unmount());
  host.remove();
});

describe("«سياق البحث» on the search page", () => {
  it("heads the list with the question, each term's count and the figures", async () => {
    await render();
    expect(host.querySelector(".qb-ctx-question")?.textContent).toBe(context.question);
    expect(chip(0).textContent).toContain("صبر");
    // Two, in Arabic, is the dual.
    expect(chip(0).querySelector(".n")?.textContent).toBe("آيتان");
    expect(chip(1).textContent).toContain("بلو");
    expect([...host.querySelectorAll(".qb-ctx-stats .v")].map((v) => v.textContent)).toEqual(["3", "2", "1"]);
  });

  it("lists every ayah once in mushaf order, the answer's own marked", async () => {
    await render();
    expect(rows()).toEqual([45, 155, 400]);
    const cited = host.querySelector('.row[data-ayah="155"]');
    expect(cited?.querySelector(".qb-ctx-tag.kept")?.textContent).toContain("1");
    expect(cited?.querySelectorAll(".qb-ctx-tag:not(.kept)")).toHaveLength(2);
    expect(host.querySelector('.row[data-ayah="155"]')?.getAttribute("data-hl")).toBe("1,12");
  });

  it("switching a term off drops its ayahs and its highlighted words, but never the last term", async () => {
    await render();
    await click(chip(1));
    expect(chip(1).getAttribute("aria-pressed")).toBe("false");
    expect(rows()).toEqual([45, 155]);
    expect(host.querySelector('.row[data-ayah="155"]')?.getAttribute("data-hl")).toBe("12");
    await click(chip(0));
    expect(chip(0).getAttribute("aria-pressed")).toBe("true");
    expect(rows()).toEqual([45, 155]);
  });

  it("can hide the ayahs the answer already cites", async () => {
    await render();
    await click(host.querySelector(".qb-ctx-check input"));
    expect(rows()).toEqual([45, 400]);
  });

  it("groups by term, an ayah under each term that found it", async () => {
    await render({ order: "term" });
    expect(host.querySelectorAll(".qb-ctx-group")).toHaveLength(2);
    expect(rows()).toEqual([45, 155, 155, 400]);
  });

  it("goes back to the chat, or on as an ordinary search", async () => {
    await render();
    const [back, plain] = host.querySelectorAll<HTMLButtonElement>(".qb-ctx-actions button");
    await click(back);
    await click(plain);
    expect(onBackToChat).toHaveBeenCalledTimes(1);
    expect(onPlainSearch).toHaveBeenCalledTimes(1);
  });
});
