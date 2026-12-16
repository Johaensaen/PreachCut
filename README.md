# PreachCut

Lokaler Predigt-Video-Editor und -Workflow mit KI-Transkription (`faster-whisper`), automatischer Erkennung von Bibelstellen und Tags, 9:16-Shorts (inkl. Vers-Split wie `19a`/`19b` und Gemeinde-Overlay bei vorhandenen Folien), Thumbnail-Studio sowie direktem YouTube-Upload.

## Ordnerstruktur

Das Wurzelverzeichnis (`Root`) bleibt bewusst schlank auf die Start- und Einstiegsdateien beschränkt:

```text
PreachCut-main/
├── .gitignore
├── README.md
├── Start.bat
├── Start.command
├── start.py
├── index.html
├── setup/
│   ├── requirements.txt
│   ├── client_secret.json
│   └── youtube_token.json
├── config/
│   ├── settings.json
│   └── secrets.local.json
├── brand/
│   ├── brand.json
│   ├── logo.*
│   └── fonts/
├── languages/
│   └── de.json
├── work/
└── output/
