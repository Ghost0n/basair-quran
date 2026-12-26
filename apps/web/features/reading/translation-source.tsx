import type { ReactNode } from "react";

import { t } from "@/lib/i18n";

/** Each source's site, as its attribution names it (QuranEnc asks for "Source: QuranEnc.com"). */
const SOURCE_SITES: Record<string, { label: string; href: string }> = {
  quranenc: { label: "QuranEnc.com", href: "https://quranenc.com" },
  tanzil: { label: "Tanzil.net", href: "https://tanzil.net/trans/" },
};

export type TranslationSourceMeta = {
  source?: string | null;
  source_url?: string | null;
  name?: string | null;
  version?: string | null;
};

/**
 * The attribution line shown wherever a translation's text appears:
 * «المصدر: QuranEnc.com · <translation's name> · الإصدار <version>», the name
 * linked to the translation's page at its source. QuranEnc's conditions ask
 * for the source, the translation's name and its version beside the text.
 */
export function TranslationSource({ meta, children }: { meta: TranslationSourceMeta; children?: ReactNode }) {
  const site = SOURCE_SITES[meta.source ?? ""];
  const name = meta.name?.trim();
  const version = meta.version?.trim();
  return (
    <span className="qb-tr-source" dir="auto">
      {site ? (
        <>
          {t("المصدر:")}{" "}
          <a href={site.href} target="_blank" rel="noopener noreferrer" dir="ltr">
            {site.label}
          </a>
        </>
      ) : null}
      {name ? (
        <>
          {site ? " · " : null}
          {meta.source_url ? (
            <a href={meta.source_url} target="_blank" rel="noopener noreferrer">
              {name}
            </a>
          ) : (
            name
          )}
        </>
      ) : null}
      {version ? (
        <>
          {" · "}
          {t("الإصدار {0}", { 0: version })}
        </>
      ) : null}
      {children}
    </span>
  );
}

/** The same attribution as plain text, for lists that show text only (the app's Downloads). */
export function translationSourceText(meta: TranslationSourceMeta): string {
  const site = SOURCE_SITES[meta.source ?? ""];
  const version = meta.version?.trim();
  return [site ? `${t("المصدر:")} ${site.label}` : null, version ? t("الإصدار {0}", { 0: version }) : null]
    .filter(Boolean)
    .join(" · ");
}
