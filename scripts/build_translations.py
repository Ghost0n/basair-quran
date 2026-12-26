"""Build data/translations.db — Quran translations of meanings from trusted sources.

Sources (scripts/translation_sources.json):

* QuranEnc (primary) — https://quranenc.com, the Noble Quran Encyclopedia's
  reviewed translations. Its catalogue is read live, so every language it
  publishes can be installed; the manifest only says which translation to
  prefer per language. Each translation is downloaded as its full file
  (the catalogue's `database_url`), as QuranEnc asks, and only when its
  version differs from the one already installed.
* Tanzil (secondary) — https://tanzil.net/trans/, for languages QuranEnc does
  not cover (and the Latin transliteration).

Every text is stored verbatim with its source, translator, version and terms.
A translation is installed only when it covers all 6,236 ayahs (Ḥafṣ
numbering); anything partial or malformed is skipped with a warning.

Usage:
    python scripts/build_translations.py                    # recommended preset, 1 per language
    python scripts/build_translations.py --languages en,fr,ur --per-language 2
    python scripts/build_translations.py --all              # every QuranEnc language + Tanzil gaps
    python scripts/build_translations.py --offline-dir DIR  # pre-downloaded files, no network

Versions: the catalogue (with each translation's version number) is always
read live. A QuranEnc translation whose version matches the one in the
existing database is kept as it is, without a download; a Tanzil one (Tanzil
publishes no versions) is kept too unless `--refresh` is given. When nothing
changed the database is left untouched. Downloaded QuranEnc files are cached
under data/translation_cache/ by key and version, so an interrupted build
resumes and a new version is never served from an old file. The database is
written to a temp file and swapped in atomically.
"""

from __future__ import annotations

import argparse
import io
import json
import os
import sqlite3
import sys
import time
import urllib.parse
import urllib.request
import zipfile
from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable, Protocol

ROOT = Path(__file__).resolve().parent.parent
MANIFEST = Path(__file__).resolve().parent / "translation_sources.json"
DEFAULT_DB = ROOT / "data" / "translations.db"
DEFAULT_CACHE = ROOT / "data" / "translation_cache"

TOTAL_AYAHS = 6236
SURAH_COUNT = 114
# Ayah counts per surah (Ḥafṣ ʿan ʿĀṣim, Kufan count).
SURAH_AYAHS = [
    7, 286, 200, 176, 120, 165, 206, 75, 129, 109, 123, 111, 43, 52, 99, 128, 111, 110, 98, 135,
    112, 78, 118, 64, 77, 227, 93, 88, 69, 60, 34, 30, 73, 54, 45, 83, 182, 88, 75, 85,
    54, 53, 89, 59, 37, 35, 38, 29, 18, 45, 60, 49, 62, 55, 78, 96, 29, 22, 24, 13,
    14, 11, 11, 18, 12, 12, 30, 52, 52, 44, 28, 28, 20, 56, 40, 31, 50, 40, 46, 42,
    29, 19, 36, 25, 22, 17, 19, 26, 30, 20, 15, 21, 11, 8, 8, 19, 5, 8, 8, 11,
    11, 8, 3, 9, 5, 4, 7, 3, 6, 3, 5, 4, 5, 6,
]
assert len(SURAH_AYAHS) == SURAH_COUNT and sum(SURAH_AYAHS) == TOTAL_AYAHS

RTL_LANGUAGES = {"ar", "fa", "ur", "ps", "sd", "ug", "dv", "ku", "ckb", "he", "yi", "ks"}

class Fetcher(Protocol):
    """GET a URL. `cache_name` names an immutable download (a file of a given
    version) that may be served from the on-disk cache; anything without one,
    such as QuranEnc's catalogue, is always fetched live."""

    def __call__(self, url: str, cache_name: str | None = None) -> bytes: ...


class TranslationError(ValueError):
    pass


