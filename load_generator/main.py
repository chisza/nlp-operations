# Imports
import asyncio
import aiohttp
import json
import logging
import os
import random
import re
import time
import argparse

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
log = logging.getLogger(__name__)

# Env Variables
OPENAI_API_BASE = os.getenv("OPENAI_API_BASE", "https://api.openai.com/v1")
OPENAI_API_KEY  = os.getenv("OPENAI_API_KEY", "")
OPENAI_MODEL    = os.getenv("OPENAI_MODEL", "gpt-4o-mini")
N_COMMENTS      = int(os.getenv("N_COMMENTS", "30"))

CATEGORIES = [
    "sachliche Kritik",
    "Zustimmung",
    "Sarkasmus oder Ironie",
    "Off-Topic-Kommentar",
    "Empörung oder Rant",
    "Desinformation oder Verschwörung",
]

SAMPLE_COMMENTS = [
    # Sachliche Kritik
    "Der Artikel erwähnt nicht, dass die Studie nur 50 Probanden hatte.",
    "Ich vermisse hier eine Quellenangabe für diese Behauptung.",
    "Die Analyse ist einseitig – die Gegenperspektive fehlt völlig.",
    "Interessanter Bericht, aber die Zahlen aus 2019 sind nicht mehr aktuell.",
    # Zustimmung
    "Endlich mal ein Artikel, der das Problem klar benennt!",
    "Danke für diesen ausgewogenen Bericht. Genau so sollte Journalismus sein.",
    "Dem kann ich nur zustimmen. Das sehe ich genauso.",
    "Sehr guter Punkt – das habe ich auch schon lange beobachtet.",
    # Sarkasmus oder Ironie
    "Ja klar, und als nächstes landen wir auf dem Mars bis nächsten Dienstag.",
    "Oh wow, dass Politiker lügen – wer hätte das gedacht?",
    "Super Idee! Und warum machen wir das nicht schon seit 30 Jahren? Ach ja...",
    "Natürlich ist das die Lösung für alle Probleme. Perfekt.",
    # Off-Topic-Kommentar
    "Hat jemand das Rezept für Omas Apfelkuchen? Frage für einen Freund.",
    "Ich habe gerade meinen neuen Fernseher bekommen, der ist super!",
    "Apropos Nachrichten: Hat jemand die Champions League gestern gesehen?",
    "Völlig anderes Thema, aber kennt jemand gute Hotels in Lissabon?",
    # Empörung oder Rant
    "Das ist eine absolute Frechheit! Die Regierung versagt auf ganzer Linie!!!",
    "Ich habe den Artikel nicht gelesen, aber ich bin trotzdem dagegen.",
    "WANN hört das endlich auf?! Ich bin es so leid!!! #WakeUp",
    "Typisch wieder! Diese korrupten Politiker machen was sie wollen!",
    # Desinformation oder Verschwörung
    "Das sagen die Medien – in Wirklichkeit ist alles ganz anders geplant.",
    "Bill Gates steckt dahinter, das ist doch offensichtlich.",
    "Die 5G-Masten sind kein Zufall, informiert euch mal selbst!",
    "Das ist Ablenkung vom echten Skandal, den niemand berichten darf.",
]


async def generate_comments(session: aiohttp.ClientSession, n: int) -> list[str]:
    log.info("Generating %d comments via OpenAI API", n)
    prompt = (
        f"Generiere {n} realistische Kommentare einer deutschen Online-Zeitung. "
        f"Verteile sie gleichmäßig auf diese Kategorien: {json.dumps(CATEGORIES, ensure_ascii=False)}. "
        "Ausgabe: nur ein JSON-Array von Strings. Kein Markdown, kein Text außerhalb des Arrays."
    )
    async with session.post(
        f"{OPENAI_API_BASE}/chat/completions",
        headers={"Authorization": f"Bearer {OPENAI_API_KEY}"},
        json={
            "model": OPENAI_MODEL,
            "messages": [{"role": "user", "content": prompt}],
            "temperature": 1.0,
        },
        timeout=aiohttp.ClientTimeout(total=60),
    ) as resp:
        resp.raise_for_status()
        data = await resp.json()
        choice = data["choices"][0]
        finish_reason = choice.get("finish_reason")
        raw = choice["message"]["content"]
        log.info("finish_reason=%s raw_preview=%r", finish_reason, raw[:200] if raw else raw)
        if not raw:
            raise ValueError(f"empty content from API (finish_reason={finish_reason})")
        comments = json.loads(raw[raw.index("["):raw.rindex("]") + 1])
        log.info("Generated %d comments via API", len(comments))
        return comments


