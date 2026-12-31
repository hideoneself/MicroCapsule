"""Validated ZIP installation with one database/directory commit boundary."""
from dataclasses import asdict
from types import SimpleNamespace
import json
import os
import stat
from pathlib import Path
import re
import shutil
import sqlite3
import uuid
import ast
import tempfile

from fastapi import HTTPException

from app.config import settings
from app.database import utcnow
from app.models.app import AppUploadRecord, MicroApp
from app.services.app_lifecycle import prepare_app_runtime, remove_app_runtime, stop_app_runtime
from app.services.app_presentation import audit_app, describe_app, public_runtime_error, runtime_error_status
from app.services.auth import check_permission
from app.services.app_audit import audit_actor
from app.services.container_bundle import (
    ContainerBundleError, extract_container_image, validate_container_bundle,
)
from app.services.operations import app_operation_lock, save_upload, validate_app_options
from app.services.sandbox import MicroAppSandbox, SandboxError
from app.services.scanner import scan_directory

MAX_APP_UPLOAD_SIZE = 100 * 1024 * 1024
_APP_ID = re.compile(r'[A-Za-z0-9][A-Za-z0-9_-]{0,63}\Z')


def _carry_sqlite_databases(previous: Path, staged: Path):
    """Keep top-level SQLite app state when replacing a Python application."""
    for source in previous.glob('*.sqlite3'):
        if source.is_symlink() or not source.is_file():
            raise HTTPException(400, '应用数据库路径无效')
        target = staged / source.name
        if target.exists() or target.is_symlink():
            raise HTTPException(400, '更新包不得包含已有应用数据库')
        try:
            with sqlite3.connect(source.as_uri() + '?mode=ro', uri=True) as old, sqlite3.connect(target) as new:
                old.backup(new)
            os.chmod(target, 0o600)
        except sqlite3.Error as exc:
            target.unlink(missing_ok=True)
            raise HTTPException(400, '无法保留应用数据库，更新已取消') from exc


class _InstallSession:
    """Runtime.prepare may flush this installation, but cannot commit it early.

    All other session operations retain SQLAlchemy behavior. The outer installer
    alone commits the new app metadata, verified digest and upload record.
    """
    def __init__(self, session):
        self.session = session

    def __getattr__(self, name):
        return getattr(self.session, name)

    def commit(self):
        self.session.flush()


def _require_owner(user, app):
    if user.role != 'admin' and not (user.role == 'developer' and app.owner_id == user.id):
        raise HTTPException(403, '权限不足：只有管理员或应用所有者可以升级此应用')


def _oci_upload_available():
    if settings.docker_enabled:
        return True
    worker = os.getenv("MICROCAPSULE_OCI_WORKER_SOCKET")
    if not worker or not settings.containers_enabled:
        return False
    try:
        return stat.S_ISSOCK(os.stat(worker).st_mode)
    except OSError:
        return False


def _metadata(zip_path, runtime_type, original_filename):
    if runtime_type == 'oci':
        bundle = validate_container_bundle(str(zip_path))
        if not bundle.read_only or bundle.max_cpu > 4:
            raise HTTPException(400, 'OCI 应用须使用只读根目录，CPU 配额为 0.1–4 核')
        config = asdict(bundle)
        config.update(image_ref=bundle.image_ref, image_digest='', runtime_type='oci')
    else:
        config = MicroAppSandbox.validate_zip_structure(str(zip_path))
        config = {**config, 'runtime_type': 'python', 'image_ref': '',
                  'image_digest': '', 'container_port': 0, 'max_cpu': 1.0}
    app_id = config.get('app_id') or os.path.splitext(original_filename)[0]
    if not isinstance(app_id, str) or not _APP_ID.fullmatch(app_id):
        raise HTTPException(400, 'app_id 不合法：仅支持字母/数字/下划线/连字符，长度 1-64 位')
    options = validate_app_options(config)
    options.update(
        app_id=app_id, name=config.get('name', app_id), version=config.get('version', '1.0.0'),
        description=config.get('description', ''),
        max_memory_mb=config.get('max_memory_mb', settings.default_max_memory_mb),
        max_cpu_time_s=config.get('max_cpu_time_s', settings.default_max_cpu_time_s),
        runtime_type=runtime_type, image_ref=config['image_ref'], image_digest='',
        container_port=config['container_port'], max_cpu=config['max_cpu'],
    )
    if settings.docker_enabled:
        _validate_docker_metadata(options)
    return options


