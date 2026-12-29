"""Story packs and voices on a WebDAV folder (SPEC §13.5a, §14.3): listing, dry run, import,
install, errors."""

import hashlib
import json
from collections.abc import Iterator
from pathlib import Path
from typing import Any
from urllib.parse import unquote

import httpx
import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from kidsmedia import speech, webdav
from kidsmedia.clock import FixedClock
from kidsmedia.config import Settings
from kidsmedia.deps import get_pack_folder
from kidsmedia.main import create_app
from tests.conftest import ADMIN_PASSWORD
from tests.test_activities_api import import_json, make_zip, pack
from tests.test_speech import JOY, fake_render, fake_voice

URL = "https://dav.example.com/seafdav/Kidsmedia%20Packs/"
FOLDER = "/seafdav/Kidsmedia Packs/"


class FakeDav:
    """A WebDAV folder with Basic auth (user `dad`, password `secret`)."""

    def __init__(self) -> None:
        self.files: dict[str, bytes] = {}
        self.requests: list[httpx.Request] = []

    def handler(self, request: httpx.Request) -> httpx.Response:
        self.requests.append(request)
        if request.headers.get("Authorization") != httpx.BasicAuth("dad", "secret")._auth_header:
            return httpx.Response(401)
        path = unquote(request.url.path)
        if request.method == "PROPFIND":
            assert path == FOLDER and request.headers["Depth"] == "1"
            return httpx.Response(207, content=self.listing())
        if request.method == "GET" and path.startswith(FOLDER):
            data = self.files.get(path[len(FOLDER) :])
            return httpx.Response(200, content=data) if data is not None else httpx.Response(404)
        return httpx.Response(405)

    def listing(self) -> bytes:
        def entry(href: str, size: int | None, collection: bool) -> str:
            kind = "<d:collection/>" if collection else ""
            length = f"<d:getcontentlength>{size}</d:getcontentlength>" if size is not None else ""
            return (
                f"<d:response><d:href>{href}</d:href><d:propstat><d:prop>"
                f"<d:resourcetype>{kind}</d:resourcetype>{length}"
                "<d:getlastmodified>Sun, 22 Nov 2026 09:00:00 GMT</d:getlastmodified>"
                "</d:prop><d:status>HTTP/1.1 200 OK</d:status></d:propstat></d:response>"
            )

        rows = [entry("/seafdav/Kidsmedia%20Packs/", None, True)]
        rows.append(entry("/seafdav/Kidsmedia%20Packs/old/", None, True))
        rows.append(entry("/seafdav/Kidsmedia%20Packs/notes.txt", 3, False))
        rows += [
            entry(f"/seafdav/Kidsmedia%20Packs/{name.replace(' ', '%20')}", len(data), False)
            for name, data in self.files.items()
        ]
        return ('<d:multistatus xmlns:d="DAV:">' + "".join(rows) + "</d:multistatus>").encode()


@pytest.fixture
def dav() -> FakeDav:
    return FakeDav()


@pytest.fixture
def dav_settings(settings: Settings) -> Settings:
    return settings.model_copy(update={"packs_webdav_url": URL})


@pytest.fixture
def dav_admin(dav_settings: Settings, clock: FixedClock, dav: FakeDav) -> Iterator[TestClient]:
    app: FastAPI = create_app(dav_settings, clock)
    folder = webdav.PackFolder(URL, "dad", "secret", transport=httpx.MockTransport(dav.handler))
    app.dependency_overrides[get_pack_folder] = lambda: folder
    app.state.speech.render = fake_render
    with TestClient(app) as c:
        r = c.post("/api/admin/login", json={"username": "admin", "password": ADMIN_PASSWORD})
        c.headers["X-CSRF-Token"] = r.json()["csrf_token"]
        yield c


def pack_zip(slug: str = "ghost-clock") -> bytes:
    return make_zip({f"{slug}/world.json": json.dumps(pack(slug)).encode()})


def test_lists_only_the_zips_in_the_folder(dav_admin: TestClient, dav: FakeDav) -> None:
    dav.files = {"b pack.zip": pack_zip(), "A.ZIP": pack_zip("other")}
    assert dav_admin.get("/api/admin/activities").json()["webdav"] is True
    r = dav_admin.get("/api/admin/worlds/webdav")
    assert r.status_code == 200, r.text
    packs = r.json()["packs"]
    assert [p["name"] for p in packs] == ["A.ZIP", "b pack.zip"]
    assert packs[1]["size"] == len(dav.files["b pack.zip"])
    assert packs[1]["modified"].startswith("2026-11-22T09:00:00")


