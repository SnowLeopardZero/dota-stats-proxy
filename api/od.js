// Посредник к OpenDota для Vercel.
// OpenDota ограничивает общие адреса Cloudflare (429 «daily api limit exceeded»),
// поэтому постоянный сайт (cloudflare/worker.js) пересылает запросы сюда —
// адрес задаётся в STRATZ_PROXY в cloudflare/wrangler.toml.
// Вызывается только GET-ом: /api/od?p=players/123&qs=limit%3D100
// (p — путь внутри api.opendota.com/api, qs — исходная строка запроса без «?»).

const OD_URL = "https://api.opendota.com/api/";

const LIMIT_TOTAL = 150;  // запросов к OpenDota в минуту всего
const CACHE_SECONDS = 60; // короткий кеш, чтобы не упираться в лимиты OpenDota

// Кеш и счётчик живут в памяти, пока Vercel держит функцию запущенной
const cache = new Map();  // "путь?запрос" -> [время, статус, тело]
let requestTimes = [];

function allowed() {
  const now = Date.now();
  requestTimes = requestTimes.filter((t) => now - t < 60000);
  if (requestTimes.length >= LIMIT_TOTAL) return false;
  requestTimes.push(now);
  return true;
}

function sendJson(res, status, data) {
  res.statusCode = status;
  res.setHeader("Content-Type", "application/json; charset=utf-8");
  res.end(JSON.stringify(data));
}

module.exports = async function handler(req, res) {
  if (req.method !== "GET") return sendJson(res, 405, { error: "Нужен GET" });

  const query = new URL(req.url, "http://localhost").searchParams;
  const p = query.get("p") || "";
  const qs = query.get("qs") || "";
  if (!/^[a-zA-Z0-9_\-./]+$/.test(p) || p.includes("..") || qs.length > 500) {
    return sendJson(res, 400, { error: "Неверный адрес" });
  }

  const key = p + "?" + qs;
  const saved = cache.get(key);
  if (saved && Date.now() - saved[0] < CACHE_SECONDS * 1000) {
    res.statusCode = saved[1];
    res.setHeader("Content-Type", "application/json; charset=utf-8");
    return res.end(saved[2]);
  }

  if (!allowed()) return sendJson(res, 429, { error: "Слишком много запросов, подожди минуту" });

  try {
    const r = await fetch(OD_URL + p + (qs ? "?" + qs : ""), {
      headers: { "User-Agent": "dota-stats.ru" },
      signal: AbortSignal.timeout(20000),
    });
    const body = await r.text();
    // Ошибки не кешируем — только удачные ответы
    if (r.ok) {
      cache.set(key, [Date.now(), r.status, body]);
      if (cache.size > 500) cache.delete(cache.keys().next().value);
    }
    res.statusCode = r.status;
    res.setHeader("Content-Type", "application/json; charset=utf-8");
    res.end(body);
  } catch (e) {
    sendJson(res, 502, { error: "Не удалось связаться с OpenDota: " + e.message });
  }
};
