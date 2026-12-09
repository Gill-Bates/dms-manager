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
- In GitHub Actions use the available runner capacity for suites whose parallel isolation is demonstrated; do not impose a global one-worker limit because local runs use the wrapper. Each parallel worker must have an independent server, backend, database, session and saved UI state. Run tests that share mutable state serially or isolate them first. Today only a suite in `ISOLATED_SUITES` of `tests/layout/browser/support.mjs` (every spec on `isolatedTest`) gets more than one worker, on CI, and locally only under `tools/run-limited.sh` with `DMS_MANAGER_SUITE=responsive` (the worker count the wrapper measured from cores, load and RAM, exported as `DMS_MANAGER_TEST_WORKERS`; `workerLimit()`); specs on the shared per-engine server stay at one worker.
- After changing isolation or concurrency, run the affected parallel cases without duplicating an active run. Do not mask races with retries, higher timeouts or diagnostic suppressions.
- Do not add `waitForTimeout` or raise timeouts to turn a run green. Wait on a state signal (`expect.poll`, `waitForFunction`); keep a deliberate measurement window only with a one-line reason.
- Tests belong to the module that owns the contract and are not named after task IDs.
- Dashboard viewport-fit criteria and the owning browser spec are documented in [tests/README.md](tests/README.md).
- Every new test checks a relevant behavior or a concrete defect: an observable result, a public contract, a security or data-integrity invariant, or a confirmed regression; not a function's existence or incidental structure.
- No unnecessary duplicate tests: extend the existing owner at the lowest layer that proves the behavior, and repeat coverage only for a distinct risk the lower layer cannot show.
- Keep tests understandable, stable and as fast as possible: deterministic input, state signals instead of elapsed-time waits, distinct boundaries instead of unnecessary permutations.
- Security, data-integrity and real-integration tests (real DMS, root-level provisioning, first-start gate) stay; consolidate them only when a named retained test keeps the same guarantee.

## Coordination and evidence

- Before changing a file, check the current workflow claims and coordinator ledger (for example a local `COORDINATOR.md`). An active owner refreshes its claim timestamp at least every two hours; a claim not refreshed for more than two hours is orphaned and may be taken over, with the takeover recorded in the ledger. When the ledger is unavailable or ownership is uncertain, coordinate first; never overwrite another agent's uncommitted changes.
- Keep changes inside the assigned file scope. Do not use `git add .`, stash, checkout or reset to clear another agent's work. Commit only when explicitly authorized by the integrator, with a selective file list.
- Report tested scope precisely: targeted tests, simulated-adapter tests, live-DMS integration, and release-image checks are different evidence. Do not call a full first start proven merely because a narrower integration gate is green. A skipped check is not a passed check.
- Call a state "technically verified" or "production ready" only when every defined mandatory check is positively proven. `Unknown`, `Not measured` and an image digest that is merely declared are not a pass. Keep three claims apart: mail server reachable, technical checks passed, production readiness proven (`production_ready` in `app/services/onboarding_progress.py`).

## Language

English is mandatory for everything the repository ships or documents: UI texts, API messages and error texts (including `TechnicalError` messages and the `functional_error`/`technical_error` texts), log lines, console output, code comments, identifiers, docstrings, test names, commit messages and all documentation in `docs/`. No German in application strings or documentation, also not as a translation source: a text exists once, in English. Chat with the user may be German; nothing of it enters a file. Existing German text found while working on a file is translated in that change, and a change never adds new German text. Contract artifacts under `.agents/contracts/` follow the same rule for text a user can read; enumerated status values that the code matches against change only together with their code and tests. The local spec under `.kiro/specs/` (Git-ignored and no longer tracked since commit 5234ff5, so other clones do not have it) is written in German and is outside this rule: do not translate it as a side effect of another change, and add new spec text in the language of the file it joins.

## GUI, application and DMS adapters

- The web GUI and REST API are separate inbound adapters for the same typed application use cases. Keep authorization, setting rules, staging, review, Apply and adoption decisions in the application. Web views call application services through `ctx.services`; they do not call the local REST API or access DMS adapters or persistence directly.
- Build settings forms and views from canonical logical keys, typed metadata, allowed actions and application results. DMS environment names, file formats, codecs, probe protocols and internal operation parameters belong in the versioned DMS adapter. Do not copy those details into routes, templates or browser code.
- When a DMS release renames a parameter or changes its representation without changing its meaning, keep its logical key, application and API contracts, and GUI stable. Update the versioned mapping, any corresponding static Compose pointers, and the adapter and integration checks. If the setting's semantics change, expose that change through the application contract and its metadata. Change the GUI only when the user-facing functionality or an existing control cannot represent the new contract.

