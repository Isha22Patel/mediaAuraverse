import os
import io
import uuid
import zipfile
import tempfile
from minio import Minio
import magic
import string
from flask import Flask, request, jsonify
from minio import Minio
from minio.error import S3Error
from flask_cors import CORS

# ---------- CONFIG ----------

MINIO_ENDPOINT = os.getenv("MINIO_ENDPOINT", "localhost:9000")
MINIO_ACCESS_KEY = os.getenv("MINIO_ACCESS_KEY", "minioadmin")
MINIO_SECRET_KEY = os.getenv("MINIO_SECRET_KEY", "minioadmin")
BUCKET = os.getenv("MINIO_BUCKET", "user-uploads")
DEFAULT_URL_EXPIRES = int(os.getenv("DEFAULT_URL_EXPIRES", "3600"))

# ---------- INIT CLIENT ----------
client = Minio(
    MINIO_ENDPOINT,
    access_key=MINIO_ACCESS_KEY,
    secret_key=MINIO_SECRET_KEY,
    secure=True
)

# ---------- EXTENSION SETS ----------
IMAGE_EXTS = {"jpg","jpeg","jpe","png","webp","svg","heic","heif","raw","cr2","nef","arw","dng","rw2","raf","orf"}
DOC_EXTS   = {"pdf","docx","doc","xlsx","xls","pptx","ppt","txt","md","markdown","rtf","srt"}
AUDIO_EXTS = {"wav","mp3","m4a","aac","flac","ogg","oga","opus","amr","wma"}
VIDEO_EXTS = {"mp4","mov","m4v","webm","mkv","avi","mpg","mpeg","flv","3gp"}
ARCHIVE_EXTS = {"zip","tar","gz","tgz","7z","rar"}

# ---------- HELPERS ----------
def ensure_bucket(name):
    if not client.bucket_exists(name):
        client.make_bucket(name)

def sanitize_filename(name: str) -> str:
    name = os.path.basename(name or "")
    name = name.replace(" ", "_")
    # remove dangerous chars
    allowed = "-_.() %s%s" % (string.ascii_letters, string.digits)
    return "".join(c for c in name if c in allowed)[:240] or "file"

def _ext_of(filename: str) -> str:
    return os.path.splitext(filename or "")[1].lower().lstrip(".")

def detect_type_and_folder(file_bytes: bytes, filename: str):
    """
    Return tuple: (mime, folder, ext)
    folder ∈ {"images","docs","audio","video","archives","others"}
    """
    try:
        mime = magic.from_buffer(file_bytes, mime=True)
    except Exception:
        mime = None

    ext = _ext_of(filename or "")

    if mime:
        if mime.startswith("image/"):
            return mime, "images", ext
        if mime.startswith("audio/"):
            return mime, "audio", ext
        if mime.startswith("video/"):
            return mime, "video", ext
        if mime in ("application/pdf",):
            return mime, "docs", ext
        if mime.startswith("text/") or mime in ("application/json","application/xml"):
            return mime, "docs", ext
        if "officedocument" in (mime or "") or "word" in (mime or ""):
            return mime, "docs", ext

    # extension fallback
    if ext in IMAGE_EXTS:
        guessed = f"image/{'jpeg' if ext in ('jpg','jpeg','jpe') else ext}"
        return guessed, "images", ext
    if ext in AUDIO_EXTS:
        guessed = f"audio/{ext}"
        return guessed, "audio", ext
    if ext in VIDEO_EXTS:
        guessed = f"video/{ext}"
        return guessed, "video", ext
    if ext in DOC_EXTS:
        guessed = {
            "pdf":"application/pdf",
            "docx":"application/vnd.openxmlformats-officedocument.wordprocessingml.document",
            "doc":"application/msword",
            "xlsx":"application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
            "txt":"text/plain",
            "md":"text/markdown",
            "srt":"text/plain",
        }.get(ext, "application/octet-stream")
        return guessed, "docs", ext
    if ext in ARCHIVE_EXTS:
        guessed = "application/zip" if ext=="zip" else "application/x-compressed"
        return guessed, "archives", ext

    return (mime or "application/octet-stream"), "others", ext

