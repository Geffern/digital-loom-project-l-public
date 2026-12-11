# Rerun the 30-case catalogue

Run this walkthrough from the repository root in Bash on Linux, macOS, or a WSL shell with Docker integration. It uses Docker Compose, Python 3.13 with uv, a standalone Ollama instance on loopback for the judge, and access to the selected assistant model. Use Compose 2.35.1 or a later version that supports the override tags in the checked-in files.

Start with the [evaluation evidence](../evidence/README.md). Record your Git revision, assistant and judge model IDs, and fixture configuration with the new run. Adjusted reference inputs, model versions, or fixture settings can change outcomes. See the [runner reference](../evals/README.md) for case selection, the timeout scenario, and interpretation limits.

## 1. Prepare an isolated fixture

Choose a fresh Compose project and a new credential export directory for each full run. The catalogue includes simulated writes and expects fresh state. Pick unused loopback ports for the API, sign-in portal, and database.

Create a private `.env.eval` with settings like these. Replace the database password placeholders with distinct random passwords and supply your own provider credential.

```dotenv
COMPOSE_PROJECT_NAME=project-l-eval-01
DOCKER_POSTGRES_PASSWORD=replace_with_admin_password
DOCKER_DB_PASSWORD=replace_with_app_password
DOCKER_API_PORT=22024
DOCKER_PORTAL_PORT=18501
EVAL_DB_PORT=25432
EVAL_FIXTURE_DIR=./output/eval-fixture-01
LLM_PROVIDER=openai
LLM_MODEL=gpt-6-luna
OPENAI_API_KEY=replace_with_your_own_key
LANGSMITH_TRACING=false
```

For the local Gemma configuration, set `LLM_PROVIDER=ollama`, `LLM_MODEL=gemma4:12b`, `OLLAMA_THINK=true`, and `DOCKER_OLLAMA_BASE_URL=http://host.docker.internal:11434`. Pull `gemma4:12b` in the host Ollama instance and confirm that the app container can reach its listener. See [local model setup](setup.md#2-select-the-assistant-model).

In the same shell, define the Compose command and start the standalone evaluation app. The hosted web and HTTPS overlays are for deployment. The evaluation runner uses the local LangGraph API and Streamlit sign-in portal.

```bash
chmod 600 .env.eval
eval_compose() {
  docker compose --env-file .env.eval -f compose.yaml \
    -f evals/compose.timeout.yaml -f evals/compose.local.yaml "$@"
}
eval_compose config --quiet
eval_compose up -d --build --wait app
eval_compose exec -T db sh -c \
  'PGPASSWORD="$PROJECT_L_DB_PASSWORD" exec psql -h 127.0.0.1 -U project_l -d project_l -v ON_ERROR_STOP=1' \
  < evals/fixtures.sql
curl --fail --show-error http://127.0.0.1:22024/ok
```

Confirm that `output/eval-fixture-01/demo-users.json` exists. Keep this generated sign-in file private. The timeout overlay registers the isolated recovery fixture used by the catalogue.

## 2. Run the suite

With the standalone Ollama service running, pull the judge used by the recorded runs. The runner requires an Ollama judge model distinct from the assistant model.

```bash
ollama pull qwen3.5:9b
uv sync --locked --python 3.13
export EVAL_API_URL=http://127.0.0.1:22024
export EVAL_JUDGE_BASE_URL=http://127.0.0.1:11434
export EVAL_DATABASE_URL=postgresql://project_l@127.0.0.1:25432/project_l
export LLM_MODEL=gpt-6-luna
read -rsp 'Evaluation application database password: ' PGPASSWORD
printf '\n'
export PGPASSWORD
uv run --locked --python 3.13 python -m evals.eval --all --confirm-synthetic-renewals \
  --users-file output/eval-fixture-01/demo-users.json \
  --judge-model qwen3.5:9b
unset PGPASSWORD
```

Use the same ports and model ID here as in `.env.eval`. Enter the evaluation stack's `DOCKER_DB_PASSWORD` at the prompt. Use `--case P-06` in place of `--all` for one successful renewal scenario on a fresh fixture. The confirmation option applies the catalogue's explicit decisions to synthetic drafts in this evaluation stack.

The runner writes the results workbook and execution traces to a timestamped directory under `output/evals/` and exits with code 1 if any case fails or cannot run. Preserve the output before you repeat the run with a fresh fixture.

```bash
eval_compose down
```
