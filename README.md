# CodeRefactor AI — Code Similarity Analysis, Idiomatic Refactoring & Sandboxed Equivalence Verification Workbench

**CodeRefactor AI** is a full-stack code intelligence workbench for analyzing stylistic/structural similarity signals, refactoring implementations into concise idiomatic code, and verifying behavioral equivalence in isolated multi-language sandboxes. Built with **React**, **Monaco Editor**, **Flask**, and **Google Vertex AI**, it ships with **Google Sign-In**, a two-step `/admin` allowlist manager, daily quota & rate-limit controls, and a multi-stage **Google Cloud Run** deployment pipeline.

---

## Core Engineering Highlights

- **Hybrid Similarity & Pattern Analysis (`Analyze Similarity`)**
  - Combines stateless **Google Vertex AI** evaluation (**75%** weight) with deterministic local AST/regex heuristics (**25%** weight) to score boilerplate scaffolding, predictability, comment/naming signals, and idiomatic conciseness with line-level Monaco Editor annotations.
  - Supports runtime model selection (`gemini-3.5-flash-lite`, `gemini-3.8-flash`, `gemini-4-hydrogen`, `gemini-4-argon`) and configurable reasoning depth (`LOW`, `MEDIUM`, `HIGH`).
- **Multi-Retry Idiomatic Refactoring (`Refactor & Verify` & `Retry Better`)**
  - Streams live progress via Server-Sent Events (SSE) with cooperative request cancellation and runs up to **3 verification-gated refactor retries**, enforcing **5-gram token fingerprinting + `SequenceMatcher`** structural divergence checks to prevent oscillation.
  - Includes clickable per-attempt history chips and a side-by-side **Monaco `DiffEditor`** view comparing original vs. refactored output.
- **Anti-Drift & Sandboxed I/O Equivalence Gate**
  - Extracts and locks an immutable **Problem Contract** (algorithm, complexity bounds, edge cases, sample I/O, adversarial inputs) and checks syntactic completeness (Python AST + brace/paren balance across C/C++/Java/JS) before execution.
  - Compiles and runs both original and refactored code in isolated temporary sandboxes across **Python**, **Node.js (JavaScript)**, **C++ (`g++`)**, and **C (`gcc`)** to confirm identical normalized stdout across sample and adversarial inputs.
- **Document & Image Specification Parsing (`Upload Spec / Problem` & `Solve Spec`)**
  - Accepts `.txt`, `.md`, `.pdf`, or problem screenshots (`.png`, `.jpg`, `.webp`) to extract structured problem contracts or synthesize verified solutions directly from specifications.
- **Authentication, Two-Step `/admin` Access Control & Persistence**
  - Verifies **Google Sign-In** ID tokens (`google-auth`) against an allowlist and issues HMAC-SHA256 `HttpOnly` signed session cookies, with single active workspace-seat locking, per-user rate limiting, TTL response caching, daily run quotas, and **5-day auto-expiring private code history**.
  - **Admin Panel (`/admin`):** Protected by both `ADMIN_EMAIL` Google Sign-In and a constant-time `.env` `ADMIN_PASSCODE` check, supporting **Google Cloud Storage** (`ALLOWLIST_GCS_BUCKET`) in production or local JSON (`backend/data/allowlist.json`) during development.

---

## Screenshots

### 1. Hybrid Similarity Analysis & Sandboxed I/O Verification (`96% -> 18%`, `4/4 Matched`)

![CodeRefactor AI Workbench and Sandbox Verification](docs/screenshots/workbench-sandbox-verification.png)

### 2. Monaco Side-by-Side `DiffEditor` & Post-Refactor Risk Breakdown

![Monaco Side-by-Side DiffEditor Comparison](docs/screenshots/monaco-diff-editor.png)

---

## Tech Stack

| Layer | Technologies |
| :--- | :--- |
| **Frontend** | React 18, Vite, Tailwind CSS v4, `@monaco-editor/react` (`Editor` & `DiffEditor`), `lucide-react` |
| **Backend API** | Python 3.13, Flask, Flask-CORS, Gunicorn (`gthread`), Pydantic, Server-Sent Events (SSE) |
| **AI & Cloud** | Google Vertex AI (`google-genai`), Google OAuth 2.0 (`google-auth`), Google Cloud Storage, Cloud Run |
| **Sandboxed Execution** | Python 3, Node.js, GCC (`gcc`), G++ (`g++`), AST & structural completeness validators |
| **Security & Cost Controls** | HMAC-signed `HttpOnly` cookies, sliding-window rate limiter, 30-min response TTL cache, daily quotas |

---

## Project Structure

