# Imports
import asyncio
import json
import logging
import os
import re
import time
from contextlib import asynccontextmanager
from dataclasses import dataclass, field

import httpx
from fastapi import FastAPI, HTTPException
from prometheus_client import Counter, Gauge, Histogram, make_asgi_app
from pydantic import BaseModel

log = logging.getLogger(__name__)

# Env Variables
OPENAI_API_BASE = os.getenv("OPENAI_API_BASE", "https://api.openai.com/v1")
OPENAI_API_KEY  = os.getenv("OPENAI_API_KEY", "")
OPENAI_MODEL    = os.getenv("OPENAI_MODEL",   "gpt-4o-mini")
BATCH_WINDOW_MS = int(os.getenv("BATCH_WINDOW_MS", "200"))
MAX_BATCH_SIZE  = int(os.getenv("MAX_BATCH_SIZE",  "8"))
MAX_QUEUE_SIZE  = int(os.getenv("MAX_QUEUE_SIZE",  "128"))

LABELS = [
    "sachliche Kritik",
    "Zustimmung",
    "Sarkasmus oder Ironie",
    "Off-Topic-Kommentar",
    "Empörung oder Rant",
    "Desinformation oder Verschwörung",
]

SYSTEM_PROMPT = (
    "Du klassifizierst Kommentare einer deutschen Online-Zeitung. "
    "Eingabe: JSON-Array von Strings. "
    f"Erlaubte Kategorien: {json.dumps(LABELS, ensure_ascii=False)}. "
    "Ausgabe: JSON-Array mit {\"label\": \"...\", \"score\": 0.0–1.0} pro Kommentar. "
    "Kein Markdown, kein Text außerhalb des Arrays. Reihenfolge beibehalten."
)

# Metrics
comments_total = Counter("comments_classified_total", "Classified comments")
batches_total = Counter("batches_processed_total", "Processed batches")
batch_size = Histogram("batch_size", "Batch size", buckets=list(range(1, MAX_BATCH_SIZE + 2)))
inference_duration  = Histogram("batch_inference_duration_seconds","API call duration",  buckets=[.1,.5,1,2,5,10,30])
wait_time = Histogram("batch_wait_time_seconds", "Queue wait time", buckets=[.01,.05,.1,.2,.5,1,2])
queue_size = Gauge("microbatch_queue_size", "Queue depth")
by_label = Counter("comments_classified_by_label_total","Comments per label", ["label"])

# Microbatcher
@dataclass
class BatchItem:
    comment:      str
    future:       asyncio.Future
    enqueue_time: float = field(default_factory=time.monotonic)


class MicroBatcher:
    def __init__(self) -> None:
        self.queue: asyncio.Queue[BatchItem] = asyncio.Queue(maxsize=MAX_QUEUE_SIZE)
        self._worker: asyncio.Task | None = None

    def start(self) -> None:
        if self._worker is None:
            self._worker = asyncio.create_task(self._run())

    async def submit(self, comment: str) -> dict:
        fut = asyncio.get_running_loop().create_future()
        await self.queue.put(BatchItem(comment=comment, future=fut))
        queue_size.set(self.queue.qsize())
        return await fut

    async def _collect(self, first: BatchItem) -> list[BatchItem]:
        batch = [first]
        deadline = asyncio.get_running_loop().time() + BATCH_WINDOW_MS / 1000
        while len(batch) < MAX_BATCH_SIZE:
            timeout = deadline - asyncio.get_running_loop().time()
            if timeout <= 0:
                break
            try:
                batch.append(await asyncio.wait_for(self.queue.get(), timeout=timeout))
            except asyncio.TimeoutError:
                break
        return batch

    async def _run(self) -> None:
        while True:
            first = await self.queue.get()
            batch = await self._collect(first)
            queue_size.set(self.queue.qsize())
            try:
                batch_size.observe(len(batch))
                results = await _call_api([i.comment for i in batch])
                batches_total.inc()
                comments_total.inc(len(batch))
                for item, result in zip(batch, results):
                    wait_time.observe(time.monotonic() - item.enqueue_time)
                    by_label.labels(label=result["label"]).inc()
                    if not item.future.done():
                        item.future.set_result(result)
            except Exception as exc:
                log.error("batch failed: %s", exc)
                for item in batch:
                    if not item.future.done():
                        item.future.set_exception(exc)


batcher = MicroBatcher()

# API
http: httpx.AsyncClient | None = None

async def _call_api(comments: list[str]) -> list[dict]:
    t0 = time.monotonic()
    resp = await http.post(
        f"{OPENAI_API_BASE}/chat/completions",
        headers={"Authorization": f"Bearer {OPENAI_API_KEY}"},
        json={
            "model": OPENAI_MODEL,
            "messages": [
                {"role": "system", "content": SYSTEM_PROMPT},
                {"role": "user",   "content": json.dumps(comments, ensure_ascii=False)},
            ],
            "temperature": 0,
        },
        timeout=30.0,
    )
    resp.raise_for_status()
    inference_duration.observe(time.monotonic() - t0)

    choice  = resp.json()["choices"][0]
    raw     = choice["message"]["content"] or ""
    log.debug("finish_reason=%s raw=%r", choice.get("finish_reason"), raw[:200])
    if not raw:
        raise ValueError(f"empty response from API (finish_reason={choice.get('finish_reason')})")
    results = json.loads(raw[raw.index("["):raw.rindex("]") + 1])
    while len(results) < len(comments):
        results.append({"label": LABELS[0], "score": 0.0})
    return results[:len(comments)]


# App
@asynccontextmanager
async def lifespan(app: FastAPI):
    global http
    if not OPENAI_API_KEY:
        raise RuntimeError("OPENAI_API_KEY not set")
    http = httpx.AsyncClient()
    batcher.start()
    log.info("ready  model=%s  base=%s", OPENAI_MODEL, OPENAI_API_BASE)
    yield
    if batcher._worker:
        batcher._worker.cancel()
    await http.aclose()


app = FastAPI(lifespan=lifespan)
app.mount("/metrics", make_asgi_app())


class CommentIn(BaseModel):
    comment: str

class CommentOut(BaseModel):
    comment: str
    label:   str
    score:   float


@app.post("/classify", response_model=CommentOut)
async def classify(req: CommentIn):
    try:
        result = await batcher.submit(req.comment)
    except Exception as exc:
        raise HTTPException(502, detail=str(exc))
    return CommentOut(comment=req.comment, **result)

@app.get("/health")
async def health():
    return {"status": "ok", "queue_size": batcher.queue.qsize()}
