"""uvicorn entry point:  uvicorn cf_mcp.asgi:app --host 0.0.0.0 --port 8100 --proxy-headers"""
from .server import build

app = build().streamable_http_app()
