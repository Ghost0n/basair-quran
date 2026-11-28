"use client";

import { useCallback, useEffect, useMemo, useState } from "react";
import { useSearchParams } from "next/navigation";

import { createQBasairApiClient } from "@q-basair/api-client";

import { goTo } from "@/features/shell/navigation";
import { API_BASE_URL } from "@/lib/config";

import { decodeSearchContext, loadContextVerses, type LoadedContext, type SearchContext } from "./search-context";

const api = createQBasairApiClient({ baseUrl: API_BASE_URL });

/** The `ctx` URL value of the search page, or null on an ordinary search. */
export function useSearchContextParam(): { raw: string | null; context: SearchContext | null } {
  const raw = useSearchParams().get("ctx");
  const context = useMemo(() => decodeSearchContext(raw), [raw]);
  return { raw: context ? raw : null, context };
}

export type ContextOrder = "mushaf" | "term";

/** What the reader chose on the list: kept per context so the reader's back (a remount on phones) finds it as left. */
export type ContextViewState = {
  disabled: number[];
  onlyNew: boolean;
  order: ContextOrder;
  surah: number | null;
  shown: number;
};

export const CONTEXT_PAGE = 40;
const DEFAULT_VIEW: ContextViewState = { disabled: [], onlyNew: false, order: "mushaf", surah: null, shown: CONTEXT_PAGE };

// The last context's list and view: one search page at a time, so one is enough.
let loaded: { raw: string; promise: Promise<LoadedContext> } | null = null;
let savedView: { raw: string; view: ContextViewState } | null = null;

export type ContextLoad =
  | { status: "loading" }
  | { status: "failed" }
  | { status: "ready"; result: LoadedContext };

export function useSearchContext() {
  const { raw, context } = useSearchContextParam();
  const [load, setLoad] = useState<ContextLoad>({ status: "loading" });
  const [attempt, setAttempt] = useState(0);
  const [view, setViewState] = useState<ContextViewState>(() =>
    raw && savedView?.raw === raw ? savedView.view : DEFAULT_VIEW,
  );

  useEffect(() => {
    if (!raw || !context) return;
    setViewState(savedView?.raw === raw ? savedView.view : DEFAULT_VIEW);
    if (!loaded || loaded.raw !== raw) {
      loaded = { raw, promise: loadContextVerses((query, mode, mushaf) => api.searchAll(query, mode, mushaf), context) };
    }
    const current = loaded;
    let cancelled = false;
    setLoad({ status: "loading" });
    current.promise.then(
      (result) => {
        if (!cancelled) setLoad({ status: "ready", result });
      },
      () => {
        // A failed load is not kept: «إعادة المحاولة» asks again.
        if (loaded === current) loaded = null;
        if (!cancelled) setLoad({ status: "failed" });
      },
    );
    return () => {
      cancelled = true;
    };
    // `context` follows `raw`.
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [raw, attempt]);

  const setView = useCallback(
    (update: (current: ContextViewState) => ContextViewState) => {
      setViewState((current) => {
        const next = update(current);
        if (raw) savedView = { raw, view: next };
        return next;
      });
    },
    [raw],
  );

  const retry = useCallback(() => setAttempt((count) => count + 1), []);

  return { raw, context, load, view, setView, retry };
}

/**
 * Leaves «سياق البحث» for an ordinary search page, as a new screen: the
 * browser's back returns to the context. `search` is the ordinary search the
 * page then runs (it fills its own `q`/`sm`); without it the page is empty.
 */
export function leaveSearchContext(search?: { query: string; mode: string }): void {
  const params = new URLSearchParams(window.location.search);
  params.delete("ctx");
  params.delete("q");
  params.delete("sm");
  params.set("mode", "search");
  if (search) {
    params.set("q", search.query);
    params.set("sm", search.mode);
  }
  goTo(`/?${params.toString()}`);
}