def test_dry_run_then_import(dav_admin: TestClient, dav: FakeDav) -> None:
    dav.files = {"ghost clock.zip": pack_zip()}
    url = "/api/admin/worlds/webdav/import"
    r = dav_admin.post(url, params={"name": "ghost clock.zip", "dry_run": "true"})
    assert r.status_code == 200, r.text
    assert r.json()["slug"] == "ghost-clock" and r.json()["world_id"] is None
    assert dav_admin.get("/api/admin/activities").json()["worlds"] == []

    r = dav_admin.post(url, params={"name": "ghost clock.zip"})
    assert r.status_code == 200, r.text
    assert r.json()["world_id"] is not None and r.json()["complete"] is True
    assert [w["slug"] for w in dav_admin.get("/api/admin/activities").json()["worlds"]] == [
        "ghost-clock"
    ]
    # Asked for exactly that file, with the login.
    get = [q for q in dav.requests if q.method == "GET"][-1]
    assert get.url.raw_path == b"/seafdav/Kidsmedia%20Packs/ghost%20clock.zip"


def test_invalid_pack_is_reported_like_an_upload(dav_admin: TestClient, dav: FakeDav) -> None:
    dav.files = {"broken.zip": make_zip({"readme.txt": b"hi"})}
    r = dav_admin.post("/api/admin/worlds/webdav/import", params={"name": "broken.zip"})
    assert r.status_code == 422
    assert r.json()["reason"] == "invalid_pack"


@pytest.mark.parametrize("name", ["../x.zip", "a/b.zip", "a\\b.zip", ".hidden.zip", "pack.txt"])
def test_names_outside_the_folder_are_refused(
    dav_admin: TestClient, dav: FakeDav, name: str
) -> None:
    r = dav_admin.post("/api/admin/worlds/webdav/import", params={"name": name})
    assert r.status_code == 422, r.text
    assert r.json()["reason"] == "invalid_name"
    assert dav.requests == []


def test_missing_pack(dav_admin: TestClient) -> None:
    r = dav_admin.post("/api/admin/worlds/webdav/import", params={"name": "gone.zip"})
    assert r.status_code == 404
    assert r.json() == {"reason": "webdav_pack_not_found", "params": {"name": "gone.zip"}}


def test_too_large(dav_admin: TestClient, dav: FakeDav, monkeypatch: pytest.MonkeyPatch) -> None:
    from kidsmedia.routes import activities_admin

    monkeypatch.setattr(activities_admin, "MAX_PACK_BYTES", 1024 * 1024)
    dav.files = {"big.zip": b"PK" + b"\0" * (1024 * 1024)}
    r = dav_admin.post("/api/admin/worlds/webdav/import", params={"name": "big.zip"})
    assert r.status_code == 413
    assert r.json()["reason"] == "pack_too_large"


def test_wrong_login(dav_settings: Settings, clock: FixedClock, dav: FakeDav) -> None:
    app = create_app(dav_settings, clock)
    folder = webdav.PackFolder(URL, "dad", "wrong", transport=httpx.MockTransport(dav.handler))
    app.dependency_overrides[get_pack_folder] = lambda: folder
    with TestClient(app) as c:
        c.post("/api/admin/login", json={"username": "admin", "password": ADMIN_PASSWORD})
        r = c.get("/api/admin/worlds/webdav")
    assert r.status_code == 502
    assert r.json() == {"reason": "webdav_auth_failed", "params": {"status": 401}}


