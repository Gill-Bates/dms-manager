# ADR-004: Zero-configuration first start (manager first, generated `dms.env`)

Status: superseded. This record preserves the historical decision of 2026-11-29; it is not the current first-start contract. See [AGENTS.md](../../AGENTS.md) and [Requirement 52](../../.kiro/specs/dms-management-platform/requirements.md#requirement-52-automated-dms-first-start).

Relation to earlier ADRs: ADR-001 (two-container architecture, model M2b) stays valid and unchanged. ADR-002 (automated first provisioning, job `dms-bootstrap`) is amended: its start order and input path are superseded as described below; its text is not rewritten. Historical gate results (`gate-result-17.0.0`) are not touched.

Spec changes: `.kiro/specs/dms-management-platform/requirements.md` (3.1, 3.5, 12.10, 12.11, 27.5, 41.10, 41.14, 42.1, 42.17, 43.23, 45.10, 45.11, 45.13, 52.2, 52.7, 52.11, 52.21 to 52.23, 52.26, 52.28 to 52.31), `design.md` (section "Erststart Variante B") and `tasks.md` (task 27).

## Decision

Variant B: the manager starts first with no domain, hostname or key prepared by hand. DMS is provisioned after the onboarding wizard. Variant A (minimal DMS with an internal setup identity) is rejected because it conflicts with 52.7 and 52.9 (real domain, no placeholder accounts) and would leave a setup identity to migrate.

| Id | Decision | Conditions |
|---|---|---|
| D1 | Approved. The entrypoint override and `dms-start.conf` are removed. | The official DMS start chain stays unchanged; existing data and configuration are kept on migration. Requirements 3.1, 3.5 and 52.3 stay in force. |
| D2 | Approved in changed form (the proposal that the operator copies the file is rejected). | `dms.env` is a machine-generated data file. The manager writes it automatically to a fixed persistent path that Compose reads as `env_file`. Nobody copies, moves or edits it. |
| D3 | Approved with change. | `dms-prepare` prepares the manager. `dms-bootstrap` and `mailserver` run under the Compose profile `dms`, after the wizard. One displayed host command (`tools/activate-dms.sh`) is accepted; it must work with the real file path and check completeness before DMS starts. |
| D4 | Approved. | Domain, FQDN and TLS are entered only in the wizard. `env_file` does not interpolate `hostname:`, so the hostname comes from the same generated state without a second leading source. |
| D5 | Approved. | Keys are generated only on a provably new installation and never silently regenerated on an existing one; recovery export is a confirmed wizard step. |
| D6 | Approved. | Wizard input is only staged (no implicit initial adoption, no early snapshot); apply, audit and verification are not bypassed. |
| D7 | Approved. | `export-deployment`, `read-deployment-state` and the public API contract are extended additively and consistently; existing contract tests must pass. Status: not yet implemented in the contract. |
| D8 | Approved. | GUI states at least: setup required, DMS not started, configuration generated, activation pending, activation failed, DMS verified operational. |
| D9 | Approved as a product goal; prepare only. | A pinned manager image without `release_token` on the operator side; the token only in the secure CI build. Licence, distribution and secret protection are checked first. Nothing is published by the agent. |

## Security assessment

- The removed override sourced a manager-writable file as shell in the DMS container. Only names were checked; loader variables such as `LD_PRELOAD`, `PATH` or `BASH_ENV` would have given code execution as root in DMS (derived from the code, not executed). The gate evidence for 12.10 and 12.11 did not cover this path.
- `dms.env` is read by Compose on the host as data and not executed in any container. Writing and reading are limited by an adapter allowlist and a character whitelist; symlinks, special files, group- or world-writable files and oversized files are rejected. Evidence that data parsing differs from script execution: `tests/provisioning/test_start_artifact.py`.
- Residual risk: a compromised manager can change allowlisted values in `dms.env`. `tools/activate-dms.sh` and `verify-start-artifact` check the file before DMS starts; the change is not applied without the operator command.
- Unchanged: M2b mount and rights model, `nosymfollow` requirement, no Docker socket, no added capabilities, `cap_drop: ALL`, read-only manager root, two long-running containers (one-shot jobs are allowed).

## Alternatives considered

- Keep and harden the entrypoint override: needs a release of 3.1, 3.5, 52.3 and 12.10, keeps a duplicated start command. Rejected.
- Derived DMS image: forbidden by 3.2.
- `env_file` pointing at the manager-writable path without an operator command: accepted in the approved form only together with the pre-start check of D3.
- Start of DMS by the manager through the Docker socket: forbidden by 3.6, 3.7, 45.12.

## Consequences

- Plain `docker compose up -d` starts the manager and the one-shot `dms-prepare`. It does not start the mail server; an existing running container stays untouched.
- Existing installations run no new first-run provisioning; keys and `dms.env` are never overwritten.
- The wizard states are not a new data model: they derive from the owners of each setting (`app/services/config_lifecycle.py`).

## Open points (not part of the approval)

- Verification against the real DMS 17.0.0 (first-start gate `tools/integration-gate/first-start/`) has not been run; the production verification probe is not wired, so the verified state stays unknown outside tests.
- First-start blocker: on a plain first start the manager cannot yet write `dms.env` into `mailserver/managed` (ownership), and `dms-bootstrap` sits behind the profile that needs `dms.env`. The user decides the direction (`.agents/OPEN_TASKS.md`).
- The development stack mounts the DMS configuration root writable and without `nosymfollow` locally; the cause is unresolved and ADR-001 wording is not met there.
- Capability matrix lacks five start variables (`ENABLE_FETCHMAIL`, `ENABLE_GETMAIL`, `ENABLE_MANAGESIEVE`, `ENABLE_POSTGREY`, `ENABLE_SPAMASSASSIN`); they stay unverified.
- `dms-start-set.md` in the docs archive still mentions the removed `dms-start.conf` path.