def _validate_docker_metadata(metadata):
    from app.runtime_agent_policy import (
        app_container_name, import_image_reference, validate_resource_options, PolicyError,
    )
    from app.services.docker_python_runtime import DockerPythonRuntime
    from app.services.docker_oci_runtime import DockerOCIRuntime
    try:
        app_container_name(settings.docker_instance_id, metadata['app_id'])
        row = SimpleNamespace(**metadata)
        runtime = DockerOCIRuntime() if row.runtime_type == 'oci' else DockerPythonRuntime()
        options = runtime._options(row)
        validate_resource_options({**options, 'internal_port': row.container_port if row.runtime_type == 'oci' else 5000}, require_port=True)
        if row.runtime_type == 'oci':
            import_image_reference(settings.docker_instance_id, settings.docker_python_runner_image,
                                   row.app_id, row.image_ref)
    except (PolicyError, SandboxError, ValueError, TypeError, OverflowError):
        raise HTTPException(400, '应用配置超出 Docker 运行策略，请检查应用 ID、镜像、64–2048 MiB 内存、CPU、PID 和网络设置') from None


def _application_root(root, project_root):
    """Resolve only the root-owned shared apps link created by managed releases."""
    directory = Path(root)
    if not directory.is_symlink():
        return directory
    release = Path(project_root)
    shared = release.parent.parent / "apps"
    if (directory != release / "apps" or release.parent.name != "releases"
            or directory.lstat().st_uid != 0 or os.readlink(directory) != "../../apps"
            or shared.is_symlink() or not shared.is_dir()):
        raise HTTPException(400, "应用安装目录无效")
    return shared


