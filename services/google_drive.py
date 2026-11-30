
import os
from googleapiclient.discovery import build
from googleapiclient.http import MediaFileUpload
from googleapiclient.errors import HttpError
from google_auth_oauthlib.flow import InstalledAppFlow
from google.auth.transport.requests import Request
import pickle

from config import SCOPES
from core.path import ProjectPaths

def _drive_service():
    creds = None

    with open(ProjectPaths().pickle, "rb") as token:
        creds = pickle.load(token)

    if not creds or not creds.valid:
        if creds and creds.expired and creds.refresh_token:
            creds.refresh(Request())
        else:
            flow = InstalledAppFlow.from_client_secrets_file(
                ProjectPaths().credentials, SCOPES
            )
            creds = flow.run_local_server(port=0)

        with open(ProjectPaths().pickle, "wb") as token:
            pickle.dump(creds, token)

    return build("drive", "v3", credentials=creds)


def reserve_drive_file_id():
    return _drive_service().files().generateIds(count=1, space='drive').execute()['ids'][0]


def upload_to_drive(file_path, folder_name=None, filename=None, *, file_id=None):
    service = _drive_service()

    # 👇 自动创建/获取文件夹
    print(f"🔍 查找文件夹: {folder_name}")
    folder_id = None
    if folder_name:
        folder_id = _get_or_create_folder(service, folder_name)
        print("\n✅ 文件夹 ID:", folder_id)

    file_metadata = {
        "name": filename or os.path.basename(file_path)
    }

    if folder_id:
        file_metadata["parents"] = [folder_id]
    if file_id:
        file_metadata['id'] = file_id

    media = MediaFileUpload(file_path, resumable=True)

    try:
        file = service.files().create(
            body=file_metadata, media_body=media, fields="id"
        ).execute()
    except HttpError as error:
        if not file_id or error.resp.status != 409:
            raise
        # The previous request may have completed before its response was saved.
        # Reusing its reserved ID updates the same file, including manual rerenders.
        file = service.files().update(
            fileId=file_id, body={'name': file_metadata['name']},
            media_body=MediaFileUpload(file_path, resumable=True), fields='id'
        ).execute()

    return file.get("id")

def _get_or_create_folder(service, folder_name, parent_id=None):
    # 1. 查找文件夹
    query = (
        "mimeType='application/vnd.google-apps.folder' "
        f"and name='{folder_name}' "
        "and trashed=false"
    )

    if parent_id:
        query += f" and '{parent_id}' in parents"

    results = service.files().list(
        q=query,
        spaces="drive",
        fields="files(id, name)"
    ).execute()

    files = results.get("files", [])

    if files:
        return files[0]["id"]

    # 2. 不存在 → 创建
    metadata = {
        "name": folder_name,
        "mimeType": "application/vnd.google-apps.folder"
    }

    if parent_id:
        metadata["parents"] = [parent_id]

    folder = service.files().create(
        body=metadata,
        fields="id"
    ).execute()

    return folder["id"]

def upload_covers_to_drive(covers, folder_name, title):
    """Upload available cover images alongside the finished video."""
    from pathlib import Path

    uploaded = {}
    for orientation, cover_path in covers.items():
        if not cover_path or not Path(cover_path).is_file():
            continue
        filename = f"{title}_封面_{orientation}{Path(cover_path).suffix}"
        print(f"上传封面: {filename}", flush=True)
        file_id = upload_to_drive(str(cover_path), folder_name=folder_name, filename=filename)
        uploaded[orientation] = dict(file_id=file_id, filename=filename,
                                    folder_name=folder_name, image_path=str(cover_path))
    return uploaded
