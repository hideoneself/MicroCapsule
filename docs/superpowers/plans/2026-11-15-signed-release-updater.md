# Signed Release Updater Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Require Ed25519-signed releases and provide a root-isolated, crash-recoverable systemd updater with health-gated code rollback.

**Architecture:** Offline build tooling signs canonical format-2 manifests. The unprivileged platform preflights and queues immutable jobs; a root-owned one-shot updater independently verifies, backs up, switches releases, migrates, starts, health-checks, and rolls code/config back on failure.

**Tech Stack:** Python 3.12, cryptography Ed25519, FastAPI, SQLite Backup API, systemd path/service units, pytest and shell integration tests.

**Spec:** `docs/superpowers/specs/2026-11-15-security-release-and-cache-design.md`

## Global Constraints

- Every web-uploaded release must have a valid signature from a locally trusted `key_id`; no bypass flag exists.
- Private keys stay offline with mode `0600`; servers store public keys only.
- Upgrades and code rollbacks never delete or overwrite `apps`, `data`, `uploads`, `logs`, `backups`, virtual environments, or the trust store.
- Database backups use SQLite Backup API; database restore is a separate offline, double-confirmed operation.
- Only the root updater may stop/start systemd services or mutate the installed release pointer.

---

### Task 1: Canonical format-2 manifest and key tools

**Files:**
- Create: `app/services/release_signing.py`
- Create: `tools/release_keys.py`
- Modify: `build_dist.py`
- Modify: `release.sh`
- Test: `tests/test_release_signing.py`
- Test: `tests/test_build_dist.py`

**Interfaces:**
- Produces: `canonical_manifest_bytes(dict) -> bytes`, `sign_manifest`, `verify_manifest_signature`, and CLI `generate`, `public`, `sign` commands.

- [ ] **Step 1: Write failing deterministic-vector tests for canonical JSON, valid signature, altered manifest, altered file, unknown key ID, missing signature, and private-key mode.**
- [ ] **Step 2: Run tests and confirm format/signing functions are missing.**
- [ ] **Step 3: Implement Ed25519 tools using `cryptography`, canonical UTF-8 JSON (`sort_keys=True`, compact separators), base64 signature encoding, strict key lengths, and atomic `0600` private-key creation.**
- [ ] **Step 4: Upgrade build output to format 2 with version, commit, build time, asset version, migration head, key ID, hashes, and `release.sig`; prove reproducible output with fixed inputs.**
- [ ] **Step 5: Commit with `git commit -m "Sign canonical format two releases"`.**

### Task 2: Trust store and double verification

**Files:**
- Create: `app/services/release_trust.py`
- Modify: `app/services/upgrades.py`
- Create: `tools/manage_release_trust.py`
- Test: `tests/test_release_trust.py`
- Test: `tests/test_operations.py`

**Interfaces:**
- Produces: `TrustStore.load(path)`, `verify_release(stage, trust_store) -> VerifiedRelease`, and local-only trust add/remove/list CLI.

- [ ] **Step 1: Write failing tests for strict key IDs, malformed public keys, unknown keys, signed inventory equality, protected paths, duplicate members, and attempts to package trust/systemd files.**
- [ ] **Step 2: Run tests and confirm v1 hash-only archives are accepted by current code but rejected by the new assertions.**
- [ ] **Step 3: Implement root-owned trust directory parsing, atomic local CLI changes, format-2-only verification, constant public error messages, and detailed secret-free operator logs.**
- [ ] **Step 4: Run archive adversarial tests for zip/tar path traversal, links, devices, expansion limits, and signature failures.**
- [ ] **Step 5: Commit with `git commit -m "Require trusted signatures for release archives"`.**

### Task 3: Durable updater job protocol

**Files:**
- Create: `app/services/update_jobs.py`
- Modify: `app/models/upgrade.py`
- Create: `alembic/versions/012_add_update_job_state.py`
- Modify: `app/api/admin.py`
- Test: `tests/test_update_jobs.py`

**Interfaces:**
- Produces immutable job directories containing `request.json`, archive, `.ready`; atomic status files containing task ID, phase, timestamps, result, and safe message.

- [ ] **Step 1: Write failing tests for unique IDs, atomic writes, one active job, archive immutability, untrusted paths, stale admin responses, and restart-readable phase state.**
- [ ] **Step 2: Run tests and confirm current upload directly mutates installed files.**
- [ ] **Step 3: Refactor upload to preflight then queue only; validate version/description bounds, fsync files and directories, and expose status/list APIs without privileged operations.**
- [ ] **Step 4: Run admin upgrade and concurrent upload tests.**
- [ ] **Step 5: Commit with `git commit -m "Queue durable platform update jobs"`.**

### Task 4: Root updater engine

**Files:**
- Create: `tools/updater.py`
- Create: `app/services/update_engine.py`
- Create: `deploy/systemd/microcapsule-updater.path`
- Create: `deploy/systemd/microcapsule-updater.service`
- Test: `tests/test_update_engine.py`
- Test: `tests/test_updater_systemd.py`

**Interfaces:**
- Consumes verified jobs and trust store; produces phase/status files, code/config snapshots, SQLite backup, installed metadata, and exit status.

