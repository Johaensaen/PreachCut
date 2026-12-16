YT_SCOPES = ["https://www.googleapis.com/auth/youtube.upload"]
YT_CLIENT_SECRET = BASE / "client_secret.json"
YT_TOKEN_FILE = BASE / "youtube_token.json"

def get_youtube_service():
    from google.auth.transport.requests import Request
    from google.oauth2.credentials import Credentials
    from google_auth_oauthlib.flow import InstalledAppFlow
    from googleapiclient.discovery import build

    creds = None
    if YT_TOKEN_FILE.exists():
        creds = Credentials.from_authorized_user_file(str(YT_TOKEN_FILE), YT_SCOPES)

    if not creds or not creds.valid:
        if creds and creds.expired and creds.refresh_token:
            creds.refresh(Request())
        else:
            if not YT_CLIENT_SECRET.exists():
                raise FileNotFoundError("client_secret.json fehlt im Projektordner.")
            flow = InstalledAppFlow.from_client_secrets_file(str(YT_CLIENT_SECRET), YT_SCOPES)
            creds = flow.run_local_server(port=0)
        YT_TOKEN_FILE.write_text(creds.to_json(), encoding="utf-8")

    return build("youtube", "v3", credentials=creds)

def upload_to_youtube_job(p):
    job = JOBS[p["jid"]]
    ui_lang = p.get("ui_lang", "de")
    try:
        job["msg"] = "Verbinde mit YouTube..." if ui_lang == "de" else "Connecting to YouTube..."
        job["pct"] = 10
        youtube = get_youtube_service()

        from googleapiclient.http import MediaFileUpload

        video_path = OUT / p.get("file", "Sermon_Longversion_16x9.mp4")
        if not video_path.exists():
            raise FileNotFoundError(f"Video nicht gefunden: {video_path.name}")

        body = {
            "snippet": {
                "title": p.get("title", "Predigt")[:100],
                "description": p.get("description", ""),
                "categoryId": p.get("category_id", "22"),
            },
            "status": {
                "privacyStatus": p.get("privacy_status", "unlisted"),
                "selfDeclaredMadeForKids": False,
            },
        }

        job["msg"] = "Lade Video auf YouTube hoch..." if ui_lang == "de" else "Uploading video to YouTube..."
        job["pct"] = 30
        media = MediaFileUpload(str(video_path), mimetype="video/mp4", resumable=True, chunksize=4 * 1024 * 1024)
        request = youtube.videos().insert(part="snippet,status", body=body, media_body=media)

        response = None
        while response is None:
            if job.get("state") == "cancelled":
                return
            status, response = request.next_chunk()
            if status:
                job["pct"] = 30 + int(status.progress() * 50)

        video_id = response.get("id")
        thumb_path = OUT / "Sermon_Thumbnail_Best_Scene.jpg"
        thumb_set = False

        if p.get("set_thumbnail", True) and thumb_path.exists() and video_id:
            job["msg"] = "Setze YouTube-Thumbnail..." if ui_lang == "de" else "Setting YouTube thumbnail..."
            job["pct"] = 88
            try:
                youtube.thumbnails().set(
                    videoId=video_id,
                    media_body=MediaFileUpload(str(thumb_path), mimetype="image/jpeg")
                ).execute()
                thumb_set = True
            except Exception as te:
                print(f"[WARN] Thumbnail upload failed: {te}")

        job.update(
            state="done",
            pct=100,
            msg="YouTube-Upload abgeschlossen!" if ui_lang == "de" else "YouTube upload complete!",
            youtube_url=f"https://youtu.be/{video_id}" if video_id else None,
            thumbnail_set=thumb_set,
        )
    except Exception as e:
        if job.get("state") != "cancelled":
            traceback.print_exc()
            job.update(state="error", msg=str(e))
