# PreachCut

A local, AI-assisted tool for editing sermon recordings. Speech recognition, Bible reference detection, branding, thumbnail generation, and video rendering run primarily locally on your computer.

> Note on Language & Modularity: PreachCut uses a modular language system. Out of the box, it supports **German** (`languages/de.json`) and **English**, and you can add support for other languages by placing new JSON files into the `languages/` folder.

---

## Features

- **Local Speech Recognition & Verse Detection (`faster-whisper`):** Transcribes sermon audio locally with word-level timestamps (`words.json`), detects Bible references and custom keyword tags based on the selected language profile, and avoids redundant re-transcription unless forced.
- **Dynamic Language Selection & Persistence:** Select the sermon's audio recognition language (e.g., German, English) directly in the UI. UI language preferences (DE/EN) are saved across sessions.
- **Workflow Modes (`Manual`, `Mixed`, `Agent`):**
  - **Manual:** Full control over transcription, trimming, short selection, thumbnail generation, and YouTube upload.
  - **Mixed:** Combine manual checks with automated steps.
  - **Agent:** Runs analysis first, then trimming, 9:16 short rendering, thumbnail creation, and YouTube metadata drafting—with an optional checkpoint before upload.
- **Upload Preview Thumbnail:** As soon as a sermon video is selected, one small preview image appears next to the file name (plus duration, resolution, and file size), so you can assign the recording at a glance. The frame is generated locally in the browser; formats the browser cannot decode (e.g. some MKV codecs) still process normally, just without a preview image.
- **Agent Wake-Up Feedback:** Clicking **Start with Agent** immediately wakes the agent up on screen (sleepy `Zzz`, ringing bell, speech bubble) and then walks through the real stages of the run—video upload with percentage, transcription, planning, rendering, and thumbnail/review—including the live backend status message and elapsed time. Upcoming stages are dimmed, the active stage is highlighted and animated, and finished stages turn green.
- **Connection Resilience & Debug Dialogs:** Job-status polling retries transient connection hiccups instead of aborting the UI, distinguishes “server unreachable” from “job unknown after a server restart” (via `/api/ping`), and lets you resume watching the same job. Error dialogs explain likely causes, list checks, and provide a copyable report (endpoint, job ID, last known progress, attempts, original error). The server also logs job/HTTP activity to the terminal and appends errors to `logs/preachcut-errors.log`.
- **Interactive Multi-View Editing & Slide Patching:** Choose layouts for slides/overlays, split long scripture verses (e.g., `19a` / `19b`), patch missing slides into the 16:9 long version with overlap checks for 9:16 shorts, and collect local slide-detection feedback/diagnostics.
- **Audio Mastering & Render Quality:** Long version and short are loudness-normalized to about -14 LUFS (YouTube level) with a gentle high-pass/compressor chain and soft fades, so the sermon does not sound quieter than other videos. The agent trims by detected speech (first/last spoken word plus a small margin) instead of fixed 15 s/10 s cuts. Rendering defaults to a high-quality profile (x264 `medium`, CRF 19, 192k AAC, original frame rate kept, blurred background instead of black bars for non-16:9 sources); a fast profile and toggles for mastering/smart trim are available in Settings.
- **Captions, Verse Lower Thirds & Chapters:** The 9:16 short gets burned-in word-by-word captions in the safe zone plus a hook title in the first seconds (most people watch shorts muted). The long version shows detected Bible references as calm lower-third overlays (skipped when the slide is already visible in the recording), writes an SRT subtitle file (`Sermon_Untertitel.srt`) for YouTube, and adds chapter markers from the detected references to the description. Captions and lower thirds can be toggled in Settings.
- **Content-Fit Shorts & Endcards:** Short candidates are snapped to sentence boundaries (variable length, target 25–55 s instead of a fixed window), scored by source, hook, completeness, length and speech density, and shown best-first with their reasons. Up to three distinct shorts are rendered (`Sermon_Short_1_9x16.mp4` …) so you can pick the one that fits. The long version ends with a 5 s endcard pointing to more sermons on the channel; each short ends with a 2.5 s card pointing to the full sermon. Short count and endcards are configurable in Settings.
- **Title Card, Thumbnail Variants & QC Report:** The long version starts with a 3 s branded title card (sermon title + church; subtitle/chapter timings account for it). Three thumbnail variants are generated—classic layout, big speaker with few large words, and a calm scripture-focused design—and can be selected by clicking in the review; the selected variant is used for the YouTube upload. Before upload, a QC report checks loudness/true peak, black frames, long silence, short formats/lengths, subtitles, chapters and thumbnail size.
- **Branding Assistant:** In the settings (or via the start hint when no branding exists yet), enter the church website and/or Instagram handle or attach reference files such as flyers (image/PDF/DOCX). PreachCut detects brand colors (theme-color, CSS, logo/profile/flyer palettes), church name, logo and social links, then offers three proposals—detected, calmer, bolder—with preview cards. Nothing changes until a proposal is applied; your own logo/template uploads remain available.
- **Element Library:** Save the elements of a finished run (title card, endcards, selected thumbnail) or a branding proposal into the library in the settings. Pin an element as the standard and rendering reuses exactly that element instead of regenerating it; unpin to generate fresh variants again and compare. Built-in suggestions flag contrast issues, fixed sermon titles on pinned title cards, and color mismatches with the current branding.
- **Thumbnail Studio (`.pdf` & `.docx`):** Extracts a speaker frame and builds a `1280x720` thumbnail using church brand colors, title text, and optional text from `.pdf` or `.docx` templates.
- **YouTube Assist & Upload:** Generates title suggestions and descriptions (via a local `.gguf` model in `models/` with `gpt4all` when present, or a template fallback) and uploads videos/thumbnails via YouTube Data API v3.
- **Dual-Format Output:** Generates a 16:9 long-form video (`output/Sermon_Longversion_16x9.mp4`) and a 9:16 portrait highlight video (`output/Sermon_Highlight_Short_9x16.mp4`).
- **Smart Caching:** Fast re-rendering using local transcription caches (`work/`) without re-running heavy AI analysis.

