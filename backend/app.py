import json
import os
import secrets
from datetime import datetime, timedelta
from io import BytesIO
from urllib.parse import urlparse

from docx import Document
from dotenv import load_dotenv
from flask import Flask, jsonify, redirect, request, send_file, send_from_directory, session
from flask_cors import CORS
from flask_mail import Mail, Message
from reportlab.lib.pagesizes import letter
from reportlab.lib.styles import getSampleStyleSheet
from reportlab.platypus import Paragraph, SimpleDocTemplate, Spacer
import requests
from werkzeug.security import check_password_hash, generate_password_hash
from werkzeug.utils import secure_filename

if __package__:
    from . import education, persistence
else:
    import education
    import persistence

BASE_DIR = os.path.abspath(os.path.dirname(__file__))
load_dotenv(os.path.join(BASE_DIR, "..", ".env"))

DATA_DIR = os.path.join(BASE_DIR, "data")
FRONTEND_DIR = os.path.abspath(os.path.join(BASE_DIR, "..", "frontend"))
UPLOAD_DIR = os.path.join(DATA_DIR, "uploads")
ALLOWED_UPLOAD_EXTENSIONS = {
    "pdf", "ppt", "pptx", "doc", "docx", "png", "jpg", "jpeg", "webp", "mp4", "webm"
}

app = Flask(
    __name__,
    static_folder=FRONTEND_DIR,
    static_url_path="",
    template_folder=FRONTEND_DIR
)
app.config["SECRET_KEY"] = os.getenv("SECRET_KEY", "ai-study-hub-secret-key")
app.config["SESSION_COOKIE_SAMESITE"] = "Lax"
app.config["MAX_CONTENT_LENGTH"] = 4 * 1024 * 1024 if os.getenv("VERCEL") else 100 * 1024 * 1024

# Email config
app.config["MAIL_SERVER"] = os.getenv("MAIL_SERVER", "smtp.gmail.com")
app.config["MAIL_PORT"] = int(os.getenv("MAIL_PORT", 587))
app.config["MAIL_USERNAME"] = os.getenv("MAIL_USERNAME", "your-email@gmail.com")
app.config["MAIL_PASSWORD"] = os.getenv("MAIL_PASSWORD", "your-app-password")
app.config["MAIL_USE_TLS"] = True
app.config["MAIL_USE_SSL"] = False
app.config["MAIL_DEFAULT_SENDER"] = os.getenv("MAIL_DEFAULT_SENDER", "your-email@gmail.com")
app.config["FRONTEND_URL"] = os.getenv("FRONTEND_URL", "http://localhost:5000")

mail = Mail(app)
CORS(app, supports_credentials=True, resources={r"/api/*": {"origins": "*"}})
if os.getenv("VERCEL") and not persistence.using_postgres():
    raise RuntimeError("Set DATABASE_URL to a persistent Neon PostgreSQL database before deploying to Vercel.")
if os.getenv("VERCEL") and not os.getenv("SECRET_KEY"):
    raise RuntimeError("Set SECRET_KEY in the Vercel project environment variables before deploying.")
if persistence.using_postgres():
    persistence.initialize_json_documents()
education.initialize()

# Gemini
GEMINI_API_KEY = os.getenv("GEMINI_API_KEY")
GEMINI_MODEL = os.getenv("GEMINI_MODEL", "gemini-2.5-flash")


def gemini_is_configured():
    return bool(
        GEMINI_API_KEY
        and GEMINI_API_KEY.strip()
        and GEMINI_API_KEY.strip().lower() not in {
            "your-gemini-api-key",
            "your_gemini_api_key",
            "replace-me",
        }
    )


class GeminiAPIError(RuntimeError):
    pass


def generate_gemini_content(contents, system_instruction, json_response=False):
    if not gemini_is_configured():
        raise GeminiAPIError("Gemini is not configured. Set GEMINI_API_KEY to your real API key in the project .env file and restart the app.")

    url = f"https://generativelanguage.googleapis.com/v1beta/models/{GEMINI_MODEL}:generateContent"
    payload = {
        "systemInstruction": {"parts": [{"text": system_instruction}]},
        "contents": contents,
        "generationConfig": {"temperature": 0.7, "maxOutputTokens": 2048}
    }
    if json_response:
        payload["generationConfig"]["responseMimeType"] = "application/json"

    try:
        response = requests.post(
            url,
            headers={"x-goog-api-key": GEMINI_API_KEY},
            json=payload,
            timeout=(10, 60)
        )
    except requests.RequestException as exc:
        raise GeminiAPIError("Could not connect to Gemini. Check your network and try again.") from exc

    if not response.ok:
        app.logger.error("Gemini API returned HTTP %s", response.status_code)
        raise GeminiAPIError(
            f"Gemini request failed (HTTP {response.status_code}). Check your API key, model access, and usage limits."
        )

    try:
        result = response.json()
        text = "".join(
            part.get("text", "")
            for candidate in result.get("candidates", [])
            for part in candidate.get("content", {}).get("parts", [])
            if isinstance(part.get("text"), str)
        ).strip()
    except (ValueError, AttributeError, TypeError) as exc:
        raise GeminiAPIError("Gemini returned an invalid response. Please try again.") from exc

    if not text:
        raise GeminiAPIError("Gemini returned no text. The request may have been blocked; try rephrasing it.")
    return text


# --------------------------
# JSON helpers
# --------------------------
def ensure_data_dir():
    os.makedirs(DATA_DIR, exist_ok=True)


def read_json(file_name, default):
    path = os.path.join(DATA_DIR, file_name)
    if persistence.using_postgres():
        try:
            initial_value = persistence.load_json_document_file(path, default)
        except (json.JSONDecodeError, OSError) as exc:
            app.logger.exception("Unable to load initial JSON data from %s", path)
            raise RuntimeError(f"Unable to load initial data file: {file_name}") from exc
        return persistence.read_json_document(file_name, default, initial_value)
    ensure_data_dir()
    if not os.path.exists(path):
        with open(path, "w", encoding="utf-8") as f:
            json.dump(default, f, indent=2)
    with open(path, "r", encoding="utf-8") as f:
        try:
            return json.load(f)
        except json.JSONDecodeError:
            return default


def write_json(file_name, data):
    if persistence.using_postgres():
        persistence.write_json_document(file_name, data)
        return
    ensure_data_dir()
    path = os.path.join(DATA_DIR, file_name)
    with open(path, "w", encoding="utf-8") as f:
        json.dump(data, f, indent=2)


if os.getenv("VERCEL"):
    for file_name in (
        "users.json",
        "subjects.json",
        "chat_sessions.json",
        "chat_messages.json",
        "password_reset_tokens.json",
    ):
        read_json(file_name, [])


def next_id(prefix):
    return f"{prefix}_{secrets.token_hex(6)}"


def user_payload(user):
    admin_emails = {
        email.strip().lower()
        for email in os.getenv("ADMIN_EMAILS", "").split(",")
        if email.strip()
    }
    return {
        "id": user.get("id"),
        "full_name": user.get("full_name"),
        "email": user.get("email"),
        "education_stream": user.get("education_stream", "Software Engineering"),
        "is_onboarded": user.get("is_onboarded", False),
        "is_admin": user.get("email", "").lower() in admin_emails,
        "created_at": user.get("created_at")
    }


