# Deploy the hosted demo over HTTPS

Start with tag `v0.1.0-demo.1`. Use a Linux host with Docker Engine and the Compose plugin, a DNS name you control, and an assistant model provider you can access. The overlays were tested with Compose 2.35.1. Keep the same Compose project name across upgrades so the stack reuses its named volumes.

## 1. Verify the build in a private preview

Follow [local setup](setup.md) with a disposable fixture. Check guest guidance, synthetic sign-in, draft review, approval, and receipt recovery after reload. Use the [evaluation setup](evaluation.md) to run the catalogue with an isolated database.

## 2. Configure the host

- Point the demo hostname's DNS record at the host. Allow inbound TCP 80 and 443 for Caddy. Reserve those ports for this stack.
- Create a host-local `.env` from `.env.example`. Set unique values for `DOCKER_POSTGRES_PASSWORD`, `DOCKER_DB_PASSWORD`, and `WEB_SESSION_SECRET`. Set `WEB_ORIGIN` to your public origin such as `https://demo.example.org`. Use the scheme and hostname without a path.
- For the evaluated hosted configuration, set `LLM_PROVIDER=openai`, `LLM_MODEL=gpt-6-luna`, your own `OPENAI_API_KEY`, and `LANGSMITH_TRACING=false`. Choose a provider and model you can access. Record any substitutions with the results.
- Set a strong `WEB_INVITE_CODE` if the demo should be limited to an invited audience. An empty value allows guest access. Keep the configuration file owner-readable with `chmod 600 .env`.

## 3. Start the HTTPS stack

Run these commands from the release checkout. Substitute your actual origin for the example in the health check.

```sh
docker compose -f compose.yaml -f compose.web.yaml -f compose.https.yaml config --quiet
docker compose -f compose.yaml -f compose.web.yaml -f compose.https.yaml up -d --build --wait proxy
docker compose -f compose.yaml -f compose.web.yaml -f compose.https.yaml ps
curl --fail --show-error https://demo.example.org/healthz
```

Caddy accepts public requests, obtains the TLS certificate, and forwards traffic to the web app. The web app handles sign-in and sends chat requests through a private HTTP API to LangGraph. PostgreSQL and LangGraph have no published ports in the HTTPS configuration. The health check confirms HTTP availability. Repeat the browser walkthrough on the deployed site to check model calls and the renewal flow.

## 4. Preserve state when updating

Keep and back up the PostgreSQL, LangGraph, and Caddy volumes before an upgrade. PostgreSQL holds synthetic accounts and license records, drafts, approvals, receipts, and audit events. LangGraph keeps conversation checkpoints in its own volume. Caddy uses its volumes for certificate and proxy state.

Rebuild or restart with the same Compose project and overlays. A routine `down` preserves volumes. The `--volumes` option removes them and deletes their state. Keep provider keys, the web session secret, the invite code, and generated demo credentials out of repository files.
