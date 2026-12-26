"""Quran translations of meanings — build pipeline (trusted sources) and read API."""

import io
import json
import sqlite3
import sys
import urllib.parse
import zipfile
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "scripts"))

import build_translations as bt  # noqa: E402

from src.app.core import config  # noqa: E402
from src.app.services import translation_service  # noqa: E402

API = "https://quranenc.com/api/v1"
DOWNLOADS = "https://quranenc.com/downloads/sqlite"


def _all_refs():
    return [(sura, ayah) for sura in range(1, 115) for ayah in range(1, bt.SURAH_AYAHS[sura - 1] + 1)]


def quranenc_zip(key, text, broken=False):
    """A QuranEnc download: a zip holding `<key>.sqlite` with its `translations` table."""
    connection = sqlite3.connect(":memory:")
    connection.execute("CREATE TABLE translations (id INTEGER PRIMARY KEY, sura INTEGER, aya INTEGER, translation TEXT, footnotes TEXT)")
    connection.executemany(
        "INSERT INTO translations (sura, aya, translation, footnotes) VALUES (?, ?, ?, ?)",
        [(s, a, text(s, a), "fn" if (s, a) == (1, 1) else "") for s, a in _all_refs() if not (broken and (s, a) == (114, 6))],
    )
    connection.commit()
    body = connection.serialize()
    connection.close()
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w") as archive:
        archive.writestr(f"{key}.sqlite", body)
    return buffer.getvalue()


class FakeNet:
    """Serves a QuranEnc catalogue + full translation files and Tanzil txt-2 files."""

    def __init__(self, catalogue, quranenc=None, tanzil=None, broken=()):
        self.catalogue = catalogue
        self.quranenc = quranenc or {}
        self.tanzil = tanzil or {}
        self.broken = set(broken)
        self.calls = []

    def __call__(self, url, cache_name=None):
        self.calls.append(url)
        if url == f"{API}/translations/list":
            if "catalogue" in self.broken:
                raise bt.TranslationError("offline")
            return json.dumps({"translations": self.catalogue}).encode()
        if url.startswith(f"{DOWNLOADS}/"):
            key = url.rsplit("/", 1)[-1].removesuffix(".zip")
            return quranenc_zip(key, self.quranenc[key], broken=key in self.broken)
        trans_id = url.split("transID=")[1].split("&")[0]
        if trans_id not in self.tanzil:
            raise bt.TranslationError("404")
        lines = [f"{s}|{a}|{self.tanzil[trans_id](s, a)}" for s, a in _all_refs()]
        return ("\n".join(lines) + "\n\n# Tanzil licence footer\n").encode()


def _entry(key, language, direction, version, title):
    return {"key": key, "language_iso_code": language, "direction": direction, "version": version, "title": title,
            "database_url": f"{DOWNLOADS}/{key}.zip"}


CATALOGUE = [
    _entry("english_saheeh", "en", "ltr", "1.1.3", "Saheeh International"),
    _entry("english_rwwad", "en", "ltr", "1.0.2", "Rowwad Translation Center"),
    _entry("urdu_junagarhi", "ur", "rtl", "1.0.0", "محمد جوناگڑھی"),
    _entry("french_montada", "fr", "ltr", "1.0.4", "Montada Islamic Foundation"),
]


def _net(**kwargs):
    return FakeNet(
        CATALOGUE,
        quranenc={
            "english_saheeh": lambda s, a: f"EN {s}:{a}",
            "english_rwwad": lambda s, a: f"RW {s}:{a}",
            "urdu_junagarhi": lambda s, a: f"اردو {s}:{a}",
            "french_montada": lambda s, a: f"FR {s}:{a}",
        },
        tanzil={
            "nl.siregar": lambda s, a: f"NL {s}:{a}",
            "en.transliteration": lambda s, a: f"Bismi {s}:{a}",
            "fr.hamidullah": lambda s, a: f"HAM {s}:{a}",
        },
        **kwargs,
    )