def normalize_payload(payload):
    if payload is None:
        return {}
    if isinstance(payload, dict):
        return payload
    return {}


def require_login():
    user_id = session.get("user_id")
    if not user_id:
        return None

    users = read_json("users.json", [])
    for user in users:
        if user.get("id") == user_id:
            return user
    return None


def require_admin():
    user = require_login()
    admin_emails = {
        email.strip().lower()
        for email in os.getenv("ADMIN_EMAILS", "").split(",")
        if email.strip()
    }
    if not user:
        return None, (jsonify({"error": "Unauthorized"}), 401)
    if user.get("email", "").lower() not in admin_emails:
        return None, (jsonify({"error": "Administrator access required"}), 403)
    return user, None


def education_rows(query, params=()):
    with education.database() as db:
        return [dict(row) for row in db.execute(query, params).fetchall()]


def material_select(where_clause="1 = 1", params=(), limit=100):
    results = education_rows(
        f"""SELECT m.id, m.title, m.description, m.category, m.file_url, m.file_type,
                   m.file_name, m.storage_provider, m.tags, m.uploaded_by, m.uploaded_at, m.visible,
                   s.id AS subject_id, s.name AS subject,
                   t.id AS term_id, t.term_name, t.academic_year, t.term_type,
                   t.term_number, c.id AS course_id, c.name AS course,
                   b.id AS branch_id, b.name AS branch,
                   ec.id AS category_id, ec.name AS education_category,
                   COALESCE(m.university_id, t.university_id) AS university_id,
                   u.name AS university
            FROM materials m
            JOIN subjects s ON s.id = m.subject_id AND s.active = 1
            JOIN academic_terms t ON t.id = s.term_id AND t.active = 1
            JOIN courses c ON c.id = t.course_id AND c.active = 1
            JOIN education_categories ec ON ec.id = c.category_id AND ec.active = 1
            LEFT JOIN branches b ON b.id = t.branch_id AND b.active = 1
            LEFT JOIN universities u ON u.id = COALESCE(m.university_id, t.university_id)
            WHERE m.active = 1 AND {where_clause}
            ORDER BY m.uploaded_at DESC LIMIT ?""",
        (*params, limit),
    )
    for material in results:
        if hasattr(material.get("uploaded_at"), "isoformat"):
            material["uploaded_at"] = material["uploaded_at"].isoformat()
    return results


def normalize_resource_url(raw_url):
    value = (raw_url or "").strip()
    if not value:
        return None
    if not value.lower().startswith(("http://", "https://")):
        value = f"https://{value}"
    try:
        parsed = urlparse(value)
        if parsed.scheme not in {"http", "https"} or not parsed.hostname:
            return None
        parsed.port
    except ValueError:
        return None
    return parsed.geturl()


def infer_resource_type(resource_url):
    parsed = urlparse(resource_url)
    hostname = (parsed.hostname or "").lower()
    if hostname == "youtu.be" or any(
        hostname == domain or hostname.endswith(f".{domain}")
        for domain in ("youtube.com", "vimeo.com")
    ):
        return "video"
    extension = os.path.splitext(parsed.path)[1].lower().lstrip(".")
    return extension if extension in ALLOWED_UPLOAD_EXTENSIONS else "link"


def blob_token():
    return os.getenv("BLOB_READ_WRITE_TOKEN", "").strip()


def upload_to_vercel_blob(filename, content, content_type):
    token = blob_token()
    if not token:
        raise RuntimeError("Set BLOB_READ_WRITE_TOKEN to upload study files on Vercel.")
    from urllib.parse import quote

    url = f"https://blob.vercel-storage.com/{quote(filename, safe='/')}"
    try:
        response = requests.put(
            url,
            headers={
                "Authorization": f"Bearer {token}",
                "x-api-version": "7",
                "x-content-type": content_type or "application/octet-stream",
                "x-add-random-suffix": "1",
            },
            data=content,
            timeout=(10, 90),
        )
    except requests.RequestException as exc:
        raise RuntimeError("Could not connect to Vercel Blob. Please try the upload again.") from exc
    if not response.ok:
        app.logger.error("Vercel Blob upload returned HTTP %s", response.status_code)
        raise RuntimeError(f"Vercel Blob rejected the upload (HTTP {response.status_code}).")
    try:
        payload = response.json()
    except ValueError as exc:
        raise RuntimeError("Vercel Blob returned an invalid upload response.") from exc
    if not isinstance(payload, dict) or not payload.get("url"):
        raise RuntimeError("Vercel Blob did not return a file URL.")
    return payload["url"]


def parse_visibility(value, default=True):
    if value is None:
        value = default
    if isinstance(value, str):
        return value.strip().lower() not in {"false", "0", "no", "off"}
    return bool(value)


def send_reset_email(user_email, token):
    reset_url = f"{app.config['FRONTEND_URL']}/reset.html?token={token}"
    msg = Message(
        subject="AI Study Hub - Password Reset",
        recipients=[user_email],
        body=(
            "Hello,\n\n"
            "You requested a password reset for your AI Study Hub account.\n\n"
            f"Reset your password here: {reset_url}\n\n"
            "This link is valid for 60 minutes.\n\n"
            "If you did not request this, you can ignore this email."
        ),
        html=(
            "<p>Hello,</p>"
            "<p>You requested a password reset for your AI Study Hub account.</p>"
            f"<p><a href='{reset_url}'>Reset Password</a></p>"
            "<p>This link is valid for 60 minutes.</p>"
            "<p>If you did not request this, you can ignore this email.</p>"
        )
    )
    mail.send(msg)


def create_word_document(notes):
    doc = Document()
    doc.add_heading(notes.get("title", "Study Notes"), level=1)

    if notes.get("summary"):
        doc.add_paragraph(notes["summary"])

    if notes.get("key_concepts"):
        doc.add_heading("Key Concepts", level=2)
        for item in notes["key_concepts"]:
            doc.add_paragraph(f"- {item}")

    if notes.get("study_plan"):
        doc.add_heading("Study Plan", level=2)
        for idx, item in enumerate(notes["study_plan"], start=1):
            doc.add_paragraph(f"{idx}. {item}")

    buffer = BytesIO()
    doc.save(buffer)
    buffer.seek(0)
    return buffer


def create_pdf_document(notes):
    buffer = BytesIO()
    doc = SimpleDocTemplate(
        buffer,
        pagesize=letter,
        rightMargin=40,
        leftMargin=40,
        topMargin=40,
        bottomMargin=40
    )

    styles = getSampleStyleSheet()
    story = []

    story.append(Paragraph(notes.get("title", "Study Notes"), styles["Title"]))
    story.append(Spacer(1, 20))

    if notes.get("summary"):
        story.append(Paragraph(notes["summary"], styles["BodyText"]))
        story.append(Spacer(1, 12))

    if notes.get("key_concepts"):
        story.append(Paragraph("Key Concepts", styles["Heading2"]))
        for item in notes["key_concepts"]:
            story.append(Paragraph(f"• {item}", styles["BodyText"]))
        story.append(Spacer(1, 12))

    if notes.get("study_plan"):
        story.append(Paragraph("Study Plan", styles["Heading2"]))
        for idx, item in enumerate(notes["study_plan"], start=1):
            story.append(Paragraph(f"{idx}. {item}", styles["BodyText"]))

    doc.build(story)
    buffer.seek(0)
    return buffer


