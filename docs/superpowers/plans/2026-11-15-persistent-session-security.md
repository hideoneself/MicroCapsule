# Persistent Session Security Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Add independently revocable multi-device sessions and persistent account/IP login protections.

**Architecture:** JWTs identify a database-backed session with `sid`; every platform authorization validates session ownership, revocation, absolute expiry, idle expiry, and password version. SQLite-backed security state replaces process-memory login limits, while last-seen writes are throttled.

**Tech Stack:** FastAPI, SQLAlchemy, SQLite/Alembic, python-jose, pytest, browser Node tests.

**Spec:** `docs/superpowers/specs/2026-11-15-security-release-and-cache-design.md`

## Global Constraints

- Multiple devices are allowed; each login has an independent session.
- Defaults: 5 account failures, 15-minute lock, 10 IP attempts/minute, 12-hour lifetime, 30-minute idle timeout, 60-second activity-write interval.
- Password change/reset revokes every old session, then password change creates one new current session.
- Existing microapp tokens must never be accepted as platform sessions.
- Do not return JWTs, password hashes, or unbounded User-Agent text from session APIs.

---

### Task 1: Session and login-security schema

**Files:**
- Create: `app/models/auth_session.py`
- Create: `alembic/versions/011_add_auth_sessions.py`
- Modify: `app/models/__init__.py`
- Modify: `app/database.py`
- Modify: `app/config.py`
- Test: `tests/test_auth_session_schema.py`

**Interfaces:**
- Produces: `AuthSession`, `AccountLoginSecurity`, `IpLoginWindow` ORM models and revision `011`.

- [ ] **Step 1: Write failing schema tests that migrate a copy of the prepared SQLite database and assert required columns, indexes, foreign keys, defaults, and revision head `011`.**
- [ ] **Step 2: Run `python -m pytest -q tests/test_auth_session_schema.py` and confirm missing-table failure.**
- [ ] **Step 3: Implement models and migration using UTC timestamps, bounded strings (`client_ip<=64`, `user_agent<=512`, `device_label<=128`, `reason<=64`), indexed user/session/expiry fields, and cascade-safe user references.**
- [ ] **Step 4: Run schema tests on both empty and upgraded fixtures; confirm PASS.**
- [ ] **Step 5: Commit with `git commit -m "Add persistent authentication session schema"`.**

### Task 2: Session service and JWT binding

**Files:**
- Create: `app/services/sessions.py`
- Modify: `app/services/auth.py`
- Test: `tests/test_auth_sessions.py`

**Interfaces:**
- Produces: `create_session(db, user, request, now=None) -> AuthSession`, `revoke_session`, `revoke_user_sessions`, `validate_session`, `touch_session`, and `create_access_token(user, session)`.

- [ ] **Step 1: Write failing tests for independent sessions, wrong-user SID, revoked session, 12-hour expiry, 30-minute idle expiry, password-version mismatch, and 60-second touch throttling.**
- [ ] **Step 2: Run the named tests and confirm JWTs without valid `sid` are rejected.**
- [ ] **Step 3: Implement cryptographically random 256-bit session IDs, JWT `sid`, constant-shape 401 responses, session validation in `get_current_user`, and throttled activity updates.**
- [ ] **Step 4: Run auth/session tests plus existing app-token isolation tests.**
- [ ] **Step 5: Commit with `git commit -m "Bind platform JWTs to revocable sessions"`.**

### Task 3: Persistent login protection

**Files:**
- Create: `app/services/login_security.py`
- Modify: `app/api/auth.py`
- Modify: `app/config.py`
- Test: `tests/test_login_security.py`

**Interfaces:**
- Produces: `SecurityPolicy`, `check_login_allowed`, `record_login_failure`, `record_login_success`, `prune_login_security`.

- [ ] **Step 1: Write clock-controlled tests for fifth account failure, 15-minute unlock, eleventh IP request, one-minute window reset, success reset, persistence across a new DB session, and bounded pruning.**
- [ ] **Step 2: Run tests and confirm the current in-memory limiter fails persistence/default-policy assertions.**
- [ ] **Step 3: Implement transactional SQLite counters with normalized username keys, validated IPs, generic credential errors, configurable bounded policy values, and audit events without passwords.**
- [ ] **Step 4: Run login security and concurrent transaction tests; confirm exactly one boundary request succeeds where specified.**
- [ ] **Step 5: Commit with `git commit -m "Persist account and IP login protections"`.**

### Task 4: Session APIs and password transitions

**Files:**
- Modify: `app/api/auth.py`
- Modify: `app/api/admin.py`
- Modify: `app/services/auth.py`
- Test: `tests/test_auth_session_api.py`

**Interfaces:**
- Produces: `/api/auth/sessions`, `/api/auth/logout`, `/api/auth/logout-others`, session DELETE, and admin user-session endpoints.

- [ ] **Step 1: Write API tests for own-session listing, current marker, single revoke, logout others, cross-user denial, admin revoke, password-change revoke-all/new-session, and reset-password revoke-all.**
- [ ] **Step 2: Run tests and confirm endpoints are absent.**
- [ ] **Step 3: Implement response schemas with bounded device/IP metadata, ownership checks, idempotent revoke semantics, audit records, and transaction rollback on failure.**
- [ ] **Step 4: Run API tests and existing permission/auth suites.**
- [ ] **Step 5: Commit with `git commit -m "Add user and administrator session controls"`.**

### Task 5: Session and policy management UI

**Files:**
- Modify: `templates/index.html`
- Modify: `static/js/app.js`
- Modify: `static/css/style.css`
- Test: `tests/test_session_management_ui.js`
- Test: `tests/test_permission_navigation.js`

**Interfaces:**
- Consumes session APIs from Task 4 and policy admin endpoints.

- [ ] **Step 1: Write failing DOM-harness tests for current-device marker, revoke button ownership, logout-others, admin user session dialog, safe rendering, stale-response suppression, and server logout before local credential cleanup.**
- [ ] **Step 2: Run Node tests and confirm missing controls/functions.**
- [ ] **Step 3: Add focused render/load/action functions, abortable requests tied to authenticated generation, confirmation dialogs, accessible status output, and policy form validation matching server bounds.**
- [ ] **Step 4: Run all frontend tests and verify cross-tab logout/password-rotation regressions remain green.**
- [ ] **Step 5: Commit with `git commit -m "Add session and login security management UI"`.**

### Task 6: Cleanup, documentation, and verification

**Files:**
- Modify: `app/services/maintenance.py`
- Modify: `README.md`
- Modify: `MicroCapsule_Platform_Guide.md`
- Test: `tests/test_session_maintenance.py`

- [ ] **Step 1: Write failing tests for retention pruning that never deletes active sessions and bounds each maintenance batch.**
- [ ] **Step 2: Implement scheduled pruning with database rollback and audit-safe error logging.**
- [ ] **Step 3: Document default policy, API behavior, password transitions, and operator recovery.**
- [ ] **Step 4: Run `git diff --check`, all auth/permission Python tests, and all frontend Node tests.**
- [ ] **Step 5: Request security and code-quality reviews; resolve every blocking finding and commit with `git commit -m "Document and maintain persistent sessions"`.**