@dataclass
class Translation:
    key: str
    language: str
    name: str
    translator: str
    source: str
    source_url: str
    version: str
    direction: str
    kind: str = "translation"
    description: str = ""
    ayahs: dict[tuple[int, int], tuple[str, str | None]] = field(default_factory=dict)


def load_manifest(path: Path = MANIFEST) -> dict:
    return json.loads(path.read_text(encoding="utf-8"))


def http_fetcher(cache_dir: Path | None, delay: float = 0.2, retries: int = 3) -> Fetcher:
    """GET with polite retries; only versioned downloads (`cache_name`) are cached on disk."""

    def fetch(url: str, cache_name: str | None = None) -> bytes:
        cached = None
        if cache_dir is not None and cache_name:
            cache_dir.mkdir(parents=True, exist_ok=True)
            cached = cache_dir / cache_name
            if cached.exists() and cached.stat().st_size > 0:
                return cached.read_bytes()
        last: Exception | None = None
        for attempt in range(retries):
            try:
                request = urllib.request.Request(url, headers={"User-Agent": "Q-Basair translation builder"})
                with urllib.request.urlopen(request, timeout=120) as response:
                    body = response.read()
                if cached is not None:
                    cached.parent.mkdir(parents=True, exist_ok=True)
                    temp = cached.with_name(cached.name + ".part")
                    temp.write_bytes(body)
                    os.replace(temp, cached)
                time.sleep(delay)
                return body
            except Exception as exc:  # noqa: BLE001 — network errors of any kind are retried
                last = exc
                time.sleep(delay * (attempt + 2) * 4)
        raise TranslationError(f"GET {url} failed: {last}")

    return fetch


def prune_legacy_cache(cache_dir: Path) -> None:
    """Drop the old one-file-per-URL cache (catalogue and surah responses that
    never expired): only versioned files under `quranenc/` are kept now."""
    if not cache_dir.is_dir():
        return
    for path in cache_dir.iterdir():
        if path.is_file():
            path.unlink(missing_ok=True)


def offline_fetcher(directory: Path) -> Fetcher:
    """Serve pre-downloaded files: `quranenc/list.json`, `quranenc/<key>.zip`, `tanzil/<id>.txt`."""

    def fetch(url: str, cache_name: str | None = None) -> bytes:
        parsed = urllib.parse.urlparse(url)
        if "quranenc" in parsed.netloc:
            parts = [part for part in parsed.path.split("/") if part]
            if "list" in parts:
                return (directory / "quranenc" / "list.json").read_bytes()
            return (directory / "quranenc" / parts[-1]).read_bytes()
        trans_id = urllib.parse.parse_qs(parsed.query).get("transID", [""])[0]
        return (directory / "tanzil" / f"{trans_id}.txt").read_bytes()

    return fetch


# ----------------------------------------------------------------------
# QuranEnc
# ----------------------------------------------------------------------


def quranenc_catalogue(manifest: dict, fetch: Fetcher) -> list[dict]:
    api = manifest["sources"]["quranenc"]["api"]
    payload = json.loads(fetch(f"{api}/translations/list"))
    return [entry for entry in payload.get("translations", []) if entry.get("key")]


def choose_quranenc(manifest: dict, catalogue: list[dict], languages: list[str] | None) -> list[tuple[str, list[dict]]]:
    """Candidates per wanted language, best first: the manifest's preferred keys
    (in order), then the rest of the catalogue for that language."""
    config = manifest.get("quranenc", {})
    preferred: dict[str, list[str]] = config.get("preferred", {})
    excluded = set(config.get("exclude", []))
    by_language: dict[str, list[dict]] = {}
    for entry in catalogue:
        if entry["key"] in excluded:
            continue
        by_language.setdefault(normalise_language(entry.get("language_iso_code", "")), []).append(entry)
    wanted = languages if languages is not None else sorted(by_language)
    chosen: list[tuple[str, list[dict]]] = []
    for language in wanted:
        entries = by_language.get(language, [])
        if not entries:
            continue
        rank = {key: index for index, key in enumerate(preferred.get(language, []))}
        chosen.append((language, sorted(entries, key=lambda entry: (rank.get(entry["key"], len(rank)), entry["key"]))))
    return chosen


