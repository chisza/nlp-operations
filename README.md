# NLP Operations Project


## Configuration

Copy `.env.example` to `.env` and fill in the required values before starting the services.

| Variable | Required | Default | Description |
| --- | --- | --- | --- |
| `OPENAI_API_BASE` | Yes | `https://api.openai.com/v1` | Base URL of the OpenAI-compatible API endpoint |
| `OPENAI_API_KEY` | Yes | — | API key used by both the classifier and the load generator |
| `OPENAI_MODEL` | No | `gpt-4o-mini` | Model used for classification and comment generation |
| `BATCH_WINDOW_MS` | No | `200` | How long (ms) the classifier waits to collect requests into a batch before sending them to the API |
| `MAX_BATCH_SIZE` | No | `8` | Maximum number of comments per API batch call |
| `MAX_QUEUE_SIZE` | No | `128` | Maximum number of requests that can queue up before backpressure is applied |
| `N_COMMENTS` | No | `30` | Number of synthetic comments the load generator generates via the API at startup |

## Instructions
1. Create a `.env` file in the `root` directory based on the example provided.
    This file will be mapped during the creation of the services. There is no need to 
    modify the `docker-compose` file.
2. Start the application with `docker compose up`. Use `docker compose up --build` to build the containers when starting 
    first time.
3. To use the automatically generated comments, use `docker compose --profile loadtest up`. Attach `--build` to initially 
    build the necessary container images.
4. To run a burst load test and stress the batching queue, run:
    ```bash
    docker compose --profile loadtest run --rm load-generator \
      python main.py \
        --url http://classifier-service:8080/classify \
        --mode burst \
        --burst-size 8 \
        --bursts 20 \
        --pause 2
    ```
   This fires `--burst-size 8` requests all at once, waits `--pause 2` seconds, then repeats for
   `--bursts 20` rounds. Because `MAX_BATCH_SIZE` is also 8 in `.env.example`, each burst maps to exactly one API
   batch call — making it easy to observe latency and queue depth spikes in the dashboard.
   Increase `--burst-size` beyond `MAX_BATCH_SIZE` to force multiple back-to-back batches per burst.
   It will take some time until `Queue-Grösse` shows values.
5. To access the monitoring dashboard, go to `http://localhost:3000` (login: `admin` / `admin`)


## Explanations

The directories `classifier` and `load_generator` contain each a `main.py` with the code, `Dockerfile` to build the docker container
and `requirements.txt`, which specifies the necessary dependencies for that part.

The directories `prometheus` and `grafana` contain the necessary files to allow the monitoring of the application with 
a dashboard.

### Directories

- `classifier`: Contains the code for the classification of comments. 
    The classifier accepts comments in the following format `{"comment": "<comment">}` and will return `{"comment": 
    "<comment>", "label": "<label>", "score": <score>}`
  - You can use the following command to test the classifier alone directly in the command line:
    ```bash
    curl -X POST http://localhost:8080/classify \
    -H "Content-Type: application/json" \
    -d '{"comment": "Das ist ein toller Artikel!"}'
    ```
- `load_generator`: Contains the code for the automatic generation of comments, that will be 
    classified by the `classifier`, based on example comments given to the model. If the generation fails or no API key 
    has been provided, the sample comments will be used.