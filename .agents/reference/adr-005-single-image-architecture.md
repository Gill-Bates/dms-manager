# ADR-005: Single-image architecture (Decision_Record of the single-image spike)

Status: accepted on 2026-12-10 (section 11): Option_Single, Variant_L.

Basis: manager revision `758ba07d68416c74681410a919d9fa946d45294e`, DMS 17.0.0 `sha256:95c253916e477c3dcd5caadf182978489f40cfdb29d694ca2bc6a0b51915bbe2`. Spike area: `tools/spike/single-image/`, `tools/integration-gate/single-image-spike/`. Time box 24 h, used about 6.7 h (see `.agents/tasks/single-image-spike/hours.md`).

## 1. Evidence base and its limits

Evidence classes are kept apart. "Real image" means a check ran in containers of the built spike image on the pinned DMS 17.0.0 image through `tools/integration-gate/single-image-spike/run.sh` under `tools/run-limited.sh`. "Unit" means pytest without a container. A check that did not run is `not_executed` and is never a pass.

| Evidence file (under `.agents/tasks/single-image-spike/`) | Groups | Class | Note |
|---|---|---|---|
| `evidence-20261210T112147Z-198187.json` | START, LIFECYCLE, CLAMAV, SECURITY | real image | final run on the final spike area (hash `3d8ce6d3...`, same as Checkpoint C): 61 passed, 6 failed, 4 not executed (`VARIANT_R.*`, `CLAMAV.message-size-limit`); the six failures are the points marked failed or open in 1.2 |
| `evidence-20261209T201027Z-1421642.json` | START, CLAMAV, SECURITY | real image | Checkpoint C run; LIFECYCLE not executed there |
| `evidence-20261209T151815Z-841168.json` | START (partial), LIFECYCLE | real image | Checkpoint B run, before tasks 12 to 15 changed executor and overlay |
| `evidence-20261209T141411Z-415225.json` | START | real image | Checkpoint A |
| unit tests (`uv run --no-sync pytest tools/spike/single-image`) | executor, probe, overlay | unit | 133 passed (also in the final check) |

### 1.1 Deviation: clean committed state
Nothing was committed or staged by the spike agents. The image is built from `git archive` of `758ba07` plus the spike area; each evidence file records the content hash of the spike area. The integrator committed parts of the spike area during the work (for example `fe65354`, `d3ac935`); the hash, not the commit, identifies the tested state. The comparison base `758ba07` is older than the current `HEAD` (later commits changed `app/`, for example the removal of the Deployment_Export); the Removal_Catalogue in section 8 was searched against the current working copy.

### 1.2 Results per criterion
Class is "real image" unless stated. "Open" means shown not to hold or not proven.

