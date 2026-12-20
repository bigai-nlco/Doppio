# Doppio evaluation

Keep benchmarks outside the desktop agent. Use a disposable environment for interactive checks and keep all trajectories and reports in ignored `results/`. Start with `make setup` and the [provider configuration](../docs/models.md). Live checks call configured services and can incur charges.

## Controller and host checks

| Command | Measurement |
|---|---|
| `.venv/bin/python -m benchmark.decision_replay` | [Offline controller replay](../docs/performance.md#paired-controller-replay) with synthetic frames, decisions and receipts |
| `make doctor` | Offline parsing and required credentials |
| `make probe` | Provider connectivity and, for batch recognition, detector startup |
| `make live` | Typed controller, annotations and visual localization on generated pixels |
| `make live-mac` | Swift and Python communication plus offscreen rendering |
| `make live-edit` | Reversible insertion and clarification in an isolated AppKit editor |
| `make speech` | Generated speech loopback through synthesis and recognition |
| `make speech-fixture` then `make listen` | Generate a single batch probe signal, then measure recognition without resynthesizing it |
| `.venv/bin/python -m benchmark.decision_recovery` | Escalation to the reasoning service when confidence is insufficient |
| `.venv/bin/python -m benchmark.parallel_intent` | Typed decision reuse on synthetic controls |
| `.venv/bin/python -m benchmark.window_tasks --source` | Background inspection and foreground routing in an isolated session |
| `.venv/bin/python -m benchmark.voice_monitor var/metrics/desktop.jsonl` | Local summary of numeric telemetry |

The [hardware guide](../docs/hardware.md) covers physical devices, explicit consent and interruption. Keep physical checks separate from CI and generated inputs. [Release checks](../docs/acceptance.md) describe the evidence required to claim an actual application result.

## Moving target

Run `make package` and then `make reaction RUNS=5` for five one-minute pixel-to-coordinate runs. Each proposal can spend API credits. Recompute a report with `.venv/bin/python -m benchmark.latency path/to/runs.jsonl`. Keep invalid runs and distinguish a coordinate proposal from a real browser click.

For an interactive measurement, open [target.html](target.html) in a dedicated browser window. Prepare a fresh run, check the task badge and request tracking of the isolated disk. Confirm the bounded interaction only on that surface. The first hit starts the scoring interval. Stop Doppio before saving the measurements. Do not expose the page internals, generator, seed or target coordinates to the agent. See [latency definitions](../docs/performance.md).

## OSWorld 2.1

Follow [the setup guide](../docs/osworld.md) for dataset access, release integrity, guest isolation and interpretation. The official runner has its own environment. Only a prepared disposable guest may execute generated inputs.

```sh
./scripts/osworld-setup.sh --sources-only
./scripts/osworld-setup.sh --check-access
make osworld-setup
.venv/bin/python benchmark/run.py --check --task 054 --isolate-guest
```

A preflight runs no policy and produces no score. After provisioning a dedicated host, start one isolated pilot with a fresh output directory.

```sh
var/osworld/OSWorld-V2/.venv/bin/python benchmark/run.py --task 054 --isolate-guest --out results/pilot
.venv/bin/python benchmark/report.py results/pilot/runs.jsonl
```

Keep partial pilots and `make osworld-visual` diagnostics separate from complete evaluator results. Record task selection, model settings, environment, number of attempts and actual evaluator coverage.
