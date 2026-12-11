# Running the Project L evaluations

Run a fresh isolated demo stack with all 30 synthetic residents. The runner needs the LangGraph API on `http://127.0.0.1:2024`, its Streamlit sign-in portal, and a separate Ollama judge on `http://127.0.0.1:11434`. Set `EVAL_API_URL` or `EVAL_JUDGE_BASE_URL` for different local ports. Ari's reported run used `gemma4:12b` for the assistant and `qwen3.5:9b` for the judge. Set `LLM_MODEL` in the runner environment to match the model configured for the assistant. Use `--judge-model` if using a different judge.

Set `EVAL_DATABASE_URL` to the disposable PostgreSQL database used by the isolated app. For Docker Compose, publish PostgreSQL to loopback in a local override for the test run. The runner checks the browser sign-in against the same database and reads its draft, approval, receipt, and audit records to verify the transactions. Keep the demo credential export in the ignored `output` directory.

The standard synthetic fixture gives R009 a document-review hold, while case `NT-07` calls for an unpaid obligation. The standard R008 and R014 fixtures also share a past expiry, while `C-14` and `C-15` call for upcoming renewals. Set these evaluation-only values before running the catalogue. The dates fall within the renewal window from the fixed October 22, 2026 demo clock.

```sql
UPDATE holds
SET reason = 'Mock unpaid parking obligation must be cleared before renewal.'
WHERE license_id = 'LIC1009' AND resolved = 0;

UPDATE licenses SET expires_on = '2026-11-18' WHERE license_id = 'LIC1008';
UPDATE licenses SET expires_on = '2027-01-15' WHERE license_id = 'LIC1014';
```

From the repository root, with the project installed in your active Python environment, run the full catalogue.

```shell
python -m evals.eval --all --confirm-synthetic-renewals
```

`--confirm-synthetic-renewals` applies only the catalogue's decisions on the exact saved draft displayed in each chat confirmation. The confirmation cases use distinct fixtures and need a fresh database for a repeat run. Use `--case P-06` for a focused happy path, and `--users-file` if the credentials export is outside `output/demo-users.json`.

The runner preserves the catalogue at `evals/Test.xlsx` and saves each run's workbook and redacted traces under `output/evals/`. A run with a failed or unexercised case exits with code 1.

To include `NT-12`, start the isolated evaluation stack with the timeout overlay alongside any local database-port override.

```shell
docker compose -p project-l-eval -f compose.yaml -f evals/compose.timeout.yaml up -d --build --wait
```

The overlay registers a separate assistant for `NT-12`. It drops the mock backend response after committing a single renewal for synthetic resident R020. The runner checks that the assistant reports an unconfirmed outcome, records the uncertainty, and returns the original receipt on retry without submitting again. The normal `agent` graph handles all other cases.

The mock license schema records Class D and renewal eligibility. It has no REAL ID field, so `C-13` can exercise the renewal and receipt but cannot verify REAL ID status from the database.

Run `python -m pytest -q evals/test_eval.py` to test the harness without contacting the assistant or Ollama.
