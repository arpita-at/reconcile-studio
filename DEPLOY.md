# Deploy

This app is a single process: FastAPI + Uvicorn serving the API and the static page. It listens on `$PORT`.

## Railway

1. Create a new Railway project and an empty service from this directory (Dockerfile builder).
2. Railway sets `PORT`. The image already runs `uvicorn app.main:app --host 0.0.0.0 --port $PORT`.
3. Optional: set `XAI_API_KEY` (or another provider key) and, if you want a non-default model, `LITELLM_MODEL`.
4. Attach a public domain. Health check path is `/health`.

`railway.json` pins the Dockerfile builder and the health check. You do not need a database.

If you deploy from the Railway CLI after linking a project:

```bash
railway up --detach -m "First deploy of Reconcile Studio"
```

Do not commit API keys. Set them in the Railway service variables UI.

## Docker elsewhere

```bash
docker build -t reconcile-studio .
docker run --rm -p 8080:8080 -e PORT=8080 reconcile-studio
```

## Local without Docker

```bash
pip install -r requirements.txt
uvicorn app.main:app --host 0.0.0.0 --port ${PORT:-8000}
```

Procfile is included for platforms that read a `web:` process type instead of a Dockerfile.
