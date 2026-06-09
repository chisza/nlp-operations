# NLP Operations – Comment Classifier

An NLP inference service for the fictional online newspaper **30Sekunden** that automatically classifies comments using a zero-shot classification pipeline.

---

## Starting the stack

```bash
# Start all services (add --build on first run)
docker compose up --build

# Also start the load generator
docker compose --profile loadtest up --build

# Burst load test (makes queue and batching clearly visible in Grafana)
docker compose --profile loadtest run --rm load-generator \
  python main.py \
    --url http://classifier-service:8080/classify \
    --mode burst \
    --burst-size 8 \
    --bursts 20 \
    --pause 2
```

> **First start**: The model `facebook/bart-large-mnli` (~1.6 GB) is downloaded automatically and stored in the `model_cache` Docker volume. This can take several minutes. Subsequent starts load from cache (~30–60 s).

## Testing

```bash
curl -X POST http://localhost:8080/classify \
  -H "Content-Type: application/json" \
  -d '{"comment": "Das ist ein toller Artikel!"}'
```

Response:
```json
{
  "comment": "Das ist ein toller Artikel!",
  "label": "Zustimmung",
  "score": 0.91
}
```

| Endpoint | Description |
|---|---|
| `POST http://localhost:8080/classify` | Classify a comment |
| `GET  http://localhost:8080/health` | Health check |
| `GET  http://localhost:8080/metrics` | Prometheus metrics |
| `http://localhost:9090` | Prometheus UI |
| `http://localhost:3000` | Grafana dashboard (admin / admin) |

---

## Configuration

| Variable | Default | Description |
|---|---|---|
| `HF_MODEL` | `facebook/bart-large-mnli` | Hugging Face model used for zero-shot classification |
| `BATCH_WINDOW_MS` | `200` | How long (ms) the batcher waits to collect requests before processing |
| `MAX_BATCH_SIZE` | `8` | Maximum number of comments per batch |
| `MAX_QUEUE_SIZE` | `128` | Maximum queue depth before backpressure is applied |

---

## Project structure

```
classifier/          Classifier service (FastAPI + HuggingFace)
load_generator/      Load generator using sample comments
prometheus/          Prometheus scrape configuration
grafana/             Grafana provisioning (datasource + dashboard)
docker-compose.yml
```

---

## How microbatching works

Incoming requests are not classified immediately one by one. Instead they are collected internally and passed to the model together. This reduces per-inference overhead significantly, since the model processes multiple texts in a single forward pass.

**Implementation** (`classifier/main.py`):

1. Each `POST /classify` request places a `BatchItem` into an `asyncio.Queue` and suspends, waiting on a `Future`.
2. A background worker loop picks up the first item from the queue.
3. It then collects additional items until one of two conditions is met:
   - The **time window** (`BATCH_WINDOW_MS`, default 200 ms) expires.
   - The **maximum batch size** (`MAX_BATCH_SIZE`, default 8) is reached.
4. The collected batch is passed together to the HuggingFace pipeline.
5. Results are distributed back to each waiting `Future` — every suspended request receives its individual result.

Since the HuggingFace pipeline is synchronous and CPU-bound, it runs inside a `ThreadPoolExecutor(max_workers=1)`. This keeps the asyncio event loop free while inference runs on a thread, and `max_workers=1` intentionally serialises inference calls (running two BART passes in parallel on the same CPU would be slower, not faster).

---

## Prometheus metrics

| Metric | Type | Meaning |
|---|---|---|
| `comments_classified_total` | Counter | Total comments classified since startup. Use `rate(...[1m])` to get comments per second. |
| `batches_processed_total` | Counter | Total microbatches processed. Compared to `comments_classified_total` it shows the average effective batch size. |
| `batch_size` | Histogram | Distribution of batch sizes. Shows whether the time window or the max-size limit is the more frequent trigger. |
| `batch_inference_duration_seconds` | Histogram | Time from handing the batch to the model until results are returned. Depends on model size and batch length. |
| `batch_wait_time_seconds` | Histogram | Time from a comment entering the queue until its classification is complete. Includes both the window wait and inference time. |
| `microbatch_queue_size` | Gauge | Current queue depth. Rises under high load — approaching `MAX_QUEUE_SIZE` means backpressure is active. |
| `comments_classified_by_label_total{label}` | Counter | Classification count per label. Use `sum by (label) (rate(...[5m]))` to observe the distribution of comment categories over time. |