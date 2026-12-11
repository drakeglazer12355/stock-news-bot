import json
import os
import time
from datetime import datetime, timedelta, timezone
import requests
from google import genai
from google.genai import types

FINNHUB_API_KEY = os.environ["FINNHUB_API_KEY"]
GEMINI_API_KEY = os.environ["GEMINI_API_KEY"]
DISCORD_WEBHOOK_URL = os.environ["DISCORD_WEBHOOK_URL"]

WATCHLIST = [
    # AI & Polovodiče
    "NVDA", "AMD", "TSM", "AVGO", "INTC", "ARM", "ASML", "SMCI", "MU",
    # Big Tech & Cloud
    "AAPL", "MSFT", "GOOGL", "AMZN", "META", "ORCL", "PLTR", "CRM", "NFLX",
    # EV, Space & Energie
    "TSLA", "RIVN", "RKLB", "VST", "CEG",
    # Krypto-akcie & Fintech
    "COIN", "MSTR", "HOOD", "PYPL", "SOFI",
    # Finance & Obrana
    "JPM", "LMT"
]

SEEN_FILE = "seen_ids.json"
BATCH_SIZE = 25

client = genai.Client(api_key=GEMINI_API_KEY)


def load_seen_ids() -> set:
    if os.path.exists(SEEN_FILE):
        with open(SEEN_FILE, "r", encoding="utf-8") as f:
            return set(json.load(f))
    return set()


def save_seen_ids(seen_ids: set):
    recent_ids = sorted(seen_ids)[-2000:]
    with open(SEEN_FILE, "w", encoding="utf-8") as f:
        json.dump(recent_ids, f)


def fetch_company_news(ticker: str) -> list:
    today = datetime.now(timezone.utc).strftime("%Y-%m-%d")
    yesterday = (datetime.now(timezone.utc) - timedelta(days=1)).strftime("%Y-%m-%d")
    url = "https://finnhub.io/api/v1/company-news"
    params = {"symbol": ticker, "from": yesterday, "to": today, "token": FINNHUB_API_KEY}
    resp = requests.get(url, params=params, timeout=10)
    resp.raise_for_status()
    return resp.json()


def fetch_general_news() -> list:
    url = "https://finnhub.io/api/v1/news"
    params = {"category": "general", "token": FINNHUB_API_KEY}
    resp = requests.get(url, params=params, timeout=10)
    resp.raise_for_status()
    return resp.json()


def analyze_batch_with_gemini(articles_batch: list) -> list:
    formatted_items = [
        {
            "id": item["article"]["id"],
            "ticker": item["ticker"],
            "headline": item["article"].get("headline", ""),
            "summary": item["article"].get("summary", "")[:300],
        }
        for item in articles_batch
    ]

    prompt = f"""
    Jsi přísný finanční analytik. Projdi tento seznam zpráv a vyber POUZE zásadní katalyzátory,
    které mohou okamžitě a výrazně hnout cenou konkrétní akcie nebo celého trhu:
    slyšení v senátu/kongresu, exportní zákazy, regulace, rozhodnutí Fedu/inflace, cla,
    výsledky hospodaření (earnings), akvizice, žaloby, změny CEO nebo velké produktové/kontraktové oznámení.

    Ignoruj běžný šum, názory analytiků, clickbait a souhrny typu "Why X stock moved today".

    Zprávy:
    {json.dumps(formatted_items, ensure_ascii=False)}

    Vrať striktně JSON pole objektů POUZE pro důležité zprávy (pokud žádná není důležitá, vrať prázdné pole []):
    [
      {{
        "id": 123456,
        "sentiment": "bullish" nebo "bearish" nebo "neutral",
        "reason": "Stručné vysvětlení v češtině (max 2 věty), proč to může hnout s cenou."
      }}
    ]
    """
    response = client.models.generate_content(
        model="gemini-2.5-flash",
        contents=prompt,
        config=types.GenerateContentConfig(response_mime_type="application/json"),
    )
    return json.loads(response.text)


def send_discord_alert(ticker: str, article: dict, analysis: dict):
    colors = {"bullish": 3066993, "bearish": 15158332, "neutral": 15105570}
    sentiment = analysis.get("sentiment", "neutral")

    payload = {
        "embeds": [
            {
                "title": f"[{ticker}] {article['headline']}",
                "url": article["url"],
                "description": analysis.get("reason", ""),
                "color": colors.get(sentiment, 15105570),
                "fields": [
                    {"name": "Dopad", "value": sentiment.upper(), "inline": True},
                    {"name": "Zdroj", "value": article.get("source", "Neznámý"), "inline": True},
                ],
                "timestamp": datetime.fromtimestamp(article["datetime"], tz=timezone.utc).isoformat(),
            }
        ]
    }
    requests.post(DISCORD_WEBHOOK_URL, json=payload, timeout=10)
    time.sleep(0.5)


def main():
    seen_ids = load_seen_ids()
    cutoff_ts = int(time.time()) - 7200
    new_items = {}

    for ticker in WATCHLIST:
        try:
            for article in fetch_company_news(ticker):
                art_id = article.get("id")
                if not art_id or art_id in seen_ids or art_id in new_items:
                    continue
                if article.get("datetime", 0) < cutoff_ts:
                    continue
                new_items[art_id] = {"ticker": ticker, "article": article}
        except Exception as e:
            print(f"Chyba u {ticker}: {e}")
        time.sleep(0.3)

    try:
        for article in fetch_general_news():
            art_id = article.get("id")
            if not art_id or art_id in seen_ids or art_id in new_items:
                continue
            if article.get("datetime", 0) < cutoff_ts:
                continue
            new_items[art_id] = {"ticker": "MAKRO", "article": article}
    except Exception as e:
        print(f"Chyba u MAKRO: {e}")

    items_list = list(new_items.values())
    if not items_list:
        print("Žádné nové zprávy.")
        return

    for i in range(0, len(items_list), BATCH_SIZE):
        batch = items_list[i : i + BATCH_SIZE]
        try:
            important_results = analyze_batch_with_gemini(batch)
            for res in important_results:
                art_id = res.get("id")
                if art_id in new_items:
                    item = new_items[art_id]
                    print(f"[ALERT] {item['ticker']}: {item['article']['headline']}")
                    send_discord_alert(item["ticker"], item["article"], res)
        except Exception as e:
            print(f"Chyba Gemini batch: {e}")

    seen_ids.update(new_items.keys())
    save_seen_ids(seen_ids)


if __name__ == "__main__":
    main()