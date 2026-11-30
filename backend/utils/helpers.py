from __future__ import print_function
import io
import os
from googleapiclient.discovery import build
from googleapiclient.http import MediaIoBaseUpload
from google.oauth2.credentials import Credentials
from google_auth_oauthlib.flow import InstalledAppFlow
from google.auth.transport.requests import Request
from dotenv import load_dotenv

load_dotenv()

SCOPES = ["https://www.googleapis.com/auth/drive.file"]
ROOT_FOLDER_ID = os.getenv("ROOT_FOLDER_ID")

TOKEN_PATH = os.getenv("TOKEN_PATH")
CLIENT_SECRET_PATH = os.getenv("CLIENT_SECRET_PATH")


def get_drive_service():
    """Authenticates user using OAuth and returns Drive service."""
    creds = None

    if os.path.exists(TOKEN_PATH):
        creds = Credentials.from_authorized_user_file(TOKEN_PATH, SCOPES)

    if not creds or not creds.valid:
        if creds and creds.expired and creds.refresh_token:
            creds.refresh(Request())
        else:
            # First-time OAuth login
            flow = InstalledAppFlow.from_client_secrets_file(
                CLIENT_SECRET_PATH, SCOPES
            )
            creds = flow.run_local_server(port=0)

        # Save token.json
        with open(TOKEN_PATH, "w") as token_file:
            token_file.write(creds.to_json())

    return build("drive", "v3", credentials=creds)


def get_or_create_folder(service, name, parent_id=None):
    """Returns folder ID, creates folder if missing."""
    # Escape user input (bank name) so it cannot alter the Drive query.
    safe_name = name.replace("\\", "\\\\").replace("'", "\\'")
    query = (
        f"name='{safe_name}' and mimeType='application/vnd.google-apps.folder' "
        f"and trashed=false"
    )
    if parent_id:
        query += f" and '{parent_id}' in parents"

    results = service.files().list(q=query, fields="files(id)").execute()
    folders = results.get("files", [])

    if folders:
        return folders[0]["id"]

    metadata = {
        "name": name,
        "mimeType": "application/vnd.google-apps.folder",
    }

    if parent_id:
        metadata["parents"] = [parent_id]

    folder = service.files().create(body=metadata, fields="id").execute()
    return folder["id"]


def upload_file_bytes(service, file_bytes, file_name, parent_id):
    """Uploads file to Google Drive from raw bytes."""
    buffer = io.BytesIO(file_bytes)
    media = MediaIoBaseUpload(buffer, mimetype="application/octet-stream", resumable=False)

    metadata = {"name": file_name, "parents": [parent_id]}

    file = service.files().create(
        body=metadata, media_body=media, fields="id"
    ).execute()

    return file["id"]


async def save_document(bank_name: str, user_email: str, file_bytes: bytes, file_name: str):
    service = get_drive_service()

    bank_folder_id = get_or_create_folder(service, bank_name, ROOT_FOLDER_ID)
    user_folder_id = get_or_create_folder(service, user_email, bank_folder_id)
    file_id = upload_file_bytes(service, file_bytes, file_name, user_folder_id)

    return {
        "root_folder_id": ROOT_FOLDER_ID,
        "bank_folder_id": bank_folder_id,
        "user_folder_id": user_folder_id,
        "file_id": file_id,
    }