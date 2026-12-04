"""Allowlisted Docker specifications for the privileged runtime agent.

Request paths are never accepted. The installation's apps root and Docker daemon
must be controlled by the operator; application code is untrusted.
"""
from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
import re

_ID = re.compile(r"[A-Za-z0-9][A-Za-z0-9_-]{0,63}\Z")
_DIGEST = re.compile(r"sha256:[a-f0-9]{64}\Z")
_IMAGE_REFERENCE = re.compile(
    r"(?:[a-z0-9]+(?:[._-][a-z0-9]+)*(?::[0-9]{1,5})?/)*"
    r"[a-z0-9]+(?:[._-][a-z0-9]+)*(?::[A-Za-z0-9_][A-Za-z0-9_.-]{0,127})?\Z"
)
RESOURCE_FIELDS = frozenset({"memory", "nano_cpus", "pids", "network"})
PREPARE_CODE = (
    "import pathlib,subprocess,venv; "
    "venv.EnvBuilder(with_pip=True,symlinks=False,clear=True).create('/app/venv'); "
    "subprocess.run(['/app/venv/bin/python','-I','-m','pip','--isolated','install',"
    "'--no-index','--only-binary=:all:','--find-links=/app/packages',"
    "'-r','/app/requirements.txt'],check=True) "
    "if pathlib.Path('/app/requirements.txt').is_file() else None"
)


class PolicyError(ValueError):
    """A caller requested behavior outside the fixed agent policy."""


def strict_fields(data: object, required: set, optional=frozenset()) -> dict:
    if not isinstance(data, dict) or not required <= data.keys() or data.keys() - required - optional:
        raise PolicyError("invalid_request")
    return data


def mutation_condition(data: dict) -> str | None:
    """An optional immutable identity precondition for stop/remove only."""
    strict_fields(data, set(), {'expected_container_id'})
    if 'expected_container_id' not in data:
        return None
    identifier = data['expected_container_id']
    if not isinstance(identifier, str) or not re.fullmatch(r'[a-f0-9]{64}', identifier):
        raise PolicyError('invalid_request')
    return identifier


def validate_digest(value: object) -> str:
    if not isinstance(value, str) or not _DIGEST.fullmatch(value):
        raise PolicyError("invalid_request")
    return value


def canonical_image_reference(reference: str) -> str:
    """Normalize Docker Hub shorthand and implicit latest for identity checks."""
    repository, _, digest = reference.partition("@")
    last = repository.rsplit("/", 1)[-1]
    if ":" not in last:
        repository += ":latest"
    first, separator, remainder = repository.partition("/")
    if not separator or ("." not in first and ":" not in first and first != "localhost"):
        repository = "docker.io/" + repository
    elif first == "index.docker.io":
        repository = "docker.io/" + remainder
    if repository.startswith("docker.io/") and "/" not in repository[len("docker.io/"):]:
        repository = "docker.io/library/" + repository[len("docker.io/"):]
    return repository + ("@" + digest if digest else "")


def validate_image_reference(value: object) -> str:
    if not isinstance(value, str) or len(value) > 255 or not _IMAGE_REFERENCE.fullmatch(value):
        raise PolicyError("invalid_request")
    return value


# Shared by upload preflight, client validation and privileged policy.
RESOURCE_BOUNDS = {
    'memory': (64 * 1024**2, 2 * 1024**3, 512 * 1024**2),
    'nano_cpus': (100_000_000, 4_000_000_000, 1_000_000_000),
    'pids': (16, 256, 128), 'internal_port': (1, 65535, 8000),
}


def validate_resource_options(data, *, require_port=False):
    if require_port and 'internal_port' not in data:
        raise PolicyError('invalid_request')
    values = {}
    for key, (low, high, default) in RESOURCE_BOUNDS.items():
        value = data.get(key, default)
        if type(value) is not int or not low <= value <= high:
            raise PolicyError('invalid_request')
        values[key] = value
    return values


def app_container_name(instance_id, app_id, *, preparing=False):
    if (not isinstance(instance_id, str) or not _ID.fullmatch(instance_id)
            or not isinstance(app_id, str) or not _ID.fullmatch(app_id)):
        raise PolicyError('invalid_app_id')
    name = f'mc-app-{instance_id}-{app_id}'
    # Reserve the preparation suffix for the entire lifecycle.
    if len(name) + len('-prepare') > 63 or not re.fullmatch(r'[a-z0-9](?:[a-z0-9-]*[a-z0-9])?', name):
        raise PolicyError('invalid_container_name')
    return name + ('-prepare' if preparing else '')


def import_image_reference(instance_id, runner_image, app_id, reference):
    reference = validate_image_reference(reference)
    canonical = canonical_image_reference(reference)
    destination = canonical_image_reference(f'microcapsule/{instance_id}/{app_id}:imported')
    runner = canonical_image_reference(runner_image).split('@', 1)[0]
    runner_repository = runner.rsplit(':', 1)[0]
    if (canonical.rsplit(':', 1)[0] == runner_repository or
            destination.rsplit(':', 1)[0] == runner_repository):
        raise PolicyError('reserved_image_reference')
    repository, tag = canonical.rsplit(':', 1)
    namespace = repository.split('/', 1)[1]
    if namespace.startswith('microcapsule/') and tag == 'imported' and canonical != destination:
        raise PolicyError('reserved_image_reference')
    return reference


