"""Settings -> Kiosks: voice, sounds and options reach every Android kiosk."""

from __future__ import annotations

import re
from pathlib import Path
from unittest import mock

import pytest

from app.desktop.kiosk_site import kiosk_summary, match_files
from app.services import kiosk_site as svc
from tests import test_kiosk_help

ROOT = Path(__file__).resolve().parents[1]
KIOSK = ROOT / "android-kiosk/app/src/main"
MP3 = b"ID3" + b"\x00" * 60
WAV = b"RIFF\x24\x00\x00\x00WAVE" + b"\x00" * 60


@pytest.fixture()
def site(tmp_path):
    case = test_kiosk_help.KioskHelpTests("test_the_desk_sees_the_call_with_photo_and_voice_and_answers")
    with mock.patch.object(svc, "media_dir", return_value=tmp_path):
        case.setUp()
        yield case
        case.tearDown()
        case.doCleanups()


def upload(site, where, raw, headers=None):
    return site.client.post(f"/settings/kiosks/media/{where}", headers=headers or site.admin, files={"file": ("x.bin", raw)})


def beat(site, **extra):
    return site.client.post("/kiosk/v1/heartbeat", headers=site.kiosk, json={"app_version": "0.3.0", **extra}).json()


def test_an_uploaded_voice_reaches_the_kiosk(site):
    before = beat(site)["site_version"]
    assert upload(site, "sw/paid", MP3).status_code == 200
    after = beat(site, site_version=before)["site_version"]
    assert after and after != before
    got = site.client.get("/kiosk/v1/site", headers=site.kiosk).json()
    [file] = got["files"]
    assert got["version"] == after and file["name"] == "sw/paid.mp3"
    assert site.client.get(file["url"], headers=site.kiosk).content == MP3
    [kiosk] = site.client.get("/settings/kiosks", headers=site.admin).json()["kiosks"]
    assert not kiosk["current"]
    beat(site, site_version=after)
    [kiosk] = site.client.get("/settings/kiosks", headers=site.admin).json()["kiosks"]
    assert kiosk["current"]


def test_a_new_recording_replaces_the_old_one_whatever_its_format(site):
    upload(site, "sounds/tap", MP3)
    upload(site, "sounds/tap", WAV)
    assert [f["name"] for f in svc.files()] == ["sounds/tap.wav"]
    assert site.client.delete("/settings/kiosks/media/sounds/tap", headers=site.admin).status_code == 200
    assert svc.files() == []


def test_only_real_sounds_with_known_names_are_kept(site):
    assert upload(site, "en/paid", b"MZ this is a program").status_code == 422
    assert upload(site, "en/paid", b"").status_code == 422
    assert upload(site, "en/paid", MP3 + b"\x00" * svc.MAX_BYTES).status_code == 413
    assert upload(site, "en/other", MP3).status_code == 404
    assert upload(site, "en/..%2f..%2fpaid", MP3).status_code in (404, 405)
    assert svc.files() == []


def test_only_settings_managers_change_it_and_kiosks_only_read(site):
    for headers in (site.desk, site.kiosk):
        assert upload(site, "en/paid", MP3, headers).status_code == 403
        assert site.client.put("/settings/kiosks", headers=headers, json={"options": {"volume": 1}}).status_code == 403


def test_options_reach_the_kiosk_and_none_leaves_the_choice_to_it(site):
    put = lambda options: site.client.put("/settings/kiosks", headers=site.admin, json={"options": options})
    assert put({"look": "light", "volume": 40, "receipt_footer": " Asante \n\n Karibu tena "}).status_code == 200
    got = site.client.get("/kiosk/v1/site", headers=site.kiosk).json()["options"]
    assert (got["look"], got["volume"], got["receipt_footer"], got["voice_enabled"]) == ("light", 40, "Asante\nKaribu tena", None)
    assert put({"volume": None}).json()["options"]["volume"] is None
    for bad in ({"volume": 101}, {"look": "pink"}, {"voice_enabled": "yes"}, {"nothing": 1}):
        assert put(bad).status_code == 422, bad


def test_a_storage_problem_never_stops_the_heartbeat(site):
    with mock.patch.object(svc, "version", side_effect=OSError("disk")):
        answer = beat(site)
    assert answer["ok"] and answer["site_version"] is None


def test_the_sentences_are_the_ones_the_kiosk_speaks():
    def strings(folder):
        text = (KIOSK / f"res/{folder}/strings.xml").read_text(encoding="utf-8")
        return {k: re.sub(r"%\d\$s", "…", v.replace("\\'", "'")) for k, v in re.findall(r'name="(voice_\w+)">(.*?)</string>', text)}

    kotlin = (KIOSK / "kotlin/com/zirp/kiosk/audio/VoiceGuide.kt").read_text(encoding="utf-8")
    sounds = (KIOSK / "kotlin/com/zirp/kiosk/audio/Sounds.kt").read_text(encoding="utf-8")
    english, kiswahili = strings("values"), strings("values-sw")
    assert list(svc.PROMPTS) == [(key, label, english[res], kiswahili[res]) for key, res, label in
                                 re.findall(r'^    [A-Z_]+\("(\w+)", R\.string\.(\w+), "(.*?)"\)', kotlin, re.M)]
    assert list(svc.SOUNDS) == re.findall(r'^    [A-Z]+\("(\w+)", R\.raw\.\w+, "(.*?)"\)', sounds, re.M)
    options = (ROOT / "android-kiosk/api/src/main/kotlin/com/zirp/kiosk/api/SiteKiosk.kt").read_text(encoding="utf-8")
    for name in svc.OPTIONS:
        assert f'"{name}"' in options or f"val {name}:" in options, name


def test_the_kiosks_voice_page_fills_every_amount():
    """A sentence with two amounts got one and the page crashed as it opened."""
    needed = max(len(set(re.findall(r"%(\d)\$s", (KIOSK / f"res/{f}/strings.xml").read_text(encoding="utf-8").split(name)[1].split("</string>")[0])))
                 for f in ("values", "values-sw") for name in ('"voice_note_accepted"',))
    page = (KIOSK / "kotlin/com/zirp/kiosk/ui/VoiceActivity.kt").read_text(encoding="utf-8")
    given = re.search(r"voice\.sentence\(prompt, language, (.*?)\)", page).group(1).split(",")
    assert needed == len(given) == 2


def test_a_folder_of_recordings_is_matched_by_name():
    files = [Path(p) for p in ("v/en/paid.mp3", "v/sw_paid.m4a", "v/tap.wav", "v/en/tap.wav", "v/en/paid.txt", "v/holiday.mp3")]
    assert {(f, n) for f, n, _ in match_files(files, {"paid"}, {"tap"})} == {("en", "paid"), ("sw", "paid"), ("sounds", "tap")}
    assert "needs the new kiosk app" in kiosk_summary([{"name": "Exit", "current": False, "supported": False}])
