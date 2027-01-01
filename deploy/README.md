# Deployment notes

## Update

Set `KIDSMEDIA_TAG` in `/opt/kidsmedia/.env` to the new release, then `cd /opt/kidsmedia && sudo docker compose pull && sudo docker compose up -d`. The tag is required: `docker compose` stops with a message when it is missing.

Or install releases from a web page with [tap-deploy](https://github.com/docdru/tap-deploy), which only accepts images signed by this repository's release workflow. The entry in its `helper.toml`:

```toml
[apps.kidsmedia]
title = "Kids Media"
dir = "/opt/kidsmedia"
services = ["kidsmedia"]

[apps.kidsmedia.update]
workflow = "docdru/kidsmedia/.github/workflows/release.yml"
images = { kidsmedia = "ghcr.io/docdru/kidsmedia" }
backup = ["data/kidsmedia.db"]
```

- `data/kidsmedia.db` is the only database. The other folders in `data/` (media, covers, voices, photos, the app) are not copied.
- tap-deploy pins the image in `compose.override.yml`. From then on `KIDSMEDIA_TAG` in `.env` has no effect.
- Releases up to 0.16.2 are not signed, so tap-deploy can't install them.

## Checking a release

Needs [cosign](https://github.com/sigstore/cosign) 3. This succeeds only if `release.yml` of this repository signed the image for exactly this tag:

```bash
VERSION=1.2.3
cosign verify "ghcr.io/docdru/kidsmedia:$VERSION" \
  -a image=ghcr.io/docdru/kidsmedia \
  --certificate-identity "https://github.com/docdru/kidsmedia/.github/workflows/release.yml@refs/tags/v$VERSION" \
  --certificate-oidc-issuer https://token.actions.githubusercontent.com \
  --certificate-github-workflow-repository docdru/kidsmedia \
  --certificate-github-workflow-trigger push
```

## Install

Installation and nginx: see `install.sh`, `docker-compose.yml`, `nginx/kidsmedia.conf` and SPEC §4.1. Settings: `.env.example`.

## Check the nginx routing

If `KM_PORT` isn't 8080 (another service already uses it), change `$km_backend` in the snippet. A hand-written config from an older snippet may still have `proxy_pass http://127.0.0.1:8080;` in the nested upload locations: then uploads go to whatever runs on 8080, and a tablet's photos of drawings and stories never arrive. After every nginx change, check that the upload paths reach Kids Media. Each must answer **JSON** (`{"reason": …}`, usually 401 without a login), never an HTML page:

```bash
for p in "POST /api/activities/photo?world_id=1&position=1&kind=draw" \
         "PUT /api/admin/groups/1/upload" "PUT /api/admin/app/apk" \
         "PUT /api/admin/worlds/import" "PUT /api/admin/worlds/1/cover"; do
  set -- $p
  printf '%-40s ' "$2"
  curl -s -o /dev/null -w '%{http_code} %{content_type}\n' -X "$1" "https://YOUR-DOMAIN$2"
done
```

## Single sign-on with Authelia (SPEC §7.1)

The admin can sign in through Authelia's OpenID Connect provider. Once it is on, the password login is off; tablets are not affected.

1. Make a client secret and its hash (on the Authelia host):

   ```bash
   docker run --rm authelia/authelia:latest authelia crypto hash generate pbkdf2 --variant sha512 --random --random.length 72 --random.charset rfc3986
   ```

   It prints the random password (goes to Kids Media) and its digest (goes to Authelia).

2. Add the client to Authelia's `configuration.yml` (under `identity_providers.oidc`, which needs its `hmac_secret` and `jwks` set up already) and restart Authelia:

   ```yaml
   identity_providers:
     oidc:
       clients:
         - client_id: 'kidsmedia'
           client_name: 'Kids Media'
           client_secret: '$pbkdf2-sha512$...'      # the digest from step 1
           public: false
           authorization_policy: 'one_factor'      # or two_factor
           require_pkce: true
           pkce_challenge_method: 'S256'
           redirect_uris:
             - 'https://YOUR-DOMAIN/api/admin/oidc/callback'
           scopes: ['openid', 'profile', 'groups']
           grant_types: ['authorization_code']
           response_types: ['code']
           token_endpoint_auth_method: 'client_secret_basic'
           userinfo_signed_response_alg: 'none'
   ```

3. In `/opt/kidsmedia/.env`:

   ```bash
   OIDC_ISSUER=https://auth.example.com
   OIDC_CLIENT_SECRET=<the random password from step 1>
   OIDC_ALLOWED_USERS=mama,papa          # Authelia user names …
   OIDC_ALLOWED_GROUPS=                  # … and/or groups, e.g. kidsmedia-admins
   ```

   `OIDC_ISSUER` must start with `https://`, or the server doesn't start. Then `cd /opt/kidsmedia && sudo docker compose up -d`. The log says `Single sign-on with … is on`, or names what is missing.

To give someone access, add their account (or add them to an allowed group in Authelia) and restart the container. To take it away, remove them and restart: their open sessions end at once. An account removed only in Authelia loses access when its session ends, after `SSO_SESSION_HOURS` (default 12) at the latest. To go back to the password, empty `OIDC_ISSUER` and restart; the first admin account from `ADMIN_PASSWORD` still exists.

nginx needs no change: the sign-in routes are under `/api/`. The server must reach Authelia over HTTPS (`OIDC_ISSUER`); if both run on the same host behind the host nginx, check that the container can resolve and reach that address.

## Read-aloud voices (SPEC §14.3)

The server reads the activity texts aloud with [Piper](https://github.com/OHF-Voice/piper1-gpl) and stores the result as `data/media/_speech/<key>.m4a`. nginx serves these files through the existing `/_media/` location, so its configuration doesn't change. A background worker renders what is missing at start-up and after an import, an example add or a world save, worlds in the queue first. Texts without a file yet use the tablet's own TextToSpeech. Admin → Activities shows the voice of each language, its licence and how many files are rendered, pending or failed. Failed texts are tried again after the next restart (`docker compose restart kidsmedia`).

**Bundled voices** (in the image under `/app/voices/`, listed with licence and attribution in `server/src/kidsmedia/voices.json`):

| Language | Voice | Licence |
|---|---|---|
| de | `de_DE-thorsten-medium` | model MIT, dataset Thorsten-Voice CC0 |
| en | `en_GB-cori-medium` | model MIT, dataset LibriVox public domain |
| el | `el_GR-rapunzelina-low` | model MIT, dataset CC0 |

They add about 190 MB to the image, and Piper with ONNX Runtime about another 100 MB. While the worker renders it uses about one CPU core and a few hundred MB of RAM; it frees the voices when it is idle.

**JOY for Greek.** JOY is a better Greek voice under CC BY-NC 4.0 (non-commercial use with attribution: "JOY Greek voice — Gemma4GR project, CC BY-NC 4.0"). It isn't in the public image: Hugging Face only hands it out after sign-in, and its licence doesn't allow passing it on freely. `voices.json` knows it, so once its two files are there it becomes the default Greek voice, and the admin shows its attribution: download `el_GR-joy-medium.onnx` and `el_GR-joy-medium.onnx.json` from https://huggingface.co/Efso/joy-greek-tts, put them into `data/voices/` and restart. Or put them into the WebDAV folder of the story packs (see "Story packs and voices on WebDAV") and install the voice in the admin, without a restart. The expected sha256 of both files is in `voices.json`; an install from WebDAV checks it.

To use another voice, put its `.onnx` and `.onnx.json` into `data/voices/` and choose it with `VOICE_DE`, `VOICE_EN` or `VOICE_EL` in `.env`. A voice in `data/voices/` wins over a bundled one of the same name. For a voice that isn't in `voices.json`, you can record its licence and attribution in `data/voices/voices.json` (same format: `{"voices": [{"id": "…", "lang": "el", "license": "…", "attribution": "…"}]}`) so the admin shows them.

## Story packs and voices on WebDAV

Private story packs and voices that can't be in the public image (SPEC §13.5a, §18) wait in one WebDAV folder, e.g. a Seafile library through SeafDAV:

1. Put the pack zips (with their `speech/` recordings) and the voices directly into the folder, not into subfolders. A voice is two files: `<id>.onnx` and `<id>.onnx.json`.
2. Set `PACKS_WEBDAV_URL`, `PACKS_WEBDAV_USER` and `PACKS_WEBDAV_PASSWORD` in `.env` and run `docker compose up -d`. With Seafile, SeafDAV must be enabled, and if the server asks for a separate WebDAV password (set in your Seafile profile), use that one.
3. In the admin under Ideas, import the packs under *Story packs on WebDAV* and install the voices under *Read aloud* → *Voices on WebDAV*.

Both are copied into `data/`, so the WebDAV server is only needed while you import or install.

## Signing the app

Tablets update themselves when the release image carries a signed APK (SPEC §4.3). `release.yml` builds it if the repository has a keystore. Set it up once:

1. GitHub → Settings → Environments → New environment `release`. Under *Deployment branches and tags* choose *Selected branches and tags* and add the **tag** rule `v*`. Then no pull request or branch can read the keystore.
2. Add these secrets to the environment (not to the repository): `ANDROID_KEYSTORE_BASE64` (the `.jks` file in base64), `ANDROID_KEYSTORE_PASSWORD`, `ANDROID_KEY_ALIAS`, `ANDROID_KEY_PASSWORD`.
3. Recommended: add the environment variable `ANDROID_CERT_SHA256`, the SHA-256 fingerprint of the certificate (`keytool -list -v -keystore release.jks` shows it, with or without colons). A release signed with another key then fails.

Keep the keystore and its passwords in a safe place outside GitHub: secrets can't be read back, and updates to an installed app must be signed with the same key. Without a keystore the release works but has no APK.

## Protecting the release tags

Whoever can push a tag `v1.2.3` can publish a signed release. Turn on two-factor login for the GitHub account, and add two tag rulesets (GitHub → Settings → Rules → Rulesets → New ruleset → New tag ruleset). Both: *Enforcement status* Active, *Target tags* → *Include by pattern* `v*`. They are separate because a bypass applies to every rule in a ruleset.

1. *Restrict creations*, with yourself (the role *Repository admin*) in the bypass list. Only you can release.
2. *Restrict updates* and *Restrict deletions*, with an empty bypass list. Nobody can move or delete a release tag.

A release made on GitHub's release page, which creates the tag as well, still works: the workflow adds the APK to it.

## Moving from a private image to the public one

If your server runs its own image built on this one (`KIDSMEDIA_IMAGE`), change over in this order. It keeps the rendered recordings: they belong to the voice's name, and the server deletes files of a voice it no longer has at start-up.

1. Update your own image to a version with *Voices on WebDAV* and start it.
2. Import the packs you still want from WebDAV, and install the voices. *Read aloud* must show JOY as "added by you", not "bundled". Stories you imported before stay as they are, with their pictures and recordings.
3. Set up the signing above, with the **same** keystore, and publish a release.
4. Set `KIDSMEDIA_IMAGE=ghcr.io/docdru/kidsmedia` and `KIDSMEDIA_TAG` to that version (not lower than the one that runs) in `.env`, then `docker compose pull && docker compose up -d`.

## Your own image

You can still put content into an image built on the public one instead:

```dockerfile
FROM ghcr.io/docdru/kidsmedia:0.5.0
COPY voices/ /app/voices/
COPY packs/ /app/packs/
ENV EXTRA_PACKS_DIR=/app/packs
```

- `packs/<slug>/` are story packs in the pack format (SPEC §13.5). Check them before you build: `docker run --rm -v "$PWD/packs:/packs:ro" ghcr.io/docdru/kidsmedia:0.5.0 python -m kidsmedia.packcheck /packs`. Leave the `art/` sources out of the image (`.dockerignore`).
- For your own signed app, replace `/app/apk-bundle/`: the APK and a `release.json` (`{"version_name":"0.5.0","version_code":500,"file":"kidsmedia-0.5.0.apk"}`; version code = major × 10000 + minor × 100 + patch).
- On the server, set `KIDSMEDIA_IMAGE` (and `KIDSMEDIA_TAG`) in `.env` to your image, and `docker login ghcr.io` if it's private.