@dataclass(frozen=True)
class RuntimePolicy:
    instance_id: str
    apps_root: Path
    network_name: str
    runner_image: str

    def __post_init__(self):
        self.validate_app_id(self.instance_id)
        root = Path(self.apps_root)
        if not root.is_absolute() or root.resolve() != root or not root.is_dir():
            raise PolicyError("invalid_configuration")
        if not isinstance(self.network_name, str) or not _ID.fullmatch(self.network_name) or self.network_name in {"host", "none", "bridge"}:
            raise PolicyError("invalid_configuration")
        if not isinstance(self.runner_image, str) or not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._/:@-]{0,255}", self.runner_image):
            raise PolicyError("invalid_configuration")
        object.__setattr__(self, "apps_root", root)

    @staticmethod
    def validate_app_id(app_id: object) -> str:
        if not isinstance(app_id, str) or not _ID.fullmatch(app_id):
            raise PolicyError("invalid_app_id")
        return app_id

    def app_directory(self, app_id: str) -> Path:
        directory = self.apps_root / self.validate_app_id(app_id)
        if directory.resolve() != directory or not directory.is_dir():
            raise PolicyError("invalid_app_directory")
        # Docker's Binds syntax cannot represent these characters unambiguously.
        if any(c in str(directory) for c in (":", "\x00", "\n", "\r")):
            raise PolicyError("invalid_app_directory")
        return directory

    def container_name(self, app_id: str, *, preparing=False) -> str:
        return app_container_name(self.instance_id, app_id, preparing=preparing)

    def image_reference(self, app_id: str) -> str:
        # OCI repository components must be lowercase, unlike legacy app IDs.
        app_id = self.validate_app_id(app_id)
        if app_id != app_id.lower() or self.instance_id != self.instance_id.lower():
            raise PolicyError("invalid_image_identity")
        return f"microcapsule/{self.instance_id}/{app_id}:imported"

    def import_reference(self, app_id: str, reference: object) -> str:
        self.image_reference(app_id)  # Retain OCI lower-case identity validation.
        return import_image_reference(self.instance_id, self.runner_image, app_id, reference)

    def labels(self, app_id: str) -> dict:
        return {"io.microcapsule.managed": "true", "io.microcapsule.instance": self.instance_id,
                "io.microcapsule.app_id": self.validate_app_id(app_id)}

    def require_owner(self, app_id: str, inspected: dict) -> str:
        config = inspected.get("Config")
        labels = config.get("Labels") if isinstance(config, dict) else None
        if not isinstance(labels, dict) or any(labels.get(k) != v for k, v in self.labels(app_id).items()):
            raise PolicyError("ownership_conflict")
        identifier = inspected.get("Id")
        if not isinstance(identifier, str) or not re.fullmatch(r"[a-f0-9]{64}", identifier):
            raise PolicyError("ownership_conflict")
        return identifier

    def container_config(self, app_id: str, data: dict, *, preparing=False) -> dict:
        required = {"runtime"} if preparing else {"runtime", "internal_port"}
        optional = RESOURCE_FIELDS | ({"image", "expected_digest"} if data.get("runtime") == "oci" and not preparing else set())
        strict_fields(data, required, optional)
        runtime = data["runtime"]
        if not isinstance(runtime, str) or runtime not in ({"python"} if preparing else {"python", "oci"}):
            raise PolicyError("invalid_request")
        if data.get("network", self.network_name) != self.network_name:
            raise PolicyError("invalid_request")
        values = validate_resource_options(data, require_port=not preparing)
        directory = self.app_directory(app_id)
        image = self.runner_image
        if runtime == "oci":
            image = self.image_reference(app_id)
            if data.get("image") != image:
                raise PolicyError("invalid_request")
            validate_digest(data.get("expected_digest"))
        config = {
            "Image": image, "User": "10001:10001", "WorkingDir": "/app",
            "Labels": self.labels(app_id), "Tty": False,
            "HostConfig": {
                "ReadonlyRootfs": True, "Privileged": False, "CapDrop": ["ALL"],
                "SecurityOpt": ["no-new-privileges:true"], "PidsLimit": values["pids"],
                "Memory": values["memory"], "MemorySwap": values["memory"],
                "NanoCpus": values["nano_cpus"], "Tmpfs": {"/tmp": "rw,noexec,nosuid,nodev,size=67108864,mode=1777"},
                "Binds": [f"{directory}:/app:rw,rprivate"],
                "NetworkMode": "none" if preparing else self.network_name,
                "PortBindings": {}, "PublishAllPorts": False,
                "LogConfig": {"Type": "json-file", "Config": {"max-size": "10m", "max-file": "2"}},
            },
        }
        if runtime == "python":
            config["Entrypoint"] = (["/usr/local/bin/python", "-I", "-c", PREPARE_CODE] if preparing
                                    else ["/app/venv/bin/python", "-I", "/app/main.py"])
            config["Cmd"] = []
            if not preparing:
                config["Env"] = ["APP_HOST=0.0.0.0", f"APP_PORT={values['internal_port']}"]
        if not preparing:
            config["Labels"]["io.microcapsule.internal_port"] = str(values["internal_port"])
            config["ExposedPorts"] = {f"{values['internal_port']}/tcp": {}}
            config["NetworkingConfig"] = {"EndpointsConfig": {self.network_name: {
                "Aliases": [self.container_name(app_id)]}}}
        return config
