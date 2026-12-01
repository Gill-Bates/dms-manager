# AGENTS.md

Rules for AI agents working in this repository. The test-budget and run-limited tooling were adapted from justUp! (MIT); its project-specific conventions were not adopted. This repository has its own `setup.conf`.

## Heavy local test runs

Run heavy local suites only through `tools/run-limited.sh`: a complete `pytest` run, Playwright (`npx playwright test`), complete Node runs (`npm test`), integration-gate runs and anything comparably heavy.
The project supports Python 3.14 and newer; CI uses Python 3.14. Run project Python commands with `uv`.

```bash
tools/run-limited.sh uv run --no-sync pytest -n auto
tools/run-limited.sh npm test
tools/run-limited.sh tools/integration-gate/run.sh <dms-version>
```

The Ruff CI gate is `uv run --no-sync ruff check --output-format=github .` followed by `uv run --no-sync ruff format --check --diff .`.

- Start only the tests and specs the change affects. Run complete suites and browser matrices once the related changes are integrated in the working copy and before the final commit or release, or for a justified final check.
- Run at most three implementation agents at the same time, two by default. Parallel work does not mean parallel full suites.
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

Every computed value is at least 1, so the budget never rules a run out; a run still waits while all slots are taken (`DMS_MANAGER_TEST_WAIT`). RAM is a second cap: `DMS_MANAGER_TEST_RAM_SHARE` and `DMS_MANAGER_TEST_RAM_PER_WORKER_MB` limit the Playwright workers per run (pytest workers follow `runCores`). Overrides come from the environment only and are validated: `DMS_MANAGER_TEST_SLOTS`, `DMS_MANAGER_TEST_CPU_SHARE`, `DMS_MANAGER_TEST_RUN_SHARE`, `DMS_MANAGER_TEST_CORES_PER_RUN`, `DMS_MANAGER_TEST_RAM_SHARE`, `DMS_MANAGER_TEST_RAM_PER_WORKER_MB`, `DMS_MANAGER_TEST_LOAD_THRESHOLD`, `DMS_MANAGER_TEST_LOAD_AWARE=0`, `DMS_MANAGER_TEST_WAIT`, `DMS_MANAGER_TEST_LOAD_WAIT`, `DMS_MANAGER_TEST_CGROUP=off`, `DMS_MANAGER_TEST_LOCK_DIR`, and `DMS_MANAGER_TEST_CORES` and `DMS_MANAGER_TEST_RAM_MB` (pin the machine figures; the wrapper tests use them). The lock directory defaults to `${TMPDIR:-/tmp}/dms-manager-test-slots-<uid>` (mode 0700, owned by you, never a symlink).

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
- Every new test checks a relevant behavior or a concrete defect: an observable result, a public contract, a security or data-integrity invariant, or a confirmed regression; not a function's existence or incidental structure.
- No unnecessary duplicate tests: extend the existing owner at the lowest layer that proves the behavior, and repeat coverage only for a distinct risk the lower layer cannot show.
- Keep tests understandable, stable and as fast as possible: deterministic input, state signals instead of elapsed-time waits, distinct boundaries instead of unnecessary permutations.
- Security, data-integrity and real-integration tests (real DMS, root-level provisioning, first-start gate) stay; consolidate them only when a named retained test keeps the same guarantee.

## Coordination and evidence

- Before changing a file, check the current workflow claims and coordinator ledger (for example a local `COORDINATOR.md`). A claim does not expire merely because its owner is idle or its timestamp is old. When the ledger is unavailable or ownership is uncertain, coordinate first; never overwrite another agent's uncommitted changes.
- Keep changes inside the assigned file scope. Do not use `git add .`, stash, checkout or reset to clear another agent's work. Commit only when explicitly authorized by the integrator, with a selective file list.
- Report tested scope precisely: targeted tests, simulated-adapter tests, live-DMS integration, and release-image checks are different evidence. Do not call a full first start proven merely because a narrower integration gate is green. A skipped check is not a passed check.

## Language

English is mandatory for everything the repository ships or documents: UI texts, API messages and error texts (including `TechnicalError` messages and the `functional_error`/`technical_error` texts), log lines, console output, code comments, identifiers, docstrings, test names, commit messages and all documentation in `docs/`. No German in application strings or documentation, also not as a translation source: a text exists once, in English. Chat with the user may be German; nothing of it enters a file. Existing German text found while working on a file is translated in that change, and a change never adds new German text. Contract artifacts under `.agents/contracts/` follow the same rule for text a user can read; enumerated status values that the code matches against change only together with their code and tests.

## Deployment and configuration

