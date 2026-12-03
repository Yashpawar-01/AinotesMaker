import io
import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock, patch


BACKEND_DIR = Path(__file__).resolve().parent
sys.path.insert(0, str(BACKEND_DIR))

import app as server


class ResourceLinkTests(unittest.TestCase):
    def setUp(self):
        self.previous_admin_emails = os.environ.get("ADMIN_EMAILS")
        os.environ["ADMIN_EMAILS"] = "links-admin@example.test"
        self.temp_dir = tempfile.TemporaryDirectory()
        self.data_dir = Path(self.temp_dir.name) / "data"
        self.data_dir.mkdir()
        self.previous_data_dir = server.DATA_DIR
        self.previous_upload_dir = server.UPLOAD_DIR
        self.previous_db_path = server.education.DB_PATH
        server.DATA_DIR = str(self.data_dir)
        server.UPLOAD_DIR = str(self.data_dir / "uploads")
        server.education.DB_PATH = str(self.data_dir / "education.db")
        server.education.initialize()
        server.app.config.update(TESTING=True, SECRET_KEY="resource-link-test-key")
        self.client = server.app.test_client()
        self.client.post(
            "/api/register",
            json={
                "full_name": "Link Admin",
                "email": "links-admin@example.test",
                "password": "password-123",
            },
        )
        catalog = self.client.get("/api/education/catalog").get_json()
        self.course = catalog["categories"][0]["courses"][0]
        term = self.client.post(
            "/api/admin/terms",
            json={
                "course_id": self.course["id"],
                "term_name": "First Year",
                "term_type": "year",
            },
        )
        self.assertEqual(term.status_code, 201, term.get_json())
        self.subject = self.client.post(
            "/api/admin/subjects",
            json={"term_id": term.get_json()["id"], "name": "Link Test Subject"},
        ).get_json()

    def tearDown(self):
        server.DATA_DIR = self.previous_data_dir
        server.UPLOAD_DIR = self.previous_upload_dir
        server.education.DB_PATH = self.previous_db_path
        if self.previous_admin_emails is None:
            os.environ.pop("ADMIN_EMAILS", None)
        else:
            os.environ["ADMIN_EMAILS"] = self.previous_admin_emails
        self.temp_dir.cleanup()

    def test_pasted_browser_link_opens_and_is_recorded(self):
        response = self.client.post(
            "/api/admin/materials",
            data={
                "subject_id": self.subject["id"],
                "title": "Lecture video",
                "category": "Video Lectures",
                "file_url": "youtu.be/dQw4w9WgXcQ",
                "visible": "true",
            },
            content_type="multipart/form-data",
        )
        self.assertEqual(response.status_code, 201)
        material_id = response.get_json()["id"]

        material = self.client.get(f"/api/materials/{material_id}").get_json()["material"]
        self.assertEqual(material["file_url"], "https://youtu.be/dQw4w9WgXcQ")
        self.assertEqual(material["file_type"], "video")

        opened = self.client.get(
            f"/api/materials/{material_id}/file", follow_redirects=False
        )
        self.assertEqual(opened.status_code, 302)
        self.assertEqual(opened.headers["Location"], material["file_url"])

        dashboard = self.client.get("/api/dashboard").get_json()
        self.assertIn(
            material_id,
            [item["id"] for item in dashboard["recently_viewed"]],
        )

    def test_link_can_be_updated_and_hidden(self):
        created = self.client.post(
            "/api/admin/materials",
            json={
                "subject_id": self.subject["id"],
                "title": "Lecture link",
                "category": "Video Lectures",
                "file_url": "https://youtu.be/dQw4w9WgXcQ",
            },
        )
        material_id = created.get_json()["id"]

        updated = self.client.patch(
            "/api/admin/materials",
            json={
                "id": material_id,
                "file_url": "https://www.youtube.com/watch?v=abc123",
                "title": "Updated lecture link",
            },
        )
        self.assertEqual(updated.status_code, 200)
        material = self.client.get(f"/api/materials/{material_id}").get_json()["material"]
        self.assertEqual(material["file_url"], "https://www.youtube.com/watch?v=abc123")
        self.assertEqual(material["title"], "Updated lecture link")

        hidden = self.client.patch(
            "/api/admin/materials", json={"id": material_id, "visible": False}
        )
        self.assertEqual(hidden.status_code, 200)
        self.assertEqual(self.client.get("/api/education/materials").get_json()["materials"], [])

    def test_unsafe_resource_scheme_is_rejected(self):
        response = self.client.post(
            "/api/admin/materials",
            json={
                "subject_id": self.subject["id"],
                "title": "Invalid link",
                "category": "Other Resources",
                "file_url": "javascript:alert(1)",
            },
        )
        self.assertEqual(response.status_code, 400)

    def test_vercel_upload_is_saved_and_served_from_blob(self):
        blob_url = "https://example.public.blob.vercel-storage.com/study-materials/notes.pdf"
        with patch.dict(os.environ, {"VERCEL": "1", "BLOB_READ_WRITE_TOKEN": "test-token"}):
            with patch.object(server, "upload_to_vercel_blob", return_value=blob_url):
                response = self.client.post(
                    "/api/admin/materials",
                    data={
                        "subject_id": self.subject["id"],
                        "title": "Cloud-hosted notes",
                        "category": "Notes",
                        "file": (io.BytesIO(b"%PDF-1.4 test file"), "notes.pdf"),
                    },
                    content_type="multipart/form-data",
                )
            self.assertEqual(response.status_code, 201, response.get_json())
            material_id = response.get_json()["id"]
            material = self.client.get(f"/api/materials/{material_id}").get_json()["material"]
            self.assertEqual(material["storage_provider"], "blob")
            self.assertEqual(material["file_url"], blob_url)

            blob_response = Mock(ok=True, content=b"%PDF-1.4 test file")
            blob_response.headers = {"Content-Type": "application/pdf"}
            with patch.object(server.requests, "get", return_value=blob_response) as download:
                fetched = self.client.get(f"/api/materials/{material_id}/file")
            self.assertEqual(fetched.status_code, 200)
            self.assertEqual(fetched.mimetype, "application/pdf")
            download.assert_called_once_with(
                blob_url,
                headers={"Authorization": "Bearer test-token"},
                timeout=(10, 90),
            )

    def test_blob_upload_uses_configured_token(self):
        response = Mock(ok=True)
        response.json.return_value = {"url": "https://example.public.blob.vercel-storage.com/file.pdf"}
        with patch.dict(os.environ, {"BLOB_READ_WRITE_TOKEN": "test-token"}):
            with patch.object(server.requests, "put", return_value=response) as upload:
                url = server.upload_to_vercel_blob(
                    "study-materials/file.pdf", b"pdf content", "application/pdf"
                )

        self.assertEqual(url, response.json.return_value["url"])
        self.assertEqual(
            upload.call_args.kwargs["headers"]["Authorization"],
            "Bearer test-token",
        )
        self.assertEqual(upload.call_args.kwargs["headers"]["x-api-version"], "7")

    def test_postgres_json_storage_does_not_create_local_data_directory(self):
        with patch.object(server.persistence, "using_postgres", return_value=True), \
                patch.object(server.persistence, "load_json_document_file", return_value=None), \
                patch.object(server.persistence, "read_json_document", return_value=[]), \
                patch.object(server.persistence, "write_json_document") as write_document, \
                patch.object(server, "ensure_data_dir") as ensure_data_dir:
            self.assertEqual(server.read_json("users.json", []), [])
            server.write_json("users.json", [{"id": "test"}])

        write_document.assert_called_once_with("users.json", [{"id": "test"}])
        ensure_data_dir.assert_not_called()


if __name__ == "__main__":
    unittest.main()
