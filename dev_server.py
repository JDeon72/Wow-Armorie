"""Serveur de développement : sert public/ et expose POST /api/preview.

    python api/dev_server.py [port]      # puis ouvrir http://127.0.0.1:8000/fiche.html

/api/preview analyse le texte collé (parser.parse_export) et renvoie
{"parsed": …, "summary": …} sans rien stocker. Écoute sur 127.0.0.1 uniquement :
outil local, pas un serveur de production (l'application Flask le remplacera).
"""
import json
import os
import sys
from functools import partial
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import parser as P  # noqa: E402

PUBLIC = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "public")
MAX_BODY = 500_000


class Handler(SimpleHTTPRequestHandler):
    def _json(self, status, obj):
        data = json.dumps(obj, ensure_ascii=False).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def do_POST(self):
        if self.path != "/api/preview":
            return self._json(404, {"error": "introuvable"})
        n = int(self.headers.get("Content-Length") or 0)
        if n > MAX_BODY:
            return self._json(413, {"error": "export trop volumineux (500 Ko max)"})
        try:
            parsed = P.parse_export(self.rfile.read(n).decode("utf-8", "replace"))
        except P.ExportError as exc:
            return self._json(400, {"error": str(exc)})
        self._json(200, {"parsed": parsed, "summary": P.summarize(parsed)})


if __name__ == "__main__":
    port = int(sys.argv[1]) if len(sys.argv) > 1 else 8000
    srv = ThreadingHTTPServer(("127.0.0.1", port), partial(Handler, directory=PUBLIC))
    print(f"http://127.0.0.1:{port}/fiche.html  (Ctrl+C pour arrêter)")
    srv.serve_forever()
