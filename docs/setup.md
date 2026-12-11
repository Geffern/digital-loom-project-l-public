# Run the browser demo locally

Use tag `v0.1.0-demo.1` and open a terminal in the checkout directory containing `compose.yaml`. Install Docker Desktop with Linux containers, or Docker Engine with the Compose plugin. The overlays were tested with Compose 2.35.1. Start Docker, then confirm that the engine responds.

```sh
docker version
docker compose version
```

## 1. Configure the database and browser

Create `.env` from `.env.example` on a fresh checkout. Keep an existing `.env` if you already have a configuration for this stack.

```powershell
if (-not (Test-Path .env)) { Copy-Item .env.example .env }
```

```sh
test -f .env || cp .env.example .env
```

Edit these values in `.env`:

| Setting | Value |
| --- | --- |
| `DOCKER_POSTGRES_PASSWORD` | A unique random password for the database administrator. |
| `DOCKER_DB_PASSWORD` | A different random password for the application database role. |
| `WEB_ORIGIN` | `http://127.0.0.1:8080`. If you set `WEB_PORT`, match it here. |
| `WEB_SESSION_SECRET` | A unique random value of at least 32 characters. |
| `LANGSMITH_TRACING` | `false` for an independent run without external tracing. |

Keep `.env` private. Docker also writes a local synthetic account export under `output/`. The browser can provision a fresh synthetic resident through **Start a demo session**.

## 2. Select the assistant model

To match the hosted evaluation's assistant settings, use `LLM_PROVIDER=openai` and `LLM_MODEL=gpt-6-luna`. Supply your own `OPENAI_API_KEY` with access to that model. Record any model substitution with your results.

The local Gemma run used `LLM_PROVIDER=ollama`, `LLM_MODEL=gemma4:12b`, and `OLLAMA_THINK=true`. With Ollama running on the host, pull the model there and set `DOCKER_OLLAMA_BASE_URL=http://host.docker.internal:11434`. On native Linux, make the Ollama listener reachable from the Docker bridge and restrict that listener to your local network. The Compose preview targets the web service and its prerequisites, so this path uses your host's Ollama instance.

## 3. Start and check the preview

```sh
docker compose -f compose.yaml -f compose.web.yaml config --quiet
docker compose -f compose.yaml -f compose.web.yaml up -d --build --wait web
```

Open the [browser demo](http://127.0.0.1:8080) using the same origin you configured. Ask a guest question such as “Where do I apply for SNAP in Massachusetts?” Then choose **Start a demo session**, ask for your license status, and request a simulated renewal. Review the exact draft before selecting **Approve renewal**. Check that the simulated receipt is still visible after reload.

Inspect startup problems with:

```sh
docker compose -f compose.yaml -f compose.web.yaml logs --tail 100 db-init app web
```

When finished, stop the preview. Compose retains the named database and LangGraph state volumes.

```sh
docker compose -f compose.yaml -f compose.web.yaml down
```

## Run tests

The container test service runs the application test suite against a development test database. The catalogue uses a separate isolated stack with its own synthetic fixture, evaluation database, and Ollama judge. Follow the [evaluation setup](evaluation.md) to reproduce that run. See the [published evidence](../evidence/README.md) for the catalogue, results, and traces.

```sh
docker compose --profile test run --rm --build test
```