def test_build_prefers_quranenc_and_fills_gaps_from_tanzil(tmp_path):
    net = _net()
    output = tmp_path / "translations.db"
    installed = bt.build(fetch=net, output=output, languages=["en", "ur", "fr", "nl", "xx"], log=lambda _: None)
    keys = [t.key for t in installed]
    # Preferred QuranEnc key per language; Tanzil only where QuranEnc has nothing (nl) + transliteration.
    assert keys == ["quranenc:english_saheeh", "quranenc:urdu_junagarhi", "quranenc:french_montada", "tanzil:nl.siregar", "tanzil:en.transliteration"]
    assert not any("fr.hamidullah" in url for url in net.calls)

    config.set_translations_db_path(str(output))
    translation_service.reset_connection()
    catalogue = {item["key"]: item for item in translation_service.catalogue()}
    assert catalogue["quranenc:urdu_junagarhi"]["direction"] == "rtl"
    assert catalogue["quranenc:english_saheeh"]["source"] == "quranenc"
    assert catalogue["quranenc:english_saheeh"]["ayah_count"] == 6236
    assert "attribution" in catalogue["quranenc:english_saheeh"]["terms"]
    assert catalogue["tanzil:en.transliteration"]["kind"] == "transliteration"
    assert "Non-commercial" in catalogue["tanzil:nl.siregar"]["terms"]


def test_per_language_takes_the_next_translations(tmp_path):
    installed = bt.build(fetch=_net(), output=tmp_path / "t.db", languages=["en"], per_language=2,
                         with_transliteration=False, log=lambda _: None)
    assert [t.key for t in installed] == ["quranenc:english_saheeh", "quranenc:english_rwwad"]


def test_incomplete_translation_is_skipped_and_others_still_install(tmp_path):
    logs = []
    installed = bt.build(fetch=_net(broken={"english_saheeh"}), output=tmp_path / "t.db", languages=["en"],
                         with_transliteration=False, log=logs.append)
    # The partial one is rejected; the next English translation replaces it.
    assert [t.key for t in installed] == ["quranenc:english_rwwad"]
    assert any("skipped english_saheeh" in line and "1 ayahs missing" in line for line in logs)


def test_unreachable_quranenc_falls_back_to_tanzil(tmp_path):
    installed = bt.build(fetch=_net(broken={"catalogue"}), output=tmp_path / "t.db", languages=["fr"],
                         with_transliteration=False, log=lambda _: None)
    assert [t.key for t in installed] == ["tanzil:fr.hamidullah"]


def test_nothing_installable_leaves_existing_database(tmp_path):
    output = tmp_path / "t.db"
    output.write_bytes(b"previous")
    with pytest.raises(bt.TranslationError):
        bt.build(fetch=_net(broken={"catalogue"}), output=output, languages=["xx"], with_transliteration=False,
                 log=lambda _: None)
    assert output.read_bytes() == b"previous"


def test_tanzil_parser_rejects_malformed_lines():
    assert bt.parse_tanzil("1|1|In the name\n# footer\n") == {(1, 1): ("In the name", None)}
    with pytest.raises(bt.TranslationError):
        bt.parse_tanzil("garbage line")


def test_tanzil_parser_keeps_mis_decoded_ellipsis_inside_the_ayah():
    # Tanzil's it.piccardo carries U+0085 (a Windows-1252 "…") mid-ayah.
    body = "3|121|ai posti di combattimento\x85 Allah è Colui\r\n3|122|Quando\n"
    assert bt.parse_tanzil(body) == {
        (3, 121): ("ai posti di combattimento\u2026 Allah è Colui", None),
        (3, 122): ("Quando", None),
    }


def test_offline_directory_build(tmp_path):
    offline = tmp_path / "offline"
    (offline / "quranenc").mkdir(parents=True)
    (offline / "quranenc" / "list.json").write_text(json.dumps({"translations": CATALOGUE[:1]}))
    (offline / "quranenc" / "english_saheeh.zip").write_bytes(quranenc_zip("english_saheeh", lambda s, a: f"EN {s}:{a}"))
    output = tmp_path / "t.db"
    code = bt.main(["--languages", "en", "--no-transliteration", "--offline-dir", str(offline), "--output", str(output)])
    assert code == 0 and output.exists()


def test_each_translation_is_one_full_file_download(tmp_path):
    net = _net()
    bt.build(fetch=net, output=tmp_path / "t.db", languages=["en", "ur"], with_transliteration=False, log=lambda _: None)
    quranenc = [url for url in net.calls if urllib.parse.urlparse(url).hostname == "quranenc.com"]
    assert quranenc == [f"{API}/translations/list", f"{DOWNLOADS}/english_saheeh.zip", f"{DOWNLOADS}/urdu_junagarhi.zip"]
    assert not any("/translation/sura/" in url for url in net.calls)