def normalise_language(code: str) -> str:
    code = (code or "").strip().lower().replace("_", "-")
    return {"zh-cn": "zh", "zh-tw": "zh", "pt-br": "pt", "ckb": "ku", "fil": "tl"}.get(code, code.split("-")[0])


def quranenc_translation(manifest: dict, entry: dict) -> Translation:
    """A QuranEnc catalogue entry as a translation, without its text yet."""
    language = normalise_language(entry.get("language_iso_code", ""))
    return Translation(
        key=f"quranenc:{entry['key']}",
        language=language,
        name=(entry.get("title") or entry["key"]).strip(),
        translator=(entry.get("title") or "").strip(),
        source="quranenc",
        source_url=f"https://quranenc.com/en/browse/{entry['key']}",
        version=str(entry.get("version") or ""),
        direction=(entry.get("direction") or ("rtl" if language in RTL_LANGUAGES else "ltr")).lower(),
        description=(entry.get("description") or "").strip(),
    )


def quranenc_download_url(entry: dict) -> str:
    """The translation's full file, as QuranEnc asks rebuilds to use (`database_url`)."""
    url = entry.get("database_url") or entry.get("database_uncompressed_url")
    if not url:
        raise TranslationError(f"{entry.get('key')}: no database_url in QuranEnc's catalogue")
    return url


def parse_quranenc_database(body: bytes) -> dict[tuple[int, int], tuple[str, str | None]]:
    """QuranEnc's SQLite file (zipped or not): `translations(sura, aya, translation, footnotes)`."""
    if body[:2] == b"PK":
        with zipfile.ZipFile(io.BytesIO(body)) as archive:
            names = [name for name in archive.namelist() if name.lower().endswith((".sqlite", ".db", ".sqlite3"))]
            if not names:
                raise TranslationError("QuranEnc archive holds no SQLite file")
            body = archive.read(names[0])
    if not body.startswith(b"SQLite format 3"):
        raise TranslationError("QuranEnc download is not a SQLite database")
    connection = sqlite3.connect(":memory:")
    try:
        connection.deserialize(body)
        rows = connection.execute("SELECT sura, aya, translation, footnotes FROM translations").fetchall()
    except sqlite3.DatabaseError as exc:
        raise TranslationError(f"Unreadable QuranEnc database: {exc}") from exc
    finally:
        connection.close()
    ayahs: dict[tuple[int, int], tuple[str, str | None]] = {}
    for sura, aya, text, footnotes in rows:
        ayahs[(int(sura), int(aya))] = ((text or "").strip(), (footnotes or "").strip() or None)
    return ayahs


def fetch_quranenc(manifest: dict, entry: dict, fetch: Fetcher) -> Translation:
    """Download one translation's full file (one request), cached by key and version."""
    translation = quranenc_translation(manifest, entry)
    url = quranenc_download_url(entry)
    suffix = ".zip" if url.lower().endswith(".zip") else ".sqlite"
    cache_name = f"quranenc/{entry['key']}-{translation.version}{suffix}" if translation.version else None
    translation.ayahs = parse_quranenc_database(fetch(url, cache_name=cache_name))
    return translation


# ----------------------------------------------------------------------
# Tanzil
# ----------------------------------------------------------------------


