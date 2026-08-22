"""Vercel serverless entry. Re-exports the FastAPI app so Vercel's Python
runtime serves it as an ASGI application. All routes go through here."""

from app.main import app  # noqa: F401
