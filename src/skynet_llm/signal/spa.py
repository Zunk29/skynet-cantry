"""Serve a built React client without turning missing API routes into HTML."""

from pathlib import Path

from fastapi import FastAPI
from starlette.exceptions import HTTPException
from starlette.responses import Response
from starlette.staticfiles import StaticFiles
from starlette.types import Scope


class SPAFiles(StaticFiles):
    """StaticFiles retains its path containment checks before the SPA fallback."""

    async def get_response(self, path: str, scope: Scope) -> Response:
        path = path.replace("\\", "/").lstrip("/")
        if path == "api" or path.startswith("api/"):
            raise HTTPException(status_code=404)
        can_fallback = not Path(path).suffix and scope.get("method") in {
            "GET",
            "HEAD",
        }
        try:
            response = await super().get_response(path, scope)
        except HTTPException as error:
            if error.status_code != 404 or not can_fallback:
                raise
        else:
            if response.status_code != 404 or not can_fallback:
                return response
        return await super().get_response("index.html", scope)


def mount_frontend(app: FastAPI, directory: str | Path) -> None:
    """Call after registering API routes; the build must be explicitly present."""
    root = Path(directory).resolve()
    if not (root / "index.html").is_file():
        raise ValueError(
            "Сборка интерфейса не найдена. Выполните npm run build в frontend."
        )
    app.mount("/", SPAFiles(directory=root, html=True), name="signal-ui")