def parse_tanzil(body: str) -> dict[tuple[int, int], tuple[str, None]]:
    """`sura|aya|text` lines; `#` lines are the licence/metadata footer.

    Lines end at "\n" only: `str.splitlines()` would also break on U+0085,
    which some Tanzil files carry inside an ayah as a mis-decoded Windows-1252
    ellipsis (byte 0x85). That one character is restored to "…" — an encoding
    repair, not an edit of the translation.
    """
    ayahs: dict[tuple[int, int], tuple[str, None]] = {}
    for line in body.replace("\x85", "\u2026").split("\n"):
        line = line.strip("﻿").rstrip()
        if not line or line.startswith("#"):
            continue
        parts = line.split("|", 2)
        if len(parts) != 3 or not parts[0].isdigit() or not parts[1].isdigit():
            raise TranslationError(f"Unexpected Tanzil line: {line[:80]}")
        ayahs[(int(parts[0]), int(parts[1]))] = (parts[2].strip(), None)
    return ayahs


def fetch_tanzil(manifest: dict, item: dict, fetch: Fetcher) -> Translation:
    url = manifest["sources"]["tanzil"]["download"].format(id=item["id"])
    language = normalise_language(item["language"])
    translation = Translation(
        key=f"tanzil:{item['id']}",
        language=language,
        name=item.get("name") or item["id"],
        translator=item.get("translator") or "",
        source="tanzil",
        source_url=f"https://tanzil.net/trans/{item['id']}",
        version=item.get("version", ""),
        direction="rtl" if language in RTL_LANGUAGES else "ltr",
        kind=item.get("kind", "translation"),
    )
    translation.ayahs = parse_tanzil(fetch(url).decode("utf-8"))
    return translation


# ----------------------------------------------------------------------
# Validation & storage
# ----------------------------------------------------------------------


def validate(translation: Translation) -> None:
    expected = {(sura, ayah) for sura in range(1, SURAH_COUNT + 1) for ayah in range(1, SURAH_AYAHS[sura - 1] + 1)}
    present = set(translation.ayahs)
    missing = expected - present
    extra = present - expected
    if missing or extra:
        raise TranslationError(
            f"{translation.key}: {len(missing)} ayahs missing, {len(extra)} unexpected references (Ḥafṣ numbering expected)"
        )
    filled = sum(1 for text, _ in translation.ayahs.values() if text)
    if filled < TOTAL_AYAHS * 0.98:
        raise TranslationError(f"{translation.key}: only {filled} of {TOTAL_AYAHS} ayahs have text")


SCHEMA = """
CREATE TABLE translations (
    key TEXT PRIMARY KEY,
    language TEXT NOT NULL,
    kind TEXT NOT NULL DEFAULT 'translation',
    name TEXT NOT NULL,
    translator TEXT NOT NULL,
    description TEXT NOT NULL DEFAULT '',
    source TEXT NOT NULL,
    source_url TEXT NOT NULL,
    terms TEXT NOT NULL,
    version TEXT NOT NULL,
    direction TEXT NOT NULL,
    ayah_count INTEGER NOT NULL,
    fetched_at INTEGER NOT NULL
);
CREATE TABLE translation_ayahs (
    key TEXT NOT NULL,
    surah INTEGER NOT NULL,
    ayah INTEGER NOT NULL,
    text TEXT NOT NULL,
    footnotes TEXT,
    PRIMARY KEY (key, surah, ayah)
) WITHOUT ROWID;
CREATE TABLE build_info (name TEXT PRIMARY KEY, value TEXT NOT NULL);
"""


def write_database(path: Path, translations: list[Translation], manifest: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    temp = path.with_suffix(".db.tmp")
    if temp.exists():
        temp.unlink()
    connection = sqlite3.connect(temp)
    try:
        connection.executescript(SCHEMA)
        now = int(time.time())
        for translation in translations:
            connection.execute(
                "INSERT INTO translations VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (
                    translation.key,
                    translation.language,
                    translation.kind,
                    translation.name,
                    translation.translator,
                    translation.description,
                    translation.source,
                    translation.source_url,
                    manifest["sources"][translation.source]["terms"],
                    translation.version,
                    translation.direction,
                    len(translation.ayahs),
                    now,
                ),
            )
            connection.executemany(
                "INSERT INTO translation_ayahs VALUES (?, ?, ?, ?, ?)",
                [
                    (translation.key, sura, ayah, text, footnotes)
                    for (sura, ayah), (text, footnotes) in sorted(translation.ayahs.items())
                ],
            )
        connection.execute("INSERT INTO build_info VALUES ('manifest_version', ?)", (str(manifest.get("version", 1)),))
        connection.execute("INSERT INTO build_info VALUES ('built_at', ?)", (str(int(time.time())),))
        connection.commit()
        connection.execute("VACUUM")
    finally:
        connection.close()
    os.replace(temp, path)


