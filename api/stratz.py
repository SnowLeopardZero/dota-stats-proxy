# Посредник к Stratz для Vercel (python-версия).
#
# API-серверы (Stratz, OpenDota) режут серверные node-запросы (1010), а питон
# с тех же адресов пускают — поэтому функция переписана с node на python.
# Логика та же, что у прежнего stratz.js: запросы только по готовым шаблонам,
# лимиты, кеш. Токен — в настройках проекта Vercel (STRATZ_TOKEN),
# в файлах его нет.

import json
import os
import threading
import time
import urllib.error
import urllib.request
from http.server import BaseHTTPRequestHandler

STRATZ_URL = "https://api.stratz.com/graphql"

# Ограничения, чтобы не потратить лимит токена
LIMIT_PER_VISITOR = 30   # запросов к Stratz в минуту с одного адреса
LIMIT_TOTAL = 150        # запросов к Stratz в минуту всего
CACHE_SECONDS = {"player": 120, "match": 600, "heroItems": 3600}  # сколько хранить ответ

# Типы матчей — те же, что в app.js (CATEGORIES)
CATEGORY_FILTERS = {
    "all": "",
    "ranked": "lobbyTypeIds: [7]",
    "normal": "gameModeIds: [1, 22], lobbyTypeIds: [0]",
    "turbo": "gameModeIds: [23]",
}


def player_query(pid):
    groups = "".join(
        f"""h_{key}: matchesGroupBy(request: {{ playerList: SINGLE, groupBy: HERO, take: 100000 {", " + f if f else ""} }}) {{
          ... on MatchGroupByHeroType {{ heroId matchCount winCount }}
        }}
        """ for key, f in CATEGORY_FILTERS.items())
    return f"""query {{ player(steamAccountId: {pid}) {{
      matchCount
      winCount
      steamAccount {{ seasonRank seasonLeaderboardRank smurfFlag }}
      ranks {{ rank asOfDateTime }}
      {groups}
      matches(request: {{ take: 100 }}) {{
        id didRadiantWin durationSeconds startDateTime gameMode lobbyType rank
        players(steamAccountId: {pid}) {{
          heroId kills deaths assists isRadiant leaverStatus
          goldPerMinute experiencePerMinute numLastHits
        }}
      }}
    }} }}"""


def match_query(mid):
    return f"""query {{ match(id: {mid}) {{
      radiantNetworthLeads
      radiantExperienceLeads
      topLaneOutcome midLaneOutcome bottomLaneOutcome
      players {{
        heroId imp position lane award intentionalFeeding
        playbackData {{ playerUpdatePositionEvents {{ time x y }} }}
        stats {{
          itemPurchases {{ itemId time }}
          deathEvents {{ time }}
          killEvents {{ time }}
          wards {{ type }}
          campStack
          runes {{ time }}
          lastHitsPerMinute
        }}
      }}
    }} }}"""


def hero_items_query(hid):
    return f"""query {{ heroStats {{
      itemFullPurchase(heroId: {hid}) {{ itemId time matchCount winCount }}
      itemBootPurchase(heroId: {hid}) {{ itemId time matchCount winCount }}
    }} }}"""


# Разрешённые запросы: вид -> (шаблон, самый большой допустимый ID)
QUERIES = {
    "player": (player_query, 2 ** 32),
    "match": (match_query, 2 ** 40),
    "heroItems": (hero_items_query, 1000),
}

_cache = {}          # (вид, id) -> (время, ответ)
_requests_log = {}   # адрес -> список времён запросов
_lock = threading.Lock()


def allowed(visitor):
    # Не больше LIMIT_PER_VISITOR запросов в минуту с адреса и LIMIT_TOTAL всего
    now = time.time()
    with _lock:
        for key in list(_requests_log):
            _requests_log[key] = [t for t in _requests_log[key] if now - t < 60]
            if not _requests_log[key]:
                del _requests_log[key]
        total = sum(len(v) for v in _requests_log.values())
        mine = _requests_log.setdefault(visitor, [])
        if len(mine) >= LIMIT_PER_VISITOR or total >= LIMIT_TOTAL:
            return False
        mine.append(now)
        return True


def send_json(h, status, data):
    body = json.dumps(data).encode("utf-8")
    h.send_response(status)
    h.send_header("Content-Type", "application/json; charset=utf-8")
    h.send_header("Content-Length", str(len(body)))
    h.end_headers()
    h.wfile.write(body)


class handler(BaseHTTPRequestHandler):
    def do_POST(self):
        if self.path != "/api/stratz":
            return send_json(self, 404, {"error": "Нет такого адреса"})

        token = (os.environ.get("STRATZ_TOKEN") or "").strip()
        if not token:
            return send_json(self, 503, {"error": "Токен Stratz не задан"})

        # Страница присылает {"kind": "player" | "match" | "heroItems", "id": число}
        try:
            length = min(int(self.headers.get("Content-Length", 0)), 1000)
            body = json.loads(self.rfile.read(length))
            kind = body["kind"]
            item_id = int(body["id"])
            template, max_id = QUERIES[kind]
            if not 0 < item_id < max_id:
                raise ValueError
        except Exception:
            return send_json(self, 400, {"error": "Неверный запрос"})

        # Если недавно уже спрашивали то же самое — отвечаем из кеша
        key = (kind, item_id)
        with _lock:
            saved = _cache.get(key)
        if saved and time.time() - saved[0] < CACHE_SECONDS[kind]:
            return send_json(self, 200, saved[1])

        visitor = self.headers.get("CF-Connecting-IP") or self.client_address[0]
        if not allowed(visitor):
            return send_json(self, 429, {"error": "Слишком много запросов, подожди минуту"})

        payload = json.dumps({"query": template(item_id)}).encode("utf-8")
        req = urllib.request.Request(STRATZ_URL, data=payload, headers={
            "Content-Type": "application/json",
            "Authorization": "Bearer " + token,
            "User-Agent": "STRATZ_API",  # Stratz требует такой заголовок
        })
        try:
            with urllib.request.urlopen(req, timeout=25) as r:
                data = json.loads(r.read())
        except urllib.error.HTTPError as e:
            detail = e.read()[:200].decode("utf-8", "replace")
            return send_json(self, e.code, {"error": "Stratz ответил ошибкой " + str(e.code), "detail": detail})
        except Exception as e:
            return send_json(self, 502, {"error": "Не удалось связаться со Stratz: " + str(e)})

        with _lock:
            _cache[key] = (time.time(), data)
            if len(_cache) > 500:  # чтобы кеш не разрастался
                _cache.pop(next(iter(_cache)))
        return send_json(self, 200, data)

    def log_message(self, *args):
        pass  # не засоряем лог сообщениями о каждом запросе
