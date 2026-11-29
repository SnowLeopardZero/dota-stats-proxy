# Тестовый эндпоинт: ходим в OpenDota питоном и смотрим, пускают ли нас
from http.server import BaseHTTPRequestHandler
import json, urllib.request

class handler(BaseHTTPRequestHandler):
    def do_GET(self):
        try:
            req = urllib.request.Request(
                "https://api.opendota.com/api/players/1591897273",
                headers={"User-Agent": "dota-stats.ru"})
            with urllib.request.urlopen(req, timeout=15) as r:
                chunk = r.read(100)
            out = {"ok": True, "head": chunk.decode("utf-8", "replace")[:60]}
        except Exception as e:
            code = getattr(e, "code", None)
            detail = ""
            if hasattr(e, "read"):
                try:
                    detail = e.read()[:100].decode("utf-8", "replace")
                except Exception:
                    pass
            out = {"ok": False, "code": code, "detail": detail or str(e)[:100]}
        body = json.dumps(out).encode("utf-8")
        self.send_response(200)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.end_headers()
        self.wfile.write(body)
