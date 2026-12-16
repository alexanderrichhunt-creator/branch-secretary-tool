"""Grok Build / Vercel entrypoint.

Render does not use this file. It still starts with
`gunicorn --bind 0.0.0.0:$PORT run:app`.
"""

from run import app

__all__ = ["app"]
