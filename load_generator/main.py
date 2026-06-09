import asyncio
import aiohttp
import logging
import os
import random
import time
import argparse

# Set up logging
logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
log = logging.getLogger(__name__)

# Env Variable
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

# Define the load generator
class LoadGenerator:
    # create a load and send it to a target url. The logs show how many were sent and how many were executed ok
    def __init__(self, url: str) -> None:
        self.url = url
        self.total_sent = 0
        self.total_ok = 0

    async def _send(self, session: aiohttp.ClientSession, comment: str) -> dict:
        # Tries to send a request to be classified and returns the response (json or the error)
        try:
            async with session.post(
                self.url,
                json={"comment": comment},
                timeout=aiohttp.ClientTimeout(total=60),
            ) as resp:
                if resp.status == 200:
                    return await resp.json()
                log.warning("HTTP %d for: %s", resp.status, comment[:50])
                return {}
        except Exception as exc:
            log.error("Request failed: %s", exc)
            return {}

    async def run_steady(self, rps: float, duration: int) -> None:
        # Send the requests at a steady rate for a specific duration
        interval = 1.0 / rps
        end_time = time.time() + duration
        log.info("Steady load: %.1f req/s for %ds → %s", rps, duration, self.url)

        async with aiohttp.ClientSession() as session:
            while time.time() < end_time:
                comment = random.choice(SAMPLE_COMMENTS)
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

    async def run_burst(self, burst_size: int, bursts: int, pause: float) -> None:
        # Send several requests at the same time -> bursts
        log.info("Burst load: %d bursts × %d requests, pause=%.1fs → %s", bursts, burst_size, pause, self.url)

        async with aiohttp.ClientSession() as session:
            for i in range(bursts):
                batch = random.choices(SAMPLE_COMMENTS, k=burst_size)
                log.info("Burst %d/%d: %d concurrent requests", i + 1, bursts, len(batch))
                results = await asyncio.gather(*[self._send(session, c) for c in batch])
                ok = sum(1 for r in results if r)
                self.total_sent += len(batch)
                self.total_ok += ok
                log.info("  → %d/%d succeeded", ok, len(batch))
                await asyncio.sleep(pause)

        log.info("Done. sent=%d ok=%d failed=%d", self.total_sent, self.total_ok, self.total_sent - self.total_ok)


if __name__ == "__main__":
    # define command line arguments 
    parser = argparse.ArgumentParser(description="Load generator for comment classifier")
    parser.add_argument("--url", default="http://localhost:8080/classify")
    parser.add_argument("--mode", choices=["steady", "burst"], default="steady")
    parser.add_argument("--rps", type=float, default=2.0)
    parser.add_argument("--duration", type=int, default=60)
    parser.add_argument("--burst-size", type=int, default=8)
    parser.add_argument("--bursts", type=int, default=10)
    parser.add_argument("--pause", type=float, default=2.0)
    args = parser.parse_args()

    gen = LoadGenerator(url=args.url)

    if args.mode == "steady":
        asyncio.run(gen.run_steady(rps=args.rps, duration=args.duration))
    else:
        asyncio.run(gen.run_burst(burst_size=args.burst_size, bursts=args.bursts, pause=args.pause))