| Req | Check | Result |
|---|---|---|
| 2.1 to 2.5 | build on pinned digest, ENTRYPOINT/CMD inherited, separate Python 3.14, programs registered, no token in layers | passed (`BUILD.*`, `START.programs-registered`). `BUILD.entrypoint-cmd-inherited` failed once in the Checkpoint C run only because the DMS base image had been removed from the host during the run |
| 2.6 | size, build time, private repository dependency | image 751,135,360 bytes versus DMS 654,937,647 bytes (+96.2 MB); cold build 35 s (`SPIKE_BUILD_NO_CACHE=1`, Checkpoint A), 111 s in the Checkpoint C run; the build needs the private `Gill-Bates/python-libraries` repository through a BuildKit secret (token); the build without that access was not tested |
| 3.1, 3.2 | bootstrap on empty volumes, valid keys unchanged, unsafe key blocks the manager with a complete message | passed |
| 3.3, 3.4 | runtime configuration, wizard served, DMS stopped before the wizard | passed |
| 3.5 | wizard, Setup_Marker, DMS start without a second host command; fingerprint equals a Reference_Container | passed (`LIFECYCLE.wizard-and-dms-start`, `LIFECYCLE.fingerprint-equals-reference`) |
| 3.6, 3.7 | abort after the wizard: no DMS program running, manager and executor running, container not restarted, failure shown | passed (`LIFECYCLE.abort-after-wizard`) |
| 3.6, 3.7 | abort before the wizard | open: isolation holds (no running program, failure file written), but the manager shows no DMS failure before the wizard (pages redirect to the wizard). Judged a display gap of the overlay |
| 3.7 | abort with running services | partial: the patched `_shutdown` stops 8 running programs (passed), but an abort that ends `start-mailserver.sh` in-process while daemons run was not induced (an invalid Dovecot override did not abort DMS; the second-process emulation cannot end the script) |
| 3.6 | corrected retry after an abort with started daemons (second `_setup()` on a changed file system) | open, not proven (`LIFECYCLE.retry-after-abort` failed because of the emulation). Per requirement 10.5 this is a material counter-argument until it is shown |
| 3.9 | restart with and without Setup_Marker | passed |
| 4.1 to 4.3 | mailbox through the GUI Change_Set flow, IMAP login, delivery, no restart | passed (`LIFECYCLE.mailbox-via-gui`) |
| 5.1, 5.2 | `services.clamav.enabled` through staging, executor, observation | passed; Effective only from the executor observation |
| 5.3, 5.7 | ClamAV_Cycle fingerprint per step against a fresh Reference_Container | failed in one source: `clamav.lib_clamav` after OFF (the spike keeps the link target directory `clamav:clamav 755`, a fresh OFF container has none). Steps 1, 3 and the restart (step 4) equal the reference. Checks `CLAMAV.fingerprint-step2`, `CLAMAV.cycle-via-apply-path` and `CLAMAV.failed-apply-recovery` therefore failed |
| 5.4 | EICAR | passed: rejected in every ON step and after the restart (`554 5.7.1 ... FOUND VIRUS`), accepted in OFF |
| 5.5 | restart without `_setup_adjust_state_permissions` error, fingerprint unchanged | passed |
| 5.6 | Patch_Inventory covers every cleanup (`antivirus.conf`, Amavis bypass, logrotate, group `_rspamd`, `lib-clamav`) | inventory complete (section 3). Necessity of each single cleanup was not isolated by removing it; only the sum is proven by the equal fingerprints |
| 5.8 | `mail.message_size_limit` through the same flow | not_executed (optional task 14.3, tool-call budget of slice C2) |
| 6.1, 6.2, 6.4, 6.6 | no accepted message lost, queued messages keep ID and content, Mail_Baseline_Data unchanged, integrity passes together with the fingerprint | passed in all four steps (504, 3, 694 accepted messages in steps 1 to 3) |
| 6.3 | failed apply (clamd made non-executable): services recover, fingerprint equals the state before | services recovered at once (0 s after the GUI answer), `ENABLE_CLAMAV` restored; fingerprint deviates only by `lib_clamav` (same cause), so the check failed. Proposed recovery deadline: 120 s |
| 6.5 | interruption per variant, Variant_L | step 1: port 25 16.2 s, 587 4.6 s; step 2 (OFF): 0 s; step 3: 25 and 587 39.8 s; IMAP 993 never dropped (sampling every 0.5 s, so the values are bounds). Variant_R: not executed |
| 7.1 to 7.3 | Variant_L executed with Patch_Inventory | passed as inventory (section 3) |
| 7.4, 7.5 | Variant_R | not_executed, therefore **not accepted** (7.5). Reason in section 5 |
| 8.1 to 8.3 | UID 10001, all capability sets empty, `NoNewPrivs 1`, from `/proc/<pid>/status` | passed |
| 8.4 | no write access to executable DMS start files, separate program and runtime paths | passed (37 paths measured as UID 10001: config root, `user-patches.sh`, `postfix-main.cf`, `postfix-master.cf`, `dovecot.cf`, Rspamd overrides, `/usr/local/bin`, Supervisord configuration, spike files, `/opt/dms-manager/app` and venv, active start value files refused the write) |
| 8.5 | no Supervisord control socket access | passed |
| 8.6 to 8.8 | catalogue-only operations, peer UID check, no shell, no free paths or programs | passed (`SECURITY.neg-protocol-refusals`, `neg-foreign-uid`, `neg-no-effect-of-refused-requests`) |
| 8.9, 8.10 | enforced bounds and measured effects kept apart; effects measured for clamav-on and clamav-off | passed: zero deviations from the expected effects in every step (one `apply steps` line per apply) |
| 8.11 | Root_Consumed_File inventory | passed, table in section 4 |
| 8.12 | manager writes only structured staging for start values; active files not writable | passed |
| 8.13 | validate into a root-owned place, no manager-planted link followed, no swap window | passed for start values (150 applies against a swap race, staging parent replaced by a link). **Risk 8.13 closed for all four managed files by Way D and for `dovecot-masters.cf` by D24 (task 49.9b, D23), live proof pending (final gate: START, LIFECYCLE, HANDLERS, SECURITY, CLAMAV).** The account, alias, regexp and quota files are created empty `root:10001` 0640 by the bootstrap and written only by the executor (`install-managed`) after root-side validation of the manager's staged copy, so a compromised manager cannot inject malformed lines, control characters or links into files root processes parse. It can still request valid but unwanted accounts, which is its job. Assumption: the executor imports `app/` as root (`docker/image/executor.py`); this is safe only because the `app/` tree is root-owned (`COPY --chmod=u=rwX,go=rX` without `--chown` in `docker/Dockerfile`), and a Dockerfile change must not make it manager-writable. Residual limits: after an executor crash during a quota rewrite the file can stay unrecovered until the next executor start or quota install, which repairs it; `dovecot-masters.cf` is written only by the root bootstrap from `quota-master.json` as `root:10001` 0640 (D24), so that gap is closed too; `dovecot-quotas.cf` is `root:10001` 0640 since D23, written only by the executor in place on the same inode (never renamed) |
| 8.14 | no Docker socket or API | passed |
| 8.15 | negative and hostile checks in throwaway containers | passed: no root code execution, including a planted `pipe` transport and a planted patch script (refused) |
| 8.16 | security comparison | section 4 |
| 9.x | gate script, evidence JSON with digest, commit, time; unit and integration kept apart | passed; the evidence field `patch_inventory` stays empty, `patch-inventory.md` is the inventory |
| 10.3 | patches applied to a second DMS release | not executed; update-effort ratings in section 6 are **not verified** |

## 2. Findings that weigh on the decision
1. Requirement 8 is met in the measured form (no finding triggers requirement 10.4).
2. Requirement 3.6 and 3.7 are met for the abort after the wizard. The retry after an abort with started daemons is not proven (requirement 10.5 applies until it is).
3. The ClamAV_Cycle works through the unchanged Apply engine, but not without one failed source (`lib_clamav`) and not without the depth 2 patch of `error.sh` plus wrappers with Reproduced_Logic. Requirement 10.6: the highest-depth element is a small reproduced function (11 lines in shape of `mail_state.sh`, one directory). It was not isolated whether the cycle needs it; the owner should treat requirement 10.6 as possibly triggered.
4. The Variant_L apply interrupts SMTP for tens of seconds per ON switch (Rspamd restart), not the mail data.
5. Variant_R was not executed and is not accepted.

## 3. Patch_Inventory
Depth: 0 none, 1 hook, wrapper or Supervisord configuration, 2 change of `start-mailserver.sh`, `error.sh` or a setup script, 3 reproduced setup function. Full file list with lines and evidence: `.agents/tasks/single-image-spike/patch-inventory.md`. The line counts of the reproduced DMS lines in this section are estimated from the wrappers, not counted at the DMS sources (D25).