# --------------------------
# AI generation
# --------------------------
def generate_notes_placeholder(topic, stream_name):
    topic_clean = (topic or "Study Topic").strip()
    stream = stream_name or "Software Engineering"

    response_text = generate_gemini_content(
        [{"role": "user", "parts": [{"text": (
            f"Generate concise, useful, beginner-friendly study notes on {topic_clean} "
            f"for a student in {stream}. Return a JSON object with title, summary, "
            "key_concepts (an array of strings), and study_plan (an array of strings)."
        )}]}],
        "You are an expert academic tutor. Return only valid JSON.",
        json_response=True
    )
    try:
        data = json.loads(response_text)
    except json.JSONDecodeError as exc:
        raise GeminiAPIError("Gemini did not return valid study notes. Please try again.") from exc

    if not isinstance(data, dict):
        raise GeminiAPIError("Gemini returned study notes in an unexpected format.")
    if not isinstance(data.get("key_concepts"), list):
        data["key_concepts"] = []
    if not isinstance(data.get("study_plan"), list):
        data["study_plan"] = []
    data["title"] = data.get("title") or topic_clean
    data["summary"] = data.get("summary") or f"Study notes for {topic_clean}."
    return data


def generate_ai_reply(message, stream_name, conversation_history=None):
    contents = []
    for item in (conversation_history or [])[-12:]:
        role = item.get("role")
        content = item.get("content")
        if role in {"user", "assistant"} and isinstance(content, str) and content.strip():
            contents.append({
                "role": "model" if role == "assistant" else "user",
                "parts": [{"text": content}]
            })
    contents.append({"role": "user", "parts": [{"text": message}]})

    return generate_gemini_content(
        contents,
        (
            "You are a helpful academic tutor and coding mentor. "
            "Answer the student's actual question clearly and educationally. "
            f"The student's education stream is {stream_name}."
        )
    )


# --------------------------
# Routes
# --------------------------
@app.route("/api/health", methods=["GET"])
def health():
    return jsonify({
        "status": "ok",
        "message": "AI Study Hub backend is running",
        "storage": "postgres" if persistence.using_postgres() else "sqlite",
    })

@app.route("/api/register", methods=["POST"])
def register():
    data = normalize_payload(request.get_json(silent=True))
    if not data:
        data = request.form.to_dict()

    full_name = (data.get("full_name") or "").strip()
    email = (data.get("email") or "").strip().lower()
    password = data.get("password") or ""

    if not full_name or not email or not password:
        return jsonify({"error": "Full name, email, and password are required"}), 400

    if len(password) < 8:
        return jsonify({"error": "Password must be at least 8 characters long"}), 400

    users = read_json("users.json", [])
    if any(u.get("email", "").lower() == email for u in users):
        return jsonify({"error": "User with this email already exists"}), 409

    user = {
        "id": next_id("user"),
        "full_name": full_name,
        "email": email,
        "password_hash": generate_password_hash(password),
        "education_stream": "Software Engineering",
        "is_onboarded": False,
        "created_at": datetime.utcnow().isoformat()
    }
    users.append(user)
    write_json("users.json", users)

    session["user_id"] = user["id"]
    return jsonify({"message": "Registration successful", "user": user_payload(user)}), 201


@app.route("/api/login", methods=["POST"])
def login():
    data = normalize_payload(request.get_json(silent=True))
    if not data:
        data = request.form.to_dict()

    email = (data.get("email") or "").strip().lower()
    password = data.get("password") or ""

    users = read_json("users.json", [])
    user = next((u for u in users if u.get("email", "").lower() == email), None)

    if not user:
        return jsonify({"error": "Invalid email or password"}), 401

    if not check_password_hash(user.get("password_hash", ""), password):
        return jsonify({"error": "Invalid email or password"}), 401

    session["user_id"] = user["id"]
    return jsonify({"message": "Login successful", "user": user_payload(user)})


@app.route("/api/logout", methods=["POST"])
def logout():
    session.pop("user_id", None)
    return jsonify({"message": "Logged out successfully"})


@app.route("/api/me", methods=["GET"])
def me():
    user = require_login()
    if not user:
        return jsonify({"error": "Unauthorized"}), 401
    return jsonify({"user": user_payload(user)})


@app.route("/api/onboarding", methods=["POST"])
def onboarding():
    user = require_login()
    if not user:
        return jsonify({"error": "Unauthorized"}), 401

    data = normalize_payload(request.get_json(silent=True))
    if not data:
        data = request.form.to_dict()

    stream = (data.get("education_stream") or "").strip()
    if not stream:
        return jsonify({"error": "Please select an education stream"}), 400

    users = read_json("users.json", [])
    for item in users:
        if item.get("id") == user["id"]:
            item["education_stream"] = stream
            item["is_onboarded"] = True
            break
    write_json("users.json", users)

    user = next((u for u in read_json("users.json", []) if u.get("id") == user["id"]), None)
    return jsonify({"message": "Profile updated", "user": user_payload(user)})


@app.route("/api/dashboard", methods=["GET"])
def dashboard():
    user = require_login()
    if not user:
        return jsonify({"error": "Unauthorized"}), 401

    stream = user.get("education_stream", "Software Engineering")
    subjects = read_json("subjects.json", [])

    filtered = [s for s in subjects if s.get("stream") == stream]
    profile_rows = education_rows(
        """SELECT sp.course_id, sp.branch_id, sp.term_id, c.name AS course,
                  b.name AS branch, t.term_name, t.academic_year
           FROM student_profiles sp
           LEFT JOIN courses c ON c.id = sp.course_id
           LEFT JOIN branches b ON b.id = sp.branch_id
           LEFT JOIN academic_terms t ON t.id = sp.term_id
           WHERE sp.user_id = ?""",
        (user["id"],),
    )
    saved = material_select(
        "m.visible = 1 AND m.id IN (SELECT material_id FROM bookmarks WHERE user_id = ?)",
        (user["id"],),
    )
    viewed = material_select(
        """m.visible = 1 AND m.id IN (
             SELECT material_id FROM material_activity
             WHERE user_id = ? AND action = 'view'
             GROUP BY material_id ORDER BY MAX(created_at) DESC LIMIT 8
           )""",
        (user["id"],),
        limit=8,
    )
    downloads = material_select(
        """m.visible = 1 AND m.id IN (
             SELECT material_id FROM material_activity
             WHERE user_id = ? AND action = 'download'
             GROUP BY material_id ORDER BY MAX(created_at) DESC LIMIT 8
           )""",
        (user["id"],),
        limit=8,
    )
    profile = profile_rows[0] if profile_rows else {}
    recommendation_filter = "m.visible = 1"
    recommendation_params = ()
    if profile.get("course_id"):
        recommendation_filter += " AND t.course_id = ?"
        recommendation_params = (profile["course_id"],)
    recommended = material_select(recommendation_filter, recommendation_params, limit=8)
    recent = material_select("m.visible = 1", (), limit=8)
    return jsonify({
        "user": user_payload(user),
        "subjects": filtered,
        "profile": profile,
        "saved_materials": saved,
        "recently_viewed": viewed,
        "download_history": downloads,
        "recommended_materials": recommended,
        "recently_added": recent,
    })


