import os
import sqlite3
import uuid
from contextlib import contextmanager

if __package__:
    from . import persistence
else:
    import persistence


BASE_DIR = os.path.abspath(os.path.dirname(__file__))
DB_PATH = os.path.join(BASE_DIR, "data", "education.db")
try:
    import psycopg

    IntegrityError = psycopg.IntegrityError
except ImportError:
    IntegrityError = sqlite3.IntegrityError

CATEGORIES = {
    "Engineering": {
        "BTech": [
            "Computer Science Engineering (CSE)",
            "Information Technology (IT)",
            "Artificial Intelligence and Machine Learning (AI & ML)",
            "Artificial Intelligence and Data Science (AI & DS)",
            "Electronics and Telecommunication (ENTC)",
            "Electronics Engineering",
            "Mechanical Engineering",
            "Civil Engineering",
            "Electrical Engineering",
            "Chemical Engineering",
            "Robotics and Automation",
            "Mechatronics",
            "Cyber Security",
            "Data Science",
        ],
        "BE": [],
    },
    "Computer Applications": {
        "BCA": [], "MCA": [], "BSc Computer Science": [], "MSc Computer Science": [],
        "BSc IT": [], "MSc IT": [], "BCS": [], "B.Voc Computer Applications": [],
    },
    "Management and Commerce": {
        "BBA": [], "MBA": [], "BCom": [], "MCom": [], "BMS": [], "BBM": [],
        "Bachelor of Finance": [], "Business Analytics": [],
    },
    "Diploma": {
        "Diploma": [
            "Computer Engineering", "Information Technology", "Mechanical Engineering",
            "Civil Engineering", "Electrical Engineering", "Electronics Engineering",
            "Artificial Intelligence and Machine Learning", "Other diploma programs",
        ],
    },
    "Science": {
        "BSc": [
            "Physics", "Chemistry", "Mathematics", "Statistics", "Biotechnology",
            "Microbiology", "Computer Science", "Environmental Science",
        ],
        "MSc": [
            "Physics", "Chemistry", "Mathematics", "Statistics", "Biotechnology",
            "Microbiology", "Computer Science", "Environmental Science",
        ],
    },
    "Arts and Humanities": {
        "BA": [
            "Psychology", "Economics", "Political Science", "History", "Geography",
            "Sociology", "English", "Philosophy",
        ],
        "MA": [
            "Psychology", "Economics", "Political Science", "History", "Geography",
            "Sociology", "English", "Philosophy",
        ],
    },
    "Pharmacy": {"BPharm": [], "MPharm": [], "DPharm": []},
    "Medical and Allied Health Sciences": {"Medical and Allied Health Sciences": []},
    "Law": {"LLB": [], "LLM": []},
    "Agriculture": {"Agriculture": []},
    "Hotel Management": {"Hotel Management": []},
    "Design and Architecture": {"Design": [], "Architecture": []},
    "Education": {"BEd": [], "MEd": []},
    "Other professional courses": {"Other professional courses": []},
}

MATERIAL_CATEGORIES = [
    "Notes", "Textbooks and Reference Books", "Previous Year Question Papers",
    "Question Banks", "MCQs and Practice Tests", "Assignments", "Practical Programs",
    "Lab Manuals", "Syllabus", "Important Questions", "Unit-wise Study Material",
    "Video Lectures", "Presentation Slides", "Projects and Mini Projects",
    "Viva Questions", "Exam Preparation Material", "Other Resources",
]


def connect():
    os.makedirs(os.path.dirname(DB_PATH), exist_ok=True)
    db = sqlite3.connect(DB_PATH)
    db.row_factory = sqlite3.Row
    db.execute("PRAGMA foreign_keys = ON")
    return db


@contextmanager
def database():
    if persistence.using_postgres():
        with persistence.postgres_database() as db:
            yield db
        return
    db = connect()
    try:
        yield db
        db.commit()
    except Exception:
        db.rollback()
        raise
    finally:
        db.close()