| Item | Count / lines | Depth | DMS-update effort (not verified, see 10.3) |
|---|---|---|---|
| DMS files changed | 2: `dms-services.conf` (1 line, `autostart=false` of `mailserver`), `helpers/error.sh` (`_shutdown`, failure state and the durable restore marker `<tls>/.dms-restore-needed`, +33/-3 plus the later fixes) | 1 and 2 | `dms-services.conf`: low, re-check one line. `error.sh`: medium; the build checks the v17.0.0 hash and fails on any other file, so every DMS release needs a manual re-port. Other callers of `_shutdown` now stop only themselves and no longer signal PID 1 |
| DMS functions called as they are | `_early_variables_setup`, `_rspamd_get_envs`, `__setup__security__clamav`, `__rspamd__setup_clamav` | 1 | medium: they are private functions without a stability promise and depend on `DMS_AMAVIS_FILE` through dynamic scope and on `RSPAMD_*_D` read-only variables |
| New wrappers and hooks | `spike-init`, `manager-launch`, `clamav-common.sh`, `clamav-on`, `clamav-off`, Supervisord `spike.conf` | 1 | low to medium |
| Reproduced_Logic | `lib-clamav` link and move (one directory, shape of `mail_state.sh` 76-100), cleanups for Amavis bypass, logrotate copies, `antivirus.conf`, group `_rspamd`, a `_shutdown` override inside the wrappers | 3 (lib-clamav), 1 (cleanups) | high for the reproduced part; each cleanup mirrors a DMS line that DMS releases may change |
| Removed Debian package | `step-cli` (`dpkg --purge` in `docker/Dockerfile`; removes its 26 Go scan findings, 25 with a fix and `go-jose/v3` without) | 1 | low if the search below stays empty. After every DMS update rerun it in the new image and keep the purge only while it finds no call: `grep -rInE 'step(-cli\|-ca)?[[:space:]]+(ca\|certificate\|crypto\|path\|oauth\|ssh)\|step-cli\|step-ca' /usr/local/bin /usr/local/lib /etc/supervisor /etc/cron* /etc/logrotate.d /etc/postfix /etc/dovecot /etc/rspamd /opt/dms-image /opt/dms-manager/app`, plus `grep -rIwn step` over the same paths without comment lines, and `dpkg -S /usr/bin/step-cli` to confirm the package. Result on 2026-12-10 (DMS 17.0.0): no call; the self-signed certificate is written by the manager. Proof: first start with TLS in the product gate |
| Pristine store (HD3) | `docker/image/pristine.py`, `/opt/dms-image/pristine/` (`root:root`, files `0444`, 412 entries, 13 trees: `/etc/amavis`, `clamav`, `cron.d`, `cron.daily`, `cron.weekly`, `dovecot`, `fail2ban`, `logrotate.d`, `opendkim` (absent in the base, recorded as absent), `opendmarc`, `postfix`, `postgrey`, `rspamd`) | 1 | low to medium. The trees are the Effect_Bound trees of the executor plus those DMS `_setup()` edits (Postgrey, Fail2ban, cron). The Dockerfile pins the SHA-256 of `manifest.json`, so a DMS update fails the build until the hash is re-taken after checking the new tree. The executor restores the trees (links are never followed, store must be root-owned) before `start-dms` when a failure state exists, because `_setup()` is not idempotent (requirement 3.6: `protocols = lmtp imap imap`, a second `check_policy_service`). `/etc/supervisor` is excluded: supervisord runs from it. Single files (`/etc/dms-settings`, `/root/.bashrc`, `/etc/aliases`) are not covered; the HD3 handler copies share this store |
| Privileged_Executor | about 860 lines Python, 3 operations plus the handlers | own code | owned by this project; grows with every new runtime operation |
| Loader entry, user `dmsmanager` | 2 files | 0 | none |

Not changed: `ENTRYPOINT`, `CMD`, `start-mailserver.sh`, all other `target/scripts` files.

