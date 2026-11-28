"use client";

import { useMemo, type ReactNode } from "react";

import type { SearchVerse } from "@q-basair/shared";

import { Icon } from "@/components/icon";
import { Ribbon, SURAH_NAMES } from "@/components/ribbon";
import { useNumerals } from "@/lib/preferences-context";

import {
  contextSurahCounts,
  contextTermCounts,
  filterContextVerses,
  visibleHighlights,
  type ContextVerse,
  type SearchContext,
  type SearchContextTerm,
} from "./search-context";
import { CONTEXT_PAGE, type ContextLoad, type ContextViewState } from "./use-search-context";

import { t, tn } from "@/lib/i18n";

/** How a term reads on its chip and on the verse rows. */
export function contextTermLabel(term: SearchContextTerm): string {
  return term.mode === "root" ? t("جذر {0}", { 0: term.query }) : t("لفظ «{0}»", { 0: term.query });
}

/** Renders one verse row the way the search results do (the panel owns its actions). */
export type RenderContextRow = (verse: SearchVerse, resultKey: string, index: number, extra: ReactNode) => ReactNode;

/**
 * «سياق البحث» — every ayah a research answer's own searches find in the
 * whole Quran, in place of an ordinary search's results.
 */
export function SearchContextView({
  context,
  load,
  view,
  setView,
  retry,
  renderRow,
  onBackToChat,
  onPlainSearch,
}: {
  context: SearchContext;
  load: ContextLoad;
  view: ContextViewState;
  setView: (update: (current: ContextViewState) => ContextViewState) => void;
  retry: () => void;
  renderRow: RenderContextRow;
  onBackToChat: () => void;
  onPlainSearch: () => void;
}) {
  const formatNumber = useNumerals();
  const verses = load.status === "ready" ? load.result.verses : [];
  const failed = useMemo(() => new Set(load.status === "ready" ? load.result.failed : []), [load]);
  const kept = useMemo(() => new Set(context.kept), [context.kept]);
  const keptOrder = useMemo(() => new Map(context.kept.map((id, index) => [id, index + 1])), [context.kept]);
  const enabled = useMemo(
    () => new Set(context.terms.map((_, index) => index).filter((index) => !view.disabled.includes(index))),
    [context.terms, view.disabled],
  );
  const termCounts = useMemo(() => contextTermCounts(verses, context.terms.length), [verses, context.terms.length]);
  // The figures and the ribbon follow the terms switched on, not the other filters.
  const byTerms = useMemo(() => filterContextVerses(verses, { enabled, onlyNew: false, kept, surah: null }), [verses, enabled, kept]);
  const spread = useMemo(() => contextSurahCounts(byTerms), [byTerms]);
  const surahCount = spread.filter(Boolean).length;
  const keptFound = byTerms.filter((verse) => kept.has(verse.ayah_id)).length;
  const list = useMemo(
    () => filterContextVerses(verses, { enabled, onlyNew: view.onlyNew, kept, surah: view.surah }),
    [verses, enabled, view.onlyNew, kept, view.surah],
  );

  function toggleTerm(index: number) {
    setView((current) => {
      const off = current.disabled.includes(index);
      // One term at least stays on: an empty list would say nothing.
      if (!off && enabled.size <= 1) return current;
      return { ...current, disabled: off ? current.disabled.filter((term) => term !== index) : [...current.disabled, index], shown: CONTEXT_PAGE };
    });
  }

  function row(verse: ContextVerse, resultKey: string, index: number) {
    const citation = keptOrder.get(verse.ayah_id);
    const extra = (
      <div className="qb-ctx-tags">
        {verse.terms.map((term) => (
          <span key={term} className={`qb-ctx-tag t${term % 6}`}>
            {contextTermLabel(context.terms[term])}
          </span>
        ))}
        {citation ? <span className="qb-ctx-tag kept">{t("في الجواب [{0}]", { 0: formatNumber(citation) })}</span> : null}
      </div>
    );
    return renderRow({ ...verse, highlights: visibleHighlights(verse, enabled) }, resultKey, index, extra);
  }

  const groups =
    view.order === "term"
      ? context.terms
          .map((term, index) => ({ term, index, verses: list.filter((verse) => verse.terms.includes(index)) }))
          .filter((group) => enabled.has(group.index))
      : null;
  const hasMore = groups ? groups.some((group) => group.verses.length > view.shown) : list.length > view.shown;

  return (
    <div className="qb-ctx">
      <section className="qb-ctx-card" aria-label={t("سياق البحث")}>
        <div className="qb-ctx-kicker">
          <Icon name="sparkles" size={12} />
          {t("سياق البحث · من محادثة البحث")}
        </div>
        {context.question ? (
          <h3 className="qb-ctx-question" dir="auto">
            {context.question}
          </h3>
        ) : null}
        <p className="qb-ctx-note">
          {t("كل آيات القرآن التي تطابق مصطلحات هذا الجواب، بإعادة بحث القرآن نفسه دون ذكاء اصطناعي: الآيات التي فيها هذه المصطلحات، لا كل ما يتصل بالموضوع.")}
        </p>

        <div className="qb-ctx-chips" role="group" aria-label={t("مصطلحات البحث")}>
          {context.terms.map((term, index) => {
            const on = enabled.has(index);
            const broken = failed.has(index);
            return (
              <button
                key={`${term.mode}:${term.query}`}
                type="button"
                className={`qb-ctx-chip t${index % 6}${on ? " on" : ""}${broken ? " failed" : ""}`}
                aria-pressed={on}
                disabled={broken || load.status !== "ready"}
                onClick={() => toggleTerm(index)}
              >
                <span className="sw" aria-hidden />
                <span className="lbl">{contextTermLabel(term)}</span>
                <span className="n">
                  {broken ? t("تعذّر البحث") : load.status === "ready" ? tn("{0} آية", termCounts[index], { 0: formatNumber(termCounts[index]) }) : "…"}
                </span>
              </button>
            );
          })}
        </div>

        {load.status === "ready" ? (
          <>
            <div className="root-stats qb-ctx-stats">
              <div className="s">
                <div className="v">{formatNumber(byTerms.length)}</div>
                <div className="l">{t("آية")}</div>
              </div>
              <div className="s">
                <div className="v">{formatNumber(surahCount)}</div>
                <div className="l">{t("سورة")}</div>
              </div>
              <div className="s">
                <div className="v">{formatNumber(keptFound)}</div>
                <div className="l">{t("في الجواب")}</div>
              </div>
            </div>
            <Ribbon
              className="qb-conc-ribbon"
              counts={spread}
              label={t("انتشار الآيات في السور")}
              height={56}
              focus={view.surah ? view.surah - 1 : null}
              readout={(i) => t("{0}: {1}", { 0: SURAH_NAMES[i], 1: formatNumber(spread[i]) })}
              restReadout={t("المس سورة لتعرض مواضعها فيها")}
              onPick={(i) =>
                setView((current) => ({
                  ...current,
                  surah: i == null || current.surah === i + 1 || !spread[i] ? null : i + 1,
                  shown: CONTEXT_PAGE,
                }))
              }
            />
          </>
        ) : null}

        <div className="qb-ctx-actions">
          <button type="button" className="qb-follow-root" onClick={onBackToChat}>
            <Icon name="arrowRight" size={12} />
            {t("رجوع إلى المحادثة")}
          </button>
          <button type="button" className="qb-follow-root" onClick={onPlainSearch}>
            <Icon name="search" size={12} />
            {t("تعديل كبحث عادي")}
          </button>
        </div>
      </section>

      {load.status === "loading" ? (
        <>
          <div className="qb-ctx-status" role="status">
            {t("جارٍ البحث في القرآن كله…")}
          </div>
          <div className="qb-conc-skeleton" />
          <div className="qb-conc-skeleton" />
          <div className="qb-conc-skeleton" />
        </>
      ) : null}

      {load.status === "failed" ? (
        <div className="qb-conc-error" role="alert">
          {t("تعذّر جلب آيات هذا البحث.")}
          <div className="did-you-mean">
            <button type="button" onClick={retry}>
              <Icon name="history" size={13} /> {t("إعادة المحاولة")}
            </button>
          </div>
        </div>
      ) : null}

      {load.status === "ready" ? (
        <>
          <div className="qb-ctx-controls">
            <div className="qb-ctx-seg" role="group" aria-label={t("الترتيب")}>
              <button type="button" aria-pressed={view.order === "mushaf"} onClick={() => setView((current) => ({ ...current, order: "mushaf", shown: CONTEXT_PAGE }))}>
                {t("ترتيب المصحف")}
              </button>
              <button type="button" aria-pressed={view.order === "term"} onClick={() => setView((current) => ({ ...current, order: "term", shown: CONTEXT_PAGE }))}>
                {t("حسب المصطلح")}
              </button>
            </div>
            {context.kept.length ? (
              <label className="qb-ctx-check">
                <input
                  type="checkbox"
                  checked={view.onlyNew}
                  onChange={(event) => {
                    const onlyNew = event.currentTarget.checked;
                    setView((current) => ({ ...current, onlyNew, shown: CONTEXT_PAGE }));
                  }}
                />
                {t("ما لم يذكره الجواب فقط")}
              </label>
            ) : null}
          </div>

          <div className="qb-ctx-count" aria-live="polite">
            {tn("{0} آية", list.length, { 0: formatNumber(list.length) })}
            {view.surah ? (
              <button
                type="button"
                className="qb-conc-filter"
                onClick={() => setView((current) => ({ ...current, surah: null, shown: CONTEXT_PAGE }))}
                aria-label={t("اعرض كل السور")}
              >
                {t("سورة {0}", { 0: SURAH_NAMES[view.surah - 1] })}
                <Icon name="close" size={13} />
              </button>
            ) : null}
          </div>

          {list.length === 0 ? <div className="qb-ctx-status">{t("لا آيات بهذا الاختيار.")}</div> : null}

          {groups
            ? groups.map((group) => (
                <div key={group.index}>
                  <div className="qb-ctx-group">
                    <span className={`qb-ctx-tag t${group.index % 6}`}>{contextTermLabel(group.term)}</span>
                    {tn("{0} آية", group.verses.length, { 0: formatNumber(group.verses.length) })}
                  </div>
                  {group.verses.slice(0, view.shown).map((verse, index) => row(verse, `ctx:${group.index}`, index))}
                </div>
              ))
            : list.slice(0, view.shown).map((verse, index) => row(verse, "ctx", index))}

          {hasMore ? (
            <div className="qb-conc-pager">
              <button type="button" onClick={() => setView((current) => ({ ...current, shown: current.shown + CONTEXT_PAGE }))}>
                {t("عرض المزيد")}
              </button>
            </div>
          ) : null}
        </>
      ) : null}
    </div>
  );
}

/**
 * The top bar's field on a «سياق البحث» page: the question it comes from, in
 * place of the command bar, and a way back to an ordinary search.
 */
export function SearchContextBar({ context, onExit }: { context: SearchContext; onExit: () => void }) {
  return (
    <div className="qb-ctx-bar" role="group" aria-label={t("سياق البحث")}>
      <span className="qb-ctx-bar-tag">
        <Icon name="sparkles" size={13} />
        {t("سياق البحث")}
      </span>
      <span className="qb-ctx-bar-q" dir="auto" title={context.question}>
        {context.question || context.terms.map(contextTermLabel).join(t("، "))}
      </span>
      <button type="button" className="qb-ctx-bar-exit" onClick={onExit} aria-label={t("الخروج من سياق البحث")} title={t("بحث عادي")}>
        <Icon name="close" size={14} />
      </button>
    </div>
  );
}