def initialize():
    activity_id_column = (
        "BIGSERIAL PRIMARY KEY"
        if persistence.using_postgres()
        else "INTEGER PRIMARY KEY AUTOINCREMENT"
    )
    timestamp_type = "TIMESTAMP" if persistence.using_postgres() else "TEXT"
    with database() as db:
        if persistence.using_postgres():
            persistence.acquire_initialization_lock(db)
        db.executescript(f"""
            CREATE TABLE IF NOT EXISTS education_categories (
                id TEXT PRIMARY KEY, name TEXT NOT NULL UNIQUE, active INTEGER NOT NULL DEFAULT 1
            );
            CREATE TABLE IF NOT EXISTS courses (
                id TEXT PRIMARY KEY, category_id TEXT NOT NULL REFERENCES education_categories(id),
                name TEXT NOT NULL, level TEXT NOT NULL DEFAULT '', structure_type TEXT NOT NULL DEFAULT 'custom',
                active INTEGER NOT NULL DEFAULT 1, UNIQUE(category_id, name)
            );
            CREATE TABLE IF NOT EXISTS branches (
                id TEXT PRIMARY KEY, course_id TEXT NOT NULL REFERENCES courses(id),
                name TEXT NOT NULL, active INTEGER NOT NULL DEFAULT 1, UNIQUE(course_id, name)
            );
            CREATE TABLE IF NOT EXISTS universities (
                id TEXT PRIMARY KEY, name TEXT NOT NULL UNIQUE, active INTEGER NOT NULL DEFAULT 1
            );
            CREATE TABLE IF NOT EXISTS academic_terms (
                id TEXT PRIMARY KEY, course_id TEXT NOT NULL REFERENCES courses(id),
                branch_id TEXT REFERENCES branches(id), university_id TEXT REFERENCES universities(id),
                academic_year TEXT NOT NULL DEFAULT '',
                term_name TEXT NOT NULL, term_type TEXT NOT NULL DEFAULT 'custom',
                term_number INTEGER, active INTEGER NOT NULL DEFAULT 1
            );
            CREATE TABLE IF NOT EXISTS subjects (
                id TEXT PRIMARY KEY, term_id TEXT NOT NULL REFERENCES academic_terms(id),
                name TEXT NOT NULL, description TEXT NOT NULL DEFAULT '', active INTEGER NOT NULL DEFAULT 1
            );
            CREATE TABLE IF NOT EXISTS materials (
                id TEXT PRIMARY KEY, subject_id TEXT NOT NULL REFERENCES subjects(id),
                title TEXT NOT NULL, description TEXT NOT NULL DEFAULT '', category TEXT NOT NULL,
                file_url TEXT NOT NULL, file_type TEXT NOT NULL DEFAULT '', file_name TEXT NOT NULL DEFAULT '',
                university_id TEXT REFERENCES universities(id), tags TEXT NOT NULL DEFAULT '',
                uploaded_by TEXT NOT NULL, uploaded_at {timestamp_type} NOT NULL DEFAULT CURRENT_TIMESTAMP,
                visible INTEGER NOT NULL DEFAULT 1, active INTEGER NOT NULL DEFAULT 1,
                storage_provider TEXT NOT NULL DEFAULT 'external'
            );
            CREATE TABLE IF NOT EXISTS student_profiles (
                user_id TEXT PRIMARY KEY, course_id TEXT REFERENCES courses(id),
                branch_id TEXT REFERENCES branches(id), term_id TEXT REFERENCES academic_terms(id)
            );
            CREATE TABLE IF NOT EXISTS bookmarks (
                user_id TEXT NOT NULL, material_id TEXT NOT NULL REFERENCES materials(id),
                created_at {timestamp_type} NOT NULL DEFAULT CURRENT_TIMESTAMP, PRIMARY KEY(user_id, material_id)
            );
            CREATE TABLE IF NOT EXISTS material_activity (
                id {activity_id_column}, user_id TEXT NOT NULL,
                material_id TEXT NOT NULL REFERENCES materials(id), action TEXT NOT NULL,
                created_at {timestamp_type} NOT NULL DEFAULT CURRENT_TIMESTAMP
            );
            CREATE INDEX IF NOT EXISTS idx_courses_category ON courses(category_id, active);
            CREATE INDEX IF NOT EXISTS idx_branches_course ON branches(course_id, active);
            CREATE INDEX IF NOT EXISTS idx_terms_course_branch ON academic_terms(course_id, branch_id, active);
            CREATE INDEX IF NOT EXISTS idx_subjects_term ON subjects(term_id, active);
            CREATE INDEX IF NOT EXISTS idx_materials_subject_category ON materials(subject_id, category, visible, active);
            CREATE INDEX IF NOT EXISTS idx_activity_user_action ON material_activity(user_id, action, created_at);
        """)
        if persistence.using_postgres():
            term_columns = {
                row["column_name"] for row in db.execute(
                    """SELECT column_name FROM information_schema.columns
                       WHERE table_schema = current_schema()
                         AND table_name = 'academic_terms'"""
                ).fetchall()
            }
        else:
            term_columns = {
                row["name"] for row in db.execute("PRAGMA table_info(academic_terms)").fetchall()
            }
        material_columns = (
            {row["column_name"] for row in db.execute(
                """SELECT column_name FROM information_schema.columns
                   WHERE table_schema = current_schema()
                     AND table_name = 'materials'"""
            ).fetchall()}
            if persistence.using_postgres()
            else {row["name"] for row in db.execute("PRAGMA table_info(materials)").fetchall()}
        )
        if "storage_provider" not in material_columns:
            db.execute(
                "ALTER TABLE materials ADD COLUMN storage_provider TEXT NOT NULL DEFAULT 'external'"
            )
        if "university_id" not in term_columns:
            db.execute(
                "ALTER TABLE academic_terms ADD COLUMN university_id TEXT REFERENCES universities(id)"
            )
        for category_name, courses in CATEGORIES.items():
            category_id = _stable_id("cat", category_name)
            db.execute(
                "INSERT INTO education_categories(id, name) VALUES (?, ?) ON CONFLICT DO NOTHING",
                (category_id, category_name),
            )
            for course_name, branch_names in courses.items():
                course_id = _stable_id("course", category_name + ":" + course_name)
                level = course_name if course_name not in {"BTech", "BE", "Diploma"} else course_name
                db.execute(
                    """INSERT INTO courses(id, category_id, name, level, structure_type)
                       VALUES (?, ?, ?, ?, 'custom') ON CONFLICT DO NOTHING""",
                    (course_id, category_id, course_name, level),
                )
                for branch_name in branch_names:
                    db.execute(
                        """INSERT INTO branches(id, course_id, name) VALUES (?, ?, ?)
                           ON CONFLICT DO NOTHING""",
                        (_stable_id("branch", course_name + ":" + branch_name), course_id, branch_name),
                    )


def _stable_id(prefix, value):
    return f"{prefix}_{uuid.uuid5(uuid.NAMESPACE_URL, value).hex[:16]}"
