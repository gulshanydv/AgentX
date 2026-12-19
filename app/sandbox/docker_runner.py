"""Hardened Docker-based sandbox for executing untrusted Python code."""

from __future__ import annotations

import asyncio
import logging
import os
from pathlib import Path
import shutil
import tempfile
import time
from uuid import uuid4

from pydantic import BaseModel, Field

from app.sandbox.sandbox_config import SandboxConfig

logger = logging.getLogger(__name__)


class SandboxExecutionResult(BaseModel):
    """Structured outcome from a single Docker container execution."""

    success: bool
    stdout: str = ""
    stderr: str = ""
    exit_code: int | None = None
    execution_time: float = 0.0
    timed_out: bool = False
    error: str | None = None
    container_name: str | None = None
    created_files: list[str] = Field(default_factory=list)


class DockerUnavailableError(RuntimeError):
    """Raised when the Docker CLI is missing or the Docker daemon is unreachable."""


def _truncate_output(raw: bytes, max_bytes: int) -> str:
    """Decode bytes safely and truncate oversized output streams."""
    if len(raw) <= max_bytes:
        return raw.decode("utf-8", errors="replace").rstrip("\r\n")
    truncated = raw[:max_bytes].decode("utf-8", errors="replace").rstrip("\r\n")
    return f"{truncated}\n...[output truncated to {max_bytes} bytes]"


def resolve_docker_binary(configured: str = "docker") -> str | None:
    """Resolve the Docker CLI path from PATH or standard Windows install locations."""
    found = shutil.which(configured)
    if found:
        return found

    if configured != "docker":
        return None

    candidates: list[Path] = []
    local_app_data = os.getenv("LOCALAPPDATA")
    if local_app_data:
        candidates.append(Path(local_app_data) / "Programs" / "DockerDesktop" / "resources" / "bin" / "docker.exe")
    candidates.append(Path(r"C:\Program Files\Docker\Docker\resources\bin\docker.exe"))

    for candidate in candidates:
        if candidate.is_file():
            return str(candidate)
    return None


