# Security Policy

## Supported Versions

PreachCut is currently maintained on the `main` branch. Security fixes are applied to the latest state of the repository.

## Secrets & Local Data Handling

Never commit credentials, tokens, or personal media files to Git:

* **OAuth & API credentials:** `setup/client_secret.json`, `setup/youtube_token.json`
* **SMTP & local secrets:** `config/secrets.local.json`
* **Local state & media:** `.venv/`, `work/`, `output/`, `models/`, and raw audio/video files

Before pushing changes, verify with `git status` or GitHub Desktop that no local secrets or church/member recordings are staged.

## Local Server, Home Network (LAN) & Execution Notes

* **Loopback default:** By default, the built-in HTTP server binds to `127.0.0.1` so only your computer can reach it.
* **Home-network / mobile access (QR code):** If you explicitly enable home-network access (`lan_access_enabled` / `PREACHCUT_HOST=0.0.0.0`), the UI and API become reachable to other devices on your local Wi-Fi. Use this strictly in trusted home/church networks, never on public or guest Wi-Fi, and do not expose the port to the public internet without authentication and TLS.
* **External models & templates:** Only place `.gguf` models, `.pdf`/`.docx` templates, and media files from trusted sources into `models/`, `work/`, or `output/`.
* **SMTP credentials:** Prefer app passwords where supported and restrict file permissions on `config/` on multi-user systems.

## Reporting a Vulnerability

If you discover a security issue, please report it privately (for example via a GitHub Security Advisory or direct contact with the maintainer) instead of opening a public issue with exploit details. Include:

* Operating system and Python version
* Affected script or endpoint (e.g. `start.py`, `/api/drop-file`, `/youtube-upload`)
* Steps to reproduce and potential impact
