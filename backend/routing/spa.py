"""Serves the built React single-page app from the Django process.

Keeping the SPA and the API on one origin means the deployment is a single
Render web service with no CORS configuration in production. During local
development the Vite dev server handles the frontend instead and this view is
only hit if someone opens the Django port directly -- so it explains itself
rather than returning a bare 404.
"""

from __future__ import annotations

from pathlib import PurePosixPath

from django.conf import settings
from django.http import FileResponse, Http404, HttpResponse
from django.views import View


class SPAView(View):
    """Return `frontend/dist/index.html`, or build instructions if absent."""

    def get(self, request, *args, **kwargs) -> HttpResponse:
        # A request for a file that does not exist must 404, not quietly return
        # the HTML shell. Serving index.html in place of a missing .js asset
        # produces a blank page and a "Unexpected token '<'" console error,
        # which is a genuinely confusing way to discover a bad deploy.
        if PurePosixPath(request.path).suffix:
            raise Http404(f"No such file: {request.path}")

        index = settings.FRONTEND_DIST / "index.html"
        if index.exists():
            return FileResponse(index.open("rb"), content_type="text/html")

        return HttpResponse(
            "<!doctype html><html><head><meta charset='utf-8'>"
            "<title>Frontend not built</title></head>"
            "<body style=\"font:16px/1.6 system-ui;max-width:42rem;margin:4rem auto;"
            "padding:0 1.5rem;color:#0f172a\">"
            "<h1>The React bundle has not been built</h1>"
            "<p>The API is running. To use the app, either start the Vite dev "
            "server:</p>"
            "<pre style=\"background:#f1f5f9;padding:1rem;border-radius:8px\">"
            "cd frontend\nnpm install\nnpm run dev</pre>"
            "<p>and open <a href='http://localhost:5173'>localhost:5173</a>, or "
            "build it for single-service hosting:</p>"
            "<pre style=\"background:#f1f5f9;padding:1rem;border-radius:8px\">"
            "cd frontend\nnpm run build</pre>"
            "<p>API health check: <a href='/api/health/'>/api/health/</a></p>"
            "</body></html>",
            status=200,
        )
