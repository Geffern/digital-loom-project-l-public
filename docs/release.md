# Release provenance

The public capstone handoff `v0.1.0-demo.1` starts from the December 8, 2026 hosted source revision `28dcc5b3eab4d12843d12d948df48c11f9b3913e`. That revision includes the hosted OpenAI model integration from `32ac36b`. The public repository starts with a curated release snapshot.

The assistant runtime, tools, browser app, database schema, Docker definitions, and dependency lockfile come from that revision. The public release adds setup and evaluation instructions, resets the 30-case catalogue for a fresh run, and includes structured historical evidence. The catalogue substitutes an invalid synthetic identifier in its privacy case and leaves the result cells blank for the runner to fill.

The bundled agency reference summaries are public-release inputs. [Reference inputs](reference-inputs.md) identifies the official sources and gives checksums for the original evaluated files. Changing reference inputs or model configuration can affect generated answers. The [recorded results](../evidence/README.md) describe the original evaluation runs.

The hosted evaluation used the model setting `gpt-6-luna`. The local evaluation used `gemma4:12b` through Ollama. Deployment with the hosted model requires access through the operator’s own provider account. [Local setup](setup.md) covers both configurations.

## Public snapshot checks

The clean Docker verification passed 156 application tests and all five evaluation-harness tests. One opt-in live-model test was skipped. The browser preview passed startup, guest session creation, synthetic sign-in, and sign-in recovery after reload. The HTTPS Compose configuration passed validation. The complete 30-case results in this repository come from the original evaluation runs.