- [ ] **Step 1: Write failing fake-filesystem/fake-systemd tests for every phase, global lock, second verification, disk preflight, SQLite backup integrity, protected-path preservation, atomic release switch, migration invocation, and service lifecycle.**
- [ ] **Step 2: Run tests and confirm updater modules/units are absent.**
- [ ] **Step 3: Implement a dependency-injected engine with explicit phase enum and idempotent transitions; root CLI must validate fixed absolute roots and refuse symlinked job/install/trust paths.**
- [ ] **Step 4: Add systemd hardening (`UMask=0027`, private temp, bounded capabilities, read/write paths, timeouts) while retaining only permissions required for service control and release switching.**
- [ ] **Step 5: Run unit and disposable-VM systemd tests; commit with `git commit -m "Add isolated systemd release updater"`.**

### Task 5: Deep health gate and automatic code rollback

**Files:**
- Modify: `tools/healthcheck.py`
- Modify: `app/services/update_engine.py`
- Test: `tests/test_healthcheck.py`
- Test: `tests/test_update_failure_injection.py`

**Interfaces:**
- Produces: `run_deep_health_check(installed_release) -> HealthReport`; updater rollback restores code/config only.

- [ ] **Step 1: Write failing fault-injection tests for backup, snapshot, preflight, migration, start, database, asset hash, unauthorized-auth probe, scheduler initialization, timeout, rollback, and rollback-health failures.**
- [ ] **Step 2: Run tests and confirm current healthcheck only checks `/healthz`.**
- [ ] **Step 3: Implement bounded checks for systemd active, health/database, migration head, index and asset hashes/version URLs, expected 401, service initialization, and startup log errors.**
- [ ] **Step 4: Implement automatic code/config rollback and explicit `manual_database_recovery_required` status after a forward migration when compatibility cannot be proven; never restore DB automatically.**
- [ ] **Step 5: Run all failure injection tests and commit with `git commit -m "Gate releases on deep health checks"`.**

### Task 6: Signed upgrade and rollback UI

**Files:**
- Modify: `templates/index.html`
- Modify: `static/js/app.js`
- Modify: `static/css/style.css`
- Test: `tests/test_signed_upgrade_ui.js`
- Test: `tests/test_runtime_ui.js`

**Interfaces:**
- Consumes update job/status, installed version, snapshot, and DB backup APIs.

- [ ] **Step 1: Write failing UI tests for signature/key display, preflight errors, phase polling, stale-job isolation, success, auto rollback, manual DB recovery warning, and double-confirmed code rollback copy.**
- [ ] **Step 2: Run Node tests and confirm missing status UI.**
- [ ] **Step 3: Render version/commit/key/install time, safe phase log, verified snapshots/backups, disabled actions during active job, and explicit “database will not be restored” confirmation.**
- [ ] **Step 4: Run all frontend tests and accessibility checks for keyboard focus/status announcements.**
- [ ] **Step 5: Commit with `git commit -m "Add signed release and rollback console"`.**

### Task 7: Installer, offline recovery, and final verification

**Files:**
- Modify: `install.sh`
- Modify: `prepare_offline_env.sh`
- Modify: `README.md`
- Modify: `MicroCapsule_Platform_Guide.md`
- Create: `docs/offline-database-recovery.md`
- Test: `tests/test_install.py`
- Test: `tests/test_offline_release_workflow.py`

- [ ] **Step 1: Write failing installer tests for required trust key, unit ownership/modes, updater directories, no private keys, preserved data paths, upgrade-from-existing installation, and uninstall behavior.**
- [ ] **Step 2: Implement installer creation of root trust/job/release roots, public-key bootstrap, hardened units, and rollback of newly created system files on failed install.**
- [ ] **Step 3: Document offline key ceremony, build/sign, install, upgrade, rollback, status diagnosis, and double-confirmed stopped-service DB restore with integrity checks.**
- [ ] **Step 4: In a disposable Ubuntu 24.04 VM, verify offline fresh install, signed upgrade, tampered-package rejection, injected health failure auto rollback, manual code rollback, reboot recovery at each updater phase, and database restore drill.**
- [ ] **Step 5: Run all Python and Node suites, `git diff --check`, package reproducibility checks, security review, and code-quality review; resolve blocking findings and commit with `git commit -m "Complete offline signed release operations"`.**

### Task 8: Production rollout gate

- [ ] Back up `/opt/microcapsule`, systemd units, trust store, and SQLite using the verified backup API on `192.0.2.10`.
- [ ] Install the public key and updater units without submitting an update job; verify current platform remains active.
- [ ] Deploy the session schema/code and verify existing users, grants, apps, and current app processes.
- [ ] Produce and sign a release from the offline private key; verify package hash out-of-band.
- [ ] Submit the signed package, observe every updater phase, and verify deep health success plus automatic static asset refresh.
- [ ] Verify multi-device sessions, single-session revoke, password-reset revoke-all, account lock, IP throttle, and audit entries.
- [ ] Retain rollback artifacts until an agreed observation period ends; do not delete existing backups or runtime data.