## Deployment and configuration

- The Compose stack has two long-running containers (`manager`, `mailserver`) and one **one-shot** job, `dms-prepare`. `dms-prepare` hands the manager its directories and keys and links the managed files into the DMS config root; it needs no domain, hostname or DMS. The end-user flow is exactly `docker compose up -d`, then the setup wizard, then a running mail server whose checks the wizard reports: no second host command and no profile. This rule is the first-start flow and stays unchanged. "No confirmation" means no extra manual host activation step; the wizard's own confirmations (summary activation, Continue after the recovery-package export, postmaster password entry) stay. Do not introduce a queue sidecar, a Docker socket, a DMS entrypoint or command override, or a second job. See [First start](docs/first-start.md) and [`docker/docker-compose.yml`](docker/docker-compose.yml).
- Hostname, mail domain, postmaster and TLS are entered **only in the wizard**. The **manager alone writes** the DMS start configuration: one value file per setting below `docker/mailserver/managed/start/` (`<NAME>`, bare value, no newline), the postmaster account with the wizard password hash, the self-signed certificate and the quota master account. It uses the versioned adapter start set (`app/adapters/v17/start_set.py`) and `app/services/dms_start_writer.py`. Later managed setting changes also go through the manager's GUI/apply path, not through hand-edited deployment files. A later change of a start setting (apply class `mail_server_recreate`) takes effect only after an **operator step** that the manager shows and never runs itself (no Docker socket, no new privilege): `docker compose up -d --force-recreate mailserver` in the `docker/` directory. A plain `docker compose restart` does not apply start settings consistently: DMS skips most of its setup, starts daemons from the new values and keeps the old configuration (gate SS-03); only the recreate is supported; until the operator step is done the manager reports Recreate_Pending or Applied_Unverified, never Effective without an observation, and it shows no recreate command while a write is running.
- DMS reads the value files through fixed `<NAME>__FILE=/tmp/docker-mailserver/managed/start/<NAME>` pointers in the Compose file (the pinned DMS image resolves `__FILE` variables at every container start) and reads them when the container is created and starts successfully for the first time (`restart: always`, Docker backoff of up to about one minute, until the wizard has written the files); a later plain restart of the configured container does not re-apply changed value files, a recreate does (see the operator step above). Before the wizard has written them DMS shows as restarting; show that honestly. The pointers must equal `value_file_pointers()` of the adapter; `tests/deploy/test_compose_policy.py` enforces it. The value files carry **no secrets**; a proposed secret value needs a new explicit security decision. Reject symlinks, non-regular files, foreign-writable targets and invalid values; write atomically. The manager mounts the DMS config root read-only, because DMS runs `user-patches.sh` from it as root; `dms-prepare` creates the `<name> -> managed/<name>` links instead.
- Never place DMS functional settings in `docker-compose*.yml` or another operator-maintained DMS environment file. Compose carries images, volumes, ports, networks, the security settings and the static `__FILE` pointers. The DMS version and image digest come from the release metadata (`app/adapters/dms_release.json`), and the policy test pins the Compose image to it; end users set neither. `DMS_MANAGER_TRUSTED_PROXIES` and `DMS_MANAGER_ALLOWED_ORIGINS` stay as optional, empty defaults. The adapter defines the mapping of managed settings to DMS variables.
- `dms.env`, `dms-bootstrap`, the `dms` profile and `tools/activate-dms.sh` are unsupported and must not be reintroduced. Under the pre-1.0 rule (no legacy compatibility, see the SQLite policy below) the manager does not detect, read, convert, delete or provide a recovery path for artifacts from those former setup flows. Keep the first-start integration gate against the real DMS (`tools/integration-gate/first-start/run.sh`); do not infer its result from unit tests.
- Keep manager credentials in separate secret files, never in the DMS value files. New keys are created with owner `10001:10001` and mode `0400`. Valid pre-existing key material must not be overwritten, rotated, `chmod`-ed or `chown`-ed automatically. `dms-prepare` accepts an existing key only with mode `0400`, `0600` or `0440` and owner `10001` (or root for `0440` in the manager group); any other mode, such as `0644` or `0660`, or a foreign owner stops the job with the path and a correction command. A key readable by others, a foreign owner, or an unreadable or invalid key is a startup error that names the file, the observed mode or owner and the exact recovery step (`app/provisioning/keys.py`). The Compose file sets no `*_KEY_FILE` variable: the image fixes `DMS_MANAGER_SECRETS_DIR=/srv/manager-secrets`, the manager resolves `session-key` and `backup-key` there, and `tests/deploy/test_compose_policy.py` keeps both the image setting and the mount; do not add Compose entries for it. The Zero-Config key path counts as demonstrated only with `tests/test_manager_without_dms.py` (directory fallback) and the first-start gate check `FS-02-up-and-manager-healthy` of `tools/integration-gate/first-start/run.sh` (real Compose stack, no key variable).
- Queue monitoring reads Postfix `public/showq` through the manager's existing `postdrop` group and a read-only directory mount. There is **no additional queue container**. `cap_drop: ALL`, `no-new-privileges` and a read-only manager root remain required. A read-only bind mount does **not** prevent commands to Unix sockets; the broader group access is an accepted, documented risk. Failed or incomplete reads must show *Unknown/Unavailable*, never a fabricated zero. See [Mail queue](docs/features/mail-queue.md) and [Security](docs/security/overview.md).
- Compose files by purpose: `docker/docker-compose.yml` is the versioned file for end users. `docker/docker-compose-dev.yml` is the maintainer's test stack on a VPS with a real domain. `docker/docker-compose-dev-local.yml` is the local build on this VM. Both dev files are Git-ignored because they can hold sensitive values; never stage, commit or version them, and never remove their ignore lines.
- The dev files are not evidence that CI checked the development stack. Keep the corresponding queue and security configuration consistent where a dev file exists, but report a skipped/missing dev comparison as an evidence gap, not a pass. `tests/deploy/test_compose_policy.py` covers `docker-compose-dev.yml` and `docker-compose-dev-local.yml`, but collects those checks only where the Git-ignored file exists and prints no skip: a missing dev file means parity was not checked, in CI always. Check claims before editing any Compose file.
- Spec conflicts: where `.kiro/specs/` or another older text still demands `dms-bootstrap`, the `dms` profile, `dms.env`, a host activation command or SQLite migrations before 1.0, this file and the code win. Never reintroduce a removed mechanism from such text; report the contradiction and fix the spec or contract instead.
- `managed/` (`docker/mailserver/managed`) is `root:10001` mode `1775` (sticky); `dovecot-quotas.cf` in it is root-owned and deliberately rewritten in place, not atomically, with a recovery record (`app/config/inplace.py`, [Security](docs/security/overview.md)). Do not simplify these rights or the quota write path (atomic rename, `chmod`/`chown`, another owner) without a new live integration and security proof. `nosymfollow` is not in `docker/docker-compose.yml` and cannot be set there, so the risk of manager-planted symlinks for the DMS process is accepted and documented, not solved: never describe it as mitigated.