def _replace(zip_path, metadata, runtime_type, db, user, upload_size, safe_filename):
    actor = user.id
    app_id = metadata['app_id']
    app_root = _application_root(settings.apps_dir, settings.project_root)
    final = app_root / app_id
    if os.path.lexists(final) and (final.is_symlink() or not final.is_dir()):
        raise HTTPException(400, '应用安装目录无效')
    temporary = app_root / f'{app_id}.tmp{uuid.uuid4().hex}'
    backup = None
    previous = None
    installed = False
    with app_operation_lock(app_id), audit_actor(actor):
        # Re-query under the same lock used by lifecycle operations: ownership
        # and installed metadata must not come from before an upload/upgrade wait.
        existing = db.query(MicroApp).filter_by(app_id=app_id).populate_existing().first()
        if existing:
            _require_owner(user, existing)
            if not settings.docker_enabled and existing.runtime_type == runtime_type == 'python':
                from app.services.app_rollback import rollback_metadata
                previous = rollback_metadata(existing)
        try:
            if runtime_type == 'oci':
                temporary.mkdir(mode=0o750)
                # Docker services share the platform primary group (10001).
                # Override umask and inherited setgid groups before publication.
                os.chown(temporary, -1, os.getegid())
                os.chmod(temporary, 0o750)
                extract_container_image(str(zip_path), str(temporary / 'image.tar'), readable_gid=os.getegid())
                # Persist only validated metadata, never paths/extra JSON fields.
                config = {**metadata, 'runtime': 'oci', 'image': metadata['image_ref'], 'read_only': True}
                (temporary / 'config.json').write_text(json.dumps(config, ensure_ascii=False), encoding='utf-8')
            else:
                MicroAppSandbox.extract_app(str(zip_path), str(temporary))
            initial_runtime_config = {}
            if runtime_type == 'python':
                from app.services.runtime_config_file import read_runtime_config
                try:
                    initial_runtime_config = read_runtime_config(str(temporary))
                except FileNotFoundError:
                    pass
                except (OSError, ValueError):
                    raise HTTPException(400, '应用包中的 runtime_config.json 无法读取或格式无效') from None
            findings = scan_directory(str(temporary)) if settings.static_scan_enabled and runtime_type == 'python' else []
            high = [finding for finding in findings if finding.get('severity') == 'HIGH']
            if high:
                raise HTTPException(400, {'message': '静态代码扫描发现高危风险，已拒绝上传', 'findings': high[:20]})
            if existing:
                # A failed upgrade restores the old stopped installation. Stopping
                # the previous process/container is an explicit earlier boundary.
                stop_app_runtime(existing, db)
                if not settings.docker_enabled and existing.runtime_type == 'oci' and existing.container_id:
                    remove_app_runtime(existing, db)
                if settings.docker_enabled and existing.container_id:
                    from app.services.docker_python_runtime import DockerPythonRuntime
                    from app.services.docker_oci_runtime import DockerOCIRuntime
                    runtime = DockerOCIRuntime(db) if existing.runtime_type == 'oci' else DockerPythonRuntime(db)
                    runtime.remove(existing)
                if runtime_type == 'python' and existing.runtime_type == 'python':
                    _carry_sqlite_databases(final, temporary)
            if os.path.lexists(final):
                backup = app_root / f'{app_id}.old{uuid.uuid4().hex}'
                os.replace(final, backup)
            os.replace(temporary, final)
            installed = True
            if existing:
                candidate = existing
                for key, value in metadata.items():
                    setattr(candidate, key, value)
            else:
                candidate = MicroApp(**metadata, owner_id=user.id,
                                     runtime_config=json.dumps(initial_runtime_config, ensure_ascii=False))
                db.add(candidate)
            candidate.storage_path = str(final)
            candidate.status = 'stopped'
            candidate.pid = -1
            candidate.port = 0
            candidate.container_id = ''
            candidate.runtime_host = ''
            candidate.resume_on_start = 0
            candidate.restart_count = 0
            candidate.last_error = ''
            candidate.updated_at = utcnow()
            preparation_action = 'image_import' if runtime_type == 'oci' else 'runtime_prepare'
            try:
                # The agent sees only <apps_root>/<validated_id>/image.tar.
                # Preparation commits are converted to flushes until our commit.
                prepare_app_runtime(candidate, _InstallSession(db))
            except Exception:
                if not settings.docker_enabled:
                    audit_app(actor, app_id, preparation_action, 'failure')
                raise
            if not settings.docker_enabled:
                audit_app(actor, app_id, preparation_action, 'success')
            db.add(AppUploadRecord(
                app_id=app_id, version=metadata['version'], file_name=safe_filename,
                file_size=upload_size, uploaded_by=user.id, status='success',
                scan_findings=json.dumps(findings),
            ))
            db.commit()
        except Exception:
            rollback_result = 'success'
            try:
                db.rollback()
            except Exception:
                rollback_result = 'failure'
            try:
                if installed:
                    shutil.rmtree(final)
                if backup is not None and os.path.lexists(backup):
                    os.replace(backup, final)
            except Exception:
                rollback_result = 'failure'
                raise
            finally:
                if installed or backup is not None:
                    audit_app(actor, app_id, 'upload_rollback', rollback_result)
            raise
        finally:
            shutil.rmtree(temporary, ignore_errors=True)
        if backup is not None:
            if previous:
                from app.services.app_rollback import retain_previous
                try:
                    retain_previous(app_root, candidate, backup, previous)
                except OSError:
                    audit_app(actor, app_id, 'upload_rollback', 'failure')
            else:
                shutil.rmtree(backup, ignore_errors=True)
        return candidate