def load_installed(path: Path) -> dict[str, Translation]:
    """The translations already in `path` (empty when there is no readable database)."""
    if not path.exists():
        return {}
    try:
        connection = sqlite3.connect(f"file:{path}?mode=ro", uri=True)
    except sqlite3.Error:
        return {}
    try:
        connection.row_factory = sqlite3.Row
        installed: dict[str, Translation] = {}
        for row in connection.execute("SELECT * FROM translations"):
            installed[row["key"]] = Translation(
                key=row["key"],
                language=row["language"],
                name=row["name"],
                translator=row["translator"],
                source=row["source"],
                source_url=row["source_url"],
                version=row["version"],
                direction=row["direction"],
                kind=row["kind"],
                description=row["description"],
            )
        for row in connection.execute("SELECT key, surah, ayah, text, footnotes FROM translation_ayahs"):
            translation = installed.get(row["key"])
            if translation is not None:
                translation.ayahs[(row["surah"], row["ayah"])] = (row["text"], row["footnotes"])
        return installed
    except sqlite3.Error:
        return {}
    finally:
        connection.close()


def build(
    *,
    fetch: Fetcher,
    output: Path,
    languages: list[str] | None,
    per_language: int = 1,
    with_transliteration: bool = True,
    manifest: dict | None = None,
    refresh: bool = False,
    log: Callable[[str], None] = print,
) -> list[Translation]:
    """Resolve, download, validate and store. `languages=None` means every language available.

    A QuranEnc translation whose version is the one already in `output` is kept
    without a download; so is a Tanzil one unless `refresh`. When the result is
    exactly what `output` already holds, the database is left untouched.
    """
    manifest = manifest or load_manifest()
    previous = load_installed(output)
    installed: list[Translation] = []
    covered: set[str] = set()
    changed = False

    try:
        catalogue = quranenc_catalogue(manifest, fetch)
    except Exception as exc:  # noqa: BLE001 — fall back to Tanzil when QuranEnc is unreachable
        if any(item.source == "quranenc" for item in previous.values()):
            # Never replace installed QuranEnc translations because the list was unreachable once.
            raise TranslationError(f"QuranEnc catalogue unavailable ({exc}); the existing database was left untouched.") from exc
        log(f"! QuranEnc catalogue unavailable ({exc}); using Tanzil only")
        catalogue = []
    for language, candidates in choose_quranenc(manifest, catalogue, languages):
        count = 0
        for entry in candidates:
            if count >= per_language:
                break
            key = f"quranenc:{entry['key']}"
            latest = quranenc_translation(manifest, entry)
            kept = previous.get(key)
            if kept is not None and latest.version and kept.version == latest.version:
                # Same published version: keep the installed text, refresh its catalogue details.
                latest.ayahs = kept.ayahs
                translation = latest
                if (kept.name, kept.description, kept.direction, kept.language) != (
                    latest.name, latest.description, latest.direction, latest.language,
                ):
                    changed = True
                log(f"= {key} ({language}) {latest.version or ''}, unchanged")
            else:
                try:
                    translation = fetch_quranenc(manifest, entry, fetch)
                    validate(translation)
                except Exception as exc:  # noqa: BLE001 — a bad translation falls back to the next candidate
                    log(f"! skipped {entry.get('key')}: {exc}")
                    continue
                changed = True
                was = f" (was {kept.version})" if kept is not None else ""
                log(f"+ {key} ({language}) {translation.version}{was}")
            installed.append(translation)
            covered.add(language)
            count += 1

    for item in manifest.get("tanzil", []):
        language = normalise_language(item["language"])
        is_transliteration = item.get("kind") == "transliteration"
        if is_transliteration and not with_transliteration:
            continue
        if not is_transliteration:
            if languages is not None and language not in languages:
                continue
            if language in covered:
                continue
        key = f"tanzil:{item['id']}"
        kept = previous.get(key)
        if kept is not None and not refresh:
            installed.append(kept)
            if not is_transliteration:
                covered.add(language)
            log(f"= {key} ({kept.language}, Tanzil), kept")
            continue
        try:
            translation = fetch_tanzil(manifest, item, fetch)
            validate(translation)
        except Exception as exc:  # noqa: BLE001
            log(f"! skipped {key}: {exc}")
            if kept is None:
                continue
            translation = kept
        else:
            if kept is None or kept.ayahs != translation.ayahs:
                changed = True
        installed.append(translation)
        if not is_transliteration:
            covered.add(language)
        log(f"+ {translation.key} ({translation.language}, Tanzil)")

    if not installed:
        raise TranslationError("No translation could be installed; the existing database was left untouched.")
    if set(previous) != {translation.key for translation in installed}:
        changed = True
    missing = sorted(set(languages or []) - covered)
    if changed or not previous:
        write_database(output, installed, manifest)
        log(f"Installed {len(installed)} translations in {len(covered)} languages → {output}")
    else:
        log(f"Up to date: {len(installed)} translations in {len(covered)} languages, {output} unchanged")
    if missing:
        log(f"No trusted translation found for: {', '.join(missing)}")
    return installed