Handler H1 (`services.postgrey.enabled`, task 49.6, `.agents/tasks/single-image/handler-design.md` section 4):
| Item | Lines | Depth | DMS-update effort (not verified) |
|---|---|---|---|
| DMS functions called as they are: `__setup__security__postgrey` (`setup.d/security/misc.sh`), `_reload_postfix` (`helpers/utils.sh`), `_early_variables_setup` | 0 copied | 1 | medium: private functions without a stability promise; `__setup__security__postgrey` appends the policy fragment on every call |
| New files `dms-common.sh`, `postgrey-common.sh`, `postgrey-on`, `postgrey-off` in `/opt/dms-image/wrappers/` | 4 files | 1 | low |
| Reproduced: fragment removal `sed` before the DMS call and on OFF (mirrors `misc.sh:30`, the text `, check_policy_service inet:127.0.0.1:10023`) | 1 line | 3 | medium: re-check the fragment text after every DMS update |
| Reproduced: per-directory state link `/var/lib/postgrey` to `/var/mail-state/lib-postgrey` (shape of `mail_state.sh:76-101`, idempotent) and its chown to `postgrey` (`mail_state.sh:124`) | about 15 lines | 3 | medium: same shape as the ClamAV link; the shared helper is `dms_link_state_dir` |
| Service control: `supervisorctl start|stop postgrey`, port 10023 wait (startsecs is 0, so RUNNING alone proves nothing) | 3 lines | 1 | low |
The greylist database and the link stay after OFF, like the ClamAV database (section 11 a). ON without `/var/mail-state` is refused with a reason (HD9).
Handler H2 (`spam.greylisting.enabled`, `spam.learning.auto.enabled`, `spam.move_to_junk.enabled`, `spam.check_authenticated.enabled`, task 49.6, handler design section 5):
| Item | Lines | Depth | DMS-update effort (not verified) |
|---|---|---|---|
| DMS functions called as they are: `_setup_spam_to_junk` (`setup.d/security/misc.sh`), `__rspamd__setup_learning`, `__rspamd__setup_greylisting`, `__rspamd__setup_check_authenticated` (`setup.d/security/rspamd.sh`), `_rspamd_get_envs` (`helpers/rspamd.sh`) | 0 copied | 1 | medium: private functions; the learning and move-to-Junk functions append blocks on every call |
| New file `rspamd-apply` (convergent wrapper, its own counter wrapper) in `/opt/dms-image/wrappers/` | 1 file | 1 | low |
| Neutralising by the HD3 store: `greylist.conf` and `settings.conf` are copied back from `/opt/dms-image/pristine/tree/etc/rspamd/local.d/`; the `imap_sieve` value is read from the pristine `20-imap.conf` | about 12 lines | 3 | low: no DMS text is copied, the store is re-taken per DMS update |
| Reproduced: awk filter that drops the top-level blocks `sieve_script learn_spam`, `learn_ham`, `spam_to_junk` and the comment line `# Moves e-mails marked with spam headers into Junk` from `90-sieve.conf` (HD1, matched by block name and that comment text) | about 15 lines | 3 | medium: re-check the block and comment text after every DMS update |
| Reproduced: removal of `learn-{spam,ham}.{sieve,svbin}`, `70-spam_to_junk.{sieve,svbin}`, the `rspamc` link in `sieve-pipe`, and the two `touch` lines of `_setup_post` | 5 lines | 3 | low |
| Service control: `dovecot reload`, `supervisorctl restart rspamd` (HD4) and a wait for the Rspamd controller port 11334 (startsecs is not proof) | 4 lines | 1 | low |
Before `/CONTAINER_START` exists the wrapper changes nothing, because the first DMS start applies the values (HD6, design D6). Keys that need Rspamd report null (not applicable) while `ENABLE_RSPAMD` is not 1 (design D7). Observation: `rspamadm configdump greylist|settings`, the Dovecot files and the compiled Sieve files with Rspamd and Dovecot RUNNING; Dovecot behaviour under `dovecot reload` is not measured (design D10).
Handler H3 (`postfix-apply`, task 49.6, wrapper `docker/image/wrappers/postfix-apply`):
| Item | Lines | Depth | DMS-update effort (not verified) |
|---|---|---|---|
| DMS functions called as they are: the `setup.d/security/misc.sh` Postfix functions sourced by the wrapper | 0 copied | 1 | medium: private functions without a stability promise, one-shot or destructive, so the owned parameters return to pristine first |
| New file `postfix-apply` (convergent wrapper) in `/opt/dms-image/wrappers/` | 1 file, 123 lines | 1 | low |
| Reproduced: size limits of `postfix.sh` and `dovecot.sh` of DMS v17.0.0 without their appending parts (`message_size_limit`, `mailbox_size_limit`, `virtual_mailbox_limit`, the Dovecot `quota_*_size` sed and the whole-MB unit) | about 20 lines | 3 | medium: re-check the parameter names and the unit rule after every DMS update |
| Reproduced: the `sedfile` line of `_setup_postfix_early` (`setup.d/postfix.sh`) that appends `, reject_unknown_client_hostname` to `dms_smtpd_sender_restrictions` for `POSTFIX_REJECT_UNKNOWN_CLIENT_HOSTNAME=1`. `pfx_apply_reject_unknown_hostname` reads the parameter with `postconf -h`, removes the token and appends it again when wanted, so it is idempotent and keeps the `check_sender_access` entry `_setup_postfix_late` may prepend; the parameter is never reset to pristine | about 8 lines | 3 | medium: re-check the parameter name and the token text after every DMS update |
Handler H4 (`srs-apply`, task 49.6, wrapper `docker/image/wrappers/srs-apply`):
| Item | Lines | Depth | DMS-update effort (not verified) |
|---|---|---|---|
| DMS functions called as they are: `_setup_SRS` (`setup.d/postfix.sh`), `_reload_postfix`; state directory link through the shared `dms_link_state_dir` | 0 copied | 1 | medium: private functions |
| New file `srs-apply` (convergent wrapper) in `/opt/dms-image/wrappers/` | 1 file, 121 lines | 1 | low |
| Reproduced: the `SRS_DOMAIN` and `SRS_EXCLUDE_DOMAINS` seds on the postsrsd defaults file, written before `_setup_SRS` runs | about 8 lines | 3 | medium: re-check the variable names in the defaults file after every DMS update |
Handler H6 (`services.pop3.enabled`, `services.managesieve.enabled`, wrapper `docker/image/wrappers/dovecot-apply`):

| Item | Lines | Depth | DMS-update effort (not verified) |
|---|---|---|---|
| New file `dovecot-apply` (convergent wrapper) in `/opt/dms-image/wrappers/`; restarts `dovecot` and waits for ports 995 and 4190 | 1 file | 1 | low |
| Reproduced: the `protocols` and `port = 995` seds of `_setup_dovecot` and the `protocols`/`sieve = no` seds of `_setup_dovecot_sieve` (`setup.d/dovecot.sh`, v17.0.0); `20-managesieve.conf` comes back from the HD3 store | about 6 lines | 3 | medium: re-check the sed patterns and the Debian `20-managesieve.conf` after a DMS bump |

Compose publishes 995 and 4190 for these switches (owner decision 2026-12-22, amends E3); 110 stays unpublished.

Handler H5 (`reports-apply`, task 49.6, wrapper `docker/image/wrappers/reports-apply`):
| Item | Lines | Depth | DMS-update effort (not verified) |
|---|---|---|---|
| DMS functions called as they are: `_setup_logrotate`, `_setup_mail_summary`, `_setup_logwatch`, `__rspamd__setup_logfile` | 0 copied | 1 | medium: private functions that append on every call, so the image copies of `logwatch.conf`, `clam-update.conf` and the fail2ban logrotate file are restored first (pristine store) |
| New file `reports-apply` (convergent wrapper) in `/opt/dms-image/wrappers/` | 1 file, 135 lines | 1 | low |
| Reproduced: the two seds of `__setup__security__fail2ban` for `rotate` and the interval | about 4 lines | 3 | low |
Handler H0 (ClamAV, `clamav-common.sh`, `clamav-on`, `clamav-off`), line count of the spike row in the Reproduced_Logic row above:
| Item | Lines | Depth | DMS-update effort (not verified) |
|---|---|---|---|
| Reproduced: `lib-clamav` link and move (about 12 lines), Amavis bypass and closing `1;` seds, logrotate copies, `antivirus.conf`, group `_rspamd` cleanups | about 30 lines | 3 | high for the link, medium for the cleanups |

