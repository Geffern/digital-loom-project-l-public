# Evaluation evidence

## Recorded catalogue runs

[Run summary](run-summary.csv) and [case results](case-results.csv) report the recorded verdicts from three runs of the [30-scenario catalogue](../evals/Test.xlsx) on December 8, 2026. The tests focused on Massachusetts Registry of Motor Vehicles (RMV) guidance, renewal, and governance behavior using synthetic data. The release uses the hosted source revision `28dcc5b`, which includes the OpenAI integration from `32ac36b`.

| Run | Tester model | Recorded passes |
| --- | --- | ---: |
| Initial local run | Gemma 4 12B | 29/30 |
| Final local run | Gemma 4 12B | 30/30 |
| Hosted-build evaluation | GPT-6 Luna | 30/30 |

The judge model was `qwen3.5:9b` in each run. The initial local run failed NT-12, a fixture that simulates a lost response after an RMV renewal is recorded. The final local and hosted-build evaluations passed that case. The hosted-build evaluation used separate synthetic fixtures and is distinct from the browser deployment walkthrough. The historical harness outputs do not embed source revisions for the individual runs. Models, builds, and infrastructure vary across the local and hosted evaluations.

## Structured execution traces

- [Initial local run](traces/local-gemma-initial.jsonl)
- [Final local run](traces/local-gemma-final.jsonl)
- [Hosted-build evaluation](traces/hosted-luna.jsonl)

Each line holds one case. The case ID links the trace to the catalogue and verdict. The structured exports retain message roles, selected specialist, recorded routing hops, allowlisted tool names, backend operation and outcome, sign-in check booleans, and counts of draft, approval, and receipt records at the observed renewal checkpoints. Each numbered array preserves order within its source sequence. The harness recorded the chat, routing, and backend audit as separate sequences.

`test_started_local` and `judge_started_local` are timestamps captured by the harness at the start of each phase, in the runner's local time. The original timestamps carried no UTC offset. `ollama_duration_ms`, where present, is the per-message inference duration reported by Ollama, converted from nanoseconds. The judge and test timestamps include the gap between phases and do not measure request latency.

The public exports retain a defined set of structured fields. They omit original prompts and replies, judge reasoning, tool arguments, raw model artifacts, capability links, session and record identifiers, and credentials. Each verdict comes from its original judge trace.

## Exploratory component-removal study

[Ablation outputs](ablation.csv) transcribe the success rates as recorded on slide 21, **Technical Ablation**, in the final Project L presentation. The orchestrator remained enabled in each configuration. The study reported 100.00% for the full system, 83.33% with tools removed, 86.67% with specialist documents removed, and 36.67% with the specialist stack removed.

The orchestrator-only configuration removed the specialists along with their documents and tools, so the combined change measures their joint contribution. The presentation marks these results as exploratory. Raw variant traces, per-variant matched counts, and controls for model, build, and generation settings were unavailable for this release. The separate matched experiment proposed in the presentation remains a design for future evaluation.
