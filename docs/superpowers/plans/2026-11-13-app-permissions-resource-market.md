# App Permissions, Resource Usage, and Market Actions Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Centralize per-application access/management grants in user administration, deny new users all app visibility by default, display live per-app resource usage on the dashboard, and enforce the confirmed market action matrix.

**Architecture:** Keep `AppAccessGrant` as the single tri-state grant source and add administrator-only batch grant endpoints. Add a bounded resource sampler with native `/proc` and privileged runtime-agent Docker implementations, exposed only through a permission-filtered batch API. Update the existing single-page UI without changing its visual system, and test backend authorization independently from button visibility.

**Tech Stack:** FastAPI, SQLAlchemy, SQLite, Python stdlib `/proc`, existing signed Unix-socket runtime agent, Docker Engine HTTP client, vanilla JavaScript, HTML/CSS, unittest, Node.js behavior tests.

**Spec:** `docs/superpowers/specs/2026-11-13-app-permissions-resource-market-design.md`

## Global Constraints

- `none`, `access`, and `manage` map to no row, `can_manage=false`, and `can_manage=true` respectively.
- `manage` always includes access; platform admins and app owners retain inherent management rights.
- New ordinary users receive no implicit grant and see no apps until an administrator grants access.
- Access-only users see only the market `访问` action; managers, owners, and admins see `启动`, `停止`, `访问`, and `详情`.
- Dashboard resource sampling refreshes every 5 seconds and returns only apps visible to the current user.
- Resource responses never expose PID, container ID, runtime hostname, host path, command line, environment, or raw exception text.
- Platform code never opens the Docker Socket; Docker metrics pass through the authenticated runtime agent and ownership policy.
- Preserve all unrelated dirty worktree changes and stage only task-specific files/hunks.

---

### Task 1: Administrator-Centered Tri-State Application Grants

**Files:**
- Modify: `app/api/admin.py`
- Modify: `app/api/apps.py`
- Modify: `app/services/app_access.py`
- Modify: `app/services/app_audit.py`
- Test: `tests/test_user_app_permissions.py`
- Test: `tests/test_app_access.py`

**Interfaces:**
- Produces `explicit_permission(grant) -> "none" | "access" | "manage"`.
- Produces `GET /api/admin/users/{user_id}/app-permissions`.
- Produces `PUT /api/admin/users/{user_id}/app-permissions` with body `{"permissions": [{"app_id": str, "permission": str}]}`.
- Changes legacy `PUT /api/apps/{app_id}/access` to platform-admin-only compatibility behavior.

- [ ] **Step 1: Write failing authorization and transaction tests**

Add real FastAPI/SQLite tests demonstrating:

```python
def test_new_user_has_no_visible_apps(self):
    created = self.client.post('/api/auth/register', json=self.new_user).json()
    token = self.login(created['username'])
    response = self.client.get('/api/apps?scope=market', headers=self.auth(token))
    self.assertEqual(response.status_code, 200)
    self.assertEqual(response.json(), {'total': 0, 'items': []})

def test_admin_moves_grant_through_all_three_states(self):
    for level, expected_manage in [('access', False), ('manage', True), ('access', False)]:
        response = self.put_permissions(self.reader.id, {'demo': level})
        self.assertEqual(response.status_code, 200)
        grant = self.grant('demo', self.reader.id)
        self.assertEqual(grant.can_manage, expected_manage)
    self.put_permissions(self.reader.id, {'demo': 'none'})
    self.assertIsNone(self.grant('demo', self.reader.id))

def test_invalid_batch_rolls_back_every_grant(self):
    response = self.put_permissions(self.reader.id, {'demo': 'manage', 'missing': 'access'})
    self.assertEqual(response.status_code, 400)
    self.assertIsNone(self.grant('demo', self.reader.id))
```

Also assert non-admin callers receive 403, owners/admins return `locked_reason`, current grants survive ordinary user creation, legacy owner/delegated-manager writes are denied, and audit records contain actor/target/app/level/result without secrets.

- [ ] **Step 2: Run the tests and verify RED**

Run:

```sh
python -m unittest tests.test_user_app_permissions tests.test_app_access -v
```

Expected: failures because administrator grant endpoints and tri-state serialization do not exist, and legacy owner writes remain allowed.

- [ ] **Step 3: Implement the minimal tri-state service and admin endpoints**

Use strict request models:

```python
class AppPermissionUpdate(BaseModel):
    app_id: str
    permission: Literal['none', 'access', 'manage']

class UserAppPermissionsUpdate(BaseModel):
    permissions: list[AppPermissionUpdate]
```

Validate duplicate app IDs before mutation. Load all referenced apps in one query and reject the entire request if any are missing. Within one transaction, delete rows for `none`, upsert rows for `access/manage`, and commit once. On failure, guard rollback and emit a bounded failure audit. Return the final explicit/effective permissions sorted by app ID.

Do not add grants in registration or user creation paths. Keep `visible_apps()` deny-by-default. Restrict legacy app-centric grant writes to `user.role == 'admin'` and preserve its response shape for compatibility.

- [ ] **Step 4: Run focused and access regression tests**

Run:

```sh
python -m unittest tests.test_user_app_permissions tests.test_app_access tests.test_docker_ui -v
```

Expected: all pass, including existing owner/manager lifecycle access tests.

- [ ] **Step 5: Commit Task 1**

```sh
git add app/api/admin.py app/api/apps.py app/services/app_access.py app/services/app_audit.py tests/test_user_app_permissions.py tests/test_app_access.py
git commit -m "feat: centralize application grants in user administration"
```

### Task 2: Native Process-Tree Resource Sampling and Permission-Filtered API

**Files:**
- Create: `app/services/app_resources.py`
- Modify: `app/api/apps.py`
- Test: `tests/test_app_resources.py`

**Interfaces:**
- Produces `ResourceUsage(state: str, cpu_percent: float | None, memory_mb: float | None, sampled_at: str)`.
- Produces `sample_visible_resources(apps, db) -> dict[str, dict]`.
- Produces `GET /api/apps/resources` before the dynamic `/{app_id}` route.

- [ ] **Step 1: Write failing native sampler and API tests**

Use a temporary fake proc tree rather than the host `/proc`:

```python
def test_native_sampler_sums_only_owned_process_tree(self):
    self.proc.add(100, ppid=1, start=500, ticks=20, rss_pages=10)
    self.proc.add(101, ppid=100, start=501, ticks=5, rss_pages=4)
    first = self.sampler.sample(self.app(pid=100), now=10.0)
    self.proc.update(100, ticks=30)
    self.proc.update(101, ticks=10)
    second = self.sampler.sample(self.app(pid=100), now=11.0)
    self.assertEqual(second.memory_mb, self.pages_to_mb(14))
    self.assertGreater(second.cpu_percent, 0)

def test_resources_endpoint_excludes_ungranted_apps(self):
    response = self.client.get('/api/apps/resources', headers=self.reader_headers)
    self.assertEqual(set(response.json()['items']), {'granted'})
    self.assertNotIn('pid', response.text.lower())
```

Cover first-sample `cpu_percent=None`, stopped apps, vanished process, PID start-time mismatch, malformed proc data, finite/non-negative normalization, single-app failure isolation, and cache eviction.

- [ ] **Step 2: Run tests and verify RED**

```sh
python -m unittest tests.test_app_resources -v
```

Expected: import/route failures because the sampler and endpoint do not exist.

- [ ] **Step 3: Implement bounded `/proc` sampling**

Create a sampler that accepts `proc_root`, clock ticks, page size, monotonic clock, and maximum cache entries for deterministic tests. Parse only numeric PID directories and fixed fields from `/proc/<pid>/stat` and `/proc/<pid>/statm`. Identify the root with persisted PID plus a stored or freshly captured start-time identity; traverse children by PPID; cap traversed processes and bytes read.

Cache `{app_id: (sample_time, total_ticks, root_pid, root_start_time)}` under a lock. Compute CPU only when the prior sample identifies the same process tree. Convert RSS pages to MiB. Return stable `stopped` or `unavailable` instead of exception details.

The API must first apply `visible_apps()` and then sample only returned apps. The JSON shape is:

```json
{"items":{"demo":{"state":"running","cpu_percent":1.8,"memory_mb":86.0,"sampled_at":"..."}}}
```

- [ ] **Step 4: Run resource and permission tests**

```sh
python -m unittest tests.test_app_resources tests.test_user_app_permissions tests.test_app_access -v
```

Expected: all pass.

- [ ] **Step 5: Commit Task 2**

```sh
git add app/services/app_resources.py app/api/apps.py tests/test_app_resources.py
git commit -m "feat: report permission-filtered app process resources"
```