async def get_comments(session: aiohttp.ClientSession, n: int) -> list[str]:
    if not OPENAI_API_KEY:
        log.warning("OPENAI_API_KEY not set, using sample comments")
        return SAMPLE_COMMENTS
    try:
        return await generate_comments(session, n)
    except Exception as exc:
        log.warning("Comment generation failed (%s), falling back to sample comments", exc)
        return SAMPLE_COMMENTS


# Load Generator
class LoadGenerator:
    def __init__(self, url: str) -> None:
        self.url = url
        self.total_sent = 0
        self.total_ok = 0

    async def _send(self, session: aiohttp.ClientSession, comment: str) -> dict:
        try:
            async with session.post(
                    self.url,
                    json={"comment": comment},
                    timeout=aiohttp.ClientTimeout(total=30),
            ) as resp:
                if resp.status == 200:
                    return await resp.json()
                log.warning("HTTP %d for: %s", resp.status, comment[:50])
                return {}
        except Exception as exc:
            log.error("Request failed: %s", exc)
            return {}

    async def run_steady(self, rps: float, duration: int, n_comments: int) -> None:
        interval = 1.0 / rps
        end_time = time.time() + duration
        log.info("Steady load: %.1f req/s for %ds → %s", rps, duration, self.url)

        async with aiohttp.ClientSession() as session:
            comments = await get_comments(session, n_comments)
            while time.time() < end_time:
                comment = random.choice(comments)
                t0 = time.time()
                result = await self._send(session, comment)
                self.total_sent += 1
                if result:
                    self.total_ok += 1
                    log.info("✓ [%s %.2f] %s", result.get("label", "?"), result.get("score", 0), comment[:60])
                sleep = interval - (time.time() - t0)
                if sleep > 0:
                    await asyncio.sleep(sleep)

        log.info("Done. sent=%d ok=%d failed=%d", self.total_sent, self.total_ok, self.total_sent - self.total_ok)

    async def run_burst(self, burst_size: int, bursts: int, pause: float, n_comments: int) -> None:
        log.info("Burst load: %d bursts × %d requests, pause=%.1fs → %s", bursts, burst_size, pause, self.url)

        async with aiohttp.ClientSession() as session:
            comments = await get_comments(session, n_comments)
            for i in range(bursts):
                batch = random.choices(comments, k=burst_size)
                log.info("Burst %d/%d: %d concurrent requests", i + 1, bursts, len(batch))
                results = await asyncio.gather(*[self._send(session, c) for c in batch])
                ok = sum(1 for r in results if r)
                self.total_sent += len(batch)
                self.total_ok += ok
                log.info("  → %d/%d succeeded", ok, len(batch))
                await asyncio.sleep(pause)

        log.info("Done. sent=%d ok=%d failed=%d", self.total_sent, self.total_ok, self.total_sent - self.total_ok)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="Load generator for comment classifier")
    parser.add_argument("--url", default="http://localhost:8080/classify")
    parser.add_argument("--mode", choices=["steady", "burst"], default="steady")
    parser.add_argument("--rps", type=float, default=2.0)
    parser.add_argument("--duration", type=int, default=60)
    parser.add_argument("--burst-size", type=int, default=8)
    parser.add_argument("--bursts", type=int, default=10)
    parser.add_argument("--pause", type=float, default=2.0)
    parser.add_argument("--n-comments", type=int, default=N_COMMENTS,
                        help="Number of comments to generate via API before the run")
    args = parser.parse_args()

    gen = LoadGenerator(url=args.url)

    if args.mode == "steady":
        asyncio.run(gen.run_steady(rps=args.rps, duration=args.duration, n_comments=args.n_comments))
    else:
        asyncio.run(gen.run_burst(burst_size=args.burst_size, bursts=args.bursts,
                                  pause=args.pause, n_comments=args.n_comments))