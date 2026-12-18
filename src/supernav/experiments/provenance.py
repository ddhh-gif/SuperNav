"""Record the inputs and runtime identity shared by an experiment sweep."""

from __future__ import annotations

import glob
import importlib.metadata
import json
import os
import platform
import shutil
import subprocess
import sys
from datetime import datetime, timezone
from pathlib import Path

from supernav.paths import resolve_asset_path
from supernav.runtime.config import write_json


def _git(path):
    if shutil.which("git") is None:
        return {"path": str(path), "commit": None}
    def run(*args):
        result = subprocess.run(["git", "-C", str(path), *args], capture_output=True, text=True)
        return result.stdout.strip() if result.returncode == 0 else None

    root = run("rev-parse", "--show-toplevel")
    if root is None:
        return {"path": str(path), "commit": None}
    return {
        "path": root,
        "commit": run("rev-parse", "HEAD"),
        "branch": run("branch", "--show-current"),
        "status": run("status", "--porcelain", "--untracked-files=normal"),
        "runtime_status": run("status", "--porcelain", "--untracked-files=normal", "--",
                              "src", "configs", "skills", "scripts", "pyproject.toml", "setup.cfg", "MANIFEST.in"),
    }


def current_code():
    return _git(Path(__file__).resolve().parent)


def runtime_changes(code, agent):
    lines = (code.get("runtime_status") or "").splitlines()
    if agent in {"pi", "responses", None}:
        # The Codex CLI backend is imported only when it is selected.
        lines = [line for line in lines
                 if line.split(maxsplit=1)[-1] != "src/supernav/runtime/codex_agent.py"]
    return "\n".join(lines)


def _environment():
    relevant = ("HAB_", "HABITAT_", "SUPERNAV_", "NAV_", "CUDA_", "EGL_", "LD_", "PYTHON", "OMP_")
    explicit = {"PATH", "CODEX_HOME", "VIRTUAL_ENV", "CONDA_PREFIX", "HTTP_PROXY", "HTTPS_PROXY",
                "ALL_PROXY", "NO_PROXY", "http_proxy", "https_proxy", "all_proxy", "no_proxy"}
    result = {}
    for key, value in os.environ.items():
        if key.startswith(relevant) or key in explicit:
            if any(word in key.upper() for word in ("KEY", "TOKEN", "SECRET", "PASSWORD", "AUTH")) or "://" in value and "@" in value:
                result[key] = "<present>"
            else:
                result[key] = value
    return result


class InputFiles:
    def __init__(self, root):
        self.root = Path(root)
        self.entries = {}

    def add(self, value, role, *, base=None):
        if not isinstance(value, (str, Path)) or not str(value).strip():
            return None
        path = Path(os.path.expandvars(str(value))).expanduser()
        if not path.is_absolute():
            path = (base or self.root) / path
        path = path.absolute()
        key = (str(path), role)
        if key not in self.entries:
            entry = {"path": str(path), "resolved_path": str(path.resolve()), "role": role}
            try:
                stat = path.stat()
            except OSError as error:
                entry["error"] = str(error)
            else:
                entry.update(size_bytes=stat.st_size, mtime_ns=stat.st_mtime_ns,
                             kind="directory" if path.is_dir() else "file")
            self.entries[key] = entry
        return path

    def tree(self, value, role):
        root = self.add(value, role)
        if root and root.is_dir():
            for path in sorted(root.rglob("*")):
                if path.is_file():
                    self.add(path, role)

    def scene_dataset(self, value):
        path = self.add(value, "scene_dataset_config")
        if not path or not path.is_file():
            return
        data = json.loads(path.read_text())
        for mesh in data.get("navmesh_instances", {}).values():
            self.add(mesh, "navmesh", base=path.parent)
        for group in ("stages", "scene_instances", "objects", "light_setups"):
            for extension, entries in data.get(group, {}).get("paths", {}).items():
                for entry in entries:
                    pattern = str(path.parent / entry)
                    matches = [Path(name) for name in glob.glob(pattern)]
                    for match in matches:
                        files = sorted(match.rglob(f"*{extension}")) if match.is_dir() else [match]
                        for file in files:
                            self.add(file, f"scene_{group}")
                            if group == "stages" and file.suffix == ".json":
                                stage = json.loads(file.read_text())
                                for field in ("render_asset", "collision_asset", "semantic_asset",
                                              "semantic_descriptor_filename", "nav_asset"):
                                    if stage.get(field):
                                        self.add(stage[field], field, base=file.parent)