@app.route("/api/subjects", methods=["GET"])
def list_subjects():
    stream = request.args.get("stream")
    subjects = read_json("subjects.json", [])
    if stream:
        subjects = [s for s in subjects if s.get("stream") == stream]
    return jsonify({"subjects": subjects})


@app.route("/api/subjects/<subject_id>", methods=["GET"])
def subject_detail(subject_id):
    user = require_login()
    if not user:
        return jsonify({"error": "Unauthorized"}), 401

    subjects = read_json("subjects.json", [])
    subject = next((s for s in subjects if s.get("id") == subject_id), None)
    if not subject:
        return jsonify({"error": "Subject not found"}), 404

    return jsonify({
        "subject": {
            "id": subject.get("id"),
            "name": subject.get("name"),
            "stream": subject.get("stream"),
            "icon": subject.get("icon", "📚"),
            "description": subject.get("description", ""),
            "roadmap": subject.get("roadmap", [])
        },
        "resources": subject.get("resources", [])
    })


@app.route("/api/education/catalog", methods=["GET"])
def education_catalog():
    user = require_login()
    if not user:
        return jsonify({"error": "Unauthorized"}), 401

    categories = education_rows(
        "SELECT id, name FROM education_categories WHERE active = 1 ORDER BY name"
    )
    for category in categories:
        category["courses"] = education_rows(
            """SELECT id, name, level, structure_type FROM courses
               WHERE category_id = ? AND active = 1 ORDER BY name""",
            (category["id"],),
        )
        for course in category["courses"]:
            course["branches"] = education_rows(
                "SELECT id, name FROM branches WHERE course_id = ? AND active = 1 ORDER BY name",
                (course["id"],),
            )
    universities = education_rows(
        "SELECT id, name FROM universities WHERE active = 1 ORDER BY name"
    )
    return jsonify({
        "categories": categories,
        "universities": universities,
        "material_categories": education.MATERIAL_CATEGORIES,
    })


@app.route("/api/education/terms", methods=["GET"])
def education_terms():
    user = require_login()
    if not user:
        return jsonify({"error": "Unauthorized"}), 401
    course_id = request.args.get("course_id", "").strip()
    branch_id = request.args.get("branch_id", "").strip()
    if not course_id:
        return jsonify({"terms": []})
    terms = education_rows(
        """SELECT id, course_id, branch_id, university_id, academic_year, term_name, term_type, term_number
           FROM academic_terms WHERE course_id = ? AND active = 1
           AND (branch_id IS NULL OR branch_id = ?)
           ORDER BY academic_year, term_number, term_name""",
        (course_id, branch_id or ""),
    )
    return jsonify({"terms": terms})


@app.route("/api/education/subjects", methods=["GET"])
def education_subjects():
    user = require_login()
    if not user:
        return jsonify({"error": "Unauthorized"}), 401
    term_id = request.args.get("term_id", "").strip()
    subjects = education_rows(
        """SELECT id, term_id, name, description FROM subjects
           WHERE term_id = ? AND active = 1 ORDER BY name""",
        (term_id,),
    ) if term_id else []
    return jsonify({"subjects": subjects})


@app.route("/api/education/materials", methods=["GET"])
def education_materials():
    user = require_login()
    if not user:
        return jsonify({"error": "Unauthorized"}), 401
    filters = ["m.visible = 1"]
    params = []
    for key, column in (
        ("course_id", "t.course_id"), ("branch_id", "t.branch_id"),
        ("term_id", "t.id"), ("subject_id", "s.id"),
        ("category_id", "ec.id"), ("category", "m.category"),
    ):
        value = request.args.get(key, "").strip()
        if value:
            if key == "branch_id":
                filters.append("(t.branch_id = ? OR t.branch_id IS NULL)")
            else:
                filters.append(f"{column} = ?")
            params.append(value)
    university_id = request.args.get("university_id", "").strip()
    if university_id:
        filters.append("(m.university_id = ? OR t.university_id = ?)")
        params.extend([university_id, university_id])
    year = request.args.get("academic_year", "").strip()
    if year:
        filters.append("t.academic_year = ?")
        params.append(year)
    search = request.args.get("q", "").strip()
    if search:
        filters.append(
            "(m.title LIKE ? OR m.description LIKE ? OR m.tags LIKE ? "
            "OR s.name LIKE ? OR c.name LIKE ? OR b.name LIKE ? OR u.name LIKE ? "
            "OR ec.name LIKE ?)"
        )
        pattern = f"%{search}%"
        params.extend([pattern] * 8)
    materials = material_select(" AND ".join(filters), params)
    return jsonify({
        "materials": materials,
        "categories": sorted({material["category"] for material in materials}),
    })


@app.route("/api/materials/<material_id>", methods=["GET"])
def material_detail(material_id):
    user = require_login()
    if not user:
        return jsonify({"error": "Unauthorized"}), 401
    admin_emails = {
        email.strip().lower()
        for email in os.getenv("ADMIN_EMAILS", "").split(",")
        if email.strip()
    }
    is_admin = user.get("email", "").lower() in admin_emails
    filters = ["m.id = ?"]
    params = [material_id]
    if not is_admin:
        filters.append("m.visible = 1")
    materials = material_select(" AND ".join(filters), params, limit=1)
    if not materials:
        return jsonify({"error": "Study material not found"}), 404
    with education.database() as db:
        db.execute(
            "INSERT INTO material_activity(user_id, material_id, action) VALUES (?, ?, 'view')",
            (user["id"], material_id),
        )
    return jsonify({"material": materials[0]})


@app.route("/api/materials/<material_id>/file", methods=["GET"])
def material_file(material_id):
    user = require_login()
    if not user:
        return jsonify({"error": "Unauthorized"}), 401
    materials = material_select("m.id = ?", (material_id,), limit=1)
    if not materials:
        return jsonify({"error": "Study material not found"}), 404
    material = materials[0]
    if not material["visible"] and user.get("email", "").lower() not in {
        email.strip().lower() for email in os.getenv("ADMIN_EMAILS", "").split(",") if email.strip()
    }:
        return jsonify({"error": "Study material not found"}), 404
    if material["storage_provider"] == "blob":
        token = blob_token()
        if not token:
            app.logger.error("Vercel Blob read token is not configured")
            return jsonify({"error": "Cloud storage is not configured"}), 503
        try:
            response = requests.get(
                material["file_url"],
                headers={"Authorization": f"Bearer {token}"},
                timeout=(10, 90),
            )
        except requests.RequestException as exc:
            app.logger.exception("Unable to retrieve Vercel Blob file for material %s", material_id)
            return jsonify({"error": "Could not retrieve the study material from cloud storage"}), 502
        if not response.ok:
            app.logger.error("Vercel Blob download returned HTTP %s", response.status_code)
            return jsonify({"error": "The study material is unavailable in cloud storage"}), 502
        action = "download" if request.args.get("download") == "1" else "view"
        with education.database() as db:
            db.execute(
                "INSERT INTO material_activity(user_id, material_id, action) VALUES (?, ?, ?)",
                (user["id"], material_id, action),
            )
        return send_file(
            BytesIO(response.content),
            mimetype=response.headers.get("Content-Type", "application/octet-stream"),
            as_attachment=request.args.get("download") == "1",
            download_name=material["file_name"] or None,
        )
    if material["file_url"].startswith("/api/materials/"):
        filename = material["file_name"]
        if not filename or not os.path.isfile(os.path.join(UPLOAD_DIR, filename)):
            app.logger.error("Uploaded file is missing for material %s", material_id)
            return jsonify({"error": "The study material file is unavailable"}), 404
        action = "download" if request.args.get("download") == "1" else "view"
        with education.database() as db:
            db.execute(
                "INSERT INTO material_activity(user_id, material_id, action) VALUES (?, ?, ?)",
                (user["id"], material_id, action),
            )
        return send_from_directory(
            UPLOAD_DIR, filename, as_attachment=request.args.get("download") == "1"
        )
    action = "download" if request.args.get("download") == "1" else "view"
    with education.database() as db:
        db.execute(
            "INSERT INTO material_activity(user_id, material_id, action) VALUES (?, ?, ?)",
            (user["id"], material_id, action),
        )
    return redirect(material["file_url"])