async def install_upload(file, runtime_type, db, user):
    """Own all upload cleanup, including validation and permission failures."""
    actor = user.id
    app_id = ''
    zip_path = None
    try:
        if not check_permission(user, 'upload_app'):
            raise HTTPException(403, '权限不足：无法上传应用')
        if runtime_type not in ('python', 'oci'):
            raise HTTPException(400, 'runtime_type 仅支持 python 或 oci')
        if runtime_type == 'oci' and not _oci_upload_available():
            raise HTTPException(503, 'OCI 运行服务尚未就绪')
        original = os.path.basename((file.filename or '').replace('\\', '/'))
        if not original.endswith('.zip'):
            raise HTTPException(400, '仅支持 .zip 格式')
        safe_filename = f'{uuid.uuid4().hex}_{original}'
        zip_path = Path(settings.uploads_dir) / safe_filename
        try:
            upload_size = await save_upload(file, str(zip_path), MAX_APP_UPLOAD_SIZE)
        except ValueError:
            raise HTTPException(413, '应用包超过 100MB 上限') from None
        except RuntimeError:
            raise HTTPException(507, '存储空间不足，无法接收应用包') from None
        try:
            metadata = _metadata(zip_path, runtime_type, original)
        except (ContainerBundleError, SandboxError, ValueError, TypeError):
            raise HTTPException(400, '应用包校验失败，请检查所选类型与 ZIP 规范') from None
        app_id = metadata['app_id']
        candidate = _replace(zip_path, metadata, runtime_type, db, user, upload_size, safe_filename)
        audit_app(actor, app_id, 'upload', 'success')
        return {'message': '应用上传成功', 'app': describe_app(candidate, True, True)}
    except HTTPException as error:
        audit_app(actor, app_id, 'upload', 'denied' if error.status_code == 403 else 'failure')
        raise
    except Exception as error:
        audit_app(actor, app_id, 'upload', 'failure')
        raise HTTPException(runtime_error_status(error), public_runtime_error(error, 'runtime_install_failed')) from None
    finally:
        if zip_path is not None:
            zip_path.unlink(missing_ok=True)


async def preflight_upload(file, runtime_type, db, user):
    if not check_permission(user, 'upload_app'):
        raise HTTPException(403, '权限不足：无法上传应用')
    if runtime_type not in ('python', 'oci'):
        raise HTTPException(400, '运行类型无效')
    if runtime_type == 'oci' and not _oci_upload_available():
        raise HTTPException(503, 'OCI 运行服务尚未就绪')
    original = Path((file.filename or '').replace('\\', '/')).name
    if not original.endswith('.zip'):
        raise HTTPException(400, '仅支持 ZIP 应用包')
    with tempfile.TemporaryDirectory(prefix='app-preflight-', dir=settings.uploads_dir) as directory:
        archive = Path(directory, 'package.zip')
        try:
            await save_upload(file, str(archive), MAX_APP_UPLOAD_SIZE)
            info = _metadata(archive, runtime_type, original)
            existing = db.query(MicroApp).filter_by(app_id=info['app_id']).first()
            if existing:
                _require_owner(user, existing)
            result = {'app_id': info['app_id'], 'name': info['name'], 'version': info['version'],
                      'existing_version': existing.version if existing else None}
            if runtime_type == 'oci':
                return result
            root = Path(directory, 'payload')
            MicroAppSandbox.extract_app(str(archive), str(root))
            if not (root / 'main.py').is_file() or not (root / 'config.json').is_file():
                raise ValueError('ZIP 根目录缺少 main.py 或 config.json')
            ast.parse((root / 'main.py').read_bytes(), filename='main.py')
            findings = scan_directory(str(root)) if settings.static_scan_enabled else []
            if any(item.get('severity') == 'HIGH' for item in findings):
                raise HTTPException(400, '静态扫描发现高风险项')
            requirements = root / 'requirements.txt'
            wheels = len(list((root / 'packages').glob('*.whl')))
            if requirements.is_file() and any(line.strip() and not line.lstrip().startswith('#')
                                              for line in requirements.read_text().splitlines()) and not wheels:
                raise HTTPException(400, '存在依赖清单但缺少离线 wheel')
            return {**result, 'templates': (root / 'templates').is_dir(), 'static': (root / 'static').is_dir(),
                    'wheels': wheels}
        except (SandboxError, ContainerBundleError, SyntaxError, ValueError, OSError, RuntimeError):
            raise HTTPException(400, '应用包预检失败，请检查入口、配置和离线依赖') from None
