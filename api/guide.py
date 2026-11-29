# Посредник к руководствам Steam для Vercel (python-версия).
#
# Сама Dota 2 показывает на герое руководства из Мастерской Steam.
# Берём их так: страница руководств игры с тегами «Hero Build» + имя героя
# отдаёт список, Steam API (GetPublishedFileDetails, без ключа) даёт ссылку
# на файл руководства, а в файле — закупка и прокачка в текстовом формате
# KeyValues. Кеш подольше: руководства меняются редко.
# Серверные node-запросы Steam временами режет — питон проходит.

import html as html_lib
import http.client
import json
import re
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from http.server import BaseHTTPRequestHandler

GUIDE_LIST_URL = "https://steamcommunity.com/app/570/guides/?browsefilter=toprated&l=russian&requiredtags[0]=Hero%20Build&requiredtags[1]="
GUIDE_DETAILS_URL = "https://api.steampowered.com/ISteamRemoteStorage/GetPublishedFileDetails/v1/"
GUIDE_CACHE_SECONDS = 21600  # 6 часов
GUIDE_UA = "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/130.0.0.0 Safari/537.36"

_cache = {}  # short -> (время, руководство или None)
_lock = threading.Lock()


def parse_guide_list(page):
    # Карточки руководств со страницы: id, название, автор и рейтинг в звёздах
    cards = []
    seen = set()
    for m in re.finditer(r'data-publishedfileid="(\d+)"', page):
        guide_id = m.group(1)
        if guide_id in seen:
            continue
        seen.add(guide_id)
        block = page[m.start():m.start() + 4000]
        title = re.search(r'workshopItemTitle">(.*?)</div>', block, re.S)
        author = re.search(r'workshopItemAuthorName">([^<]*)<', block)
        stars = re.search(r'fileRating" src="[^"]*?/(\d+)-star\.png', block)
        cards.append({
            "id": guide_id,
            "title": html_lib.unescape(re.sub(r"\s+", " ", title.group(1)).strip()) if title else "",
            "author": html_lib.unescape(author.group(1).strip()) if author else "",
            "stars": int(stars.group(1)) if stars else 0,
        })
    return cards


def guide_details(ids):
    # Детали файлов Мастерской: ссылка на скачивание, размер, теги (оттуда язык)
    fields = {"itemcount": str(len(ids))}
    for i, guide_id in enumerate(ids):
        fields["publishedfileids[%d]" % i] = guide_id
    req = urllib.request.Request(
        GUIDE_DETAILS_URL, data=urllib.parse.urlencode(fields).encode(),
        headers={"User-Agent": GUIDE_UA})
    with urllib.request.urlopen(req, timeout=20) as response:
        data = json.loads(response.read().decode("utf-8", "replace"))
    return data["response"]["publishedfiledetails"]


def fetch_guide_file(url):
    # Файлы лежат на steamusercontent — urllib к ней часто не подключается
    # (соединение рвётся), поэтому качаем напрямую через http.client
    parts = urllib.parse.urlsplit(url)
    for host in (parts.netloc, "images.steamusercontent.com"):
        try:
            conn = http.client.HTTPSConnection(host, timeout=15)
            try:
                conn.request("GET", parts.path, headers={"User-Agent": GUIDE_UA})
                response = conn.getresponse()
                if response.status == 200:
                    return response.read().decode("utf-8", "replace")
            finally:
                conn.close()
        except Exception:
            pass
    return None


def kv_tokens(text):
    # Токены текстового KeyValues: строки в кавычках и фигурные скобки
    tokens = []
    i = 0
    n = len(text)
    while i < n:
        c = text[i]
        if c in "{}":
            tokens.append(c)
            i += 1
        elif c == '"':
            i += 1
            buf = []
            while i < n and text[i] != '"':
                if text[i] == "\\" and i + 1 < n:
                    i += 1
                buf.append(text[i])
                i += 1
            i += 1  # закрывающая кавычка
            tokens.append("".join(buf))
        else:
            i += 1
    return tokens


def kv_parse(text):
    # Собираем дерево. Одинаковые ключи (так записаны предметы секции)
    # складываем в список. Верхний уровень: "guidedata" { ... }
    tokens = kv_tokens(text)
    pos = 0

    def block():
        nonlocal pos
        obj = {}
        while pos < len(tokens):
            key = tokens[pos]
            if key == "}":
                pos += 1
                return obj
            if key == "{":
                pos += 1
                continue
            pos += 1
            if pos < len(tokens) and tokens[pos] == "{":
                pos += 1
                value = block()
            elif pos < len(tokens):
                value = tokens[pos]
                pos += 1
            else:
                value = ""
            if key in obj:
                if not isinstance(obj[key], list):
                    obj[key] = [obj[key]]
                obj[key].append(value)
            else:
                obj[key] = value
        return obj

    while pos < len(tokens):
        key = tokens[pos]
        pos += 1
        if key in "{}":
            continue
        if pos < len(tokens) and tokens[pos] == "{":
            pos += 1
            return block()
    return {}