@app.route("/api/materials/<material_id>/bookmark", methods=["POST"])
def toggle_bookmark(material_id):
    user = require_login()
    if not user:
        return jsonify({"error": "Unauthorized"}), 401
    materials = material_select("m.id = ? AND m.visible = 1", (material_id,), limit=1)
    if not materials:
        return jsonify({"error": "Study material not found"}), 404
    with education.database() as db:
        exists = db.execute(
            "SELECT 1 FROM bookmarks WHERE user_id = ? AND material_id = ?",
            (user["id"], material_id),
        ).fetchone()
        if exists:
            db.execute(
                "DELETE FROM bookmarks WHERE user_id = ? AND material_id = ?",
                (user["id"], material_id),
            )
            saved = False
        else:
            db.execute(
                "INSERT INTO bookmarks(user_id, material_id) VALUES (?, ?)",
                (user["id"], material_id),
            )
            saved = True
    return jsonify({"saved": saved})


@app.route("/api/profile", methods=["POST"])
def update_student_profile():
    user = require_login()
    if not user:
        return jsonify({"error": "Unauthorized"}), 401
    data = normalize_payload(request.get_json(silent=True))
    course_id = (data.get("course_id") or "").strip() or None
    branch_id = (data.get("branch_id") or "").strip() or None
    term_id = (data.get("term_id") or "").strip() or None
    with education.database() as db:
        if course_id and not db.execute(
            "SELECT 1 FROM courses WHERE id = ? AND active = 1", (course_id,)
        ).fetchone():
            return jsonify({"error": "Select a valid course"}), 400
        if branch_id and not db.execute(
            "SELECT 1 FROM branches WHERE id = ? AND course_id = ? AND active = 1",
            (branch_id, course_id),
        ).fetchone():
            return jsonify({"error": "The selected branch does not belong to this course"}), 400
        if term_id and not db.execute(
            """SELECT 1 FROM academic_terms WHERE id = ? AND course_id = ? AND active = 1
               AND (branch_id IS NULL OR branch_id = ?)""",
            (term_id, course_id, branch_id),
        ).fetchone():
            return jsonify({"error": "Select a valid academic year or semester"}), 400
        db.execute(
            """INSERT INTO student_profiles(user_id, course_id, branch_id, term_id)
               VALUES (?, ?, ?, ?) ON CONFLICT(user_id) DO UPDATE SET
               course_id=excluded.course_id, branch_id=excluded.branch_id, term_id=excluded.term_id""",
            (user["id"], course_id, branch_id, term_id),
        )
    if course_id:
        courses = education_rows("SELECT name FROM courses WHERE id = ?", (course_id,))
        streams = read_json("users.json", [])
        for item in streams:
            if item.get("id") == user["id"]:
                item["education_stream"] = courses[0]["name"]
                item["is_onboarded"] = True
        write_json("users.json", streams)
    return jsonify({"message": "Study profile updated"})


ADMIN_ENTITIES = {
    "categories": ("education_categories", {"name"}, {"name"}),
    "courses": ("courses", {"category_id", "name", "level", "structure_type"}, {"category_id", "name"}),
    "branches": ("branches", {"course_id", "name"}, {"course_id", "name"}),
    "universities": ("universities", {"name"}, {"name"}),
    "terms": (
        "academic_terms",
        {"course_id", "branch_id", "university_id", "academic_year", "term_name", "term_type", "term_number"},
        {"course_id", "term_name"},
    ),
    "subjects": ("subjects", {"term_id", "name", "description"}, {"term_id", "name"}),
    "materials": (
        "materials",
        {"subject_id", "title", "description", "category", "file_url", "file_type",
         "file_name", "university_id", "tags", "uploaded_by", "visible"},
        {"subject_id", "title", "category"},
    ),
}


@app.route("/api/admin/students", methods=["GET", "PATCH"])
def admin_manage_students():
    admin, error = require_admin()
    if error:
        return error
    users = read_json("users.json", [])
    if request.method == "GET":
        profiles = education_rows(
            """SELECT sp.user_id, sp.course_id, sp.branch_id, sp.term_id,
                      c.name AS course, b.name AS branch, t.term_name, t.academic_year
               FROM student_profiles sp
               LEFT JOIN courses c ON c.id = sp.course_id
               LEFT JOIN branches b ON b.id = sp.branch_id
               LEFT JOIN academic_terms t ON t.id = sp.term_id"""
        )
        by_user = {profile["user_id"]: profile for profile in profiles}
        students = []
        for account in users:
            student = user_payload(account)
            student.update(by_user.get(account["id"], {}))
            students.append(student)
        return jsonify({"items": students})

    data = normalize_payload(request.get_json(silent=True))
    user_id = (data.get("id") or "").strip()
    student = next((account for account in users if account.get("id") == user_id), None)
    if not student:
        return jsonify({"error": "Student account not found"}), 404
    if "full_name" in data:
        full_name = str(data["full_name"]).strip()
        if not full_name:
            return jsonify({"error": "Student name cannot be empty"}), 400
        student["full_name"] = full_name
    if any(key in data for key in ("course_id", "branch_id", "term_id")):
        current = education_rows(
            "SELECT course_id, branch_id, term_id FROM student_profiles WHERE user_id = ?",
            (user_id,),
        )
        profile = current[0] if current else {}
        course_id = data.get("course_id", profile.get("course_id")) or None
        branch_id = data.get("branch_id", profile.get("branch_id")) or None
        term_id = data.get("term_id", profile.get("term_id")) or None
        if course_id and not education_rows(
            "SELECT id FROM courses WHERE id = ? AND active = 1", (course_id,)
        ):
            return jsonify({"error": "Select an active course"}), 400
        if branch_id and not education_rows(
            "SELECT id FROM branches WHERE id = ? AND course_id = ? AND active = 1",
            (branch_id, course_id),
        ):
            return jsonify({"error": "The selected branch does not belong to this course"}), 400
        if term_id and not education_rows(
            """SELECT id FROM academic_terms WHERE id = ? AND course_id = ? AND active = 1
               AND (branch_id IS NULL OR branch_id = ?)""",
            (term_id, course_id, branch_id),
        ):
            return jsonify({"error": "Select a valid academic year or semester"}), 400
        with education.database() as db:
            db.execute(
                """INSERT INTO student_profiles(user_id, course_id, branch_id, term_id)
                   VALUES (?, ?, ?, ?) ON CONFLICT(user_id) DO UPDATE SET
                   course_id=excluded.course_id, branch_id=excluded.branch_id, term_id=excluded.term_id""",
                (user_id, course_id, branch_id, term_id),
            )
        if course_id:
            course = education_rows("SELECT name FROM courses WHERE id = ?", (course_id,))
            student["education_stream"] = course[0]["name"]
            student["is_onboarded"] = True
    write_json("users.json", users)
    return jsonify({"message": "Student profile updated"})