def main(argv: list[str] | None = None) -> int:
    # Translator names and the log's arrows are not in the Windows console's
    # code page: never let printing a line abort a finished build.
    # Line-buffered too: in CI (stdout is a pipe) progress shows as it happens
    # instead of all at once when the process ends.
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure"):
            stream.reconfigure(encoding="utf-8", errors="replace", line_buffering=True)
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--languages", help="Comma-separated ISO 639-1 codes (default: the recommended preset)")
    parser.add_argument("--all", action="store_true", help="Every language QuranEnc publishes, plus Tanzil gaps")
    parser.add_argument("--per-language", type=int, default=1, help="Translations per language (default 1)")
    parser.add_argument("--no-transliteration", action="store_true")
    parser.add_argument("--output", default=os.environ.get("QBASAIR_TRANSLATIONS_DB_PATH", str(DEFAULT_DB)))
    parser.add_argument("--cache-dir", default=str(DEFAULT_CACHE))
    parser.add_argument("--offline-dir", help="Read pre-downloaded files instead of the network")
    parser.add_argument("--changed-marker", help="Create this file when the database was rewritten (for the deploy's pack rebuild)")
    parser.add_argument("--refresh", action="store_true", help="Download Tanzil texts again too (QuranEnc is always checked by version)")
    args = parser.parse_args(argv)

    manifest = load_manifest()
    if args.all:
        languages = None
    elif args.languages:
        languages = [normalise_language(code) for code in args.languages.split(",") if code.strip()]
    else:
        languages = list(manifest["presets"]["recommended"])
    prune_legacy_cache(Path(args.cache_dir))
    fetch = offline_fetcher(Path(args.offline_dir)) if args.offline_dir else http_fetcher(Path(args.cache_dir))
    output = Path(args.output)
    before = output.stat().st_mtime_ns if output.exists() else None
    try:
        build(
            fetch=fetch,
            output=output,
            languages=languages,
            per_language=max(1, args.per_language),
            with_transliteration=not args.no_transliteration,
            manifest=manifest,
            refresh=args.refresh,
        )
    except TranslationError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1
    after = output.stat().st_mtime_ns if output.exists() else None
    if args.changed_marker and after != before:
        Path(args.changed_marker).touch()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
