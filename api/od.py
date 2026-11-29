# Посредник к OpenDota для Vercel (python-версия).
#
# API-серверы режут серверные node-запросы (1010), а питон пускают — поэтому
# функция переписана с node на python. Логика та же, что у прежнего od.js.
# Вызывается только GET-ом: /api/od?p=players/123&qs=limit%3D100
# (p — путь внутри api.opendota.com/api, qs — исходная строка запроса без «?»).

import json
import re
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from http.server import BaseHTTPRequestHandler

OD_URL = "https://api.opendota.com/api/"

LIMIT_TOTAL = 150   # запросов к OpenDota в минуту всего
CACHE_SECONDS = 60  # короткий кеш, чтобы не упираться в лимиты OpenDota

_cache = {}     # "путь?запрос" -> (время, статус, тело)
_requests = []  # времена запросов к OpenDota за последнюю минуту
_lock = threading.Lock()


def send_json(h, status, data):
    body = json.dumps(data).encode("utf-8")
    h.send_response(status)
    h.send_header("Content-Type", "application/json; charset=utf-8")
    h.send_header("Content-Length", str(len(body)))
    h.end_headers()
    h.wfile.write(body)


class handler(BaseHTTPRequestHandler):
    def do_GET(self):
        params = urllib.parse.parse_qs(urllib.parse.urlparse(self.path).query)
        p = params.get("p", [""])[0]
        qs = params.get("qs", [""])[0]
        if not re.fullmatch(r"[a-zA-Z0-9_\-./]+", p) or ".." in p or len(qs) > 500:
            return send_json(self, 400, {"error": "Неверный адрес"})

        key = p + "?" + qs
        with _lock:
            saved = _cache.get(key)
        if saved and time.time() - saved[0] < CACHE_SECONDS:
            status, body = saved[1], saved[2]
            self.send_response(status)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            return self.wfile.write(body)

        now = time.time()
        with _lock:
            _requests[:] = [t for t in _requests if now - t < 60]
            if len(_requests) >= LIMIT_TOTAL:
                return send_json(self, 429, {"error": "Слишком много запросов, подожди минуту"})
            _requests.append(now)

        try:
            url = OD_URL + p + (("?" + qs) if qs else "")
            req = urllib.request.Request(url, headers={"User-Agent": "dota-stats.ru"})
            with urllib.request.urlopen(req, timeout=25) as r:
                status, body = r.status, r.read()
        except urllib.error.HTTPError as e:
            status, body = e.code, e.read()
        except Exception as e:
            return send_json(self, 502, {"error": "Не удалось связаться с OpenDota: " + str(e)})

        # Ошибки не кешируем — только удачные ответы
        if status == 200:
            with _lock:
                _cache[key] = (time.time(), status, body)
                if len(_cache) > 500:  # чтобы кеш не разрастался
                    _cache.pop(next(iter(_cache)))
                    

        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, *args):
        pass  # не засоряем лог сообщениями о каждом запросе
