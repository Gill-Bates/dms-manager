# AGENTS.md

Rules for AI agents working in this repository. Adapted from justUp! (MIT) after a technical review; justUp!-specific parts (its virtualenv, `sslyze`, `setup.conf`, the host-level UX tools, its CI tags) are not taken over.

## Heavy local test runs

Run heavy local suites only through `tools/run-limited.sh`: a complete `pytest` run, Playwright (`npx playwright test`), complete Node runs (`npm test`), integration-gate runs and anything comparably heavy.
The project supports Python 3.14 and newer; CI uses Python 3.14. Run project Python commands with `uv`.

```bash
tools/run-limited.sh uv run --no-sync pytest -n auto
tools/run-limited.sh npm test
tools/run-limited.sh tools/integration-gate/run.sh <dms-version>
```

The Ruff CI gate is `uv run --no-sync ruff check --output-format=github .` followed by `uv run --no-sync ruff format --check --diff .`.

- Start only the tests and specs the change affects. Run complete suites and browser matrices after the changes are merged together, or for a justified final check.
- Run at most 2-3 implementation agents at the same time. Parallel work does not mean parallel full suites.
- Do not start a suite in a second session when a running one already gives the same evidence.
- Never end another agent's test run or its browser, Python or Node processes. No `pkill chrome`, `killall python` or similar.
- Do not bypass the wrapper with alternative invocations. This also applies to separate worktrees and to several sessions of the same user: all share one lock directory outside the repository.

## How the wrapper sizes a run

`tools/test-budget.mjs` is the only place that computes the budget, from the CPU affinity, the cgroup limit, the available RAM and the 1-minute load average. Show the current numbers with `node tools/test-budget.mjs`.

```text
cores        = min(affinity, cgroup CPU limit)
budgetCores  = max(1, floor(cores * CPU_SHARE))                     # all heavy runs together, default 0.5
coresPerRun  = min(budgetCores, max(1, floor(cores * RUN_SHARE)))   # default 0.25
slots        = max(1, floor(budgetCores / coresPerRun))
runCores     = max(1, min(coresPerRun, floor(cores - load1)))       # shrinks on a busy machine
```

Every value is at least 1, so a run can always start. Overrides come from the environment only and are validated: `DMS_MANAGER_TEST_SLOTS`, `DMS_MANAGER_TEST_CPU_SHARE`, `DMS_MANAGER_TEST_RUN_SHARE`, `DMS_MANAGER_TEST_CORES_PER_RUN`, `DMS_MANAGER_TEST_RAM_SHARE`, `DMS_MANAGER_TEST_RAM_PER_WORKER_MB`, `DMS_MANAGER_TEST_LOAD_THRESHOLD`, `DMS_MANAGER_TEST_LOAD_AWARE=0`, `DMS_MANAGER_TEST_WAIT`, `DMS_MANAGER_TEST_LOAD_WAIT`, `DMS_MANAGER_TEST_CGROUP=off`, `DMS_MANAGER_TEST_LOCK_DIR`, and `DMS_MANAGER_TEST_CORES` and `DMS_MANAGER_TEST_RAM_MB` (pin the machine figures; the wrapper tests use them). The lock directory defaults to `${TMPDIR:-/tmp}/dms-manager-test-slots-<uid>` (mode 0700, owned by you, never a symlink).

## Limits

- `nice` and `ionice` change priorities only. The hard CPU limit (`CPUQuota`) applies only when `systemd-run --scope` works and the quota reads back from the new cgroup. Otherwise the wrapper says so, and one heavy run at a time is allowed unless `DMS_MANAGER_TEST_SLOTS` is set. The wrapper never changes systemd or cgroup configuration.
- The CPU quota covers the process tree of the run, not containers started by the Docker daemon.
- The slot is released only after the command's process group (and, with a verified scope, the scope) was cleaned up.
- Nested calls of the wrapper skip locking, keep the inherited caps and start no extra workers.
- GitHub Actions does not use the wrapper.

## Tests and browsers

- Playwright comes from the repository install (`package.json`, `package-lock.json`). Do not install tools into the repository beyond that, and do not use a host-level browser install for committed specs.
- Do not add `waitForTimeout` or raise timeouts to turn a run green. Wait on a state signal (`expect.poll`, `waitForFunction`); keep a deliberate measurement window only with a one-line reason.
- Tests belong to the module that owns the contract and are not named after task IDs.
- Dashboard viewport-fit criteria and the owning browser spec are documented in [tests/README.md](tests/README.md).

## Repository layout rules

- The GUI leads every DMS setting it manages. Never set such a setting in `docker-compose*.yml`, `mailserver*.env` or other deployment files; those carry initial values only, and changes go through the GUI and its Deployment_Export.
- Documentation is Markdown in `docs/`, built with Zensical (`zensical.toml`). Never create AsciiDoc, `src/docs/`, arc42 or docToolchain files.
- `docs/` holds user documentation only. Reports, investigations and agent output go under `.agents/`.
- `.agents/` is ignored by Git except `.agents/contracts/`, which holds the versioned contract artifacts.
- Node.js is a development tool only; the runtime image has none.