def upload_bytes_to_minio(bucket: str, object_key: str, data_bytes: bytes, content_type: str):
    bio = io.BytesIO(data_bytes)
    bio.seek(0)
    client.put_object(bucket_name=bucket, object_name=object_key, data=bio, length=len(data_bytes), content_type=content_type)
    return object_key

DEFAULT_URL_EXPIRES = 3600   # URL valid for 1 hour


def presigned_url_for(bucket: str, object_key: str, expires: int = DEFAULT_URL_EXPIRES):
    # expires is seconds
    return client.presigned_get_object(bucket, object_key, expires=int(expires))

# ---------- CORE: process upload ----------
import string
def process_upload_return_urls(user_id: str, filename: str, file_stream, expires_seconds: int = DEFAULT_URL_EXPIRES):
    """
    - user_id: string id
    - filename: original filename (may be None)
    - file_stream: file-like object supporting .read()
    - returns: list of dicts: [{"key": "...", "url": "...", "mime": "..."}]
    """
    ensure_bucket(BUCKET)

    content = file_stream.read()
    if not isinstance(content, (bytes, bytearray)):
        content = content.encode()  # just in case

    mime, folder, ext = detect_type_and_folder(content, filename or "")
    uploaded = []

    # If archive (zip/tar/7z), extract and upload each entry
    # NOTE: we explicitly handle ZIP using Python's zipfile. For rar/7z you'd need external tools.
    if ext == "zip" or mime == "application/zip":
        # Use a temporary file to avoid high memory for large zips
        with tempfile.TemporaryDirectory() as td:
            zip_path = os.path.join(td, "incoming.zip")
            with open(zip_path, "wb") as f:
                f.write(content)
            with zipfile.ZipFile(zip_path, 'r') as z:
                for zi in z.infolist():
                    if zi.is_dir():
                        continue
                    # read entry
                    with z.open(zi) as entry:
                        entry_bytes = entry.read()
                        entry_mime, entry_folder, entry_ext = detect_type_and_folder(entry_bytes, zi.filename)
                        # construct key
                        uid = str(uuid.uuid4())
                        safe = os.path.basename(zi.filename).replace(" ", "_")
                        obj_key = f"users/{user_id}/{entry_folder}/{uid}_{safe}"
                        upload_bytes_to_minio(BUCKET, obj_key, entry_bytes, entry_mime)
                        url = presigned_url_for(BUCKET, obj_key, expires=expires_seconds)
                        uploaded.append({"key": obj_key, "url": url, "mime": entry_mime})
        return uploaded

    # Non-archive file: upload to appropriate folder
    uid = str(uuid.uuid4())
    safe_name = (filename or "file").replace(" ", "_")
    obj_key = f"users/{user_id}/{folder}/{uid}_{safe_name}"
    upload_bytes_to_minio(BUCKET, obj_key, content, mime)
    url = presigned_url_for(BUCKET, obj_key, expires=expires_seconds)
    uploaded.append({"key": obj_key, "url": url, "mime": mime})
    return uploaded




# ---------- Flask endpoints ----------


@app.route('/upload', methods=['POST'])
def upload():

    if 'file' not in request.files:
        return jsonify({'error': 'no file provided'}), 400
    f = request.files['file']
    user_id = request.form.get('user_id') or request.args.get('user_id') or 'anonymous'


    try:
        results = process_upload_return_urls(user_id, f.filename, f.stream)
    except S3Error as e:
        return jsonify({'error': 'minio error', 'details': str(e)}), 500
    except Exception as e:
        return jsonify({'error': 'server error', 'details': str(e)}), 500


    return jsonify(results)




if __name__ == '__main__':
    print('Starting Flask server...')
    ensure_bucket(BUCKET)
    app.run(host='0.0.0.0', port=5000, debug=True)