## 4. Security comparison (requirement 8.16)
| Aspect | Two containers today | Spike image (measured or declared) |
|---|---|---|
| Manager process | own container, read-only root, `cap_drop: ALL`, `no-new-privileges` | UID 10001, all five capability sets empty, `NoNewPrivs 1` (measured); read-only root is not available because DMS needs a writable root |
| Container capabilities | manager none; DMS container as in the compose file | the spike compose sets neither `cap_add` nor `cap_drop`, so the container ran with Docker's default capability set. The minimal set DMS needs in a shared container was **not measured** |
| Bind address | manager `127.0.0.1` by default, own network namespace | `DMS_MANAGER_HOST=0.0.0.0` in the spike compose, port 8000 published on `127.0.0.1` only in the gate. In the shared network namespace the manager listens next to DMS; the address policy for a product image is open |
| Namespaces | separate process and file system namespaces | shared; separation only by UID, file modes and the executor boundary |
| Root-side surface | `dms-prepare` once with `CAP_CHOWN` | bootstrap once per start plus a permanent root executor with a typed operation catalogue and `SO_PEERCRED` check |
| Docker socket | none | none (measured) |
| Secrets | mounted read-only into the manager | `secrets/` is mounted read-write in the shared container (keys are created `10001:10001` mode `0400`); a compromised manager could replace them. Not measured further |
| Root_Consumed_Files | written by DMS and the manager through mounts (`managed/` rights as in AGENTS.md) | see the inventory below |

Root_Consumed_File inventory (measured as UID 10001): active start value files, `user-patches.sh`, `postfix-main.cf`, `postfix-master.cf`, Dovecot, Rspamd and Amavis overrides, executor, bootstrap and wrapper files, Supervisord configuration: not writable. Account, alias and regexp files in `managed/`: `root:10001` 0640, not writable (risk 8.13 mitigated by Way D, see section 1). `dovecot-quotas.cf` is root-owned content rewritten in place, mode 664 group 10001, as AGENTS.md describes. The manager writes only the staging directories.

The table records the spike. The product Compose file later set `cap_drop: ALL` plus the list the gate measured as the minimum (`CHOWN`, `DAC_OVERRIDE`, `SETUID`, `SETGID`, `SETPCAP`, `KILL`, `FOWNER`).

## 5. Variant_R
Not executed (task 17, optional). The Time_Box had budget left (about 17 h) but the slice that owned tasks 17 to 19 spent its capacity on the mandatory Decision_Record and a complete final gate run; Variant_L has priority (requirement 7.1). Consequence under requirement 7.5: Variant_R is **not accepted**. The checks idempotency (two `_setup()` runs, no duplicates), data integrity and repeat after restart remain `VARIANT_R.*` = `not_executed`. Open question 2 of the requirements (can Variant_R run with unchanged DMS start logic) stays open. A follow-up inside the Time_Box is possible.

## 6. Options compared
No sidecars and no helper containers appear as an option.

| Criterion | Option_Separate (official DMS, separate manager) | Option_Single, Variant_L | Option_Single, Variant_R |
|---|---|---|---|
| Stability: start | today's flow (first-start gate) | passed (START, LIFECYCLE) | not executed |
| Stability: DMS abort | DMS container ends, manager stays up as a separate container | manager survives (after wizard proven); retry after partial start and pre-wizard display open | not executed |
| Stability: start setting change | operator recreate; Recreate_Pending or Applied_Unverified until observed | applied in the running container, Effective from an observation; SMTP interruption 16 s to 40 s per ClamAV ON (measured), `lib_clamav` asymmetry after OFF | not executed |
| Security | separate namespaces, read-only manager root, `cap_drop: ALL` | UID separation, no capabilities for the manager; shared namespaces; container capability set unmeasured; 8.13 mitigated by Way D (live proof pending); secrets writable | not assessed |
| Maintainability | no DMS patches, DMS update = digest, adapter and gates | 2 patched DMS files (1 depth 2 with hash lock), 4 private DMS functions called, reproduced logic, own root executor | not assessed |
| DMS update effort | new digest in `dms_release.json`, adapter mapping, gates | the same plus re-port of `error.sh`, re-check of the 4 functions and cleanups, rebuild of the image | not assessed |

DMS update steps, Option_Separate: new digest, adapter parts that map renamed parameters, integration gates (first-start, start-settings, queue). Option_Single adds: re-port of the `error.sh` patch (the build fails on a hash mismatch by design), check of every called function and cleanup against the new `target/scripts`, rebuild with the private repository token, the spike gate as product gate. The patches were not applied to a second DMS release, so these ratings are estimates.

Existing installations before 1.0: no migration and no legacy compatibility for either option (AGENTS.md SQLite and deployment policy). Option_Single changes the deployment shape (one container, other volumes and Compose file), so an existing two-container installation is recreated from scratch; the manager does not detect or convert the old layout.

