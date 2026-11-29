"""Loopback-only viewer for the SkyNet TXT pipeline and its citation evidence."""

import json
from argparse import ArgumentParser
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from tempfile import TemporaryDirectory

from .agent import COVERAGE, analyze_txt
from .prompts import RESOURCES

VIEWER_RESOURCES = RESOURCES / "viewer"
HTML = VIEWER_RESOURCES / "citations.html"
MAX_REQUEST_BYTES = 384 * 1024


def load_examples():
    return json.loads((VIEWER_RESOURCES / "examples.json").read_text(encoding="utf-8"))


class Handler(BaseHTTPRequestHandler):
    def send_body(self, status, body, content_type):
        self.send_response(status)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header(
            "Content-Security-Policy",
            "default-src 'self'; script-src 'self' 'unsafe-inline'; style-src 'self' 'unsafe-inline'; frame-ancestors 'none'",
        )
        self.end_headers()
        self.wfile.write(body)

    def send_json(self, status, data):
        self.send_body(
            status,
            json.dumps(data, ensure_ascii=False).encode("utf-8"),
            "application/json; charset=utf-8",
        )

    def do_GET(self):
        if self.path == "/":
            self.send_body(200, HTML.read_bytes(), "text/html; charset=utf-8")
        elif self.path == "/api/examples":
            self.send_json(200, {"examples": load_examples()})
        elif self.path == "/api/health":
            self.send_json(200, {"status": "ok"})
        elif self.path == "/favicon.ico":
            self.send_body(204, b"", "image/x-icon")
        else:
            self.send_json(404, {"error": "Страница не найдена"})

    def do_POST(self):
        if self.path != "/api/analyze":
            self.send_json(404, {"error": "Страница не найдена"})
            return
        port = self.server.server_port
        origin = self.headers.get("Origin")
        if origin and origin not in {
            f"http://127.0.0.1:{port}",
            f"http://localhost:{port}",
        }:
            self.send_json(
                403, {"error": "Запрос должен исходить от локальной страницы"}
            )
            return
        if self.headers.get_content_type() != "application/json":
            self.send_json(415, {"error": "Ожидается JSON с текстом диалога"})
            return
        try:
            length = int(self.headers.get("Content-Length", 0))
            if not 0 < length <= MAX_REQUEST_BYTES:
                raise ValueError("Текст пуст или превышает 384 КБ")
            request = json.loads(self.rfile.read(length))
            text = request.get("text") if isinstance(request, dict) else None
            if not isinstance(text, str) or not text.strip():
                raise ValueError("Загрузите TXT или вставьте текст диалога")
            coverage = request.get("source_coverage", "unknown")
            if coverage not in COVERAGE:
                raise ValueError("Выберите полноту записи в форме")
            category = request.get("category")
            if category is not None and category not in ("green", "gray", "red"):
                raise ValueError("Категория должна быть green, gray или red")
            with TemporaryDirectory(prefix="skynet-local-txt-") as tmp:
                path = Path(tmp) / "consultation.txt"
                path.write_text(text, encoding="utf-8")
                result = analyze_txt(
                    path,
                    source_coverage=coverage,
                    visit_id="local-txt",
                    category=category,
                )
        except (UnicodeError, ValueError) as error:
            self.send_json(400, {"error": str(error)})
            return
        except (OSError, RuntimeError) as error:
            self.log_error("Local analyzer failed: %s", type(error).__name__)
            self.send_json(
                502,
                {"error": "Сервис не смог обработать TXT. Проверьте настройки модели."},
            )
            return
        self.send_json(200, result)


def main():
    parser = ArgumentParser(description=__doc__)
    parser.add_argument("--port", type=int, default=8765)
    parser.add_argument("--host", choices=("127.0.0.1", "0.0.0.0"), default="127.0.0.1")
    args = parser.parse_args()
    with ThreadingHTTPServer((args.host, args.port), Handler) as server:
        print(f"SkyNet citations: http://127.0.0.1:{server.server_port}/", flush=True)
        server.serve_forever()


if __name__ == "__main__":
    main()