- The Compose stack has two long-running containers (`manager`, `mailserver`) and one **one-shot** job, `dms-prepare`. `dms-prepare` hands the manager its directories and keys and links the managed files into the DMS config root; it needs no domain, hostname or DMS. The end-user flow is exactly `docker compose up -d`, then the setup wizard, then a running, technically verified mail server: no second host command, no profile, no confirmation checkbox. Do not introduce a queue sidecar, a Docker socket, a DMS entrypoint or command override, or a second job. See [First start](docs/first-start.md) and [`docker/docker-compose.yml`](docker/docker-compose.yml).
- Hostname, mail domain, postmaster and TLS are entered **only in the wizard**. The **manager alone writes** the DMS start configuration: one value file per setting below `docker/mailserver/managed/start/` (`<NAME>`, bare value, no newline), the postmaster account with the wizard password hash, the self-signed certificate and the quota master account. It uses the versioned adapter start set (`app/adapters/v17/start_set.py`) and `app/services/dms_start_writer.py`. Later managed setting changes also go through the manager's GUI/apply path, not through hand-edited deployment files.
- DMS reads the value files through fixed `<NAME>__FILE=/tmp/docker-mailserver/managed/start/<NAME>` pointers in the Compose file (the pinned DMS image resolves `__FILE` variables at every container start) and picks them up at its next restart (`restart: always`, Docker backoff of up to about one minute). Before the wizard has written them DMS shows as restarting; show that honestly. The pointers must equal `value_file_pointers()` of the adapter; `tests/deploy/test_compose_policy.py` enforces it. The value files carry **no secrets**; a proposed secret value needs a new explicit security decision. Reject symlinks, non-regular files, foreign-writable targets and invalid values; write atomically. The manager mounts the DMS config root read-only, because DMS runs `user-patches.sh` from it as root; `dms-prepare` creates the `<name> -> managed/<name>` links instead.
- Never place DMS functional settings in `docker-compose*.yml` or another operator-maintained DMS environment file. Compose carries images, volumes, ports, networks, the security settings and the static `__FILE` pointers. The DMS version and image digest come from the release metadata (`app/adapters/dms_release.json`), and the policy test pins the Compose image to it; end users set neither. `DMS_MANAGER_TRUSTED_PROXIES` and `DMS_MANAGER_ALLOWED_ORIGINS` stay as optional, empty defaults. The adapter defines the mapping of managed settings to DMS variables.
- `dms.env`, `dms-bootstrap`, the `dms` profile and `tools/activate-dms.sh` no longer exist and must not be reintroduced as an end-user path. They are dropped without conversion (pre-1.0 policy). When the manager finds an old `dms.env` or bootstrap state it detects it read-only (`app/provisioning/legacy.py`) and shows the exact recovery step; it never converts or deletes it. Keep the first-start integration gate against the real DMS (`tools/integration-gate/first-start/run.sh`); do not infer its result from unit tests.
- Keep manager credentials in separate secret files, never in the DMS value files. Valid pre-existing key material must not be overwritten or rotated; do not impose a new owner or strict `0400` rule on historically valid, readable keys (including valid `0600`/`0644` files). An unreadable or invalid key is a startup error with a recovery hint. Explicit `*_KEY_FILE` wiring in Compose must be demonstrated before claiming the complete Zero-Config path; `DMS_MANAGER_SECRETS_DIR` fallback alone is not that proof.
- Queue monitoring reads Postfix `public/showq` through the manager's existing `postdrop` group and a read-only directory mount. There is **no additional queue container**. `cap_drop: ALL`, `no-new-privileges` and a read-only manager root remain required. A read-only bind mount does **not** prevent commands to Unix sockets; the broader group access is an accepted, documented risk. Failed or incomplete reads must show *Unknown/Unavailable*, never a fabricated zero. See [Mail queue](docs/features/mail-queue.md) and [Security](docs/security/overview.md).
- Compose files by purpose: `docker/docker-compose.yml` is the versioned file for end users. `docker/docker-compose-dev.yml` is the maintainer's test stack on a VPS with a real domain. `docker/docker-compose-dev-local.yml` is the local build on this VM. Both dev files are Git-ignored because they can hold sensitive values; never stage, commit or version them, and never remove their ignore lines.
- The dev files are not evidence that CI checked the development stack. Keep the corresponding queue and security configuration consistent where a dev file exists, but report a skipped/missing dev comparison as an evidence gap, not a pass. `tests/deploy/test_compose_policy.py` compares only `docker-compose-dev.yml` and skips that comparison when the file is absent. Check claims before editing any Compose file.

## SQLite schema and backup policy

- Until the official 1.0 release, there is **one mutable baseline at schema version 1**, not a growing 0.x migration chain. Edit that baseline in place; do not increment its version or add upgrade migrations in development. At 1.0, freeze the released baseline; later schema changes use new, append-only migrations.
- An existing development database with the former migration ledger 1–8 is incompatible. Refuse startup clearly and without modifying, deleting, renaming or silently reinitializing the database. Do not add a temporary ledger-conversion path.
- Before replacing the live database during restore prior to 1.0, require an exact match of the baseline schema version **and migration-ledger checksums** in the decrypted staging database. Reject incompatible or older backups before any live-database change. Do not rely on migrations at the next start. Treat this as a required acceptance criterion, not as evidence that the present implementation already satisfies it.

## Repository layout rules

- User-facing documentation is Markdown in `docs/`, built with Zensical (`zensical.toml`). Never create AsciiDoc, `src/docs/`, arc42 or docToolchain files.
- `docs/` holds user documentation. ADRs, architecture notes, roadmap, test results, reports, investigations and agent output belong under `.agents/`; most of that tree is local and Git-ignored. Do not cite an ignored `.agents/` file as the sole authoritative reference in versioned instructions: other clones cannot open it.
- `.agents/` is ignored by Git except `.agents/contracts/` and `.agents/reference/`. Contracts hold versioned interfaces; reference holds selected, reviewed, durable internal guidance. Do not copy reports, task records, superseded decisions, or archive material wholesale into `.agents/reference/`.
- Node.js is a development tool only; the runtime image has none.