@app.route("/api/admin/<entity>", methods=["GET", "POST", "PATCH", "DELETE"])
def admin_manage_entity(entity):
    user, error = require_admin()
    if error:
        return error
    if entity not in ADMIN_ENTITIES:
        return jsonify({"error": "Unknown content type"}), 404
    table, allowed_fields, required_fields = ADMIN_ENTITIES[entity]
    if entity == "materials" and request.method == "POST":
        return create_material(user)
    if entity == "materials" and request.method == "PATCH":
        return update_material(user)
    if request.method == "GET":
        if entity == "materials":
            return jsonify({"items": material_select("1 = 1", (), limit=500)})
        return jsonify({"items": education_rows(
            f"SELECT * FROM {table} WHERE active = 1 ORDER BY id DESC"
        )})
    data = normalize_payload(request.get_json(silent=True))
    if request.method == "POST":
        missing = [field for field in required_fields if not data.get(field)]
        if missing:
            return jsonify({"error": f"Required fields: {', '.join(missing)}"}), 400
        item_id = next_id(entity[:-1] if entity.endswith("s") else entity)
        values = {key: data[key] for key in allowed_fields if key in data}
        if entity == "courses":
            values.setdefault("level", values["name"])
            values.setdefault("structure_type", "custom")
            if values["structure_type"] not in {"semester", "year", "custom"}:
                return jsonify({"error": "Academic structure must be semester, year, or custom"}), 400
        if entity == "terms":
            values.setdefault("branch_id", None)
            values.setdefault("university_id", None)
            values.setdefault("academic_year", "")
            values.setdefault("term_type", "custom")
            values.setdefault("term_number", None)
            try:
                values["term_number"] = int(values["term_number"]) if values["term_number"] else None
            except (TypeError, ValueError):
                return jsonify({"error": "Academic term number must be a whole number"}), 400
            if values["term_type"] not in {"semester", "year", "custom"}:
                return jsonify({"error": "Academic term type must be semester, year, or custom"}), 400
            if values["branch_id"] and not education_rows(
                "SELECT id FROM branches WHERE id = ? AND course_id = ? AND active = 1",
                (values["branch_id"], values["course_id"]),
            ):
                return jsonify({"error": "The selected branch does not belong to this course"}), 400
        if entity == "materials":
            values.update({
                "file_url": data.get("file_url", "").strip(),
                "file_type": data.get("file_type", "").strip(),
                "file_name": "",
                "university_id": data.get("university_id") or None,
                "tags": data.get("tags", ""),
                "uploaded_by": user["id"],
                "visible": int(parse_visibility(data.get("visible"))),
            })
            if not values["file_url"]:
                return jsonify({"error": "Add a file or external resource URL"}), 400
        columns = ["id", *values.keys()]
        placeholders = ", ".join("?" for _ in columns)
        try:
            with education.database() as db:
                db.execute(
                    f"INSERT INTO {table} ({', '.join(columns)}) VALUES ({placeholders})",
                    (item_id, *values.values()),
                )
        except education.IntegrityError as exc:
            return jsonify({"error": f"Could not add this item: {exc}"}), 409
        return jsonify({"message": "Content added", "id": item_id}), 201

    item_id = (data.get("id") or request.args.get("id") or "").strip()
    if not item_id:
        return jsonify({"error": "Item id is required"}), 400
    if request.method == "PATCH":
        updates = {key: data[key] for key in allowed_fields if key in data}
        if not updates:
            return jsonify({"error": "Provide at least one field to update"}), 400
        if entity == "materials" and "visible" in updates:
            updates["visible"] = 1 if updates["visible"] else 0
        assignments = ", ".join(f"{key} = ?" for key in updates)
        try:
            with education.database() as db:
                cursor = db.execute(
                    f"UPDATE {table} SET {assignments} WHERE id = ? AND active = 1",
                    (*updates.values(), item_id),
                )
                if not cursor.rowcount:
                    return jsonify({"error": "Content item not found"}), 404
        except education.IntegrityError as exc:
            return jsonify({"error": f"Could not update this item: {exc}"}), 409
        return jsonify({"message": "Content updated"})

    with education.database() as db:
        cursor = db.execute(
            f"UPDATE {table} SET active = 0 WHERE id = ? AND active = 1", (item_id,)
        )
        if not cursor.rowcount:
            return jsonify({"error": "Content item not found"}), 404
    return jsonify({"message": "Content removed"})


