import sqlite3
import sys
import tempfile
import unittest
from contextlib import contextmanager
from datetime import datetime
from pathlib import Path
from unittest.mock import patch


BACKEND_DIR = Path(__file__).resolve().parent
sys.path.insert(0, str(BACKEND_DIR))

import education
import persistence


class FakeCursor:
    def __init__(self, rows=()):
        self.rows = rows

    def fetchall(self):
        return self.rows


class FakePostgresDatabase:
    def __init__(self):
        self.inserts = []
        self.material_columns = {
            "id": "text",
            "file_url": "text",
            "file_name": "text",
            "uploaded_at": "timestamp without time zone",
            "storage_provider": "text",
        }

    def execute(self, sql, params=()):
        if "information_schema.columns" in sql:
            if params[0] != "materials":
                return FakeCursor()
            return FakeCursor([
                {"column_name": name, "data_type": data_type}
                for name, data_type in self.material_columns.items()
            ])
        self.inserts.append((sql, params))
        return FakeCursor()


class FakeInitializationDatabase:
    def __init__(self):
        self.statements = []

    def executescript(self, sql):
        self.statements.append(("script", sql))

    def execute(self, sql, params=()):
        self.statements.append(("execute", sql, params))
        if "academic_terms" in sql:
            return FakeCursor([{"column_name": "university_id"}])
        if "materials" in sql:
            return FakeCursor([{"column_name": "storage_provider"}])
        return FakeCursor()


class PersistenceMigrationTests(unittest.TestCase):
    def test_json_document_table_initialization_takes_advisory_lock(self):
        target = FakePostgresDatabase()

        @contextmanager
        def fake_postgres_database():
            yield target

        with patch.object(persistence, "postgres_database", fake_postgres_database):
            persistence.initialize_json_documents()

        self.assertIn("pg_advisory_xact_lock", target.inserts[0][0])
        self.assertIn("CREATE TABLE IF NOT EXISTS app_json_documents", target.inserts[1][0])

    def test_education_schema_initialization_takes_advisory_lock(self):
        target = FakeInitializationDatabase()

        @contextmanager
        def fake_database():
            yield target

        with patch.object(education, "database", fake_database), \
                patch.object(education.persistence, "using_postgres", return_value=True):
            education.initialize()

        self.assertIn("pg_advisory_xact_lock", target.statements[0][1])
        self.assertEqual(target.statements[1][0], "script")

    def test_imports_old_material_rows_and_converts_local_uploads(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            source_path = Path(temp_dir) / "education.db"
            source = sqlite3.connect(source_path)
            source.execute(
                """CREATE TABLE materials (
                    id TEXT, file_url TEXT, file_name TEXT, uploaded_at TEXT
                )"""
            )
            source.executemany(
                "INSERT INTO materials VALUES (?, ?, ?, ?)",
                [
                    ("local-1", "/api/materials/local-1/file", "notes.pdf",
                     "2025-03-01 10:30:00"),
                    ("external-1", "https://example.test/notes.pdf", "",
                     "2025-03-02 11:45:00"),
                ],
            )
            source.commit()
            source.close()

            target = FakePostgresDatabase()

            @contextmanager
            def fake_postgres_database():
                yield target

            with patch.object(persistence, "postgres_database", fake_postgres_database):
                counts = persistence.migrate_sqlite_education(str(source_path))

        self.assertEqual(counts, {"materials": 2})
        self.assertEqual(len(target.inserts), 2)
        first_values = target.inserts[0][1]
        second_values = target.inserts[1][1]
        self.assertEqual(first_values[4], "local")
        self.assertEqual(second_values[4], "external")
        self.assertIsInstance(first_values[3], datetime)
        self.assertEqual(first_values[3], datetime(2025, 3, 1, 10, 30))


if __name__ == "__main__":
    unittest.main()
