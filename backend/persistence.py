import json
import os
import sqlite3
from contextlib import contextmanager
from datetime import datetime


def postgres_url():
    return os.getenv("DATABASE_URL") or os.getenv("NEON_DATABASE_URL")


def using_postgres():
    return bool(postgres_url())


class PostgresDatabase:
    def __init__(self, connection):
        self.connection = connection

    @staticmethod
    def _query(sql):
        return sql.replace("?", "%s")

    def execute(self, sql, params=()):
        return self.connection.execute(self._query(sql), params)

    def executescript(self, sql):
        for statement in sql.split(";"):
            if statement.strip():
                self.connection.execute(statement)


@contextmanager
def postgres_database():
    import psycopg
    from psycopg.rows import dict_row

    connection = psycopg.connect(postgres_url(), row_factory=dict_row)
    database = PostgresDatabase(connection)
    try:
        yield database
        connection.commit()
    except Exception:
        connection.rollback()
        raise
    finally:
        connection.close()


def acquire_initialization_lock(database):
    database.execute(
        "SELECT pg_advisory_xact_lock(hashtext(?), hashtext(?))",
        ("ai-study-hub", "schema-initialization"),
    )


def initialize_json_documents():
    with postgres_database() as db:
        acquire_initialization_lock(db)
        db.execute("""
            CREATE TABLE IF NOT EXISTS app_json_documents (
                name TEXT PRIMARY KEY,
                content TEXT NOT NULL
            )
        """)


def missing_json_documents(names):
    with postgres_database() as db:
        rows = db.execute(
            "SELECT name FROM app_json_documents WHERE name = ANY(?)",
            (list(names),),
        ).fetchall()
    existing = {row["name"] for row in rows}
    return [name for name in names if name not in existing]


def read_json_document(file_name, default, initial_value):
    with postgres_database() as db:
        row = db.execute(
            "SELECT content FROM app_json_documents WHERE name = ?",
            (file_name,),
        ).fetchone()
        if row:
            return json.loads(row["content"])
        value = initial_value if initial_value is not None else default
        db.execute(
            """INSERT INTO app_json_documents(name, content) VALUES (?, ?)
               ON CONFLICT(name) DO NOTHING""",
            (file_name, json.dumps(value)),
        )
        return value


def write_json_document(file_name, value):
    with postgres_database() as db:
        db.execute(
            """INSERT INTO app_json_documents(name, content) VALUES (?, ?)
               ON CONFLICT(name) DO UPDATE SET content = excluded.content""",
            (file_name, json.dumps(value)),
        )


def load_json_document_file(path, default):
    if not os.path.isfile(path):
        return default
    with open(path, "r", encoding="utf-8") as file:
        return json.load(file)


def migrate_sqlite_education(source_path):
    if not os.path.isfile(source_path):
        return {}
    source = sqlite3.connect(f"file:{source_path}?mode=ro", uri=True)
    source.row_factory = sqlite3.Row
    table_order = (
        "education_categories", "courses", "branches", "universities",
        "academic_terms", "subjects", "materials", "student_profiles",
        "bookmarks", "material_activity",
    )
    counts = {}
    try:
        with postgres_database() as target:
            for table in table_order:
                exists = source.execute(
                    "SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = ?",
                    (table,),
                ).fetchone()
                if not exists:
                    continue
                source_columns = [
                    row["name"] for row in source.execute(f'PRAGMA table_info("{table}")')
                ]
                target_column_types = {
                    row["column_name"]: row["data_type"]
                    for row in target.execute(
                        """SELECT column_name, data_type FROM information_schema.columns
                           WHERE table_schema = current_schema() AND table_name = ?""",
                        (table,),
                    ).fetchall()
                }
                target_columns = set(target_column_types)
                columns = [column for column in source_columns if column in target_columns]
                if table == "materials" and "storage_provider" in target_columns and "storage_provider" not in columns:
                    columns.append("storage_provider")
                if not columns:
                    continue
                column_sql = ", ".join(f'"{column}"' for column in columns)
                placeholders = ", ".join("%s" for _ in columns)
                insert = (
                    f'INSERT INTO "{table}" ({column_sql}) VALUES ({placeholders}) '
                    "ON CONFLICT DO NOTHING"
                )
                source_column_sql = ", ".join(
                    f'"{column}"' for column in columns if column in source_columns
                )
                rows = source.execute(
                    f'SELECT {source_column_sql} FROM "{table}"'
                ).fetchall()
                for row in rows:
                    values = []
                    for column in columns:
                        if column == "storage_provider" and column not in source_columns:
                            is_local = (
                                "file_name" in source_columns
                                and bool(row["file_name"])
                                and str(row["file_url"]).startswith("/api/materials/")
                            )
                            values.append("local" if is_local else "external")
                        elif (
                            target_column_types.get(column, "").startswith("timestamp")
                            and row[column] is not None
                            and isinstance(row[column], str)
                        ):
                            values.append(datetime.fromisoformat(row[column].replace("Z", "+00:00")))
                        else:
                            values.append(row[column])
                    target.execute(insert, tuple(values))
                counts[table] = len(rows)
            if "material_activity" in counts:
                target.execute("""
                    SELECT setval(
                        pg_get_serial_sequence('material_activity', 'id'),
                        COALESCE(MAX(id), 1),
                        MAX(id) IS NOT NULL
                    ) FROM material_activity
                """)
    finally:
        source.close()
    return counts