def create_material(user):
    data = request.form.to_dict() if request.mimetype == "multipart/form-data" else normalize_payload(request.get_json(silent=True))
    title = (data.get("title") or "").strip()
    subject_id = (data.get("subject_id") or "").strip()
    category = (data.get("category") or "").strip()
    if not title or not subject_id or category not in education.MATERIAL_CATEGORIES:
        return jsonify({"error": "A title, subject, and valid material category are required"}), 400
    if not education_rows("SELECT id FROM subjects WHERE id = ? AND active = 1", (subject_id,)):
        return jsonify({"error": "Select an available subject"}), 400
    upload = request.files.get("file")
    stored_name = ""
    storage_provider = "external"
    file_type = ""
    if upload and upload.filename:
        original_name = secure_filename(upload.filename)
        extension = original_name.rsplit(".", 1)[-1].lower() if "." in original_name else ""
        if extension not in ALLOWED_UPLOAD_EXTENSIONS:
            return jsonify({"error": "File type is not supported"}), 400
        if os.getenv("VERCEL"):
            try:
                file_url = upload_to_vercel_blob(
                    f"study-materials/{secrets.token_hex(16)}-{original_name}",
                    upload.stream,
                    upload.mimetype,
                )
            except RuntimeError as exc:
                return jsonify({"error": str(exc)}), 503
            stored_name = original_name
            storage_provider = "blob"
        else:
            os.makedirs(UPLOAD_DIR, exist_ok=True)
            stored_name = f"{secrets.token_hex(16)}.{extension}"
            upload.save(os.path.join(UPLOAD_DIR, stored_name))
            file_url = f"/api/materials/{{id}}/file"
            storage_provider = "local"
        file_type = extension
    else:
        file_url = normalize_resource_url(data.get("file_url"))
        if not file_url:
            return jsonify({"error": "Paste a valid study material link, such as a YouTube or Google Drive URL, or upload a file"}), 400
        file_type = infer_resource_type(file_url)
    material_id = next_id("material")
    if storage_provider == "local":
        file_url = f"/api/materials/{material_id}/file"
    values = (
        material_id, subject_id, title, data.get("description", "").strip(), category,
        file_url, file_type, stored_name, data.get("university_id") or None,
        data.get("tags", "").strip(), user["id"], int(parse_visibility(data.get("visible"), True)),
    )
    try:
        with education.database() as db:
            db.execute(
                """INSERT INTO materials
                   (id, subject_id, title, description, category, file_url, file_type,
                    file_name, university_id, tags, uploaded_by, visible, storage_provider)
                   VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
                (*values, storage_provider),
            )
    except education.IntegrityError as exc:
        if storage_provider == "local":
            remove_uploaded_file(stored_name)
        return jsonify({"error": f"Could not add this resource: {exc}"}), 409
    return jsonify({"message": "Study material added", "id": material_id}), 201


def remove_uploaded_file(filename):
    if not filename:
        return
    path = os.path.join(UPLOAD_DIR, filename)
    if not os.path.isfile(path):
        return
    try:
        os.remove(path)
    except PermissionError:
        app.logger.warning("Uploaded file is still in use and could not be removed: %s", filename)


def update_material(user):
    data = (
        request.form.to_dict()
        if request.mimetype == "multipart/form-data"
        else normalize_payload(request.get_json(silent=True))
    )
    material_id = (data.get("id") or "").strip()
    existing = education_rows(
        "SELECT * FROM materials WHERE id = ? AND active = 1", (material_id,)
    )
    if not existing:
        return jsonify({"error": "Study material not found"}), 404
    old_material = existing[0]
    title = (data.get("title") or old_material["title"]).strip()
    subject_id = (data.get("subject_id") or old_material["subject_id"]).strip()
    category = (data.get("category") or old_material["category"]).strip()
    if not title or not subject_id or category not in education.MATERIAL_CATEGORIES:
        return jsonify({"error": "A title, subject, and valid material category are required"}), 400
    if not education_rows("SELECT id FROM subjects WHERE id = ? AND active = 1", (subject_id,)):
        return jsonify({"error": "Select an available subject"}), 400

    upload = request.files.get("file")
    new_name = ""
    submitted_url = (data.get("file_url") or "").strip()
    file_url = old_material["file_url"]
    file_type = (data.get("file_type") or old_material["file_type"]).strip()
    file_name = old_material["file_name"]
    storage_provider = old_material.get("storage_provider") or "external"
    if upload and upload.filename:
        original_name = secure_filename(upload.filename)
        extension = original_name.rsplit(".", 1)[-1].lower() if "." in original_name else ""
        if extension not in ALLOWED_UPLOAD_EXTENSIONS:
            return jsonify({"error": "File type is not supported"}), 400
        if os.getenv("VERCEL"):
            try:
                file_url = upload_to_vercel_blob(
                    f"study-materials/{secrets.token_hex(16)}-{original_name}",
                    upload.stream,
                    upload.mimetype,
                )
            except RuntimeError as exc:
                return jsonify({"error": str(exc)}), 503
            file_name = original_name
            storage_provider = "blob"
        else:
            os.makedirs(UPLOAD_DIR, exist_ok=True)
            new_name = f"{secrets.token_hex(16)}.{extension}"
            upload.save(os.path.join(UPLOAD_DIR, new_name))
            file_name = new_name
            file_url = f"/api/materials/{material_id}/file"
            storage_provider = "local"
        file_type = extension
    elif submitted_url:
        normalized_url = normalize_resource_url(submitted_url)
        if not normalized_url:
            return jsonify({"error": "Paste a valid study material link, such as a YouTube or Google Drive URL, or upload a file"}), 400
        file_url = normalized_url
        file_type = infer_resource_type(normalized_url)
        file_name = ""
        storage_provider = "external"

    try:
        with education.database() as db:
            db.execute(
                """UPDATE materials SET subject_id = ?, title = ?, description = ?, category = ?,
                   file_url = ?, file_type = ?, file_name = ?, university_id = ?, tags = ?, visible = ?,
                   storage_provider = ?
                   WHERE id = ? AND active = 1""",
                (
                    subject_id, title,                                 data.get("description", old_material["description"]).strip(), category,
                                file_url, file_type, file_name,
                                data.get("university_id") or old_material["university_id"],
                                data.get("tags", old_material["tags"]).strip(),
                                int(parse_visibility(data.get("visible"), bool(old_material["visible"]))),
                                storage_provider,
                                material_id,
                ),
            )
    except education.IntegrityError as exc:
        remove_uploaded_file(new_name)
        return jsonify({"error": f"Could not update this resource: {exc}"}), 409
    if (
        old_material["file_name"]
        and old_material["file_name"] != file_name
        and (old_material.get("storage_provider") == "local" or old_material["file_url"].startswith("/api/materials/"))
    ):
        remove_uploaded_file(old_material["file_name"])
    return jsonify({"message": "Study material updated"})


@app.route("/api/notes/generate", methods=["POST"])
def generate_notes():
    user = require_login()
    if not user:
        return jsonify({"error": "Unauthorized"}), 401

    data = normalize_payload(request.get_json(silent=True))
    if not data:
        data = request.form.to_dict()

    topic = (data.get("topic") or "").strip()
    stream = (data.get("stream") or user.get("education_stream") or "Software Engineering").strip()

    if not topic:
        return jsonify({"error": "Topic is required"}), 400

    try:
        result = generate_notes_placeholder(topic, stream)
    except GeminiAPIError as exc:
        app.logger.warning("Gemini notes generation failed: %s", exc)
        status_code = 503 if not gemini_is_configured() else 502
        return jsonify({"error": str(exc)}), status_code
    return jsonify({"notes": result})


@app.route("/api/notes/export/docx", methods=["POST"])
def export_notes_docx():
    user = require_login()
    if not user:
        return jsonify({"error": "Unauthorized"}), 401

    data = normalize_payload(request.get_json(silent=True))
    if not data:
        return jsonify({"error": "No notes data provided"}), 400

    notes = {
        "title": data.get("title", "Study Notes"),
        "summary": data.get("summary", ""),
        "key_concepts": data.get("key_concepts", []),
        "study_plan": data.get("study_plan", [])
    }

    buffer = create_word_document(notes)
    return send_file(
        buffer,
        mimetype="application/vnd.openxmlformats-officedocument.wordprocessingml.document",
        as_attachment=True,
        download_name=f"{notes['title'].replace(' ', '_')}.docx"
    )


@app.route("/api/notes/export/pdf", methods=["POST"])
def export_notes_pdf():
    user = require_login()
    if not user:
        return jsonify({"error": "Unauthorized"}), 401

    data = normalize_payload(request.get_json(silent=True))
    if not data:
        return jsonify({"error": "No notes data provided"}), 400

    notes = {
        "title": data.get("title", "Study Notes"),
        "summary": data.get("summary", ""),
        "key_concepts": data.get("key_concepts", []),
        "study_plan": data.get("study_plan", [])
    }

    buffer = create_pdf_document(notes)
    return send_file(
        buffer,
        mimetype="application/pdf",
        as_attachment=True,
        download_name=f"{notes['title'].replace(' ', '_')}.pdf"
    )


@app.route("/api/forgot-password", methods=["POST"])
def forgot_password():
    data = normalize_payload(request.get_json(silent=True))
    if not data:
        data = request.form.to_dict()

    email = (data.get("email") or "").strip().lower()
    if not email:
        return jsonify({"error": "Email is required"}), 400

    users = read_json("users.json", [])
    user = next((u for u in users if u.get("email", "").lower() == email), None)

    if user:
        token = secrets.token_urlsafe(32)
        reset_tokens = read_json("password_reset_tokens.json", [])
        reset_tokens.append({
            "id": token,
            "user_id": user["id"],
            "email": email,
            "token": token,
            "created_at": datetime.utcnow().isoformat(),
            "expires_at": (datetime.utcnow() + timedelta(minutes=60)).isoformat()
        })
        write_json("password_reset_tokens.json", reset_tokens)

        try:
            send_reset_email(email, token)
        except Exception as exc:
            print(f"Email send failed: {exc}")
            return jsonify({"error": "Unable to send reset email at the moment."}), 500

    return jsonify({
        "message": "If an account exists for this email, a password reset link has been sent."
    })


@app.route("/api/reset-password", methods=["POST"])
def reset_password():
    data = normalize_payload(request.get_json(silent=True))
    if not data:
        data = request.form.to_dict()

    token = (data.get("token") or "").strip()
    new_password = data.get("new_password") or ""

    if not token or not new_password:
        return jsonify({"error": "Token and new password are required"}), 400

    if len(new_password) < 8:
        return jsonify({"error": "Password must be at least 8 characters long"}), 400

    reset_tokens = read_json("password_reset_tokens.json", [])
    token_record = next((r for r in reset_tokens if r.get("token") == token), None)

    if not token_record:
        return jsonify({"error": "Invalid or expired reset token"}), 400

    expires_at = datetime.fromisoformat(token_record.get("expires_at"))
    if expires_at < datetime.utcnow():
        reset_tokens = [r for r in reset_tokens if r.get("id") != token_record.get("id")]
        write_json("password_reset_tokens.json", reset_tokens)
        return jsonify({"error": "Reset token has expired"}), 400

    users = read_json("users.json", [])
    for user in users:
        if user.get("id") == token_record.get("user_id"):
            user["password_hash"] = generate_password_hash(new_password)
            break

    write_json("users.json", users)

    reset_tokens = [r for r in reset_tokens if r.get("id") != token_record.get("id")]
    write_json("password_reset_tokens.json", reset_tokens)

    return jsonify({"message": "Password reset successfully"})


@app.route("/api/chat/sessions", methods=["GET"])
def chat_sessions():
    user = require_login()
    if not user:
        return jsonify({"error": "Unauthorized"}), 401

    chat_sessions = read_json("chat_sessions.json", [])
    user_sessions = [s for s in chat_sessions if s.get("user_id") == user.get("id")]

    messages = read_json("chat_messages.json", [])
    for session in user_sessions:
        last_message = ""
        for msg in messages:
            if msg.get("session_id") == session.get("id"):
                last_message = msg.get("content", "")
        session["last_message"] = last_message

    return jsonify({"sessions": user_sessions})


@app.route("/api/chat", methods=["POST"])
def chat():
    user = require_login()
    if not user:
        return jsonify({"error": "Unauthorized"}), 401

    data = normalize_payload(request.get_json(silent=True))
    if not data:
        data = request.form.to_dict()

    message = (data.get("message") or "").strip()
    session_id = data.get("session_id")

    if not message:
        return jsonify({"error": "Message is required"}), 400
    if not gemini_is_configured():
        return jsonify({
            "error": "Gemini is not configured. Set GEMINI_API_KEY to your real API key in the project .env file and restart the app."
        }), 503

    chat_sessions = read_json("chat_sessions.json", [])
    target_session = None

    if session_id:
        target_session = next((s for s in chat_sessions if s.get("id") == session_id and s.get("user_id") == user.get("id")), None)
    if not target_session:
        target_session = {
            "id": next_id("chat"),
            "user_id": user.get("id"),
            "title": message[:40] if message else "New Chat",
            "created_at": datetime.utcnow().isoformat()
        }
        chat_sessions.append(target_session)
        write_json("chat_sessions.json", chat_sessions)
        session_id = target_session["id"]

    chat_messages = read_json("chat_messages.json", [])
    chat_messages.append({
        "id": next_id("msg"),
        "session_id": session_id,
        "role": "user",
        "content": message,
        "created_at": datetime.utcnow().isoformat()
    })

    conversation_history = [
        {"role": item.get("role"), "content": item.get("content")}
        for item in chat_messages
        if item.get("session_id") == session_id
    ][-12:]
    try:
        ai_reply = generate_ai_reply(
            message,
            user.get("education_stream", "Software Engineering"),
            conversation_history[:-1]
        )
    except GeminiAPIError as exc:
        app.logger.warning("Gemini chat generation failed: %s", exc)
        status_code = 503 if not gemini_is_configured() else 502
        return jsonify({"error": str(exc)}), status_code
    chat_messages.append({
        "id": next_id("msg"),
        "session_id": session_id,
        "role": "assistant",
        "content": ai_reply,
        "created_at": datetime.utcnow().isoformat()
    })
    write_json("chat_messages.json", chat_messages)

    return jsonify({
        "message": "Reply generated",
        "session_id": session_id,
        "assistant_reply": ai_reply
    })


@app.route("/api/chat/<session_id>/messages", methods=["GET"])
def chat_messages(session_id):
    user = require_login()
    if not user:
        return jsonify({"error": "Unauthorized"}), 401

    chat_sessions = read_json("chat_sessions.json", [])
    session_obj = next((s for s in chat_sessions if s.get("id") == session_id and s.get("user_id") == user.get("id")), None)
    if not session_obj:
        return jsonify({"error": "Chat session not found"}), 404

    chat_messages = read_json("chat_messages.json", [])
    messages = [m for m in chat_messages if m.get("session_id") == session_id]
    messages.sort(key=lambda x: x.get("created_at", ""))
    return jsonify({"session_id": session_id, "messages": messages})


# --------------------------
# Frontend static routes
# --------------------------
@app.route("/")
def index_page():
    return app.send_static_file("index.html")

@app.route("/dashboard.html")
def dashboard_page():
    return app.send_static_file("dashboard.html")

@app.route("/note.html")
def note_page():
    return app.send_static_file("note.html")

@app.route("/generate.html")
def generate_page():
    return app.send_static_file("generate.html")

@app.route("/reset.html")
def reset_page():
    return app.send_static_file("reset.html")

@app.route("/admin.html")
def admin_page():
    return app.send_static_file("admin.html")


if __name__ == "__main__":
    # ensure data files exist
    for name in ["users.json", "subjects.json", "chat_sessions.json", "chat_messages.json", "password_reset_tokens.json"]:
        read_json(name, [])

    # if subjects file empty, try to load from project JSON
    if not read_json("subjects.json", []):
        try:
            with open(os.path.join(BASE_DIR, "data", "subjects.json"), "r", encoding="utf-8") as f:
                loaded = json.load(f)
            write_json("subjects.json", loaded)
        except Exception:
            pass

    app.run(debug=True, host="0.0.0.0", port=5000)