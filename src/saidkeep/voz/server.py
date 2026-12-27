"""API local do Voz Avatar: outros apps pedem a fala por HTTP. Só 127.0.0.1 e com token (qualquer programa do PC alcançaria a porta).

GET  /v1/voices                      -> lista as vozes, com os jeitos de falar (styles); em style, "auto" escolhe pela frase
POST /v1/speak   {voice,text,style?,engine?,format?,sample_rate?,language?}            -> o áudio (cabeçalhos X-Voz-Duration e X-Voz-Segments)
POST /v1/render  {…, out_dir}                                           -> grava <nome>.<ext> + <nome>.json e devolve o caminho
Cabeçalho obrigatório: Authorization: Bearer <token>   (o token fica em <dados>/voz/token.txt)
"""
from __future__ import annotations

import json
import secrets
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

from .profiles import ProfileStore, slug
from .render import DEFAULT_FORMAT, DEFAULT_RATE
from .synth import render

PORT = 8765
MAX_BODY = 1 << 20
_gpu = threading.Lock()  # um pedido por vez: a placa de vídeo é uma só


def load_token(path: Path) -> str:
    path.parent.mkdir(parents=True, exist_ok=True)
    if not path.exists():
        path.write_text(secrets.token_urlsafe(32), encoding="utf-8")
    return path.read_text(encoding="utf-8").strip()


def make_server(store: ProfileStore, token: str, engine: str | None = None, host: str = "127.0.0.1", port: int = PORT):
    if host not in ("127.0.0.1", "localhost", "::1"):
        raise ValueError("A API do Voz Avatar só escuta neste computador (127.0.0.1).")

    class H(BaseHTTPRequestHandler):
        def log_message(self, *a):
            pass

        def _send(self, code: int, body: bytes, ctype: str = "application/json", extra: dict | None = None):
            self.send_response(code)
            self.send_header("Content-Type", ctype)
            self.send_header("Content-Length", str(len(body)))
            for k, v in (extra or {}).items():
                self.send_header(k, v)
            self.end_headers()
            self.wfile.write(body)

        def _json(self, code: int, obj):
            self._send(code, json.dumps(obj, ensure_ascii=False).encode())

        def _authorized(self) -> bool:
            ok = secrets.compare_digest(self.headers.get("Authorization", ""), f"Bearer {token}")
            if not ok:
                self._json(401, {"error": "token ausente ou inválido"})
            return ok

        def do_GET(self):
            if not self._authorized():
                return
            if self.path == "/v1/voices":
                self._json(200, [{"id": p.id, "name": p.name, "language": p.language, "styles": store.styles(p.id)} for p in store.list()])
            else:
                self._json(404, {"error": "não existe"})

        def do_POST(self):
            if not self._authorized():
                return
            try:
                n = int(self.headers.get("Content-Length", 0))
                if n > MAX_BODY:
                    return self._json(413, {"error": "pedido grande demais"})
                req = json.loads(self.rfile.read(n) or b"{}")
                with _gpu:
                    enc, meta = render(store, str(req.get("voice", "")), str(req.get("text", "")), req.get("engine") or engine,
                                       req.get("language"), req.get("format", DEFAULT_FORMAT),
                                       int(req.get("sample_rate", DEFAULT_RATE)), str(req.get("style") or ""))
                if self.path == "/v1/speak":
                    self._send(200, enc.data, enc.mime, {"X-Voz-Duration": str(meta["duration_s"]),
                                                          "X-Voz-Segments": json.dumps(meta["segments"])})  # ASCII: cabe em cabeçalho
                elif self.path == "/v1/render":
                    out = Path(str(req.get("out_dir", "")))
                    if not out.is_absolute():
                        return self._json(400, {"error": "out_dir precisa ser um caminho completo"})
                    out.mkdir(parents=True, exist_ok=True)
                    stem = slug(str(req.get("name") or meta["text"][:40])) + "-" + secrets.token_hex(3)
                    (out / f"{stem}.{enc.ext}").write_bytes(enc.data)
                    (out / f"{stem}.json").write_text(json.dumps(meta, ensure_ascii=False, indent=1), encoding="utf-8")
                    self._json(200, {"audio": str(out / f"{stem}.{enc.ext}"), "meta": str(out / f"{stem}.json"), **meta})
                else:
                    self._json(404, {"error": "não existe"})
            except KeyError as e:
                self._json(404, {"error": f"voz não encontrada: {e}"})
            except (ValueError, TypeError) as e:
                self._json(400, {"error": str(e)})

    return ThreadingHTTPServer((host, port), H)
