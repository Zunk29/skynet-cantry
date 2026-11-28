"""Loopback-only viewer for the SkyNet TXT pipeline and its citation evidence."""

import json
from argparse import ArgumentParser
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import BoundedSemaphore

from pydantic import BaseModel, ConfigDict

from .agent import Coverage, analyze_txt
from .guardrails import MAX_TRANSCRIPT_BYTES
from .prompts import RESOURCES

VIEWER_RESOURCES = RESOURCES / "viewer"
STATIC_ASSETS = {
    "/": ("citations.html", "text/html; charset=utf-8"),
    "/citations.css": ("citations.css", "text/css; charset=utf-8"),
    "/citations.js": ("citations.js", "text/javascript; charset=utf-8"),
}
MAX_REQUEST_BYTES = 2 * MAX_TRANSCRIPT_BYTES
MAX_CONCURRENT_ANALYSES = 2
MAX_CONNECTIONS = 8
CONTENT_SECURITY_POLICY = (
    "default-src 'none'; script-src 'self'; style-src 'self'; connect-src 'self'; "
    "base-uri 'none'; form-action 'none'; frame-ancestors 'none'"
)


def load_examples():
    return json.loads((VIEWER_RESOURCES / "examples.json").read_text(encoding="utf-8"))


class AnalyzeRequest(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)

    text: str
    source_coverage: Coverage = "unknown"


class ViewerServer(ThreadingHTTPServer):
    def __init__(self, port: int):
        self.analyses = BoundedSemaphore(MAX_CONCURRENT_ANALYSES)
        self.connections = BoundedSemaphore(MAX_CONNECTIONS)
        super().__init__(("127.0.0.1", port), Handler)

    def process_request(self, request, client_address):
        if not self.connections.acquire(blocking=False):
            self.shutdown_request(request)
            return
        try:
            super().process_request(request, client_address)
        except Exception:
            self.connections.release()
            raise

    def process_request_thread(self, request, client_address):
        try:
            super().process_request_thread(request, client_address)
        finally:
            self.connections.release()


class Handler(BaseHTTPRequestHandler):
    timeout = 10

    def log_request(self, code="-", size="-"):
        self.log_message("HTTP status %s", code)

    def send_body(self, status, body, content_type):
        self.send_response(status)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Content-Security-Policy", CONTENT_SECURITY_POLICY)
        self.send_header("Referrer-Policy", "no-referrer")
        self.send_header("Cross-Origin-Resource-Policy", "same-origin")
        self.end_headers()
        self.wfile.write(body)

    def send_json(self, status, data):
        self.send_body(
            status,
            json.dumps(data, ensure_ascii=False).encode("utf-8"),
            "application/json; charset=utf-8",
        )

    def local_host(self):
        hosts = self.headers.get_all("Host", [])
        allowed = {
            f"{name}:{self.server.server_port}" for name in ("localhost", "127.0.0.1")
        }
        if self.server.server_port == 80:
            allowed.update({"localhost", "127.0.0.1"})
        if len(hosts) != 1 or hosts[0].lower() not in allowed:
            self.send_json(
                403, {"error": "Разрешён только адрес локального просмотрщика"}
            )
            return None
        return hosts[0].lower()

    def do_GET(self):
        if self.local_host() is None:
            return
        if asset := STATIC_ASSETS.get(self.path):
            name, content_type = asset
            self.send_body(200, (VIEWER_RESOURCES / name).read_bytes(), content_type)
        elif self.path == "/api/examples":
            self.send_json(200, {"examples": load_examples()})
        elif self.path == "/api/health":
            self.send_json(200, {"status": "ok"})
        elif self.path == "/favicon.ico":
            self.send_body(204, b"", "image/x-icon")
        else:
            self.send_json(404, {"error": "Страница не найдена"})

    def do_POST(self):
        host = self.local_host()
        if host is None:
            return
        if self.path != "/api/analyze":
            self.send_json(404, {"error": "Страница не найдена"})
            return
        origins = self.headers.get_all("Origin", [])
        if origins and origins != [f"http://{host}"]:
            self.send_json(
                403, {"error": "Запрос должен исходить от локальной страницы"}
            )
            return
        if self.headers.get_content_type() != "application/json":
            self.send_json(415, {"error": "Ожидается JSON с текстом диалога"})
            return
        lengths = self.headers.get_all("Content-Length", [])
        if (
            self.headers.get_all("Transfer-Encoding")
            or len(lengths) != 1
            or not lengths[0].isascii()
            or not lengths[0].isdigit()
            or len(lengths[0]) > 10
        ):
            self.send_json(400, {"error": "Некорректная длина JSON-запроса"})
            return
        length = int(lengths[0])
        if length > MAX_REQUEST_BYTES:
            self.send_json(413, {"error": "JSON-запрос превышает допустимый размер"})
            return
        try:
            body = self.rfile.read(length)
            if len(body) != length:
                raise ValueError("Incomplete body")
            request = AnalyzeRequest.model_validate_json(body)
            if not request.text.strip():
                raise ValueError("Empty consultation")
            if len(request.text.encode("utf-8")) > MAX_TRANSCRIPT_BYTES:
                self.send_json(413, {"error": "TXT превышает допустимый размер"})
                return
        except TimeoutError:
            self.send_json(408, {"error": "Время получения запроса истекло"})
            return
        except ValueError:
            self.send_json(
                400, {"error": "Передайте текст диалога и допустимую полноту записи"}
            )
            return
        if not self.server.analyses.acquire(blocking=False):
            self.send_json(
                429, {"error": "Два разбора уже выполняются. Повторите позже"}
            )
            return
        try:
            with TemporaryDirectory(prefix="skynet-local-txt-") as tmp:
                path = Path(tmp) / "consultation.txt"
                path.write_text(request.text, encoding="utf-8", newline="")
                result = analyze_txt(
                    path, source_coverage=request.source_coverage, visit_id="local-txt"
                )
        except ValueError:
            self.send_json(400, {"error": "Проверьте формат TXT и количество реплик"})
            return
        except (OSError, RuntimeError) as error:
            self.log_error("Local analyzer failed: %s", type(error).__name__)
            self.send_json(
                502,
                {
                    "error": "Сервис не смог обработать TXT. Проверьте доступ к Codex CLI."
                },
            )
            return
        finally:
            self.server.analyses.release()
        self.send_json(200, result)


def main():
    parser = ArgumentParser(description=__doc__)
    parser.add_argument("--port", type=int, default=8765)
    args = parser.parse_args()
    with ViewerServer(args.port) as server:
        print(f"SkyNet citations: http://127.0.0.1:{server.server_port}/", flush=True)
        server.serve_forever()


if __name__ == "__main__":
    main()