class DockerSandboxRunner:
    """Executes Python scripts inside an ephemeral, isolated Docker container.

    Security boundary note:
    Generated Python code is NEVER executed directly on the host via `exec()` or
    host Python `subprocess`. All untrusted execution is delegated exclusively to
    an isolated Docker container configured with network isolation, non-root user,
    dropped capabilities, read-only root filesystem, and strict CPU/memory/PID limits.
    """

    def __init__(self, config: SandboxConfig | None = None) -> None:
        self.config = config or SandboxConfig.from_settings()

    def get_docker_binary(self) -> str | None:
        """Return the resolved Docker CLI binary path, or None if unavailable."""
        return resolve_docker_binary(self.config.docker_binary)

    def is_docker_cli_installed(self) -> bool:
        """Return True if the Docker CLI binary is found on PATH or standard locations."""
        return self.get_docker_binary() is not None

    async def is_docker_available(self) -> tuple[bool, str | None]:
        """Verify that Docker CLI is installed and the daemon responds."""
        docker_bin = self.get_docker_binary()
        if not docker_bin:
            return (
                False,
                f"Docker CLI ('{self.config.docker_binary}') is not installed or not on PATH.",
            )

        try:
            proc = await asyncio.create_subprocess_exec(
                docker_bin,
                "info",
                "--format",
                "{{.ServerVersion}}",
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.PIPE,
            )
            stdout, stderr = await asyncio.wait_for(proc.communicate(), timeout=5.0)
        except FileNotFoundError:
            return False, f"Docker CLI ('{docker_bin}') was not found."
        except TimeoutError:
            return False, "Timed out while checking Docker daemon availability."
        except OSError as exc:
            return False, f"Failed to contact Docker daemon: {exc}"

        if proc.returncode != 0:
            err = stderr.decode("utf-8", errors="replace").strip() or "Docker daemon unavailable."
            return False, f"Docker daemon is not running or inaccessible: {err}"

        version = stdout.decode("utf-8", errors="replace").strip()
        logger.debug("Docker daemon available (server_version=%s)", version)
        return True, None

    def build_command(self, workspace_dir: Path, container_name: str) -> list[str]:
        """Construct the hardened `docker run` command list for a single execution."""
        cfg = self.config
        docker_bin = self.get_docker_binary() or cfg.docker_binary
        resolved_workspace = str(workspace_dir.resolve())
        script_path = f"{cfg.workdir}/{cfg.script_filename}"

        cmd: list[str] = [
            docker_bin,
            "run",
            "--rm",
            "--name",
            container_name,
            "--network",
            cfg.network_mode,
            "--ipc",
            "none",
            "--user",
            cfg.container_user,
            "--cpus",
            str(cfg.cpu_limit),
            "--memory",
            cfg.memory_limit,
            "--memory-swap",
            cfg.memory_limit,
            "--pids-limit",
            str(cfg.pids_limit),
            "--ulimit",
            f"nofile={cfg.nofile_limit}:{cfg.nofile_limit}",
            "--ulimit",
            f"fsize={cfg.max_file_size_bytes}:{cfg.max_file_size_bytes}",
            "--workdir",
            cfg.workdir,
            "--mount",
            f"type=bind,source={resolved_workspace},target={cfg.workdir}",
            "--tmpfs",
            f"/tmp:rw,noexec,nosuid,size={cfg.tmpfs_size}",
            "--env",
            "PYTHONDONTWRITEBYTECODE=1",
            "--env",
            "PYTHONUNBUFFERED=1",
            "--env",
            "HOME=/tmp",
        ]

        if cfg.read_only_root:
            cmd.append("--read-only")
        if cfg.drop_all_capabilities:
            cmd.extend(["--cap-drop", "ALL"])
        if cfg.no_new_privileges:
            cmd.extend(["--security-opt", "no-new-privileges:true"])

        cmd.extend([cfg.image, "python", "-I", script_path])
        return cmd

    async def execute(self, code: str) -> SandboxExecutionResult:
        """Execute Python code in an ephemeral Docker container and clean up afterwards."""
        available, reason = await self.is_docker_available()
        if not available:
            raise DockerUnavailableError(
                f"Cannot execute code safely because Docker is unavailable: {reason} "
                "Host execution is disabled for security."
            )

        cfg = self.config
        container_name = f"agentx-sandbox-{uuid4().hex[:12]}"
        temp_dir = Path(tempfile.mkdtemp(prefix="agentx_sandbox_"))
        script_file = temp_dir / cfg.script_filename
        script_file.write_text(code, encoding="utf-8")

        # Make the mounted workspace writable by the non-root container user on POSIX systems.
        try:
            temp_dir.chmod(0o777)
            script_file.chmod(0o644)
        except OSError:
            pass

        cmd = self.build_command(temp_dir, container_name)
        start_time = time.perf_counter()
        timed_out = False
        stdout_bytes = b""
        stderr_bytes = b""
        exit_code: int | None = None
        proc: asyncio.subprocess.Process | None = None

        try:
            proc = await asyncio.create_subprocess_exec(
                *cmd,
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.PIPE,
            )
            try:
                stdout_bytes, stderr_bytes = await asyncio.wait_for(
                    proc.communicate(),
                    timeout=cfg.timeout_seconds,
                )
                exit_code = proc.returncode
            except TimeoutError:
                timed_out = True
                logger.warning(
                    "Sandbox execution timed out after %.1fs (container=%s)",
                    cfg.timeout_seconds,
                    container_name,
                )
                await self._force_remove_container(container_name)
                if proc.returncode is None:
                    try:
                        proc.kill()
                        await asyncio.wait_for(proc.wait(), timeout=3.0)
                    except (ProcessLookupError, TimeoutError, OSError):
                        pass
                exit_code = -1

            elapsed = round(time.perf_counter() - start_time, 4)
            created_files = self._list_created_files(temp_dir, cfg.script_filename, cfg.max_created_files)
            stdout_text = _truncate_output(stdout_bytes, cfg.max_output_bytes)
            stderr_text = _truncate_output(stderr_bytes, cfg.max_output_bytes)

            if timed_out:
                return SandboxExecutionResult(
                    success=False,
                    stdout=stdout_text,
                    stderr=stderr_text or f"Execution timed out after {cfg.timeout_seconds} seconds.",
                    exit_code=exit_code,
                    execution_time=elapsed,
                    timed_out=True,
                    error=f"Execution timed out after {cfg.timeout_seconds} seconds.",
                    container_name=container_name,
                    created_files=created_files,
                )

            success = exit_code == 0
            error_msg = None if success else (stderr_text or f"Process exited with status code {exit_code}.")
            return SandboxExecutionResult(
                success=success,
                stdout=stdout_text,
                stderr=stderr_text,
                exit_code=exit_code,
                execution_time=elapsed,
                timed_out=False,
                error=error_msg,
                container_name=container_name,
                created_files=created_files,
            )
        except OSError as exc:
            elapsed = round(time.perf_counter() - start_time, 4)
            return SandboxExecutionResult(
                success=False,
                exit_code=None,
                execution_time=elapsed,
                error=f"Failed to launch Docker container: {exc}",
                container_name=container_name,
            )
        finally:
            await self._force_remove_container(container_name)
            shutil.rmtree(temp_dir, ignore_errors=True)

    async def _force_remove_container(self, container_name: str) -> None:
        """Best-effort cleanup ensuring no orphaned sandbox container remains."""
        docker_bin = self.get_docker_binary() or self.config.docker_binary
        try:
            cleanup_proc = await asyncio.create_subprocess_exec(
                docker_bin,
                "rm",
                "-f",
                container_name,
                stdout=asyncio.subprocess.DEVNULL,
                stderr=asyncio.subprocess.DEVNULL,
            )
            await asyncio.wait_for(cleanup_proc.wait(), timeout=5.0)
        except (FileNotFoundError, TimeoutError, OSError):
            pass

    @staticmethod
    def _list_created_files(workspace_dir: Path, script_filename: str, limit: int) -> list[str]:
        if limit <= 0 or not workspace_dir.exists():
            return []
        created: list[str] = []
        for path in sorted(workspace_dir.rglob("*")):
            if path.is_file():
                rel = path.relative_to(workspace_dir).as_posix()
                if rel != script_filename:
                    created.append(rel)
                    if len(created) >= limit:
                        break
        return created
