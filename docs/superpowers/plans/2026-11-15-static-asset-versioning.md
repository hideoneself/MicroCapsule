# Static Asset Versioning Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Make every formal release serve content-versioned JS/CSS URLs and expose installed release metadata.

**Architecture:** A focused release metadata service reads the installed `release.json`, validates safe display fields, and supplies an `asset_version` to the Jinja template and version API. HTML uses `no-cache`; versioned static assets use immutable caching.

**Tech Stack:** Python 3.12, FastAPI, Starlette StaticFiles/Jinja2, pytest, Node test runner.

**Spec:** `docs/superpowers/specs/2026-11-15-security-release-and-cache-design.md`

## Global Constraints

- Ubuntu 24.04 single-node systemd code deployment; do not enable Docker or add Redis.
- `asset_version` must contain only URL-safe characters and fall back to a deterministic content hash.
- HTML must revalidate; versioned JS/CSS may be cached immutably.
- Never expose secrets or private signing material through metadata APIs.

---

### Task 1: Installed release metadata service

**Files:**
- Create: `app/services/release_metadata.py`
- Modify: `app/config.py`
- Test: `tests/test_release_metadata.py`

**Interfaces:**
- Produces: `settings.project_root: Path`, `ReleaseMetadata(version, commit, asset_version, key_id, installed_at)` and `load_release_metadata(root: Path) -> ReleaseMetadata`.

- [ ] **Step 1: Write failing metadata tests**

```python
def test_release_metadata_uses_safe_manifest_asset_version(tmp_path):
    (tmp_path/'release.json').write_text(json.dumps({
        'version':'1.2.0','commit':'abcdef123456','asset_version':'abcdef1','key_id':'prod-1'
    }))
    assert load_release_metadata(tmp_path).asset_version == 'abcdef1'

def test_release_metadata_rejects_unsafe_asset_version(tmp_path):
    (tmp_path/'release.json').write_text('{"asset_version":"../bad"}')
    assert re.fullmatch(r'[A-Za-z0-9._-]{8,64}', load_release_metadata(tmp_path).asset_version)
```

- [ ] **Step 2: Run `python -m pytest -q tests/test_release_metadata.py` and confirm failure because the module is missing.**
- [ ] **Step 3: Implement the frozen dataclass, strict field length checks, safe regex, JSON error fallback, and SHA-256 fallback over `static/js/app.js` plus `static/css/style.css`.**
- [ ] **Step 4: Run the metadata tests and confirm PASS.**
- [ ] **Step 5: Commit with `git commit -m "Add installed release metadata service"`.**

### Task 2: Versioned template URLs and cache policy

**Files:**
- Modify: `app/main.py`
- Modify: `templates/index.html`
- Test: `tests/test_static_asset_versioning.py`
- Test: `tests/test_permission_resource_ui.js`

**Interfaces:**
- Consumes: `load_release_metadata(settings.project_root)`.
- Produces: `GET /api/system/version` and template variable `release.asset_version`.

- [ ] **Step 1: Write failing HTTP tests**

```python
def test_index_revalidates_and_references_versioned_assets(client):
    response = client.get('/')
    assert 'no-cache' in response.headers['cache-control']
    assert re.search(r'/static/js/app\.js\?v=[A-Za-z0-9._-]+', response.text)
    assert re.search(r'/static/css/style\.css\?v=[A-Za-z0-9._-]+', response.text)

def test_versioned_static_assets_are_immutable(client):
    response = client.get('/static/js/app.js?v=test1234')
    assert 'immutable' in response.headers['cache-control']
```

- [ ] **Step 2: Run the two named tests and confirm the unversioned template/cache assertions fail.**
- [ ] **Step 3: Pass release metadata to `TemplateResponse`, append `?v={{ release.asset_version }}` in both asset tags, add narrowly scoped cache middleware, and return only public metadata from `/api/system/version`.**
- [ ] **Step 4: Add a Node assertion that both template URLs contain the same version expression; run Python and Node tests.**
- [ ] **Step 5: Commit with `git commit -m "Version browser assets by installed release"`.**

### Task 3: Build metadata and end-to-end cache verification

**Files:**
- Modify: `build_dist.py`
- Modify: `release.sh`
- Modify: `tools/healthcheck.py`
- Test: `tests/test_build_dist.py`
- Test: `tests/test_healthcheck.py`
- Modify: `README.md`

**Interfaces:**
- Produces v1-compatible metadata fields now; the signed-release plan upgrades the manifest to format 2 without changing `asset_version` semantics.

- [ ] **Step 1: Write failing build tests asserting `version`, `commit`, `asset_version`, and `built_at` are deterministic and that `asset_version` changes when JS changes.**
- [ ] **Step 2: Run `python -m pytest -q tests/test_build_dist.py tests/test_healthcheck.py` and confirm failure.**
- [ ] **Step 3: Add explicit build inputs (`--version`, `--commit`, `SOURCE_DATE_EPOCH`), emit the metadata, and extend healthcheck to compare index asset URLs with `/api/system/version`.**
- [ ] **Step 4: Build twice with identical inputs and compare archive SHA-256; mutate a copied JS fixture and verify only the expected asset version changes.**
- [ ] **Step 5: Run frontend tests plus build/health tests, update offline build documentation, and commit with `git commit -m "Build and verify versioned static assets"`.**

### Task 4: Verification gate

- [ ] Run `git diff --check`.
- [ ] Run `python -m pytest -q tests/test_release_metadata.py tests/test_static_asset_versioning.py tests/test_build_dist.py tests/test_healthcheck.py`.
- [ ] Run `node --test tests/test_permission_navigation.js tests/test_permission_resource_ui.js tests/test_runtime_ui.js tests/test_config_editor.js`.
- [ ] Build an offline archive twice and confirm identical SHA-256 for identical inputs.
- [ ] Request a code review covering cache correctness, metadata disclosure, and compatibility; resolve all blocking findings before starting the session-security plan.