def test_unreachable(dav_settings: Settings, clock: FixedClock) -> None:
    def fail(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("no route", request=request)

    app = create_app(dav_settings, clock)
    folder = webdav.PackFolder(URL, "dad", "secret", transport=httpx.MockTransport(fail))
    app.dependency_overrides[get_pack_folder] = lambda: folder
    with TestClient(app) as c:
        c.post("/api/admin/login", json={"username": "admin", "password": ADMIN_PASSWORD})
        r = c.get("/api/admin/worlds/webdav")
    assert r.status_code == 502
    assert r.json()["reason"] == "webdav_unreachable"


def test_not_configured(admin: TestClient) -> None:
    assert admin.get("/api/admin/activities").json()["webdav"] is False
    r = admin.get("/api/admin/worlds/webdav")
    assert r.status_code == 409
    assert r.json()["reason"] == "webdav_not_configured"
    r = admin.post("/api/admin/worlds/webdav/import", params={"name": "a.zip"})
    assert r.json()["reason"] == "webdav_not_configured"


def test_needs_admin_and_csrf(dav_admin: TestClient) -> None:
    token = dav_admin.headers.pop("X-CSRF-Token")
    r = dav_admin.post("/api/admin/worlds/webdav/import", params={"name": "a.zip"})
    assert r.status_code == 403 and r.json()["reason"] == "csrf_failed"
    dav_admin.headers["X-CSRF-Token"] = token
    dav_admin.post("/api/admin/logout")
    assert dav_admin.get("/api/admin/worlds/webdav").status_code == 401


def test_listing_with_a_doctype_is_refused() -> None:
    raw = b'<?xml version="1.0"?><!DOCTYPE x [<!ENTITY a "aaaa">]><d:multistatus xmlns:d="DAV:"/>'
    with pytest.raises(webdav.WebDavError) as err:
        webdav.parse_listing(raw, "/")
    assert err.value.reason == "webdav_bad_listing"


@pytest.mark.parametrize(
    ("url", "ok"),
    [
        ("https://dav.example.com/packs", True),
        ("http://192.168.1.5/dav/", True),
        ("http://localhost:8080/dav/", True),
        ("http://dav.example.com/packs/", False),
        ("https://dad:pw@dav.example.com/packs/", False),
        ("ftp://dav.example.com/", False),
    ],
)
def test_url_check(url: str, ok: bool, tmp_path: Path) -> None:
    if ok:
        assert Settings(data_dir=tmp_path, packs_webdav_url=url).packs_webdav_url.endswith("/")
    else:
        with pytest.raises(ValueError):
            Settings(data_dir=tmp_path, packs_webdav_url=url)


# ---- voices (§14.3) ----

LIST = "/api/admin/speech/webdav"
INSTALL = "/api/admin/speech/webdav/install"
CONFIG = json.dumps(
    {"audio": {"sample_rate": 22050}, "num_symbols": 256, "phoneme_id_map": {"a": [1]}}
).encode()
MODEL = b"\x08\x07 a model"


@pytest.fixture
def joy(dav: FakeDav, monkeypatch: pytest.MonkeyPatch) -> FakeDav:
    """JOY in the folder, with the fake files' sha256 pinned instead of the real ones."""
    dav.files = {f"{JOY}.onnx": MODEL, f"{JOY}.onnx.json": CONFIG}
    pinned = {name: hashlib.sha256(data).hexdigest() for name, data in dav.files.items()}
    monkeypatch.setattr(speech, "_pinned_sha256", lambda v: pinned if v == JOY else {})
    return dav


def greek_pack() -> dict[str, Any]:
    body: dict[str, Any] = json.loads(json.dumps(pack()).replace('"en"', '"el"'))
    return body


def leftovers(settings: Settings) -> list[str]:
    return [p.name for p in settings.voices_dir.glob(".*")]


def test_lists_voices_with_both_files(dav_admin: TestClient, dav: FakeDav) -> None:
    dav.files = {
        f"{JOY}.onnx": MODEL,
        f"{JOY}.onnx.json": CONFIG,
        "de_DE-anna-high.onnx": MODEL,
        "de_DE-anna-high.onnx.json": CONFIG,
        "en_GB-alone-low.onnx": MODEL,  # no config
        "fr_FR-alone-low.onnx.json": CONFIG,  # no model
        ".hidden.onnx": MODEL,
        ".hidden.onnx.json": CONFIG,
        "a pack.zip": b"PK",
    }
    r = dav_admin.get(LIST)
    assert r.status_code == 200, r.text
    voices = r.json()["voices"]
    assert [(v["voice"], v["lang"], v["installed"]) for v in voices] == [
        ("de_DE-anna-high", "de", False),
        (JOY, "el", False),
    ]
    assert voices[1]["license"] == "CC BY-NC 4.0" and voices[1]["size"] == len(MODEL)
    assert voices[0]["license"] is None
    # The pack list shows only the zip.
    packs = dav_admin.get("/api/admin/worlds/webdav").json()["packs"]
    assert [p["name"] for p in packs] == ["a pack.zip"]


def test_install_uses_the_voice_without_a_restart(
    dav_admin: TestClient,
    dav_settings: Settings,
    joy: FakeDav,
) -> None:
    import_json(dav_admin, greek_pack())
    worker: speech.SpeechWorker = dav_admin.app.state.speech  # type: ignore[attr-defined]
    worker.render, worker.enabled = fake_render, True
    assert speech.chosen_voices(dav_settings)["el"] is None

    r = dav_admin.post(INSTALL, params={"voice": JOY})
    assert r.status_code == 200, r.text
    assert r.json() == {"voice": JOY, "lang": "el", "used": True}
    assert (dav_settings.voices_dir / f"{JOY}.onnx").read_bytes() == MODEL
    assert (dav_settings.voices_dir / f"{JOY}.onnx.json").read_bytes() == CONFIG
    assert leftovers(dav_settings) == []
    assert dav_admin.get(LIST).json()["voices"][0]["installed"] is True

    assert worker.queued() != []
    worker.drain()
    status = dav_admin.get("/api/admin/speech").json()
    assert status["pending"] == 0 and status["rendered"] > 0
    el = next(v for v in status["voices"] if v["lang"] == "el")
    assert el["voice"] == JOY and el["source"] == "data"


def test_installing_again_retries_failed_texts(
    dav_admin: TestClient,
    joy: FakeDav,
) -> None:
    import_json(dav_admin, greek_pack())
    worker: speech.SpeechWorker = dav_admin.app.state.speech  # type: ignore[attr-defined]

    def broken(voice: speech.Voice, text: str, out: Path) -> None:
        raise RuntimeError("no audio")

    worker.enabled = True
    dav_admin.post(INSTALL, params={"voice": JOY})
    worker.render = broken
    worker.drain()
    assert worker.failed() and not worker.queued()
    worker.render = fake_render
    dav_admin.post(INSTALL, params={"voice": JOY})
    assert worker.queued() and not worker.failed()


def test_a_voice_that_isnt_the_first_choice_is_reported(
    dav_admin: TestClient,
    dav_settings: Settings,
    dav: FakeDav,
) -> None:
    fake_voice(dav_settings.voices_dir, JOY)
    dav.files = {"el_GR-other-low.onnx": MODEL, "el_GR-other-low.onnx.json": CONFIG}
    r = dav_admin.post(INSTALL, params={"voice": "el_GR-other-low"})
    assert r.json() == {"voice": "el_GR-other-low", "lang": "el", "used": False}


@pytest.mark.parametrize(
    ("model", "config", "reason"),
    [
        (b"another model", CONFIG, "voice_checksum"),
        (MODEL, CONFIG + b" ", "voice_checksum"),
        (MODEL, b"<html>", "invalid_voice"),
        (MODEL, b"\xff\xfe", "invalid_voice"),
        (MODEL, b"[]", "invalid_voice"),
        (MODEL, b"{}", "invalid_voice"),
        (MODEL, b'{"audio": {}, "phoneme_id_map": {}}', "invalid_voice"),
        (
            MODEL,
            b'{"audio": {"sample_rate": 22050}, "num_symbols": 256, "phoneme_id_map": {}}',
            "invalid_voice",
        ),
    ],
)
def test_a_bad_voice_changes_nothing(
    dav_admin: TestClient,
    dav_settings: Settings,
    joy: FakeDav,
    model: bytes,
    config: bytes,
    reason: str,
) -> None:
    joy.files = {f"{JOY}.onnx": model, f"{JOY}.onnx.json": config}
    r = dav_admin.post(INSTALL, params={"voice": JOY})
    assert r.status_code == 422, r.text
    assert r.json()["reason"] == reason
    assert list(dav_settings.voices_dir.iterdir()) == []


def test_a_voice_that_doesnt_render_keeps_the_old_one(
    dav_admin: TestClient, dav_settings: Settings, joy: FakeDav
) -> None:
    fake_voice(dav_settings.voices_dir, JOY)

    def broken(voice: speech.Voice, text: str, out: Path) -> None:
        assert voice.model.read_bytes() == MODEL
        assert voice.model.with_name(f"{voice.model.name}.json").read_bytes() == CONFIG
        raise RuntimeError("not an onnx model")

    dav_admin.app.state.speech.render = broken  # type: ignore[attr-defined]
    r = dav_admin.post(INSTALL, params={"voice": JOY})
    assert r.status_code == 422 and r.json()["reason"] == "invalid_voice"
    assert (dav_settings.voices_dir / f"{JOY}.onnx").read_bytes() == b"not a model"
    assert (dav_settings.voices_dir / f"{JOY}.onnx.json").read_text() == "{}"
    assert leftovers(dav_settings) == []


@pytest.mark.parametrize("reinstall", [True, False])
def test_a_failed_move_changes_nothing(
    dav_admin: TestClient,
    dav_settings: Settings,
    joy: FakeDav,
    monkeypatch: pytest.MonkeyPatch,
    reinstall: bool,
) -> None:
    if reinstall:
        fake_voice(dav_settings.voices_dir, JOY)
    replace = Path.replace

    def fail_on_the_model(self: Path, target: Path) -> Path:
        if target == dav_settings.voices_dir / f"{JOY}.onnx":
            raise OSError("disk error")
        return replace(self, target)

    monkeypatch.setattr(Path, "replace", fail_on_the_model)
    r = dav_admin.post(INSTALL, params={"voice": JOY})
    assert r.status_code == 500 and r.json()["reason"] == "voice_not_saved"
    files = {p.name: p.read_bytes() for p in dav_settings.voices_dir.iterdir()}
    old = {f"{JOY}.onnx": b"not a model", f"{JOY}.onnx.json": b"{}"}
    assert files == (old if reinstall else {})


def test_joy_is_pinned_in_the_servers_own_manifest() -> None:
    assert set(speech._pinned_sha256(JOY)) == {f"{JOY}.onnx", f"{JOY}.onnx.json"}
    assert speech._pinned_sha256("de_DE-anna-high") == {}


@pytest.mark.parametrize("voice", ["../x", "a/b", "a\\b", ".hidden", "a..b", "ä", ""])
def test_odd_names_are_refused(dav_admin: TestClient, dav: FakeDav, voice: str) -> None:
    r = dav_admin.post(INSTALL, params={"voice": voice})
    assert r.status_code == 422 and r.json()["reason"] == "invalid_name"
    assert dav.requests == []


def test_missing_voice(dav_admin: TestClient) -> None:
    r = dav_admin.post(INSTALL, params={"voice": JOY})
    assert r.status_code == 404
    assert r.json() == {"reason": "webdav_voice_not_found", "params": {"name": f"{JOY}.onnx.json"}}


def test_a_voice_over_the_limit(
    dav_admin: TestClient,
    dav_settings: Settings,
    joy: FakeDav,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(speech, "MAX_VOICE_BYTES", 4)
    r = dav_admin.post(INSTALL, params={"voice": JOY})
    assert r.status_code == 413 and r.json()["reason"] == "voice_too_large"
    assert list(dav_settings.voices_dir.iterdir()) == []


def test_a_folder_that_cant_be_written(
    dav_admin: TestClient,
    dav_settings: Settings,
    joy: FakeDav,
) -> None:
    dav_settings.voices_dir.write_text("a file, not a folder")
    r = dav_admin.post(INSTALL, params={"voice": JOY})
    assert r.status_code == 500 and r.json()["reason"] == "voice_not_saved"


def test_start_up_deletes_interrupted_downloads(settings: Settings, clock: FixedClock) -> None:
    fake_voice(settings.voices_dir, JOY)
    (settings.voices_dir / f"{speech.INSTALL_PREFIX}abc").mkdir()
    (settings.voices_dir / f"{speech.INSTALL_PREFIX}abc" / "model").write_bytes(MODEL)
    with TestClient(create_app(settings, clock)):
        pass
    assert sorted(p.name for p in settings.voices_dir.iterdir()) == [
        f"{JOY}.onnx",
        f"{JOY}.onnx.json",
    ]


def test_not_configured_and_needs_admin(admin: TestClient) -> None:
    assert admin.get(LIST).json()["reason"] == "webdav_not_configured"
    assert admin.post(INSTALL, params={"voice": JOY}).json()["reason"] == "webdav_not_configured"
    token = admin.headers.pop("X-CSRF-Token")
    r = admin.post(INSTALL, params={"voice": JOY})
    assert r.status_code == 403 and r.json()["reason"] == "csrf_failed"
    admin.headers["X-CSRF-Token"] = token
    admin.post("/api/admin/logout")
    assert admin.get(LIST).status_code == 401


def test_voices_with_a_wrong_login(
    dav_settings: Settings,
    clock: FixedClock,
    dav: FakeDav,
) -> None:
    app = create_app(dav_settings, clock)
    folder = webdav.PackFolder(URL, "dad", "wrong", transport=httpx.MockTransport(dav.handler))
    app.dependency_overrides[get_pack_folder] = lambda: folder
    with TestClient(app) as c:
        c.post("/api/admin/login", json={"username": "admin", "password": ADMIN_PASSWORD})
        assert c.get(LIST).json()["reason"] == "webdav_auth_failed"