## 7. Simplification_Assessment
Product balance at `9c6d188` (task 49.11, final). Search patterns and line counts only: no Docker run, no test run, no new measurement (owner decision D18). `<sha>` is `9c6d188`; "outside docs" means `git grep -c -E <pattern> <sha> -- . ':!.agents' ':!.kiro' ':!docs'`. A match is a mention, not proof of a live mechanism.
| Group | Item | State at `9c6d188` | Command |
|---|---|---|---|
| Removed | second container, `dms-prepare` job, `group_add` in Compose | `docker/docker-compose.yml` has 65 lines and 0 matches (146 lines at `v0.4.0`). Outside docs 5 `dms-prepare` mentions (3 in `AGENTS.md` as prohibition, 1 in `CHANGELOG.md` as history, 1 negative assertion in `tests/deploy/test_compose_policy.py`) and 2 `group_add` mentions (`AGENTS.md`, `tests/deploy/test_compose_policy.py`) remain. `tools/integration-gate/queue/orchestrate.py` still reads `group_add` and a `manager` service: see the queue gate row | `git show <sha>:docker/docker-compose.yml \| grep -c -E 'dms-prepare\|group_add'`, outside-docs grep |
| Removed | duplicate mounts, operator recreate step as an operator action | 10 volume entries in Compose, none of them a second path for the same directory; the manager never asks for a recreate | `git show <sha>:docker/docker-compose.yml \| grep -n -E '^      - .*:/'` |
| Removed | one-shot `prepare` job | `prepare` subcommand removed in `ec86a57`; 0 `dms-prepare` matches in `app/` | `git grep -c 'dms-prepare' <sha> -- app` |
| Removed | two-container gates | `39ac9cb`: 15 files, 3263 lines deleted; `c238665` removed the `runner/`, its Dockerfile, five tests and `gate-result-17.0.0.json`; `821d24a` removed `rspamd/run.sh`; `e650e81` removed `start-settings-gate-17.0.0.json` | `git show --shortstat 39ac9cb c238665 821d24a e650e81` |
| Removed | `step-cli` | gone from the image by `dpkg --purge` plus a hard `! test -e` check in `docker/Dockerfile` (lines 124-125); 0 matches in `app/` and `tests/` | `git grep -n 'step-cli' <sha>` |
| Removed | `mail_server_recreate`, `Recreate_Pending`, `Applied_Unverified`, Deployment_Export | 0 matches in `app/` and `tools/`; 2 in `tests/api/test_mail_server_api.py` as negative assertions | `git grep -n -E 'mail_server_recreate\|Recreate_Pending\|recreate_pending\|Applied_Unverified\|applied_unverified' <sha> -- app tests tools` |
| Removed | Spike_Area | 0 tracked files under `tools/spike/` and `tools/integration-gate/single-image-spike/` | `git ls-files tools/spike tools/integration-gate/single-image-spike \| wc -l` |
| Retained | log ACL (`grant_log_access`, `app/provisioning/prepare.py`) | measured as needed; 6 matching lines in `app/` and `docker/image/` | `git grep -c -E 'grant_log_access\|log_access' <sha> -- app docker/image` |
| Retained | `tools/integration-gate/single-image/wizard.py` | 250 lines, the wizard client of the product gate | `wc -l` |
| Removed | queue gate `tools/integration-gate/run-queue.sh` and `queue/` | two-container proof that could no longer run (it read a `manager` service, `group_add` and `app/runtime_defaults.py`); replaced by the check `LIFECYCLE.queue-read-as-manager` in `tools/integration-gate/single-image/run.sh`. The proof of 2026-11-29 in `capability-matrix.json` stays as history. The new check is unproven until the full gate before the merge | `git ls-files tools/integration-gate \| grep -c queue/`; `grep -n queue-read-as-manager tools/integration-gate/single-image/run.sh` |
| Added | `docker/image/executor.py` | 2095 lines | `wc -l` |
| Added | wrappers in `docker/image/wrappers/` | 12 files, 824 lines: `clamav-on`, `clamav-off`, `postgrey-on`, `postgrey-off`, `rspamd-apply`, `postfix-apply`, `srs-apply`, `reports-apply` (handlers, 8); `dms-common.sh`, `clamav-common.sh`, `postgrey-common.sh` (shared); `manager-launch` (launcher) | `wc -l docker/image/wrappers/*` |
| Added | `docker/image/bootstrap/image-init` (75 lines), `supervisor/image.conf` (39) | bootstrap and Supervisord programs | `wc -l` |
| Added | pristine store: `pristine.py` (306 lines) and the manifest, pinned by hash in `docker/Dockerfile` line 120 | one manifest hash to update per DMS release | `wc -l`, `grep -n 'manifest.json' docker/Dockerfile` |
| Added | hash lock and patch of `helpers/error.sh` | `docker/image/patches/error.sh` 155 lines, applied only if the stock file has the pinned hash (`Dockerfile` lines 122-123) | `wc -l`, `grep -n 'error.sh' docker/Dockerfile` |
| Added | `awk` change of `dms-services.conf` | one `autostart=false` rewrite of the `mailserver` program plus a count check (19 programs) | `grep -n -E 'awk\|autostart' docker/Dockerfile` |
| Added | executor-side modules in `app/` | 4 files: `app/executor_link.py`, `app/adapters/v17/executor_start.py`, `app/services/dms_start_writer.py`, `app/services/start_adoption.py` | `git ls-files app \| grep -E 'executor\|dms_start\|start_adoption'` |
| Reproduced DMS lines | Patch_Inventory (section 3), depth 3 rows with a line count | H1 (Postgrey): 1 + about 15 lines; H2 (Rspamd): about 15 + 5 lines; H3 (`postfix-apply`): about 20; H4 (`srs-apply`): about 8; H5 (`reports-apply`): about 4; ClamAV: about 30; total about 98 lines in 8 rows. The counts are estimated from the wrappers, not counted at the DMS sources (D25); they were not recounted line by line at `9c6d188`. The Rspamd controller check added in `821d24a` reproduces no DMS line | `sed -n 70,140p <this file> \| grep -E '^\| Reproduced'` |
Effort per DMS update, as steps and not as measured time: (1) bump the digest in `app/adapters/dms_release.json` and `docker/Dockerfile`; (2) re-hash the stock `helpers/error.sh` and port the `_shutdown` patch if it changed (the build fails until then); (3) regenerate the pristine manifest and its hash; (4) the `dms-services.conf` count check (19 `autostart=false` programs) fails the build if programs were added or removed; (5) re-check the reproduced DMS lines of section 3; (6) run the product gate on the new digest and re-measure the capability minimum: START and LIFECYCLE per candidate, then one CLAMAV run with the final list (`AGENTS.md`, `dms-digest-watch.yml` checklist).
Conclusion: the second container, the `dms-prepare` job, `group_add`, the operator recreate and its states, and the two-container gates are gone, and the Compose file shrank from 146 to 65 lines. In return the project owns about 2.1k lines of executor, about 0.8k lines of wrappers, a pristine store and a hash-locked `error.sh` patch, so the simplification moves from operation to maintenance: the end user has one command, the maintainer has a six-step update. Not measured: end-user effort, image size, `docs/` mentions, and the update effort in hours (section 6 stays an estimate).
## 8. Required product changes (overlay) and changes to rules
Overlay modules (`.agents/tasks/single-image-spike/overlay-modules.md`) that would have to move into `app/` with tests in the owner modules under Option_Single: `app/spike_overlay.py` (new), `app/services/dms_start_writer.py`, `app/services/readiness.py`, `app/main.py`, `app/adapters/v17/spike_start.py` (new), `app/services/start_adoption.py` (replaced as whole files, based on `758ba07`; they must be merged with later changes to these files, for example the Deployment_Export removal).

