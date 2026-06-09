import asyncio
import logging
import os
import time
from concurrent.futures import ThreadPoolExecutor
from contextlib import asynccontextmanager
from dataclasses import dataclass, field

from fastapi import FastAPI, HTTPException
from prometheus_client import Counter, Gauge, Histogram, make_asgi_app
from pydantic import BaseModel
from transformers import pipeline as hf_pipeline

log = logging.getLogger(__name__)

# Env Variables
BATCH_WINDOW_MS = int(os.getenv("BATCH_WINDOW_MS", "200"))
MAX_BATCH_SIZE  = int(os.getenv("MAX_BATCH_SIZE",  "8"))
MAX_QUEUE_SIZE  = int(os.getenv("MAX_QUEUE_SIZE",  "128"))
HF_MODEL        = os.getenv("HF_MODEL", "facebook/bart-large-mnli")

LABELS = [
    "sachliche Kritik",
    "Zustimmung",
    "Sarkasmus oder Ironie",
    "Off-Topic-Kommentar",
    "Empörung oder Rant",
    "Desinformation oder Verschwörung",
]

# Metrics
comments_total     = Counter("comments_classified_total", "Classified comments")
batches_total      = Counter("batches_processed_total", "Processed batches")
batch_size_hist    = Histogram("batch_size", "Batch size", buckets=list(range(1, MAX_BATCH_SIZE + 2)))
inference_duration = Histogram("batch_inference_duration_seconds", "Inference duration", buckets=[.1,.5,1,2,5,10,30])
wait_time          = Histogram("batch_wait_time_seconds", "Queue wait time", buckets=[.01,.05,.1,.2,.5,1,2])
queue_size         = Gauge("microbatch_queue_size", "Queue depth")
by_label           = Counter("comments_classified_by_label_total", "Comments per label", ["label"])


@dataclass
class BatchItem:
    comment:      str
    future:       asyncio.Future
    enqueue_time: float = field(default_factory=time.monotonic)


_executor: ThreadPoolExecutor | None = None
_classifier = None

def _run_inference(comments: list[str]) -> list[dict]:
    # Send comments to the zero-shot pipeline
    results = _classifier(comments, candidate_labels=LABELS, truncation=True)
    if isinstance(results, dict):
        results = [results]
    # return the result, with the most fitting label
    return [{"label": r["labels"][0], "score": float(r["scores"][0])} for r in results]


async def _call_inference(comments: list[str]) -> list[dict]:
    # Start the timer
    t0 = time.monotonic()
    # Get the event loop
    loop = asyncio.get_running_loop()
    # Submit to executor
    results = await loop.run_in_executor(_executor, _run_inference, comments)
    # Measure how long the inference took
    inference_duration.observe(time.monotonic() - t0)
    return results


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
                batch_size_hist.observe(len(batch))
                results = await _call_inference([i.comment for i in batch])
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

@asynccontextmanager
async def lifespan(app: FastAPI):
    global _executor, _classifier
    log.info("loading model %s …", HF_MODEL)
    # Download the model
    _classifier = hf_pipeline("zero-shot-classification", model=HF_MODEL)
    # Define the thread pool that will execute the inference
    _executor = ThreadPoolExecutor(max_workers=1)
    # Start the microbatching service
    batcher.start()
    log.info("ready  model=%s", HF_MODEL)
    yield
    if batcher._worker:
        batcher._worker.cancel()
    _executor.shutdown(wait=False)


app = FastAPI(lifespan=lifespan)
app.mount("/metrics", make_asgi_app())

# Define the classes for the in- and output
class CommentIn(BaseModel):
    comment: str

class CommentOut(BaseModel):
    comment: str
    label:   str
    score:   float


@app.post("/classify", response_model=CommentOut)
async def classify(req: CommentIn):
    try:
        # Send the input (comment) to the batcher, to retrieve a label
        result = await batcher.submit(req.comment)
    except Exception as exc:
        raise HTTPException(502, detail=str(exc))
    # return the result
    return CommentOut(comment=req.comment, **result)

@app.get("/health")
async def health():
    return {"status": "ok", "queue_size": batcher.queue.qsize()}