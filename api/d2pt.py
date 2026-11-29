# Посредник к dota2protracker для Vercel (python-версия).
#
# У d2pt нет CORS-заголовков, поэтому страница с билдами идёт через нас.
# Сайт на SvelteKit: данные встроены в HTML как JS-литерал (объект без
# кавычек у ключей) — извлекаем его балансом скобок и отдаём как текст.
# Разбор делает страница (parseJsLiteral в app.js), без eval.
# Частые запросы d2pt блочит (Cloudflare) — поэтому кеш 30 минут.

import json
import re
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from http.server import BaseHTTPRequestHandler

D2PT_URL = "https://dota2protracker.com/hero/"
D2PT_CACHE_SECONDS = 1800
D2PT_UA = "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/130.0.0.0 Safari/537.36"

_cache = {}  # hero -> (время, литерал или None)
_lock = threading.Lock()


def extract_literal(html, marker):
    # Вырезаем из HTML балансную подстроку-объект, начиная с маркера.
    # Скобки внутри строк "..." не считаем.
    at = html.find(marker)
    if at < 0:
        return None
    start = html.index("{", at)
    depth = 0
    i = start
    n = len(html)
    while i < n:
        c = html[i]
        if c == '"':
            i += 1
            while i < n and html[i] != '"':
                if html[i] == "\\":
                    i += 1
                i += 1
        elif c == "{":
            depth += 1
        elif c == "}":
            depth -= 1
            if depth == 0:
                return html[start:i + 1]
        i += 1
    return None


def fetch_d2pt(hero):
    url = D2PT_URL + urllib.parse.quote(hero) + "?section=builds"
    req = urllib.request.Request(url, headers={
        "User-Agent": D2PT_UA,
        "Accept-Language": "ru-RU,ru;q=0.9,en;q=0.8",
    })
    with urllib.request.urlopen(req, timeout=20) as response:
        html = response.read().decode("utf-8", "replace")
    return extract_literal(html, "data:{heroMechanicsEnabled")


class handler(BaseHTTPRequestHandler):
    def do_GET(self):
        params = urllib.parse.parse_qs(urllib.parse.urlparse(self.path).query)
        hero = (params.get("hero", [""])[0]).lower()
        if not re.fullmatch(r"[a-z0-9'%\-\s]{2,40}", hero):
            return self._json(400, {"error": "Неверное имя героя"})

        with _lock:
            saved = _cache.get(hero)
        if saved and time.time() - saved[0] < D2PT_CACHE_SECONDS:
            if saved[1] is None:
                return self._json(502, {"error": "Не разобрал страницу с билдами"})
            return self._text(200, saved[1])

        try:
            literal = fetch_d2pt(hero)
        except urllib.error.HTTPError as e:
            hint = " Он временами блочит запросы — попробуй через минуту." if e.code == 403 else ""
            with _lock:
                _cache[hero] = (time.time(), None)
            return self._json(502, {"error": "dota2protracker ответил ошибкой " + str(e.code) + "." + hint})
        except Exception:
            return self._json(502, {"error": "Не удалось связаться с dota2protracker"})

        if not literal:
            return self._json(502, {"error": "Не разобрал страницу с билдами"})

        with _lock:
            _cache[hero] = (time.time(), literal)
            if len(_cache) > 500:  # чтобы кеш не разрастался
                _cache.pop(next(iter(_cache)))
        return self._text(200, literal)

    def _json(self, status, data):
        body = json.dumps(data).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def _text(self, status, text):
        body = text.encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "text/plain; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, *args):
        pass  # не засоряем лог сообщениями о каждом запросе