---

## First-Time Setup & Installation

### Prerequisites
- **Python 3.9 or higher** installed on your system.
- **FFmpeg** (automatically managed via `imageio-ffmpeg` or installed on system PATH).
- An active internet connection for the **very first launch** (to download required Python packages and local AI models).

### Step-by-Step Guide

1. **Get the Code**
   Clone this repository or download and extract the ZIP archive:
   `git clone https://github.com/Johaensaen/PreachCut.git && cd PreachCut`

2. **Launch the Application**
   Run the appropriate startup script for your operating system:
   - **Windows:** Double-click `Start.bat`
   - **macOS:** Double-click `Start.command` (if prompted with permission warnings, run `chmod +x Start.command` in Terminal once)
   - **Linux:** Run `python3 start.py` in your terminal

3. **Automatic Dependency Setup**
   On the first launch, the script creates an isolated virtual environment (`.venv`), installs dependencies from `setup/requirements.txt`, and ensures default configuration files exist (`config/settings.json`, `brand/brand.json`).

4. **First AI Model Download (Automatic)**
   On the very first launch, `start.py` automatically downloads the local AI models (`qwen2-1_5b-instruct-q4_0.gguf` and `face_detection_yunet_2023mar.onnx`) into `models/` in the background while the UI is already open. Once downloaded, subsequent launches run fully offline without needing internet access. The local Whisper speech model is fetched on the first video analysis.

5. **Open in Browser**
   Once started, your default web browser opens `http://localhost:8766`. Keep the terminal window open while using the application.

---

## Adding New Languages (Community Contributions)

PreachCut is modular regarding language support. Recognition keywords, numbers, and hints live in JSON files inside `languages/`.

1. **Run the Language Generator:** `python3 create_language.py`
2. **Follow the Prompts:** Enter the 2-letter language code (e.g., `en`, `es`) and a default prompt hint to generate a template in `languages/<code>.json`.
3. **Customize Keywords:** Refine book names, abbreviations, and number words.
4. **Select in UI:** Restart or refresh to pick the new profile in the dropdown.

---

## Workflow

1. **Upload Media & Select Language:** Upload the sermon video (plus optional intro/outro) and select the recognition language and workflow mode.
2. **Analyze Video:** Run transcription and reference/tag detection (`words.json` is cached in `work/`).
3. **Edit Verses, Slides & Shorts:** Adjust trim points, patch missing slides into the 16:9 long version (checking overlapping 9:16 shorts and recording slide-detection diagnostics), and select or split verse candidates.
4. **Thumbnail & Metadata:** Generate a custom thumbnail from `.pdf`/`.docx` templates and draft YouTube titles/descriptions.
5. **Render & Export / Upload:** Export `Sermon_Longversion_16x9.mp4` and `Sermon_Highlight_Short_9x16.mp4`, or publish via YouTube Data API v3.

---

## Secrets, Local State & Git Tracking

- **Ignored in `.gitignore`:** `.venv/`, `__pycache__/`, `work/`, `output/`, raw media files (`*.mp4`, `*.mov`, `*.mkv`, `*.wav`, `*.mp3`), sensitive credentials (`config/secrets.local.json`, `setup/client_secret.json`, `setup/youtube_token.json`), and local configuration (`config/settings.json`, `brand/brand.json`).
- **Auto-generated defaults:** If `config/settings.json` or `brand/brand.json` are missing, `start.py` creates default versions automatically on startup.
- **Security guidelines:** See [SECURITY.md](SECURITY.md) for credential handling, loopback vs. LAN (QR code) server notes, trusted-source rules for models/templates, and vulnerability reporting.

---

## System Requirements & Notes

- **Hardware & RAM:** Around 3 GB of free RAM is recommended. Total rendering and transcription time depends on CPU/GPU hardware and video length.
- **Face Detection:** Centers detected faces for 9:16 portrait crops where applicable; if multiple people appear, review the output or use overlay/framing options.
- **Power Management:** During analysis and rendering, keep the machine awake as needed for long recordings.
- **Offline Packages (Optional):** For air-gapped deployments, use your offline packaging scripts (`createOfflinePackages.bat` / `createOfflinePackages.command`) once with internet access to bundle dependencies and models.
- **UI & Offline Assets:** Tailwind CSS, Font Awesome, and the QR code generator run locally from `static/` and `qr_svg.py` without external CDN calls. Node.js/npm is only needed if you rebuild `static/tailwind.css` via `package.json`.

---

## License & Third-Party Notices

This project is licensed under the **MIT License** – see the [LICENSE.md](LICENSE.md) file for details.

### Third-Party Software
PreachCut integrates open-source libraries (such as FFmpeg via `imageio-ffmpeg`, `faster-whisper`, OpenCV, Pillow, `python-docx`, `pypdf`, `gpt4all`, and `google-api-python-client`). Users are responsible for complying with the respective licenses of these components. See `THIRD_PARTY_NOTICES.md` for third-party component notices.