## SQLite schema and backup policy

- Before 1.0 there is no legacy compatibility or migration: no SQLite upgrade mechanism and no detection, conversion or preservation of older database formats or artifacts from removed setup flows. The application initializes a new database directly from the current schema in `app/db/sqlite/schema.py` and refuses a non-empty database with a different schema without modifying it. During development, the operator may discard an incompatible development database and start with an empty one.
- Starting with the 1.x release line, supported schema upgrades require a versioned migration framework with tests for the supported upgrade paths.
- Before replacing the live database during restore, verify SQLite integrity, foreign keys and an exact match of the current schema fingerprint in the decrypted staging database. Reject damaged or schema-incompatible backups before any live-database change. Keep the backup encryption and safety-copy behavior.

## Repository layout rules

- User-facing documentation is Markdown in `docs/`, built with Zensical (`zensical.toml`). Never create AsciiDoc, `src/docs/`, arc42 or docToolchain files.
- `docs/` holds user documentation. ADRs, architecture notes, roadmap, test results, reports, investigations and agent output belong under `.agents/`; most of that tree is local and Git-ignored. Do not cite an ignored `.agents/` file as the sole authoritative reference in versioned instructions: other clones cannot open it.
- `.agents/` is ignored by Git except `.agents/contracts/` and `.agents/reference/`. Contracts hold versioned interfaces; reference holds selected, reviewed, durable internal guidance. Do not copy reports, task records, superseded decisions, or archive material wholesale into `.agents/reference/`.
- Node.js is a development tool only; the runtime image has none.
