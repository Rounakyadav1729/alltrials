# StockSense backend (FastAPI + MongoDB)

Only one setting is required: **MONGODB_URI** (your MongoDB Atlas connection string).
Never put it in the code or on GitHub. Set it as an environment variable.

## Render
1. Push this folder to GitHub (this folder = repo root).
2. Render > New > Blueprint (uses render.yaml) or New > Web Service:
   Build `pip install -r requirements.txt`, Start `uvicorn main:app --host 0.0.0.0 --port $PORT`.
3. Environment: add MONGODB_URI. Deploy.

## Vercel
1. Import the repo, Framework: FastAPI (or Other). Root Directory = this folder.
2. Environment Variables: add MONGODB_URI. Deploy.
Vercel limits (from their docs): Python bundle up to 500 MB, Hobby function up to 300 s. I have not deployed this
on Vercel myself. If the build fails on size or time, use Render.
On Vercel the in-memory caches reset between instances, so /api/report can be slower after idle.

## Check
Open `<your-url>/api/health` -> `{"ok":true,"storage":"mongodb"}` and `<your-url>/docs`.

## Frontend / n8n
Frontend env `VITE_API_URL` = this backend URL (no trailing slash), then redeploy it.
n8n Config `base_url` = this backend URL.

## Local
Copy `.env.example` to a new file named `.env`, put your MONGODB_URI in `.env` (git-ignored). Then:
    pip install -r requirements.txt
    python -m uvicorn main:app --reload --port 8000
Without MONGODB_URI it uses SQLite + a data/ folder.

## Optional settings (see .env.example)
SECRET_KEY, ALLOWED_ORIGINS, DEMO_EMAIL + DEMO_PASSWORD, MONGODB_DB.
Without ALLOWED_ORIGINS, cloud mode allows any frontend (tokens are sent as a bearer header, not cookies).

## Files
main.py routes and caches | store.py SQLite and MongoDB storage | auth.py bcrypt + JWT |
analytics.py, forecasting.py | sample_data/ | generate_sample_data.py
