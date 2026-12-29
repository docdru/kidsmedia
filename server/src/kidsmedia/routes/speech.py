"""Read aloud: the rendered speech files for the tablet and the admin, and the admin's status
of voices and files (SPEC §14.3).

Like media, the bytes are served via X-Accel-Redirect from `/_media/_speech/`, so nginx needs
no change; with ACCEL_REDIRECT=false the app serves them itself.
"""

import tempfile
from pathlib import Path
from typing import Any

from fastapi import APIRouter, Depends, Query, Request, Response
from fastapi.concurrency import run_in_threadpool
from fastapi.responses import FileResponse
from sqlalchemy import Connection

from kidsmedia import speech, webdav
from kidsmedia.config import Settings
from kidsmedia.deps import (
    Admin,
    Device,
    get_conn,
    get_pack_folder,
    get_settings,
    need_pack_folder,
    require_admin,
    require_admin_csrf,
    require_device,
)
from kidsmedia.errors import ApiError

router = APIRouter(prefix="/api")

CACHE = "private, max-age=31536000, immutable"  # content-addressed: a key never changes
AUDIO: dict[int | str, dict[str, Any]] = {200: {"content": {"audio/mp4": {}}}}


def get_worker(request: Request) -> speech.SpeechWorker:
    worker: speech.SpeechWorker = request.app.state.speech
    return worker


def serve_speech(settings: Settings, key: str) -> Response:
    """One speech file. The key format is checked strictly, which also rules out paths."""
    if not speech.KEY_RE.match(key):
        raise ApiError(404, "speech_not_found")
    path = speech.speech_file(settings, key)
    if not path.is_file():
        raise ApiError(404, "speech_not_found")
    if settings.accel_redirect:
        return Response(
            headers={"X-Accel-Redirect": f"/_media/_speech/{key}.m4a", "Cache-Control": CACHE},
            media_type="audio/mp4",
        )
    return FileResponse(path, media_type="audio/mp4", headers={"Cache-Control": CACHE})


@router.get("/speech/{key}.m4a", tags=["device: activities"], responses=AUDIO)
def device_speech(
    key: str,
    _: Device = Depends(require_device),
    settings: Settings = Depends(get_settings),
) -> Response:
    """A rendered text (the `audio` URLs in GET /api/activities)."""
    return serve_speech(settings, key)


@router.get("/admin/speech", response_model=speech.SpeechStatus, tags=["admin: activities"])
def speech_status(
    _: Admin = Depends(require_admin),
    conn: Connection = Depends(get_conn, scope="function"),
    settings: Settings = Depends(get_settings),
    worker: speech.SpeechWorker = Depends(get_worker),
) -> speech.SpeechStatus:
    """The voice per language with its licence and attribution, and how many of the spoken
    texts of all worlds are rendered, pending or failed (since the last start)."""
    return speech.status(conn, settings, worker)


@router.get(
    "/admin/speech/webdav", response_model=speech.WebDavVoicesOut, tags=["admin: activities"]
)
async def list_webdav_voices(
    _: Admin = Depends(require_admin),
    settings: Settings = Depends(get_settings),
    folder: webdav.PackFolder | None = Depends(get_pack_folder),
) -> speech.WebDavVoicesOut:
    """The Piper voices in the WebDAV folder (§13.5a, §14.3): `<id>.onnx` with its
    `<id>.onnx.json`. Nothing is installed."""
    try:
        found = await need_pack_folder(folder).voices()
    except webdav.WebDavError as exc:
        raise ApiError(exc.status_code, exc.reason, **exc.params) from exc
    infos = {i.id: i for i in speech.manifest(settings)}
    out: list[speech.WebDavVoice] = []
    for v in found:
        info = infos.get(v.id)
        present = speech.find_model(settings, v.id)
        out.append(
            speech.WebDavVoice(
                voice=v.id,
                lang=speech.voice_lang(settings, v.id),
                size=v.size,
                modified=v.modified,
                installed=present is not None and present[1] == "data",
                license=info.license if info else None,
                attribution=info.attribution if info else None,
            )
        )
    return speech.WebDavVoicesOut(voices=out)


@router.post(
    "/admin/speech/webdav/install",
    response_model=speech.VoiceInstalled,
    tags=["admin: activities"],
)
async def install_webdav_voice(
    voice: str = Query(max_length=100),
    _: Admin = Depends(require_admin_csrf),
    conn: Connection = Depends(get_conn, scope="function"),
    settings: Settings = Depends(get_settings),
    worker: speech.SpeechWorker = Depends(get_worker),
    folder: webdav.PackFolder | None = Depends(get_pack_folder),
) -> speech.VoiceInstalled:
    """Download a voice from the WebDAV folder into data/voices/ and use it at once (§14.3):
    the texts it has no file for yet are queued, no restart needed."""
    source = need_pack_folder(folder)
    try:
        settings.voices_dir.mkdir(parents=True, exist_ok=True)
        with tempfile.TemporaryDirectory(
            dir=settings.voices_dir, prefix=speech.INSTALL_PREFIX
        ) as tmp:
            # Fixed names: the voice's id is only used once it has been checked.
            model, config = Path(tmp) / "voice.onnx", Path(tmp) / "voice.onnx.json"
            with model.open("wb") as m, config.open("wb") as c:
                await source.download_voice(
                    voice, m, c, speech.MAX_VOICE_BYTES, speech.MAX_VOICE_CONFIG_BYTES
                )
            await run_in_threadpool(
                speech.install_voice, settings, voice, model, config, worker.render
            )
    except webdav.WebDavError as exc:
        raise ApiError(exc.status_code, exc.reason, **exc.params) from exc
    except speech.VoiceError as exc:
        raise ApiError(422, exc.reason, **exc.params) from exc
    except OSError as exc:  # e.g. data/voices belongs to another user, or the disk is full
        speech.log.warning("speech: can't store voice %s: %s", voice, exc)
        raise ApiError(500, "voice_not_saved") from exc
    speech.log.info("speech: installed voice %s from WebDAV", voice)
    worker.forget_failures()
    worker.enqueue_all(conn)
    chosen = speech.chosen_voices(settings)
    return speech.VoiceInstalled(
        voice=voice,
        lang=speech.voice_lang(settings, voice),
        used=any(v is not None and v.id == voice for v in chosen.values()),
    )


@router.get("/admin/speech/{key}.m4a", tags=["admin: activities"], responses=AUDIO)
def admin_speech(
    key: str,
    _: Admin = Depends(require_admin),
    settings: Settings = Depends(get_settings),
) -> Response:
    """A rendered text, for the editor's play buttons (the `audio` URLs in WorldFull)."""
    return serve_speech(settings, key)
