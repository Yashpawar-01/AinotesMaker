# AI Study Hub

AI Study Hub is a Flask application with a vanilla JavaScript frontend, AI notes and chat, and a dynamic education-resource library. Existing JSON-backed accounts, chat history, password resets, and legacy subject roadmaps remain supported.

## Run locally

Install backend dependencies with `python -m pip install -r backend/requirements.txt`, then start the app with `python backend/app.py` and open `http://localhost:5000`.

Optional Gemini setup in the project-root `.env`:

```text
GEMINI_API_KEY=your-gemini-api-key
GEMINI_MODEL=gemini-2.5-flash
```

Keep `.env` private and never commit API keys.

## Education library

The education hierarchy is stored in `backend/data/education.db` (SQLite) and initialized automatically on startup. It seeds the education categories, course programs, and branches; administrators can add, edit, or archive categories, courses, branches, universities, academic terms, subjects, and study materials without code changes. Academic terms are configurable per course and branch; they can represent semesters, years, or a custom structure.

Students can browse/search available resources, filter by course, branch, academic term, subject, university, academic year, and material type, save bookmarks, preview PDFs, and review recent activity. Resource categories appear in the filter only when matching resources are available.

When no uploaded materials match the dashboard filters, it offers subject- and course-based resources from free external learning providers including SWAYAM, NPTEL, MIT OpenCourseWare, Khan Academy, and OpenStax. These links open provider pages; learners should search for the topic shown and confirm each result matches their syllabus.

Uploaded resource files are stored under `backend/data/uploads/`. Supported uploads are PDF, PPT/PPTX, DOC/DOCX, PNG/JPG/JPEG/WEBP, MP4, and WEBM (100 MB maximum). Admins can paste a study-material URL copied from a browser address bar (including YouTube and Google Drive links); an `https://` prefix is added when omitted. External links open in a new tab through the authenticated app and are included in view history.

## Administrator access

Set `ADMIN_EMAILS` in the project-root `.env` to a comma-separated list of existing account email addresses that should receive administrator access:

```text
ADMIN_EMAILS=admin@example.com
```

Restart the app and sign in with one of those accounts. The admin screen is available from the dashboard navigation. Admin authorization is checked on every management API request; registering an account does not grant administrator access.

## Data and APIs

Account credentials and existing chat/onboarding data continue to use the current JSON files. Education catalog, student profiles, materials, bookmarks, and material activity are stored in SQLite with foreign keys and indexes. Existing accounts are not rewritten or migrated; they can select their course, branch, and academic term from the dashboard.

Main library endpoints (all require an authenticated session):

- `GET /api/education/catalog`, `/api/education/terms`, `/api/education/subjects`
- `GET /api/education/materials` with `q`, `course_id`, `branch_id`, `term_id`, `subject_id`, `university_id`, `academic_year`, and `category` filters
- `POST /api/profile`
- `GET /api/materials/<id>`, `GET /api/materials/<id>/file`, and `POST /api/materials/<id>/bookmark`
- Admin CRUD: `GET|POST|PATCH|DELETE /api/admin/<categories|courses|branches|universities|terms|subjects|materials>`

The generated SQLite database and uploaded files are runtime data and should be backed up with the existing account JSON files.

## Deploy to Vercel

The root `app.py`, root `requirements.txt`, and `vercel.json` configure Vercel's Python/Flask deployment. Select this project root as the Vercel project root directory. The Vercel deployment uses Neon PostgreSQL for education and JSON-backed account/chat data, and a private Vercel Blob store for uploaded study files. The function runs in Mumbai (`bom1`) to stay near the database and Blob store. Local runs continue to use SQLite, JSON files, and local uploads.

Create a Neon database and private Vercel Blob store, and connect both to the Vercel project so their integration-managed environment variables are available to the function. Also configure these **server-side** Vercel environment variables for Preview and Production:

- `SECRET_KEY`: a fresh random secret, generated locally with `python -c "import secrets; print(secrets.token_urlsafe(48))"`.
- `ADMIN_EMAILS`: comma-separated email addresses of existing admin accounts.
- `GEMINI_API_KEY`: optional; needed for AI notes and academic chat.
- `GEMINI_MODEL`: optional; defaults to `gemini-2.5-flash`.
- `MAIL_SERVER`, `MAIL_PORT`, `MAIL_USERNAME`, `MAIL_PASSWORD`, `MAIL_DEFAULT_SENDER`, and `FRONTEND_URL`: set these if password-reset email is enabled.

Fresh deployments initialize empty account, chat, and legacy subject documents in Neon; local accounts and chat history are not copied automatically. If you intend to move existing data, run the migration from the project root on a machine that has the local app data:

```powershell
python backend\migrate_to_neon.py
```

The migration copies existing account/chat JSON data and the SQLite education catalog into Neon, then transfers local uploads to Vercel Blob. This includes account records and chat history; run it only when you intend to move those records. Existing database rows are preserved, and files already transferred are skipped, so the migration can be rerun. `.vercelignore` excludes local data files so they are not bundled with the deployment.

Vercel functions have a request-body limit, so this deployment caps a multipart request at 4 MB; larger uploads are supported by local development (up to 100 MB), not through this function-based upload form. Uploaded Blob files are private and are proxied only after the app checks login and visibility. External video/resource links are controlled by their source host.