AGENTS.md sections that would change under Option_Single (nothing was changed by the spike): "Deployment and configuration" (two long-running containers and one-shot `dms-prepare`; first-start flow; operator recreate rule for start settings and the SS-03 text; `managed/` rights and the `nosymfollow` note; queue rule "no additional queue container", `postdrop` and the read-only mount; key rules on `dms-prepare` and `0400/0600/0440`). New rule candidates: "the manager alone writes the start configuration" becomes "the manager stages, the executor applies"; the Setup_Marker and the executor catalogue. Earlier decisions to rewrite: E1 operator recreate, E3 ports and container rights, E4 Deployment_Export (already removed ahead of the decision). Contract artifacts under `.agents/contracts/` that name the two-container layout or recreate classes (`mail_server_recreate`) would need re-export through `tools/export_contracts.py`. Under Option_Separate none of these changes.

Implemented Start_Settings: Option_Separate keeps them. Option_Single keeps the Settings_Registry and the adapter mapping; the apply class `Mail_Server_Recreate` would be replaced by a runtime handler per key (one exists for `services.clamav.enabled`); keys without a handler would need their own wrapper, with its own Patch_Inventory entries.

## 9. Removal_Catalogue
Search patterns were checked against the working copy of 2026-12-10. Acceptance check = search pattern (no hit outside "bleibt" rows) plus the named test or gate. `tools/spike/single-image/removal-check.py` from the design does not exist yet.

### 9.1 Option_Separate
| Part | Path or symbol | Replacement | Status | Acceptance check |
|---|---|---|---|---|
| Spike area | `tools/spike/single-image/**` | none | entfällt | `ls tools/spike/single-image` empty; Ruff and pytest still green |
| Spike gate | `tools/integration-gate/single-image-spike/**` | none | entfällt | search `single-image-spike` in `tools/`, `.github/`, `docs/` finds nothing |
| Spike evidence and reports | `.agents/tasks/single-image-spike/**` | summary stays in this record | entfällt (local, ignored) | directory removed |
| Spike claim | block in `.agents/COORDINATOR.md` | none | entfällt | search `single-image-spike` in `.agents/COORDINATOR.md` |
| Decision_Record | `.agents/reference/adr-005-single-image-architecture.md` | none | bleibt (summary of the evidence) | file present |
| Today's model parts below | see 9.2 | none | bleibt | superseded: the two-container gates are gone (section 7)

### 9.2 Option_Single
| Part | Path or symbol (today) | Replacement | Status | Acceptance check |
|---|---|---|---|---|
| Two-container Compose | `docker/docker-compose.yml`, `docker/docker-compose-dev*.yml` (Git-ignored dev files), `tests/deploy/test_compose_policy.py` | one-container Compose, adapted policy tests | entfällt (rewritten) | search `dms-prepare:` and `mailserver:` in `docker/`; `pytest tests/deploy` |
| Manager image | `docker/Dockerfile` | shared image from the spike Dockerfile | entfällt | search for the file in `.github/workflows/`; image build in CI |
| One-shot job | `dms-prepare` in `tests/provisioning/test_prepare.py`, `tests/services/test_dms_start_writer.py`, `tests/config/test_inplace_volume.py`, `tests/test_main_storage_check.py`, `tests/integration/test_dms_adapter.py`, `tests/tools/test_check_version_consistency.py`, `CHANGELOG.md` (history stays), `AGENTS.md` | bootstrap in the image | entfällt except `CHANGELOG.md` history ("bleibt") | search `dms-prepare` outside `CHANGELOG.md`; first-start gate |
| Log ACL | `grant_log_access` in `app/provisioning/prepare.py`, `app/provisioning/__main__.py`, `tests/provisioning/test_prepare.py` | local read access, if shown | entfällt only after the log access is shown (not shown in the spike) | search `grant_log_access`; log-reading tests |
| Queue access over a mount | `group_add: 106` in the compose files and `tests/deploy/test_compose_policy.py`; `DMS_MANAGER_SHOWQ_SOCKET` in `app/adapters/v17/queue.py`, `app/config/runtime_defaults.py`, `tools/integration-gate/queue/*` | local socket (the manager is in `postdrop`) | `group_add` entfällt; the socket path variable bleibt (the default may change) | search `group_add`; `tools/integration-gate/queue/run-queue.sh` |
| Doubled mounts | `/srv/dms-config`, `/srv/dms-managed`, `/srv/dms-tls` | one path per directory | entfällt, not proven in the spike | search the three paths in `app/`, `docker/`, `tests/` |
| Hostname `mailserver` | `DMS_MANAGER_DMS_HOST` default in `app/config/runtime_defaults.py`, `DEFAULT_HOST` in `app/adapters/imap_quota.py`, Rspamd default in `app/adapters/registry.py` | `127.0.0.1` | entfällt | search `"mailserver"` literals in `app/`; `tests/test_runtime_defaults.py`, `tests/adapters/test_imap_quota.py` |
| Operator recreate | `OPERATOR_RECREATE_NOTE` in `app/services/start_adoption.py` and `app/apply/plan.py`; `operator_steps` in `app/api/v1/public.py`, `app/templates/web/changes_results.html`; texts in `docs/first-start.md`, `docs/features/mail-server-settings.md`, `docs/features/changes-and-drift.md` | apply in the running container | entfällt for keys with a runtime handler; bleibt for keys without one until each has a wrapper | search `force-recreate`, `OPERATOR_RECREATE`; `tests/apply/test_plan.py`, `tests/services/test_start_adoption.py` |
| States without observation | `Recreate_Pending`, `Applied_Unverified` in `app/services/start_adoption.py`, `app/schemas/domain.py`, `app/api/v1/mail_server.py`, `tests/services/test_start_adoption.py` | Effective from the executor observation | entfällt for handled keys | search both names; the CLAMAV gate group |
| Apply class `Mail_Server_Recreate` | `mail_server_recreate` in `app/settings/registry.py` and the tests listed by the search (`tests/test_settings_registry.py`, `tests/apply/*`, `tests/adapters/test_contract.py`, `tests/contracts/test_public_api_contract.py`) | handler class per key | entfällt for handled keys | search `mail_server_recreate`; contract export check |
| Deployment_Export and `Container_Recreate` | removed ahead of the decision (commits `35fc5ca`, `6387c57`) | none | vorgezogen abgebaut | search `CONTAINER_RECREATE` in `app/`, `tests/`: no hit (checked) |
| Old-model gates | `tools/integration-gate/start-settings/run.sh` (SS-03 recreate against restart), parts of `tools/integration-gate/first-start/run.sh` | the spike gate as product gate | entfällt (rewritten) | search `SS-03`; the new gate green |
| AGENTS.md | "Deployment and configuration", queue and key rules | owner-approved rewrite | entfällt (rewritten) | search `dms-prepare`, `two long-running` in `AGENTS.md` |
| Spike area | `tools/spike/single-image/**` | modules moved into `app/` with tests | entfällt after the move | the overlay modules exist in `app/` with owner tests; search `spike_overlay`, `spike_start` |