def record_provenance(output, *, root, config, config_sources=(), rows=(), instructions=None,
                      skill_snapshot=None, additional_inputs=()):
    """Write once before execution; actual episode inputs remain in the existing logs."""
    files = InputFiles(root)
    for path in config_sources:
        files.add(path, "experiment_config")
    files.add(instructions or config.get("instructions_file"), "task_manifest")
    for value, role in ((config.get("prompts_dir"), "prompts"),
                        ((config.get("skill_runtime") or {}).get("root"), "skills"),
                        (skill_snapshot, "skill_snapshot")):
        if value:
            files.tree(resolve_asset_path(value, base=root) or value, role)
    datasets = {config.get("scene_dataset_config_file")}
    for row in rows:
        datasets.add(row.get("scene_dataset_config_file"))
        files.add(row.get("source_episode"), "source_episode")
        files.add((row.get("ground_truth") or {}).get("source_episode"), "source_episode")
    for dataset in sorted(value for value in datasets if value):
        files.scene_dataset(resolve_asset_path(dataset, base=root) or dataset)

    for agent in (config.get("agents") or {}).values():
        for key in ("command", "node_command"):
            command = agent.get(key)
            if command:
                files.add(shutil.which(command) or command, "agent_executable")
    for key in ("SUPERNAV_HABITAT_PYTHON", "SUPERNAV_HABITAT_ROOT", "PYTHONPATH"):
        for value in os.environ.get(key, "").split(os.pathsep):
            files.add(value, key)
    if config.get("agent") in {"codex", "codex_profile"}:
        files.add(Path(os.environ.get("CODEX_HOME", Path.home() / ".codex")) / "config.toml", "codex_source_config")
    if config.get("agent") == "pi":
        agent = (config.get("agents") or {}).get("pi", {})
        files.add(agent.get("node_command") or shutil.which("node") or Path.home() / "runtime/node/bin/node",
                  "agent_executable")
        module_root = Path(agent.get("module_root") or Path.home() / "runtime/pi-agent").expanduser()
        files.add(module_root / "package.json", "pi_package")
        files.add(module_root / "package-lock.json", "pi_dependencies")
        for name in ("pi-ai", "pi-agent-core"):
            files.add(module_root / "node_modules" / "@earendil-works" / name / "package.json", "pi_package")
    for value in config.get("provenance_inputs", []):
        files.add(value, "declared_external_input")
    for value in json.loads(os.environ.get("SUPERNAV_PROVENANCE_INPUTS", "[]")):
        files.add(value, "declared_external_input")
    for value, role in additional_inputs:
        files.add(value, role, base=Path.cwd())

    # The launcher may live outside the Git checkout. Record existing script
    # paths from the process ancestry without storing parent command strings.
    pid = os.getppid()
    while pid > 1:
        proc = Path("/proc") / str(pid)
        try:
            cwd = (proc / "cwd").resolve(strict=True)
            arguments = (proc / "cmdline").read_bytes().split(b"\0")
            status = (proc / "status").read_text()
        except OSError:
            break
        for argument in arguments:
            if len(argument) > 4096 or b"\n" in argument:
                continue
            path = Path(os.fsdecode(argument))
            if path.suffix in {".sh", ".py", ".mjs"} and (cwd / path).is_file():
                files.add(cwd / path, "launcher_script")
        parent = next((line.split()[-1] for line in status.splitlines() if line.startswith("PPid:")), "1")
        pid = int(parent)

    code = current_code()
    workspace = _git(root)
    write_json(output, {
        "schema": "supernav_run_provenance/v1",
        "recorded_at": datetime.now(timezone.utc).isoformat(),
        "code": code,
        "workspace": workspace,
        "argv": sys.argv,
        "cwd": str(Path.cwd()),
        "hostname": platform.node(),
        "platform": platform.platform(),
        "python": {"executable": sys.executable, "version": sys.version,
                   "packages": sorted({(dist.metadata.get("Name", ""), dist.version)
                                       for dist in importlib.metadata.distributions()})},
        "environment": _environment(),
        "files": list(files.entries.values()),
        "external_file_identity": "resolved path, size and mtime at execution start",
    })
    if runtime_changes(code, config.get("agent")):
        raise RuntimeError(f"Uncommitted runtime files in {code['path']}; commit them before the experiment. See {output}")
