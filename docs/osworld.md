# OSWorld 2.1 evaluation

## Comparing Doppio with Skydive

[OpenAI's Skydive announcement](https://openai.com/index/meet-skydive/) reports roughly **two minutes per OSWorld 2.1 task** versus eleven minutes for the previous GPT-6.1 Terra computer-use system, with similar accuracy. The article text provides no numeric Skydive accuracy, task list, step budget, timing boundaries or aggregation rule. The 17× and 26× figures measure a separate response-time experiment.

The [GPT-6.1 Terra launch chart](https://openai.com/index/introducing-gpt-6-1-terra/) reports scores of 53.8% at low effort, 66.7% at medium and 74.2% at maximum on the **OSWorld 2.1 offline set**. These are separate model evaluation scores. The 46-candidate diagnostic, the 82-task offline set and Skydive have different evaluation conditions. A score can include partial credit.

The local diagnostic target is an evaluator return of **1.0 within 120 seconds of interaction**. This is a conservative working definition. Only an error-free task with that return and a measured interval counts. Report the mean evaluator return, full-credit count, timing coverage and wall time alongside it. Even a positive diagnostic result would require matching the task split, runtime and measurement rules to establish parity. The Skydive announcement describes continuous video during actions. OSWorld's ordinary step API supplies discrete observations to this adapter. No isolated pilot, public-frame hit or private replay establishes parity.

## Measuring the application controller

The current [guest adapter](../benchmark/agent.py) starts the same [Doppio session](../doppio/runtime.py) as the app. The guest supplies an explicit goal and skips conversational task classification. A typed request enters the normal [session controller](../doppio/services/session.py), which owns intent routing, [planning and progress checks](../doppio/core/agent.py), selection, memory, clarification and termination. The [desktop gateway](../doppio/providers/desktop.py) asks Jev for finite choices. On a single planned input it checks the immediate target, scope and safety together. Disputed decisions go to an independent Terra call using only the original closed choices. A final refusal or requirement for review stops guest input.

The adapter maps the visible Ubuntu screen to one foreground surface. Ubuntu instructions and input limits live in `benchmark/agent.py`. It passes them through the normal session settings and uses Doppio's general UI prompt with the supported operations and guest date. It has no Mac application registry, Accessibility controls, microphone, narration, proactive activity or assisted tools. The app's session and turn budgets remain active inside OSWorld's phase limit. The current settings allow 36 steps per turn and 30 minutes per session. Since v5, `--effort default` selects `none` and the client requests fast pacing, matching the Mac defaults for automatic control. Overrides `none`, `low` and `medium` use the session's ordinary speed control. Terra resolves missing decisions with effort `none` and can return only the requested choice IDs.

OSWorld advances one step per exchange. A controller question goes to the upstream simulator, whose reply becomes the next typed turn. Reusing the observation for an answer cannot renew its timestamp or confirm a dispatch twice. A continuing controller wait requests an OSWorld `WAIT` observation. The controller owns the sleep. A silent wait needs no model review. If the target is unverified before input, one fresh observation can permit a new plan on changed pixels. The adapter adds guest restrictions to the existing safety question. The client accepts current, routine clicks, keys and plain text. Since v6 it also advertises document and list scrolling. A single reviewed scroll needs a visible viewport and a nonzero magnitude of at most 12 lines. The guest checks the limit again before compiling the input. This does not change Mac scroll consent. A human review requirement stops input. A single successful guest dispatch must match the issued operation before its receipt and subsequent frame reach the session. Doppio checks the response with its normal sequence fences. A completed controller turn maps to `DONE`. A step limit with work outstanding cannot report completion. Only the upstream evaluator assigns credit.

This measures the shared Python controller through a screenshot-only Ubuntu client. It excludes Mac rendering, native authority enforcement, voice and the timing of simultaneous speech and screen streams. Measure full-duplex interruption and response separately in the app. All earlier `guest-guarded` and `guest-step` results came from the retired standalone benchmark planner. Keep those results and each version of the session adapter separate.

## Public screen diagnostic

Use `make osworld-visual` to exercise visual grounding on public frames with configured providers. The command can incur charges. The output under `results/` summarizes predicted targets on fixed images. These are diagnostic observations only. Run a prepared disposable guest to evaluate actions and score actual tasks.

## Provision a benchmark host

Start from the Doppio source checkout on a dedicated host with Git, curl, uv and Docker Engine for Linux containers. An x86 Linux host with KVM is preferable. The pinned [Docker provider](https://github.com/xlang-ai/OSWorld-V2/blob/osworld-v2.1/desktop_env/providers/docker/provider.py) requests software emulation without `/dev/kvm`. One isolated boot succeeded under software emulation on Apple Silicon. Task performance and hardware-accelerated boot times remain unmeasured. Isolate the host and its published guest ports from other networks. No personal files, browser state or production accounts should be accessible in the guest.

1. Run `make setup` and configure Doppio's reasoning and decision endpoints. `DOPPIO_CONFIG` and `DOPPIO_ENV` can name private absolute file paths. The worker defaults to `.venv/bin/python`. Override this with `DOPPIO_PYTHON` if necessary.
2. Install the pinned code and an independent Python 3.12 environment. The [setup script](../scripts/osworld-setup.sh) verifies the release checkouts and uses upstream's frozen dependency lock. It leaves a checkout with unexpected edits in place. It does not deploy websites or launch a VM.

```sh
./scripts/osworld-setup.sh --sources-only
DOPPIO_OSWORLD_CONTRACT=1 .venv/bin/python -m unittest tests.test_osworld tests.test_osworld_setup tests.test_osworld_qemu -v
```

3. [Hugging Face requires browser consent](https://huggingface.co/docs/hub/en/datasets-gated#access-gated-datasets-as-a-user) for **each** dataset. While signed into the same account used by the runner, review and request access to [task definitions](https://huggingface.co/datasets/xlangai/osworld_v2_tasks) and [runtime assets](https://huggingface.co/datasets/xlangai/osworld_v2_assets_gated). If already logged in, run the check first. A 401 generally means no usable login. A 403 after successful authentication means the account or token still lacks permission. Check both pages and the token's gated dataset read scope. Never send a token in chat or put one in command arguments.

```sh
# Only if a login is needed
var/osworld/OSWorld-V2/.venv/bin/hf auth login

# Two pinned file metadata requests, without downloading private data
./scripts/osworld-setup.sh --check-access

# Fetch each accessible dataset independently and verify release hashes
make osworld-setup
```

The [downloader](../benchmark/osworld_download.py) uses the upstream tools with the pinned revisions. Verified local files can be reused offline. The full snapshot is about 4.92 GB. The [guest downloader](../benchmark/osworld_guest.py) separately handles the public 14.89 GB ZIP with resumable ranges and a single on-disk copy. It reserves 18 GiB of free space during transfer. The [Docker runtime installer](../benchmark/osworld_runtime.py) can recover a daemon pull timeout through Docker Hub's public registry. Run these steps independently of gated access for a boot-only test.

```sh
./scripts/osworld-setup.sh --guest
./scripts/osworld-setup.sh --runtime
var/osworld/OSWorld-V2/.venv/bin/python benchmark/osworld_boot.py
```

4. Follow the [release guide](https://github.com/xlang-ai/OSWorld-V2/blob/osworld-v2.1/docs/PUBLIC_EVALUATION_GUIDELINE_v2.1.md) for guest setup, any task proxies and isolated accounts. Set `OSWORLD_CLIENT_PASSWORD` privately if the guest uses a custom password. The adapter honors the release's task-specific proxy setting by default. Use `--no-proxy` only when the condition is intentional. Some tasks may fail without a proxy. Only the upstream proxy settings JSON is exempt from the tracked-file modification check. Keep private settings out of source control.
5. For either multi-task split deploy [OSWorld-web](https://github.com/Task-Web/OSWorld-web/tree/osworld-v2.1) at the release tag. Set the same reachable DNS suffix as `HOST_SUFFIX` for Compose and `WEBSITE_HOST_SUFFIX` for the runner. The [official configuration](https://github.com/Task-Web/OSWorld-web/tree/osworld-v2.1#custom-domain-suffix) defaults to `localhost`, which points back to the guest when used inside its browser. There is no shared hosted suffix for 2.1. Deploy on an isolated host, as the default proxy publishes ports 80 and 443 and mounts the Docker socket. Provision private `GITLAB_URL` and `GITLAB_PRIVATE_TOKEN` for tasks requiring GitLab. API inference still needs connectivity.
6. Run preflight. No guest or inference is requested. Preflight checks the release commit, tracked files, selected task hashes, full asset inventory and contents, worker configuration, required service variables and Docker daemon. It cannot verify guest boot, site reachability, model availability, task accounts or provider permissions.

```sh
.venv/bin/python benchmark/run.py --check --task 054 --isolate-guest
make osworld-check
```

The [release manifest](https://github.com/xlang-ai/OSWorld-V2/blob/osworld-v2.1/benchmark_releases/osworld-v2.1.json) pins the dependencies below. `OSWORLD_ROOT` and `OSWORLD_FILE_BASE_URL` may point at a separately provisioned local checkout and local snapshot. Run source setup here first for the pinned inventory digest check. `OSWORLD_BENCHMARK_RELEASE`, if set, must be `osworld-v2.1`.

| Dependency | Revision | Default path |
|---|---|---|
| Harness tag | `3d778a3c9a34a079316f70df023b166700445792` | `var/osworld/OSWorld-V2` |
| Websites | `60c89fe6a8ed934668619d8d26132848239eb8ee` | `var/osworld/OSWorld-web` |
| Task classes | `0a1aadad95aa79b00b3783e717d865089ab06e26` | `evaluation_examples/task_class` under the harness |
| Gated assets | `384b3834faba5700a7b589e6cc181490c9808949` | `cache/osworld_v2_assets_v2.1` under the harness |
| Public screencasts | `3a140a3df8f351b22bb5b9526846f078e738777f` | `var/osworld/frames` |

## Isolated pilots with host-native QEMU

On a dedicated host with an installed `qemu-system-x86_64`, the [optional native provider](../benchmark/osworld_qemu.py) can boot the verified guest without a running Docker daemon. Set `OSWORLD_QEMU` to the absolute executable path if it is outside `PATH`. The tested version is 11.0.0 with TCG and Unix-socket forwarding in user networking. Install the pinned release, gated data and guest as above. The firmware command reads the pinned public image layer from the local cache when present, or downloads just that layer from Docker Hub. It verifies both SHA-256 digests and leaves an existing mismatched file untouched.

```sh
runner=var/osworld/OSWorld-V2/.venv/bin/python
"$runner" benchmark/osworld_qemu.py --firmware
"$runner" benchmark/run.py --check --task 054 --native-qemu
"$runner" benchmark/run.py --task 054 --native-qemu --out results/native-pilot
.venv/bin/python benchmark/report.py results/native-pilot/runs.jsonl
"$runner" benchmark/run.py --check --task isolated --native-qemu
"$runner" benchmark/run.py --task isolated --native-qemu --no-proxy --setup-boots 1 --refresh-unchanged --out results/isolated-session
.venv/bin/python benchmark/report.py results/isolated-session/runs.jsonl
```

The `--native-qemu` flag implies network isolation. A private directory holds guest writes and Unix sockets for the control API, Chromium and VLC. The controller reaches these services through local loopback listeners. There is no VNC, host file sharing, audio, monitor, host input or SSH access. Use a trusted single-user host because other local processes can reach loopback. The upstream desktop manager uses its Docker clean-boot lifecycle, and the provider is recorded as `qemu-native`. The release still owns setup, the simulated user, guest actions and evaluation. The adapter allows 45 seconds per read from the same `/screenshot` endpoint, with a 16 MiB limit and no redirects. It preserves the exact returned PNG for the normal policy pipeline.

Native preflight also runs the emulator's version check with a minimal environment. It reads literal volume sizes from the verified task classes and checks `qemu-img` when required. A lock in the release's disk directory allows one native guest at a time through teardown. The runner checks for 18 GiB free at boot and before each step. Monitor space during setup as well. A fresh output directory owns each run's task cache. The verified asset snapshot stays in its original location.

Eleven isolated candidates declare a volume size. Three request the base image's 50 GiB. Eight request 60, 64 or 80 GiB. Larger guests require `qemu-img` on the path or an absolute `OSWORLD_QEMU_IMG`. A private macOS installation can specify its library directories in `OSWORLD_QEMU_IMG_LIBRARY_PATH`. The provider creates a new sparse QCOW2 overlay backed by the verified image and retains QEMU snapshot mode. The release's own guest helper expands the filesystem and checks the mounted root size. No volume is mounted on the host. A local image-format check verified all four virtual capacities, with 196 KiB allocated initially per new overlay. Allocation grows with guest writes.

The optional `--task isolated` selection verifies the complete 82-task offline split before excluding tasks that import either hosted controller. That leaves **46 diagnostic candidates** on this release, in the original order. Preflight passed for these 46. Dynamic dependencies can still fail during setup. This local subset cannot establish an official offline or full score. It also enforces network isolation with the standard Docker provider. The isolated runner stops on worker, boot or display startup failures to avoid repeating a broken setup.

Only the native diagnostic selection accepts `--setup-boots N`. By default the pinned runner may boot up to five times after setup errors. A limit of one lets each first setup finish normally, records a failure as unscored, and stops before starting a replacement VM for that task. It leaves task setup instructions, the stabilization wait, policy budget and evaluator unchanged.

With `--refresh-unchanged`, the native provider compares transient 240 × 135 grayscale previews before and after a confirmed GUI input. A difference greater than 16 levels on at most 0.5% of samples triggers one newer screenshot request. A missing response fails the observation. The worker receives the latest full frame. There is no input replay, extra generated action, substituted success signal or automatic approval. The additional time is included in the guest step and recorded separately under `refresh_ms`.

## Run and interpret

Use the **OSWorld interpreter** for the [runner](../benchmark/run.py). Use Doppio's interpreter for the [report](../benchmark/report.py). A pilot should complete on the disposable guest before a full run. Each run needs a new directory. Choose one three-digit task ID, `isolated`, `offline` or `all`. Full evaluation can incur substantial model charges.

```sh
runner=var/osworld/OSWorld-V2/.venv/bin/python
"$runner" benchmark/run.py --task 054 --isolate-guest --out results/pilot
.venv/bin/python benchmark/report.py results/pilot/runs.jsonl
"$runner" benchmark/run.py --task offline --out results/offline
"$runner" benchmark/run.py --task all --out results/full
.venv/bin/python benchmark/report.py results/full/runs.jsonl
```

- The official single-example runner owns task setup, the simulated user, phases, termination and scoring. A new headless guest and policy process are created for every task. The default provider uses Docker. The requested view is 1920 × 1080. The guest can deliver a different size. The worker maps PyAutoGUI actions to each screenshot's actual dimensions. Host accessibility, audio, clipboard and native editing APIs stay outside evaluation.
- New runs stage just the Python worker and Doppio modules in a private temporary directory and record a common `worker_sha256`. Source edits during a run therefore apply to later invocations. The snapshot excludes configuration, task code and runtime data. Configuration paths still resolve against the original workspace. The digest identifies Python source only. Keep the chosen environment and model settings stable as well.
- Use `--isolate-guest` for an offline task without hosted service imports. The [Docker adapter](../benchmark/osworld_docker.py) restricts QEMU networking, disables the container network and requests no extra network capability. The only host bind mount is the read-only guest disk. The image uses a separate disposable volume for writes. The host controller uses temporary loopback ports and the Docker CLI to reach the container's internal control services. Docker publishes no ports. VNC connections are refused. Keep this on a dedicated host, since other local processes can reach loopback.
- The isolated runner waits for the desktop to paint after the guest API first responds and before task setup. Attempt E used 171 seconds of the original 180-second allowance, so the runner now polls for up to 300 seconds plus any in-flight controller request. The initial policy frame is checked again. A missing image or a PNG with at least 99.9% of pixels at one grayscale value stops the run as a display error. This can also reject a deliberately blank screen. A passing image check alone cannot establish that an application is ready.
- The [worker](../benchmark/agent.py) receives only the task instruction, visible screenshot, current simulated answer, any task date and a one-use input confirmation. It retains Doppio's normal bounded conversation. Guest keyboard entry is limited by PyAutoGUI's keyboard mapping. The adapter permits only routine clicks, keys and text without control characters.
- Generated commands use one transport attempt. An absent or unsuccessful dispatch receipt stops that task. A receipt confirms only execution of the guest command. The release retains its own setup and evaluator retry behavior. `reasoning_escalations` counts batches referred to the configured reasoning endpoint. `reasoning_resolved_ms` covers completed resolutions. `unresolved_escalations` counts referrals lacking a matching completion metric. Provider latency samples can include several calls per controller step.
- `--profile balanced` uses a Lanczos thumbnail with longest side at most 1,280 px, JPEG quality 83 and original guest coordinates. `--profile native` preserves the supplied image. Defaults are `--max-steps 500` per phase and `--sleep-after-execution 0.25` seconds. Use `--record` to allow private guest recordings if a task permits. Upstream trajectory files can include raw screenshots, text and answers even without video. Keep results private.
- `runs.jsonl` has one record per attempted task. `wall_s` spans task load through evaluation, including setup and upstream waits. `ipc_total_ms` spans serialization, pipes, worker preprocessing, model calls and the returned proposal. `predict_ms` measures the worker portion. `guest_step_ms` measures the separate environment step including pause and subsequent observation. These intervals overlap or have different denominators. Report each with its sample count.
- `time_totals_s` adds measured durations for the policy, guest steps and fresh observations after answers. The two fields containing `within` break out time already included in the respective totals. An aborted run can have a prediction after the last completed guest step.
- `interaction_s` starts at the first prediction and ends after the last guest step, including intervening waits and any phase transitions. It excludes initial setup and final scoring. Older runs lack this interval. The `successful_interaction_s` and `successful_wall_s` distributions include only error-free full-credit returns. `successful_within_120s` counts measured full-credit interactions at or below the local target. `decision_ms` pools individual provider durations. `controller_input_receipts` counts successful input acknowledgements processed by the controller. Older workers did not report these events.
- New reports check invocation and policy identifiers and count attempted GUI input, waits and terminal steps separately. `tasks_with_step_breakdown` gives the coverage of those counts. Legacy records lack this breakdown. Review events distinguish target and safety abstentions from explicit declines. The offline completion flag checks the exact 82 release IDs. A restricted guest run cannot qualify for either official completion flag.
- The serial candidate run also records `task_setup_s` for calls to the release's task setup method, including retries. This excludes emulator boot, mounted-volume checks, the display wait and the subsequent stabilizing delay. A failed setup can record an operation category and exception class. Never publish commands, exception messages, traces or guest responses.
- Reports distinguish attempts, tasks with policy calls, tasks with guest steps and tasks with evaluator returns. Terminal steps such as `FAIL` can have no GUI effect. Failure stages help distinguish setup from policy and scoring errors. The mean over scored attempts and the mean over attempts counting unscored attempts as zero are separate. A full score requires one valid evaluator return for each of the 108 pinned IDs in a single consistent full run without infrastructure errors. Keep unsuccessful attempts and underlying evaluator artifacts. The manifest documents an upstream setup timeout on task 029. Report any such failure without modifying a task or omitting its record.
