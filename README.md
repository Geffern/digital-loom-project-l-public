# https://projectl-demo.loomprojectl.com/

# Digital Loom Project L

Project L is a capstone prototype for navigating Massachusetts public services. The browser demo routes questions to six agency specialists. Residents can try public guidance as guests or use a synthetic account to check a mock driver's license and approve a simulated renewal.

The demo uses synthetic records and simulated payments. Use only synthetic information when trying it.

## Run the demo

| I want to | Start here |
| --- | --- |
| Run the browser demo on my computer | [Local setup](docs/setup.md) |
| Deploy a partner or Purdue pilot over HTTPS | [Deployment guide](docs/deployment.md) |
| Understand the request, sign-in, and renewal flows | [Architecture](docs/architecture.md) |
| Review the test catalogue, results, execution traces, and ablation outputs | [Evaluation evidence](evidence/README.md) |
| Rerun the full catalogue against an isolated synthetic fixture | [Evaluation setup](docs/evaluation.md) |

## Repeat a release

Start from release tag `v0.1.0-demo.1`. The application and deployment configuration come from the evaluated hosted source revision `28dcc5b`. The Docker build uses a dependency lockfile and pinned base images. Record the assistant model, judge model, and fixture configuration with any new results. The public release supplies agency prompts and original reference summaries with links to official sources. [Release provenance](docs/release.md) · [Reference inputs](docs/reference-inputs.md)

The browser uses a Python web app backed by a private LangGraph service and a PostgreSQL database. Docker Compose runs those services together. The HTTPS deployment adds Caddy as the public reverse proxy.