### Task 3: Owned Docker Container Statistics Through the Runtime Agent

**Files:**
- Modify: `app/docker_engine.py`
- Modify: `app/runtime_agent.py`
- Modify: `app/services/runtime_agent_client.py`
- Modify: `app/services/docker_python_runtime.py`
- Modify: `app/services/docker_oci_runtime.py`
- Modify: `app/services/app_resources.py`
- Test: `tests/test_docker_engine.py`
- Test: `tests/test_runtime_agent.py`
- Test: `tests/test_runtime_agent_client.py`
- Test: `tests/test_app_resources.py`

**Interfaces:**
- Produces Docker Engine one-shot stats helper for `GET /containers/{immutable_id}/stats?stream=false`.
- Produces signed agent endpoint `GET /v1/apps/{app_id}/stats`.
- Produces client method `stats(app) -> RuntimeStats(cpu_percent, memory_bytes)`.

- [ ] **Step 1: Write failing Docker stats boundary tests**

Assert the engine uses the inspected immutable ID, bounded response parsing, finite counters, `stream=false`, and no arbitrary container name. Agent tests must prove ownership inspection happens before stats and responses contain exactly `cpu_percent` and `memory_bytes`. Client tests must reject extra fields, booleans, negative/nonfinite numbers, oversized bodies, wrong signatures, and unexpected status codes.

Add app resource tests where one Docker app succeeds, one agent call fails to `unavailable`, and no Docker identifiers appear in the public response.

- [ ] **Step 2: Run tests and verify RED**

```sh
python -m unittest tests.test_docker_engine tests.test_runtime_agent tests.test_runtime_agent_client tests.test_app_resources -v
```

Expected: missing engine, agent, and client stats interfaces.

- [ ] **Step 3: Implement one-shot owned stats**

Extend the agent action grammar with `stats` and expected `GET`. Call `inspect_owned(app_id)` first, then query stats by the returned immutable container ID. Normalize Docker counters using the previous/current CPU totals and online CPU count; use `usage - cache` for memory with bounds at zero. Reject division by zero, missing required fields, nonfinite values, and unbounded JSON.

Return only:

```json
{"cpu_percent":1.8,"memory_bytes":90177536}
```

The platform client validates the exact schema. `app_resources.py` selects runtime stats only when the app is in Docker mode; native systemd/Podman compatibility keeps the existing native or unavailable behavior without opening a Docker Socket.

- [ ] **Step 4: Run complete runtime boundary tests**

```sh
python -m unittest tests.test_docker_engine tests.test_runtime_protocol tests.test_runtime_agent tests.test_runtime_agent_client tests.test_docker_python_runtime tests.test_docker_oci_runtime tests.test_app_resources -v
```

Expected: all pass.

- [ ] **Step 5: Commit Task 3**

```sh
git add app/docker_engine.py app/runtime_agent.py app/services/runtime_agent_client.py app/services/docker_python_runtime.py app/services/docker_oci_runtime.py app/services/app_resources.py tests/test_docker_engine.py tests/test_runtime_agent.py tests/test_runtime_agent_client.py tests/test_app_resources.py
git commit -m "feat: collect owned Docker app resource statistics"
```

### Task 4: User Management Permissions, Dashboard Resources, and Market Actions UI

**Files:**
- Modify: `templates/index.html`
- Modify: `static/js/app.js`
- Modify: `static/css/style.css`
- Create: `tests/test_permission_resource_ui.js`
- Modify: `tests/test_runtime_ui.js`

**Interfaces:**
- Consumes Task 1 admin permission endpoints.
- Consumes Task 2 resource response.
- Produces testable pure render helpers for permission rows, market action sets, and resource cells.

- [ ] **Step 1: Write failing JavaScript behavior tests**

Build a minimal DOM harness and assert:

```javascript
assert.deepEqual(actionNames(managerApp), ['start', 'stop', 'visit', 'detail']);
assert.deepEqual(actionNames(accessOnlyApp), ['visit']);
assert.equal(resourceCell({state:'running', cpu_percent:1.8, memory_mb:86}), 'CPU 1.8% · 内存 86 MB');
assert.equal(resourceCell({state:'stopped'}), '未运行');
```

Also test tri-state permission serialization, immutable owner/admin controls, empty authorized market copy, dashboard timer interval `5000`, timer cancellation on navigation/logout, stale response suppression, and absence of dashboard action buttons.