def test_quranenc_text_and_footnotes_are_stored_as_published(tmp_path):
    output = tmp_path / "t.db"
    bt.build(fetch=_net(), output=output, languages=["en"], with_transliteration=False, log=lambda _: None)
    installed = bt.load_installed(output)["quranenc:english_saheeh"]
    assert installed.version == "1.1.3"
    assert installed.ayahs[(1, 1)] == ("EN 1:1", "fn")
    assert installed.ayahs[(2, 255)] == ("EN 2:255", None)


def test_unchanged_versions_are_not_downloaded_and_the_database_is_untouched(tmp_path):
    output = tmp_path / "t.db"
    bt.build(fetch=_net(), output=output, languages=["en", "nl"], log=lambda _: None)
    stamp = output.stat().st_mtime_ns
    net = _net()
    logs = []
    bt.build(fetch=net, output=output, languages=["en", "nl"], log=logs.append)
    # Only the catalogue is read: same versions, Tanzil kept.
    assert net.calls == [f"{API}/translations/list"]
    assert output.stat().st_mtime_ns == stamp
    assert any(line.startswith("Up to date") for line in logs)


def test_a_new_version_is_downloaded_alone(tmp_path):
    output = tmp_path / "t.db"
    bt.build(fetch=_net(), output=output, languages=["en", "ur"], with_transliteration=False, log=lambda _: None)
    updated = [dict(entry) for entry in CATALOGUE]
    updated[0]["version"] = "1.1.4"
    net = _net()
    net.catalogue = updated
    net.quranenc["english_saheeh"] = lambda s, a: f"EN2 {s}:{a}"
    logs = []
    bt.build(fetch=net, output=output, languages=["en", "ur"], with_transliteration=False, log=logs.append)
    assert [url for url in net.calls if url.endswith(".zip")] == [f"{DOWNLOADS}/english_saheeh.zip"]
    installed = bt.load_installed(output)
    assert installed["quranenc:english_saheeh"].version == "1.1.4"
    assert installed["quranenc:english_saheeh"].ayahs[(1, 2)] == ("EN2 1:2", None)
    assert installed["quranenc:urdu_junagarhi"].ayahs[(1, 2)] == ("اردو 1:2", None)
    assert any("english_saheeh" in line and "(was 1.1.3)" in line for line in logs)


def test_refresh_downloads_tanzil_again(tmp_path):
    output = tmp_path / "t.db"
    bt.build(fetch=_net(), output=output, languages=["nl"], with_transliteration=False, log=lambda _: None)
    net = _net()
    bt.build(fetch=net, output=output, languages=["nl"], with_transliteration=False, refresh=True, log=lambda _: None)
    assert any("transID=nl.siregar" in url for url in net.calls)


def test_unreachable_catalogue_keeps_installed_quranenc_translations(tmp_path):
    output = tmp_path / "t.db"
    bt.build(fetch=_net(), output=output, languages=["en"], with_transliteration=False, log=lambda _: None)
    before = output.read_bytes()
    with pytest.raises(bt.TranslationError):
        bt.build(fetch=_net(broken={"catalogue"}), output=output, languages=["en"], with_transliteration=False,
                 log=lambda _: None)
    assert output.read_bytes() == before


def test_downloads_are_cached_by_version_and_the_catalogue_never(tmp_path, monkeypatch):
    served = []

    class Response(io.BytesIO):
        def __enter__(self):
            return self

        def __exit__(self, *exc):
            return False

    def urlopen(request, timeout=0):
        served.append(request.full_url)
        return Response(b"body")

    monkeypatch.setattr(bt.urllib.request, "urlopen", urlopen)
    fetch = bt.http_fetcher(tmp_path / "cache", delay=0)
    fetch(f"{API}/translations/list")
    fetch(f"{API}/translations/list")
    fetch(f"{DOWNLOADS}/english_saheeh.zip", cache_name="quranenc/english_saheeh-1.1.3.zip")
    fetch(f"{DOWNLOADS}/english_saheeh.zip", cache_name="quranenc/english_saheeh-1.1.3.zip")
    fetch(f"{DOWNLOADS}/english_saheeh.zip", cache_name="quranenc/english_saheeh-1.1.4.zip")
    assert served == [f"{API}/translations/list"] * 2 + [f"{DOWNLOADS}/english_saheeh.zip"] * 2