## 10. Recommendation input (not a decision)
The evidence supports Option_Single, Variant_L as technically viable for the one setting that was carried through it: the manager runs without capabilities, the Change_Set path works unchanged, no accepted mail was lost, and the abort after the wizard leaves manager and executor running. It does not yet support replacing Option_Separate, for three reasons: the retry after an abort with started daemons is unproven (requirement 10.5), the cleanup set has one real deviation (`lib_clamav`) and contains one reproduced function (requirement 10.6, possibly triggered), and the in-place writes of `managed/` files have no validator (requirement 8.13). The maintenance burden (a hash-locked `error.sh` patch, four private DMS functions, a root executor) is real and was not measured against a second DMS release.

Recommended: keep Option_Separate as the baseline. Choose Option_Single, Variant_L only if the operator recreate step and `dms-prepare` weigh more than that burden, and only after these are closed: the abort-and-retry check, the `lib_clamav` decision, the 8.13 decision (validator or accepted risk), the container capability minimum, and the Variant_R/`message_size_limit` gaps if wanted. Variant_R is not recommended (not executed, not accepted).

Open decisions for the owner: (a) `lib_clamav` after OFF: accept the asymmetry or remove it and re-download the 200 MB database; (b) acceptance of requirement 8.13 as an open risk or a validator; (c) the AGENTS.md and contract changes of section 8; (d) the question of commit `6020504` for the integrator; (e) the final GO or NO-GO.

## 11. Decision
Status: accepted
Option: Option_Single
Variant: Variant_L
Date: 2026-12-10
Reason: The project owner wants one unified image instead of the official DMS image plus a separate manager image, handled pragmatically and with no fallback to the two-container model. Recorded by Kiro on the owner's explicit instruction in chat on 2026-12-10; the owner made the decision.
Approved AGENTS.md changes (Option_Single only): the changes listed in section 8.
Approved Removal_Catalogue (Option_Single only): section 9.2, with one change: no "bleibt" row for keys without a runtime handler. Every Start_Setting gets a runtime handler, and the operator recreate, Recreate_Pending, Applied_Unverified and `mail_server_recreate` are removed completely.
Owner answers to the open decisions of section 10: (a) `lib_clamav` after OFF is accepted, the database stays; (b) requirement 8.13 is accepted as a known risk with a follow-up task for an executor-side validator; (c) approved as above; (d) commit `6020504` needs no action (dangling, content re-committed as `299ad8d` and `2fa2e04`); (e) GO for Option_Single. The abort with started daemons and the corrected retry are an acceptance check of the product gate, not further spike work; no release without it.

## Addendum: DKIM executor operations (task 40)

Patch_Inventory additions. No new wrapper: `install-dkim-key` and `set-dkim-selector` call only `supervisorctl signal SIGHUP rspamd`, which reproduces one DMS line (`_reload_rspamd` of `helpers/utils.sh`). The operations reproduce the DMS 17.0.0 layout of `setup config dkim` (`rspamd/dkim/<domain>-<selector>.private` as `_rspamd` `0600`, `<domain>-<selector>.public.dns.txt` as root `0644`, one `<domain> <selector>` line per domain in `rspamd/dkim_selectors.map`). Public-key finding: DMS 17.0.0 writes `.public.txt` and `.public.dns.txt` as root with mode `0644` beside the private key, so UID 10001 can read them; measured in a throwaway container of the pinned image.


## Addendum: anti-spam lists and manual training (task 42, slice A)

- New wrapper `docker/image/wrappers/rspamd-lists-apply` (depth 1, copies no DMS text, no new DMS patch). It converges `/etc/rspamd/local.d/multimap.conf` to the root-owned fragment `<managed>/rspamd/manager-multimap.conf` (removes it when the fragment is empty) and sends the existing SIGHUP reload (`supervisorctl signal SIGHUP rspamd`, the line `_reload_rspamd` of DMS 17 uses) when Rspamd runs. The executor runs it after each `set-spam-rules` and in `start-dms` before the mailserver starts, because `local.d` lives in the image layer and a recreated container loses it.
- Persistence: DMS copies only `rspamd/override.d/*` into `/etc/rspamd/override.d`, and an `override.d/multimap.conf` would replace the shipped real maps; therefore the source of truth is `<managed>/rspamd/manager-lists.json` plus `maps/manager-{allow,block}-{sender,domain,ip}.map`, all root-written; the manager only stages `executor-staging/spam/{rules.json,message.eml}` (requests are limited to 16 KiB, so no payload travels over the socket).
- Staging choice: list changes follow the DKIM pattern (use case `app/services/spam_rules.py`, direct executor call, audit without entries), not the Change_Set, because the staging layer only handles registry keys. Applied only when `read-state spam_lists` shows the symbols.
- Training uses `rspamc` against the loopback controller (`127.0.0.1:11334`), the same trust the DMS Sieve learn scripts use; no controller credential is read. The manager shares the network namespace, so the loopback trust is also open to it: this is pre-existing and must be measured by the SECURITY gate group before the capability turns verified.
- Not verified yet (slice A2): multimap loads and filter names (`email:addr`, `email:domain`), the stat JSON shape of `rspamc -j stat`, the controller write path from the executor.