- [ ] **Step 2: Run tests and verify RED**

```sh
node tests/test_permission_resource_ui.js
node tests/test_runtime_ui.js
```

Expected: failures because the render helpers, permission dialog, resource column, and market action controls are missing.

- [ ] **Step 3: Implement the user-management permission editor**

Add an `应用权限` button to each administrator user row and a keyboard-accessible dialog/side panel containing application name, owner, and a native select with `无权限/仅访问/可管理`. Load and save only through admin endpoints. Disable inherent admin/owner rows with explanatory text. Show independent loading/saving/error states and reload the server result after save.

Remove the app-detail authorization panel and its load/save handlers from the template and JavaScript. Do not leave duplicate hidden controls.

- [ ] **Step 4: Implement dashboard resource refresh and market controls**

Rename the final dashboard header to `占用资源`. Render application rows first, then merge `/apps/resources` results by app ID. Start one 5-second timer only while `state.currentPage === 'dashboard'`; clear it on every navigation away and logout. Ignore responses whose request generation is older than the current page generation.

Change the market card footer to render explicit buttons in the confirmed order. The card itself must not open details for access-only users. Allow ordinary users to navigate to market and change the empty message to `暂无已授权应用，请联系管理员` when no search term is active.

- [ ] **Step 5: Run frontend behavior and syntax tests**

```sh
node --check static/js/app.js
node tests/test_permission_resource_ui.js
node tests/test_runtime_ui.js
node tests/test_config_editor.js
```

Expected: all pass.

- [ ] **Step 6: Commit Task 4**

```sh
git add templates/index.html static/js/app.js static/css/style.css tests/test_permission_resource_ui.js tests/test_runtime_ui.js
git commit -m "feat: move app grants to users and show live resources"
```

### Task 5: Integration Regression, Documentation, and Release Compatibility

**Files:**
- Modify: `README.md`
- Modify: `MicroCapsule_Platform_Guide.md`
- Modify: `docs/docker-deployment.md`
- Modify: `tests/test_integration.py`
- Modify: `tests/test_docker_ui.py`
- Modify: `tests/test_fixes.py` only if its existing response assertions conflict with the approved privacy contract; preserve unrelated local hunks through patch staging.

**Interfaces:**
- Confirms both systemd and retained Docker deployment modes implement the same public permission/resource contract.

- [ ] **Step 1: Write failing end-to-end permission and privacy tests**

Add an integration sequence that creates a new ordinary user, verifies an empty list, grants access, verifies only visit/ticket behavior, upgrades to manage, verifies lifecycle/detail, downgrades and revokes. Add privacy assertions across list/detail/resources/admin grants so no raw PID/container ID/path/exception appears for access-only users.

- [ ] **Step 2: Run integration tests and verify RED where coverage is missing**

```sh
python -m unittest tests.test_integration tests.test_docker_ui -v
```

Expected: any uncovered cross-component contract fails before documentation changes.

- [ ] **Step 3: Complete integration fixes and documentation**

Document administrator grant workflow, default-deny registration, market action matrix, 5-second resource semantics, first-sample CPU `—`, and unavailable metrics. State that Docker statistics require the runtime agent and that code deployment aggregates the managed process tree. Do not claim long-term metrics or Docker deployment on the production server.

- [ ] **Step 4: Run full verification**

Run each Python test module in a fresh process as required by the repository, then:

```sh
python -m compileall -q app
sh -n docker/*.sh
node --check static/js/app.js
node tests/test_permission_resource_ui.js
node tests/test_runtime_ui.js
node tests/test_config_editor.js
git diff --check
```

On Linux, additionally run `tests/test_oci_upload_permissions.py` and the native `/proc` sampler against a disposable managed process tree. Do not deploy to `192.0.2.10` without a separate explicit deployment authorization.

- [ ] **Step 5: Commit Task 5**

```sh
git add README.md MicroCapsule_Platform_Guide.md docs/docker-deployment.md tests/test_integration.py tests/test_docker_ui.py
git commit -m "docs: explain centralized grants and live app resources"
```

## Final Review Gate

- Run an independent whole-branch code/security review against the design spec.
- Resolve all Critical and Important findings before declaring implementation complete.
- Confirm the worktree still contains all pre-existing unrelated changes byte-for-byte and that only task commits were added.
- Report systemd code deployment as the production path and Docker deployment as retained but inactive.
