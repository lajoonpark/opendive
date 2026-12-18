# OpenDive.app

How OpenDive becomes a Mac app you can download: a self-contained `OpenDive.app`, signed with a
Developer ID, notarized by Apple, in a drag-to-Applications DMG. Everything here runs on an Apple
Silicon Mac.

```bash
packaging/macos/build.sh        # dist/OpenDive.app, signed ad-hoc: runs on this Mac only
packaging/macos/check_setup.sh  # what a real release still needs on this Mac
packaging/macos/release.sh      # dist/OpenDive-<version>.dmg: Developer ID, notarized, stapled
```

The first build downloads Python (25 MB, cached in `build/macos/cache`) and the wheels (about 400 MB, in
pip's cache). It takes 5 to 10 minutes; notarization adds a few minutes per upload.

## What is inside

| Path in the bundle | What |
|---|---|
| `Contents/MacOS/OpenDive` | [`launcher.c`](launcher.c): starts the bundled Python *in this process* and runs `opendive.app` |
| `Contents/Resources/python/` | CPython from [python-build-standalone](https://github.com/astral-sh/python-build-standalone), pinned by sha256 in [`config.sh`](config.sh), with the wheels of [`requirements-app.txt`](requirements-app.txt) |
| `Contents/Resources/app/` | the `fastcu` and `opendive` packages, `LICENSE`, the build's `pip freeze` and commit |
| `Contents/Resources/OpenDive.icns` | `assets/icon/OpenDive.icns` |
| `Contents/Info.plist` | from [`Info.plist.in`](Info.plist.in): bundle id, version, menu-bar app (`LSUIElement`), the Microphone and Automation prompts' text |

Why an in-process launcher and not a script that runs `python`: macOS gives Microphone, Accessibility,
Screen Recording and Automation permission to the *app's* code signature. With Python running inside
`OpenDive`'s own process, the prompts say "OpenDive", the grants stick to OpenDive, and the Info.plist
texts are used.

The app is about 1 GB on disk (PyTorch is 500 MB of it) and needs macOS 14 or later (PyTorch's wheels do).
The models are **not** inside: like `python -m opendive`, the app downloads them on first start.

### Where the app keeps things

| | |
|---|---|
| models (Kinglet weights), traces | `~/Library/Application Support/OpenDive/` (the working folder; `$FASTCU_HOME`) |
| base models from Hugging Face | `~/.cache/huggingface/` (shared with a terminal install) |
| settings, memory | `~/.config/fastcu/` (shared with a terminal install) |
| log | `~/Library/Logs/OpenDive/opendive.log` (also in Console.app) |

Nothing is ever written inside the signed bundle (`write_bytecode` is off and the bytecode is compiled at
build time).

On first start from Finder, a **"Getting OpenDive ready"** window ([`opendive/setup_window.py`](../../opendive/setup_window.py),
logic in [`opendive/setup.py`](../../opendive/setup.py)) downloads every model the first start would load
(Kinglet, the 2B's and the small model's base models, Earlybird) with a progress bar, the size and the time
left. A plain-words error with Try Again replaces it when something fails (no network, no Hugging Face sign-in
that can read the Kinglet weights, a full disk). Then `models-ready.json` in the data folder lets later starts
skip the check (no network). If OpenDive stops before it is ready, a dialog says why instead of quitting
without a word.

Previews of the window without anything on screen: `Contents/Resources/python/bin/python3.12 -m
opendive.setup_window out/` (light and dark, progress and error). `OPENDIVE_SETUP_DEMO=1` shows the real
window with simulated progress.

From a terminal there are no windows or dialogs:

```bash
dist/OpenDive.app/Contents/MacOS/OpenDive --no-voice      # same flags as python -m opendive
```

## Signing setup (once per Mac)

You need an [Apple Developer Program](https://developer.apple.com/programs/) membership. Both pieces end
up in this Mac's keychain; nothing secret goes into the repository.

**1. A "Developer ID Application" certificate** (only the account holder can create one). Either:

- **Xcode**: Settings > Accounts > your Apple ID > Manage Certificates… > **+** > Developer ID Application. Or
- **the website**: in Keychain Access, Certificate Assistant > Request a Certificate From a Certificate
  Authority… > your email, "Saved to disk". Then on
  [developer.apple.com > Certificates](https://developer.apple.com/account/resources/certificates/add)
  choose **Developer ID Application** (G2 Sub-CA), upload the request, download the `.cer` and open it.

`security find-identity -v -p codesigning` should then list `Developer ID Application: <Name> (<TEAMID>)`.

**2. Notarization credentials**, as an App Store Connect API key:
[App Store Connect > Users and Access > Integrations > App Store Connect API](https://appstoreconnect.apple.com/access/integrations/api)
> Team Keys > **+**, access **Developer**. Download the `.p8` (only once possible) and note the Key ID and
the Issuer ID shown on that page. Then:

```bash
xcrun notarytool store-credentials OpenDive \
  --key ~/Downloads/AuthKey_XXXXXXXXXX.p8 --key-id XXXXXXXXXX --issuer xxxxxxxx-xxxx-xxxx-xxxx-xxxxxxxxxxxx
```

The key is now in the keychain under the profile name `OpenDive`; the `.p8` can be moved somewhere safe.
`packaging/macos/check_setup.sh` checks both pieces (it asks Apple whether the key works).

## Release

```bash
packaging/macos/release.sh
```

builds, signs every Mach-O file and then the app (hardened runtime, [`entitlements.plist`](entitlements.plist)),
notarizes and staples the app, puts it in the DMG (a styled drag-to-Applications window:
[`dmg/background.html`](dmg/background.html) rendered by `dmg/render_background.js`, laid out by
[`dmg/settings.py`](dmg/settings.py) through [dmgbuild](https://github.com/dmgbuild/dmgbuild)), signs, notarizes and staples the DMG, and prints
Gatekeeper's verdict and the DMG's sha256. A refused notarization saves Apple's log in
`build/macos/notary-log.json`.

Before a public release: the Kinglet weights must be readable by everyone (today they are in a private
Hugging Face repo, so a downloaded app can only start for an account that can read it).

### Releasing from CI

[`.github/workflows/macos-app.yml`](../../.github/workflows/macos-app.yml) runs the same scripts on GitHub's
Apple Silicon runners, by hand or for a `v*` tag. Without secrets it only checks that the app builds. With
these repository secrets it makes the notarized DMG, checks a clean install from that DMG (every model
downloaded into an empty folder, OpenDive started up to its interface; the 2B is not loaded on the runner),
and adds it to a **draft** release (`v<version>` for a tag, `v<version>-build<run>` by hand). Nothing is
published until someone publishes the draft. `packaging/macos/set_github_secrets.sh` sets them all from a Mac
without printing any (it refuses a public repository):

| Secret | Value |
|---|---|
| `MACOS_CERT_P12` | the Developer ID certificate with its private key, exported from Keychain Access as .p12, base64 (`base64 -i cert.p12 \| pbcopy`) |
| `MACOS_CERT_PASSWORD` | the password chosen at that export |
| `NOTARY_KEY` | the text of the `.p8` file |
| `NOTARY_KEY_ID`, `NOTARY_ISSUER` | the Key ID and Issuer ID |
| `HF_TOKEN` | a Hugging Face token that can read the weights repo (for the clean-install check) |

## Changing things

- **Dependencies**: edit `requirements.txt` (or `requirements-app.in`), then `packaging/macos/lock.sh`
  (needs [uv](https://docs.astral.sh/uv/); runs on any OS) to re-pin `requirements-app.txt`.
- **Python**: the three `PBS_*` values in `config.sh` (the sha256 is in the release's `SHA256SUMS`).
- **Version**: `__version__` in `opendive/__init__.py` and `version` in `pyproject.toml` (a test keeps them
  equal). The build number is the commit count.
- **Bundle id** (`com.sahilmahendrakar.opendive`, `config.sh`): macOS ties every permission grant to it, so
  changing it after a release makes everyone grant Microphone, Accessibility and Screen Recording again.

Not done yet: automatic updates (Sparkle), launch at login, an Intel build.