def guide_from_text(text):
    # Достаём из файла руководства секции предметов, прокачку и таланты
    data = kv_parse(text)
    item_build = data.get("ItemBuild")
    if not isinstance(item_build, dict):
        return None
    sections = []
    for name, value in (item_build.get("Items") or {}).items():
        if not isinstance(value, dict):
            continue
        it = value.get("item")
        if it is None:
            continue
        sections.append({"name": name, "items": it if isinstance(it, list) else [it]})
    order = (data.get("AbilityBuild") or {}).get("AbilityOrder") or {}
    order = sorted(
        ((int(level), name) for level, name in order.items()
         if str(level).isdigit() and isinstance(name, str)),
        key=lambda x: x[0])
    abilities = []
    talents = []
    tier = 0
    # Таланты записаны как способности special_bonus_* — им присваиваем
    # уровни 10/15/20/25 по порядку, обычные способности идут по своим уровням
    for level, name in order:
        if name.startswith("special_bonus_"):
            tier += 1
            talents.append({"lvl": tier * 5 + 5, "name": name})
        else:
            abilities.append({"lvl": level, "name": name})
    return {
        "hero": str(data.get("Hero") or ""),
        "title": str(data.get("Title") or ""),
        "version": str(data.get("GameplayVersion") or ""),
        "role": str(data.get("Role") or ""),
        "sections": sections,
        "abilities": abilities,
        "talents": talents,
    }


def fetch_guide(hero, short):
    # Ищем лучшее руководство на героя: сначала русские, внутри — по звёздам
    req = urllib.request.Request(
        GUIDE_LIST_URL + urllib.parse.quote(hero), headers={"User-Agent": GUIDE_UA})
    with urllib.request.urlopen(req, timeout=20) as response:
        page = response.read().decode("utf-8", "replace")
    cards = parse_guide_list(page)[:12]
    if not cards:
        return None
    details = {}
    for d in guide_details([c["id"] for c in cards]):
        details[d.get("publishedfileid")] = d
    candidates = []
    for c in cards:
        d = details.get(c["id"]) or {}
        file_url = d.get("file_url")
        # Настоящий файл руководства — пара килобайт; большие файлы — картинки
        try:
            file_size = int(d.get("file_size") or 0)
        except (TypeError, ValueError):
            file_size = 0
        if not file_url or file_size > 100000:
            continue
        tags = [str(t.get("tag", "")).lower() for t in d.get("tags", [])]
        c = dict(c)
        c["file_url"] = file_url
        c["lang"] = "russian" if "russian" in tags else ("english" if "english" in tags else "")
        try:
            c["updated"] = int(d.get("time_updated") or 0)
        except (TypeError, ValueError):
            c["updated"] = 0
        candidates.append(c)
    candidates.sort(key=lambda c: (0 if c["lang"] == "russian" else 1, -c["stars"]))

    for c in candidates[:3]:
        text = fetch_guide_file(c["file_url"])
        if not text:
            continue
        guide = guide_from_text(text)
        # Файл должен быть руководством именно на этого героя
        if not guide or guide["hero"].lower() != short:
            continue
        guide.update({
            "id": c["id"],
            "author": c["author"],
            "stars": c["stars"],
            "lang": c["lang"],
            "updated": c["updated"],
            "url": "https://steamcommunity.com/sharedfiles/filedetails/?id=" + c["id"],
        })
        if not guide["title"]:
            guide["title"] = c["title"]
        return guide
    return None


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
        hero = params.get("hero", [""])[0]
        short = (params.get("short", [""])[0]).lower()
        if not re.fullmatch(r"[A-Za-z0-9'\-. ]{2,40}", hero) or not re.fullmatch(r"[a-z_]{2,40}", short):
            return send_json(self, 400, {"error": "Неверное имя героя"})

        key = short
        with _lock:
            saved = _cache.get(key)
        if saved and time.time() - saved[0] < GUIDE_CACHE_SECONDS:
            if saved[1] is None:
                return send_json(self, 404, {"error": "Руководства на этого героя не нашлось в Steam"})
            return send_json(self, 200, saved[1])

        try:
            guide = fetch_guide(hero, short)
        except Exception:
            return send_json(self, 502, {"error": "Не удалось связаться со Steam"})

        if not guide:
            with _lock:
                _cache[key] = (time.time(), None)
            return send_json(self, 404, {"error": "Руководства на этого героя не нашлось в Steam"})

        with _lock:
            _cache[key] = (time.time(), guide)
            if len(_cache) > 500:  # чтобы кеш не разрастался
                _cache.pop(next(iter(_cache)))
        return send_json(self, 200, guide)

    def log_message(self, *args):
        pass  # не засоряем лог сообщениями о каждом запросе
