# Learning Comparison

Does a trained adapter solve held-out coding tasks better than the same model with no adapter? As of 2026-10-31 this has never been measured, and this protocol has never been run. Fix the decision rule before any result is seen, and change it only by editing this file before a run.

## Rules set in advance

| Rule | Value |
|---|---|
| Primary measure | Mean per-task gain from hidden tests, paired by task |
| Test | Exact one-sided sign test at 0.05 (`heldout_benchmark.compare`) |
| Task set | 200 tasks, frozen by fingerprint before either arm runs |
| Task exposure | Report the result with and without tasks found by `exposed`. Claim a gain only if both are `better` |
| Training reward | Recorded beside the gain, and never counted as evidence |

| Verdict | What it means | What to do |
|---|---|---|
| `better` | The adapter won more tasks than chance explains | Report a gain for this adapter on this task set, with the interval |
| `no_detectable_difference` | Enough tasks differed, and neither arm clearly won | Report no gain found |
| `worse` | The adapter lost more tasks than chance explains | Reject the adapter |
| `undecidable` | Fewer than 5 tasks differed, so no split could reach 0.05 | Report that the instrument couldn't see a gain. **This is not "no gain"** |
| `incomparable` | The runs used different task sets | Re-run both on one set |

`undecidable` is the likely first result: an earlier 30-task run had 3 accepted answers, with 21 apply failures and 6 syntax failures. If so, fix the answer format next, then rebuild the set and repeat both arms.

## Running it

Run this on the GPU host, from the WSL execution clone with its venv, with no organism or training cycle running. `B` stands for the module path:

```bash
B=backend.core.ouroboros.governance.observability.heldout_benchmark
```

**1. Declare the control model in J-Prime.** Use the same GGUF file the served model loads, with no adapter. `--inherit-defaults` won't help because a new name has no defaults, so copy every default from the served model with `--default`. Otherwise the arms differ in more than the adapter.

```bash
python -m jarvis_prime.engine.declare --name qwen3-coder-ov-base:30b \
  --model <base.gguf> --sha256 <digest> --default KEY=VALUE
```

Then compare `POST /api/show` for both names. The `model_info` and `parameters` must match, and only the adapters may differ.

**2. Freeze the task set**, on the same machine that will run the arms, because hidden tests depend on the environment. This runs each candidate's tests twice and can take hours.

```bash
python -m $B build --tasks 200
```

Check `tasks` and `rejected` in the output. If it found fewer than 200 tasks, report the real number.

**3. Check repeatability.** Run the control arm twice. Greedy decoding should reproduce itself, so `compare` should show no wins or losses. If it doesn't, stop, because differences between arms can't be trusted.

```bash
JARVIS_LOCAL_MODEL_NAME=qwen3-coder-ov-base:30b python -m $B run <set> --arm control
JARVIS_LOCAL_MODEL_NAME=qwen3-coder-ov-base:30b python -m $B run <set> --arm control
python -m $B compare <run-2> <run-1>
```

**4. Run the adapter arm**, pinned to the adapter under test.

```bash
JARVIS_LOCAL_MODEL_NAME=qwen3-coder-ov:30b python -m $B run <set> --arm adapter --expect-adapter <version>
```

**5. Check exposure.** List tasks whose target file appears in the training rows.

```bash
python -m $B exposed <set> ~/.jarvis/trinity/events/*.jsonl > exposed.json
```

**6. Compare**, both ways.

```bash
python -m $B compare <adapter-run> <control-run>
python -m $B compare <adapter-run> <control-run> --exclude exposed.json
```

A run refuses to start if the organism or a training cycle is running, if J-Prime's lease is not `serving`, or if the engine can't confirm that the served adapter matches the arm. An interrupted run leaves its results in `runs/*.partial.jsonl`. It can't resume, so re-run that arm.

## What this won't show

- **Why it changed:** a difference shows that this adapter changed behaviour, not that O+V's training signal helped. That needs a placebo arm trained on the same rows with shuffled rewards, which isn't built.
- **General capability:** the tasks are single-file changes from this repository's own history.
- **Exposure exactly:** `exposed` flags any task whose path appears in a training row. It can over-flag, and it doesn't check whether the fix itself was shown.
- **Training that avoids these tasks:** Reactor doesn't exclude them yet. Any retraining should add that first.