def test_changed_marker_is_written_only_when_the_database_changes(tmp_path):
    offline = tmp_path / "offline"
    (offline / "quranenc").mkdir(parents=True)
    (offline / "quranenc" / "list.json").write_text(json.dumps({"translations": CATALOGUE[:1]}))
    (offline / "quranenc" / "english_saheeh.zip").write_bytes(quranenc_zip("english_saheeh", lambda s, a: f"EN {s}:{a}"))
    output, marker = tmp_path / "t.db", tmp_path / "changed"
    args = ["--languages", "en", "--no-transliteration", "--offline-dir", str(offline), "--output", str(output),
            "--changed-marker", str(marker)]
    assert bt.main(args) == 0 and marker.exists()
    marker.unlink()
    assert bt.main(args) == 0 and not marker.exists()


@pytest.fixture()
def translations_db(tmp_path):
    output = tmp_path / "translations.db"
    bt.build(fetch=_net(), output=output, languages=["en", "ur"], log=lambda _: None)
    original = config.get_translations_db_path()
    config.set_translations_db_path(str(output))
    translation_service.reset_connection()
    yield output
    config.set_translations_db_path(original)
    translation_service.reset_connection()


def test_api_catalogue_and_ayahs(api_client, translations_db):
    catalogue = api_client.get("/api/translations").json()
    assert {item["key"] for item in catalogue} == {"quranenc:english_saheeh", "quranenc:urdu_junagarhi", "tanzil:en.transliteration"}

    response = api_client.get(
        "/api/translations/ayahs",
        params={"keys": "quranenc:english_saheeh,quranenc:urdu_junagarhi,unknown", "refs": "1:1-3,2:255"},
    )
    assert response.status_code == 200
    body = response.json()
    assert [meta["key"] for meta in body["translations"]] == ["quranenc:english_saheeh", "quranenc:urdu_junagarhi"]
    # The reader shows each text with its source and published version.
    assert [(meta["source"], meta["version"]) for meta in body["translations"]] == [("quranenc", "1.1.3"), ("quranenc", "1.0.0")]
    assert [(a["surah"], a["ayah"]) for a in body["ayahs"]] == [(1, 1), (1, 2), (1, 3), (2, 255)]
    first = body["ayahs"][0]["texts"]
    assert first[0] == {"key": "quranenc:english_saheeh", "text": "EN 1:1", "footnotes": "fn"}
    assert first[1]["text"] == "اردو 1:1"
    assert body["ayahs"][3]["texts"][0]["text"] == "EN 2:255"


def test_api_rejects_bad_refs_and_caps_size(api_client, translations_db):
    assert api_client.get("/api/translations/ayahs", params={"keys": "x", "refs": "2:abc"}).status_code == 422
    assert api_client.get("/api/translations/ayahs", params={"keys": "x", "refs": "115:1"}).status_code == 422
    assert api_client.get("/api/translations/ayahs", params={"keys": "x", "refs": "2:1-286,3:1-200"}).status_code == 422


def test_api_without_database_is_empty(api_client, tmp_path):
    original = config.get_translations_db_path()
    config.set_translations_db_path(str(tmp_path / "missing.db"))
    translation_service.reset_connection()
    try:
        assert api_client.get("/api/translations").json() == []
        body = api_client.get("/api/translations/ayahs", params={"keys": "quranenc:english_saheeh", "refs": "1:1"}).json()
        assert body == {"translations": [], "ayahs": []}
    finally:
        config.set_translations_db_path(original)
        translation_service.reset_connection()


def test_preferences_store_up_to_three_translations(api_client):
    response = api_client.patch("/api/user/preferences", json={"translations": ["quranenc:english_saheeh", "tanzil:en.transliteration"]})
    assert response.status_code == 200
    assert api_client.get("/api/user/preferences").json()["translations"] == ["quranenc:english_saheeh", "tanzil:en.transliteration"]
    assert api_client.patch("/api/user/preferences", json={"translations": ["a", "b", "c", "d"]}).status_code == 422
    assert api_client.patch("/api/user/preferences", json={"translations": []}).json()["translations"] == []
