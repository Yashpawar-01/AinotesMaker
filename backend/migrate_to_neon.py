import mimetypes
import sys
from pathlib import Path

from dotenv import load_dotenv


BACKEND_DIR = Path(__file__).resolve().parent
PROJECT_DIR = BACKEND_DIR.parent
sys.path.insert(0, str(PROJECT_DIR))
load_dotenv(PROJECT_DIR / ".env")

from backend import app as server
from backend import persistence


DOCUMENTS = (
    "users.json",
    "subjects.json",
    "chat_sessions.json",
    "chat_messages.json",
    "password_reset_tokens.json",
)


def migrate():
    if not persistence.using_postgres():
        raise RuntimeError("Set DATABASE_URL to your Neon PostgreSQL connection string first.")

    for file_name in DOCUMENTS:
        server.read_json(file_name, [])

    table_counts = persistence.migrate_sqlite_education(server.education.DB_PATH)
    with server.education.database() as db:
        uploaded_materials = [
            dict(row) for row in db.execute(
                """SELECT id, file_name FROM materials
                   WHERE storage_provider = 'local' AND file_name != ''"""
            ).fetchall()
        ]

    migrated_files = 0
    for material in uploaded_materials:
        local_path = Path(server.UPLOAD_DIR) / material["file_name"]
        if not local_path.is_file():
            raise RuntimeError(
                f"Local uploaded file for material {material['id']} was not found: {local_path}"
            )
        content_type = mimetypes.guess_type(material["file_name"])[0]
        with local_path.open("rb") as source:
            blob_url = server.upload_to_vercel_blob(
                f"study-materials/migrated/{material['id']}-{material['file_name']}",
                source,
                content_type,
            )
        with server.education.database() as db:
            db.execute(
                """UPDATE materials SET file_url = ?, storage_provider = 'blob'
                   WHERE id = ? AND storage_provider = 'local'""",
                (blob_url, material["id"]),
            )
        migrated_files += 1

    print(f"Migrated {len(DOCUMENTS)} JSON data sets into Neon.")
    print(f"Imported SQLite education rows: {table_counts}")
    print(f"Copied {migrated_files} uploaded study files to Vercel Blob.")


if __name__ == "__main__":
    try:
        migrate()
    except Exception as exc:
        print(f"Neon migration failed: {exc}", file=sys.stderr)
        raise