```text
Code-Similarity-Workbench/
├── .dockerignore
├── .env.example                  # Root environment variable template (scrubbed placeholders)
├── .gitignore
├── Dockerfile                    # Multi-stage Vite build + Python/Node/GCC/G++ Cloud Run image
├── LICENSE                       # MIT License
├── README.md
├── docs/
│   └── screenshots/
│       ├── workbench-sandbox-verification.png
│       └── monaco-diff-editor.png
├── backend/
│   ├── .env.example              # Backend environment template with all supported variables
│   ├── app.py                    # Flask API, SSE streaming pipelines, auth/admin/history routes, SPA host
│   ├── auth_store.py             # Google ID token verification, HMAC cookies, allowlist, quotas, 5-day history
│   ├── heuristics.py             # Local style signals, 5-gram + SequenceMatcher diff, compact formatter
│   ├── rate_limit.py             # Sliding-window rate limiter and response TTL cache
│   ├── requirements.txt          # Python runtime dependencies
│   ├── sandbox.py                # Completeness checks & isolated Python/Node/C++/C I/O verifier
│   └── vertex_client.py          # Stateless Vertex AI client (model catalog, thinking levels, cost tracking)
└── frontend/
    ├── index.html                # HTML entry shell
    ├── package-lock.json         # Locked npm dependency graph
    ├── package.json              # Frontend scripts & dependencies (coderefactor-ai-frontend)
    ├── vite.config.js            # Vite config & /api dev proxy
    └── src/
        ├── App.jsx               # Main workbench, SSE stream client, routing (/ and /admin)
        ├── index.css             # Tailwind entry, Monaco line decorations & custom scrollbars
        ├── main.jsx              # React root mount
        ├── components/
        │   ├── AdminPanel.jsx    # Two-step passcode /admin allowlist, quota & session-lock manager
        │   ├── AuditPanel.jsx    # Risk scores, category meters, flagged lines, equivalence & notes
        │   ├── AuthGate.jsx      # Google Sign-In screen, access request flow & session-lock view
        │   ├── CodePanes.jsx     # Dual Monaco editors, DiffEditor toggle, spec upload & attempt bar
        │   ├── HistoryDrawer.jsx # Private 5-day auto-expiring code history drawer
        │   └── TopBar.jsx        # Model/thinking selectors, language, risk slider, primary actions
        └── utils/
            └── errorCodes.js     # Structured API error normalization & user hints
```

---

## Local Development

### Prerequisites

- **Python 3.11+** (3.13 recommended) and **Node.js 20+**
- Optional local sandbox compilers on `PATH`: `g++`, `gcc`, `node`
- A GCP service account JSON key with Vertex AI permissions saved to `backend/vertex-api-key.json` (gitignored), or Application Default Credentials

### 1. Configure Environment Variables

Copy `backend/.env.example` to `backend/.env` and fill in your values:

- Required for Vertex AI: `GOOGLE_CLOUD_PROJECT`, `GOOGLE_CLOUD_LOCATION`, `MODEL_NAME`
- Optional for local auth bypass: leave `GOOGLE_CLIENT_ID` unset on `localhost` to test both the workspace and `/admin` immediately in local dev mode (set `GOOGLE_CLIENT_ID`, `ADMIN_EMAIL`, and `ADMIN_PASSCODE` to test full Google Sign-In locally)

### 2. macOS / Linux (`bash`)

```bash
# Terminal 1 — Backend (http://127.0.0.1:5000)
cd backend
python3 -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt
cp .env.example .env
python app.py

# Terminal 2 — Frontend (http://localhost:5173)
cd frontend
npm install
npm run dev
```

### 3. Windows (`PowerShell`)

```powershell
# Terminal 1 — Backend (http://127.0.0.1:5000)
cd backend
python -m venv .venv
.\.venv\Scripts\Activate.ps1
pip install -r requirements.txt
Copy-Item .env.example .env
python app.py

# Terminal 2 — Frontend (http://localhost:5173)
cd frontend
npm install
npm run dev
```

---

## Deploying to Google Cloud Run

1. **Create a Google OAuth 2.0 Web Client ID** in Google Cloud Console (**APIs & Services -> Credentials**), and add your deployed Cloud Run URL (`https://YOUR_SERVICE_URL.run.app`) and `http://localhost:5173` under **Authorized JavaScript origins**.
2. **Create a GCS bucket** (optional, recommended for persistent `/admin` allowlist and 5-day history across Cloud Run restarts) and ensure the Cloud Run runtime service account has **Vertex AI User** (`roles/aiplatform.user`) and **Storage Object Admin** (`roles/storage.objectAdmin`) on `YOUR_BUCKET_NAME`.
3. **Deploy from the repository root:**

   **macOS / Linux (`bash`):**
   ```bash
   gcloud auth login
   gcloud config set project YOUR_GCP_PROJECT_ID
   gcloud run deploy coderefactor-ai \
     --source . \
     --region YOUR_REGION \
     --allow-unauthenticated \
     --set-env-vars "GOOGLE_CLOUD_PROJECT=YOUR_GCP_PROJECT_ID,GOOGLE_CLOUD_LOCATION=global,MODEL_NAME=YOUR_MODEL_NAME,GENERATION_THINKING_LEVEL=LOW,ADMIN_EMAIL=YOUR_ADMIN_EMAIL,ADMIN_PASSCODE=YOUR_ADMIN_PASSCODE,GOOGLE_CLIENT_ID=YOUR_CLIENT_ID,SESSION_SECRET=YOUR_RANDOM_SECRET,ALLOWLIST_GCS_BUCKET=YOUR_BUCKET_NAME"
   ```

   **Windows (`PowerShell`):**
   ```powershell
   gcloud auth login
   gcloud config set project YOUR_GCP_PROJECT_ID
   gcloud run deploy coderefactor-ai `
     --source . `
     --region YOUR_REGION `
     --allow-unauthenticated `
     --set-env-vars "GOOGLE_CLOUD_PROJECT=YOUR_GCP_PROJECT_ID,GOOGLE_CLOUD_LOCATION=global,MODEL_NAME=YOUR_MODEL_NAME,GENERATION_THINKING_LEVEL=LOW,ADMIN_EMAIL=YOUR_ADMIN_EMAIL,ADMIN_PASSCODE=YOUR_ADMIN_PASSCODE,GOOGLE_CLIENT_ID=YOUR_CLIENT_ID,SESSION_SECRET=YOUR_RANDOM_SECRET,ALLOWLIST_GCS_BUCKET=YOUR_BUCKET_NAME"
   ```

---

## License

This project is licensed under the **MIT License** — see [LICENSE](LICENSE) for details.
