from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import select

from kidsmedia.audio_outputs import MAX_OUTPUTS_PER_DEVICE
from kidsmedia.clock import FixedClock
from kidsmedia.config import Settings
from kidsmedia.db import devices, make_engine
from kidsmedia.security import RateLimiter


def bearer(token: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {token}"}


def test_pairing_flow(admin: TestClient, settings: Settings) -> None:
    created = admin.post("/api/admin/devices", json={"name": "Kids tablet"}).json()
    assert created["status"] == "waiting_for_pairing"
    code = created["pairing"]["code"]
    assert len(code) == 8 and code.isdigit()

    r = admin.post("/api/pair", json={"code": code, "app_version": "1.0.0"})
    token = r.json()["token"]
    assert r.json()["profile_id"] == 1
    me = admin.get("/api/me", headers=bearer(token)).json()
    assert me["name"] == "Kids tablet" and me["time_zone"] == "Europe/Berlin"

    # single use
    assert admin.post("/api/pair", json={"code": code}).json()["reason"] == "invalid_pairing_code"
    listed = admin.get("/api/admin/devices").json()
    assert listed[0]["status"] == "active" and listed[0]["pairing"] is None
    assert listed[0]["app_version"] == "1.0.0"
    # stored hashed (SPEC §7)
    with make_engine(settings.db_path).connect() as conn:
        assert conn.execute(select(devices.c.token_hash)).scalar_one() != token


def test_a_code_of_another_length_is_refused(client: TestClient) -> None:
    for bad in ("123456", "1234567", "123456789", "1234567a"):
        assert client.post("/api/pair", json={"code": bad}).status_code == 422, bad


def test_code_expires_after_15_minutes(admin: TestClient, clock: FixedClock) -> None:
    code = admin.post("/api/admin/devices", json={}).json()["pairing"]["code"]
    clock.advance(minutes=15, seconds=1)
    assert admin.post("/api/pair", json={"code": code}).status_code == 400


def test_device_name_from_tablet_when_admin_gave_none(admin: TestClient) -> None:
    code = admin.post("/api/admin/devices", json={}).json()["pairing"]["code"]
    token = admin.post("/api/pair", json={"code": code, "device_name": "Lenovo Tab"}).json()[
        "token"
    ]
    assert admin.get("/api/me", headers=bearer(token)).json()["name"] == "Lenovo Tab"


def test_revoke_stops_the_token(admin: TestClient, device_token: str) -> None:
    device_id = admin.get("/api/me", headers=bearer(device_token)).json()["device_id"]
    assert admin.delete(f"/api/admin/devices/{device_id}").status_code == 204
    assert admin.get("/api/me", headers=bearer(device_token)).status_code == 401
    assert admin.get("/api/admin/devices").json()[0]["status"] == "revoked"


def test_pair_again_replaces_the_token(admin: TestClient, device_token: str) -> None:
    device_id = admin.get("/api/me", headers=bearer(device_token)).json()["device_id"]
    code = admin.post(f"/api/admin/devices/{device_id}/pairing-code").json()["pairing"]["code"]
    assert (
        admin.get("/api/me", headers=bearer(device_token)).status_code == 200
    )  # still valid meanwhile
    new_token = admin.post("/api/pair", json={"code": code}).json()["token"]
    assert admin.get("/api/me", headers=bearer(device_token)).status_code == 401
    assert admin.get("/api/me", headers=bearer(new_token)).status_code == 200


def test_bad_tokens(client: TestClient) -> None:
    assert client.get("/api/me").status_code == 401
    assert client.get("/api/me", headers=bearer("nonsense")).json()["reason"] == "device_unknown"
    assert client.get("/api/me", headers={"Authorization": "Basic abc"}).status_code == 401


def test_pair_is_rate_limited(client: TestClient) -> None:
    for _ in range(5):
        client.post("/api/pair", json={"code": "00000000"})
    assert client.post("/api/pair", json={"code": "00000000"}).status_code == 429


def test_volume_cap_reaches_the_tablet(admin: TestClient, device_token: str) -> None:
    auth = bearer(device_token)
    device_id = admin.get("/api/me", headers=auth).json()["device_id"]
    url = f"/api/admin/devices/{device_id}"

    def library_cap() -> int | None:
        cap: int | None = admin.get("/api/library", headers=auth).json()["max_volume_percent"]
        return cap

    assert library_cap() is None
    r = admin.patch(url, json={"max_volume_percent": 60})
    assert r.status_code == 200 and r.json()["max_volume_percent"] == 60
    assert library_cap() == 60
    assert admin.get("/api/me", headers=auth).json()["max_volume_percent"] == 60

    # Renaming alone keeps the cap; an explicit null removes it.
    admin.patch(url, json={"name": "Living room"})
    assert admin.get("/api/admin/devices").json()[0]["max_volume_percent"] == 60
    admin.patch(url, json={"max_volume_percent": None})
    assert library_cap() is None


def test_volume_cap_is_validated(admin: TestClient, device_token: str) -> None:
    device_id = admin.get("/api/me", headers=bearer(device_token)).json()["device_id"]
    for bad in (0, 4, 101):
        r = admin.patch(f"/api/admin/devices/{device_id}", json={"max_volume_percent": bad})
        assert r.status_code == 422, bad


def test_wrong_codes_from_many_addresses_stop_pairing(admin: TestClient, app: FastAPI) -> None:
    """SPEC §7: wrong codes are also counted across all addresses, so guessing from many
    addresses (or with a forged one) doesn't get more tries. While the limit is reached,
    even the right code is refused; it works again afterwards."""
    code = admin.post("/api/admin/devices", json={}).json()["pairing"]["code"]
    wrong = "00000000" if code != "00000000" else "11111111"
    for i in range(20):
        app.state.pair_limiter = RateLimiter(limit=5, window=60)  # a new address each time
        assert admin.post("/api/pair", json={"code": wrong}).status_code == 400, i
    app.state.pair_limiter = RateLimiter(limit=5, window=60)
    assert admin.post("/api/pair", json={"code": wrong}).status_code == 429
    r = admin.post("/api/pair", json={"code": code})
    assert r.status_code == 429 and r.json()["reason"] == "rate_limited"

    app.state.pair_failure_limiter = RateLimiter(limit=20, window=60)  # a minute later
    assert admin.post("/api/pair", json={"code": code}).status_code == 200


def test_cap_per_audio_output(admin: TestClient, device_token: str, clock: FixedClock) -> None:
    """§5.1: headphones and Bluetooth devices the tablet reports get a cap of their own;
    without one they keep the tablet's cap (null), 100 = no cap."""
    auth = bearer(device_token)
    device_id = admin.get("/api/me", headers=auth).json()["device_id"]
    admin.patch(f"/api/admin/devices/{device_id}", json={"max_volume_percent": 40})
    headset = {"key": "bt:XX:XX:XX:XX:12:34", "kind": "bluetooth", "name": "Kids headset"}
    r = admin.post("/api/audio-outputs", json=headset, headers=auth)
    assert r.status_code == 200 and r.json() == {"audio_outputs": []}
    clock.advance(minutes=1)
    admin.post("/api/audio-outputs", json={"key": "wired", "kind": "wired"}, headers=auth)

    listed = admin.get("/api/admin/devices").json()[0]["audio_outputs"]
    assert [(o["key"], o["name"], o["max_volume_percent"]) for o in listed] == [
        ("wired", "", None),  # newest first
        ("bt:XX:XX:XX:XX:12:34", "Kids headset", None),
    ]
    headset_id = listed[1]["id"]
    url = f"/api/admin/devices/{device_id}/audio-outputs/{headset_id}"
    r = admin.patch(url, json={"max_volume_percent": 100})
    assert r.status_code == 200
    caps = [{"key": "bt:XX:XX:XX:XX:12:34", "max_volume_percent": 100}]
    assert admin.get("/api/library", headers=auth).json()["audio_outputs"] == caps
    assert admin.get("/api/me", headers=auth).json()["audio_outputs"] == caps
    # Reporting it again keeps the cap and a known name.
    again = {"key": headset["key"], "kind": "bluetooth", "name": ""}
    assert (
        admin.post("/api/audio-outputs", json=again, headers=auth).json()["audio_outputs"] == caps
    )
    assert admin.get("/api/admin/devices").json()[0]["audio_outputs"][0]["name"] == "Kids headset"

    for bad in (0, 4, 101):
        assert admin.patch(url, json={"max_volume_percent": bad}).status_code == 422
    assert admin.patch(url, json={"max_volume_percent": None}).status_code == 200
    assert admin.get("/api/library", headers=auth).json()["audio_outputs"] == []

    assert admin.delete(url).status_code == 200
    assert admin.delete(url).json()["reason"] == "audio_output_not_found"
    other = admin.post("/api/admin/devices", json={"name": "Other"}).json()["id"]
    wired_id = listed[0]["id"]
    r = admin.patch(
        f"/api/admin/devices/{other}/audio-outputs/{wired_id}", json={"max_volume_percent": 50}
    )
    assert r.status_code == 404


def test_audio_output_report_is_validated_and_bounded(
    admin: TestClient, device_token: str, clock: FixedClock
) -> None:
    auth = bearer(device_token)
    for bad in (
        {"key": "speaker", "kind": "wired"},
        {"key": "bt:", "kind": "bluetooth"},
        {"key": "bt:x", "kind": "hdmi"},
        {"key": "bt:" + "x" * 200, "kind": "bluetooth"},
        {"key": "bt:x", "kind": "wired"},  # kind must match the key's prefix
        {"key": "wired", "kind": "usb"},
    ):
        assert admin.post("/api/audio-outputs", json=bad, headers=auth).status_code == 422, bad
    assert (
        admin.post("/api/audio-outputs", json={"key": "wired", "kind": "wired"}).status_code == 401
    )

    device_id = admin.get("/api/me", headers=auth).json()["device_id"]
    for i in range(MAX_OUTPUTS_PER_DEVICE):
        clock.advance(seconds=1)
        admin.post("/api/audio-outputs", json={"key": f"bt:{i}", "kind": "bluetooth"}, headers=auth)
    outputs = admin.get("/api/admin/devices").json()[0]["audio_outputs"]
    oldest = next(o for o in outputs if o["key"] == "bt:0")
    second = next(o for o in outputs if o["key"] == "bt:1")
    base = f"/api/admin/devices/{device_id}/audio-outputs"
    admin.patch(f"{base}/{oldest['id']}", json={"max_volume_percent": 80})
    # Full: the oldest output without a cap of its own makes room.
    admin.post("/api/audio-outputs", json={"key": "bt:new", "kind": "bluetooth"}, headers=auth)
    keys = {o["key"] for o in admin.get("/api/admin/devices").json()[0]["audio_outputs"]}
    assert "bt:new" in keys and "bt:0" in keys and second["key"] not in keys
    assert len(keys) == MAX_OUTPUTS_PER_DEVICE


def test_audio_outputs_full_of_caps_refuse_a_new_one(admin: TestClient, device_token: str) -> None:
    """§5.1: when every remembered output has a cap of its own, none is dropped for a new
    one: 409 with the limit. A known output can still report itself."""
    auth = bearer(device_token)
    device_id = admin.get("/api/me", headers=auth).json()["device_id"]
    for i in range(MAX_OUTPUTS_PER_DEVICE):
        admin.post("/api/audio-outputs", json={"key": f"usb:{i}", "kind": "usb"}, headers=auth)
    base = f"/api/admin/devices/{device_id}/audio-outputs"
    for o in admin.get("/api/admin/devices").json()[0]["audio_outputs"]:
        admin.patch(f"{base}/{o['id']}", json={"max_volume_percent": 70})
    r = admin.post("/api/audio-outputs", json={"key": "usb:new", "kind": "usb"}, headers=auth)
    assert r.status_code == 409
    assert r.json()["reason"] == "too_many_audio_outputs"
    assert r.json()["params"] == {"limit": MAX_OUTPUTS_PER_DEVICE}
    r = admin.post("/api/audio-outputs", json={"key": "usb:0", "kind": "usb"}, headers=auth)
    assert r.status_code == 200
