"""Unit and conditional live Docker tests for the AgentX sandbox runner."""

from __future__ import annotations

import asyncio
from pathlib import Path
import tempfile
import unittest
from unittest.mock import AsyncMock, patch

from app.sandbox import DockerSandboxRunner, DockerUnavailableError, SandboxConfig


def _check_docker_ready() -> bool:
    runner = DockerSandboxRunner()
    if not runner.is_docker_cli_installed():
        return False
    available, _ = asyncio.run(runner.is_docker_available())
    return available


DOCKER_AVAILABLE = _check_docker_ready()


class TestSandboxConfigAndCommand(unittest.TestCase):
    """Unit tests verifying Docker security hardening flags."""

    def test_build_command_enforces_security_controls(self) -> None:
        cfg = SandboxConfig(
            image="python:3.12-slim",
            timeout_seconds=10.0,
            memory_limit="256m",
            cpu_limit=0.5,
            pids_limit=64,
            container_user="65534:65534",
            network_mode="none",
        )
        runner = DockerSandboxRunner(config=cfg)
        with tempfile.TemporaryDirectory() as tmp:
            workspace = Path(tmp)
            cmd = runner.build_command(workspace, "agentx-sandbox-test")

        joined = " ".join(cmd)
        self.assertIn("docker", Path(cmd[0]).name.lower())
        self.assertIn("--rm", cmd)
        self.assertIn("--network none", joined)
        self.assertIn("--ipc none", joined)
        self.assertIn("--user 65534:65534", joined)
        self.assertIn("--cpus 0.5", joined)
        self.assertIn("--memory 256m", joined)
        self.assertIn("--memory-swap 256m", joined)
        self.assertIn("--pids-limit 64", joined)
        self.assertIn("--read-only", cmd)
        self.assertIn("--cap-drop ALL", joined)
        self.assertIn("--security-opt no-new-privileges:true", joined)
        self.assertIn("--tmpfs /tmp:rw,noexec,nosuid,size=64m", joined)
        self.assertIn("--workdir /workspace", joined)
        self.assertIn(f"type=bind,source={workspace.resolve()},target=/workspace", joined)
        self.assertEqual(cmd[-4:], ["python:3.12-slim", "python", "-I", "/workspace/main.py"])
        # Ensure host secrets / env files are never forwarded.
        self.assertNotIn("--env-file", cmd)
        self.assertNotIn("HF_TOKEN", joined)


class TestSandboxExecutionBehavior(unittest.IsolatedAsyncioTestCase):
    """Unit tests for unavailable Docker handling and cleanup semantics."""

    async def test_raises_when_docker_unavailable_without_host_exec(self) -> None:
        runner = DockerSandboxRunner()
        with patch.object(
            runner,
            "is_docker_available",
            new=AsyncMock(return_value=(False, "Docker CLI not found")),
        ):
            with self.assertRaises(DockerUnavailableError) as ctx:
                await runner.execute("print('must not run on host')")
        self.assertIn("Host execution is disabled", str(ctx.exception))

    async def test_timeout_triggers_cleanup_and_reports_timeout(self) -> None:
        cfg = SandboxConfig(timeout_seconds=0.1)
        runner = DockerSandboxRunner(config=cfg)

        class _HangingProcess:
            returncode: int | None = None

            async def communicate(self) -> tuple[bytes, bytes]:
                await asyncio.sleep(5)
                return b"", b""

            def kill(self) -> None:
                self.returncode = -9

            async def wait(self) -> int:
                return -9

        cleanup_mock = AsyncMock()
        with (
            patch.object(runner, "is_docker_available", new=AsyncMock(return_value=(True, None))),
            patch("asyncio.create_subprocess_exec", new=AsyncMock(return_value=_HangingProcess())),
            patch.object(runner, "_force_remove_container", new=cleanup_mock),
        ):
            result = await runner.execute("while True:\n    pass")

        self.assertFalse(result.success)
        self.assertTrue(result.timed_out)
        self.assertIn("timed out", (result.error or "").lower())
        self.assertGreaterEqual(cleanup_mock.await_count, 2)


@unittest.skipUnless(
    DOCKER_AVAILABLE,
    "Docker CLI/daemon is not available on this machine; live sandbox security tests were NOT executed.",
)
class TestDockerSandboxIntegration(unittest.IsolatedAsyncioTestCase):
    """Real Docker container integration & security tests (run only when Docker is available)."""

    async def test_live_basic_execution_and_file_creation(self) -> None:
        # Allow headroom for Docker Desktop cold container start on Windows/WSL2.
        runner = DockerSandboxRunner(config=SandboxConfig(timeout_seconds=30.0))
        code = (
            "from pathlib import Path\n"
            "Path('output.txt').write_text('ok', encoding='utf-8')\n"
            "print('SANDBOX_OK')"
        )
        res = await runner.execute(code)
        self.assertTrue(res.success, res.stderr)
        self.assertEqual(res.stdout, "SANDBOX_OK")
        self.assertIn("output.txt", res.created_files)

    async def test_live_network_isolation(self) -> None:
        runner = DockerSandboxRunner()
        code = (
            "import socket\n"
            "try:\n"
            "    socket.create_connection(('1.1.1.1', 53), timeout=2)\n"
            "    print('NETWORK_REACHABLE')\n"
            "except OSError:\n"
            "    print('NETWORK_BLOCKED')\n"
        )
        res = await runner.execute(code)
        self.assertTrue(res.success, res.stderr)
        self.assertEqual(res.stdout, "NETWORK_BLOCKED")

    async def test_live_restricted_filesystem_and_non_root(self) -> None:
        runner = DockerSandboxRunner()
        code = (
            "import os\n"
            "print('UID:', os.getuid())\n"
            "try:\n"
            "    open('/should_fail.txt', 'w').write('x')\n"
            "    print('ROOT_WRITABLE')\n"
            "except OSError:\n"
            "    print('ROOT_READONLY')\n"
        )
        res = await runner.execute(code)
        self.assertTrue(res.success, res.stderr)
        self.assertIn("UID: 65534", res.stdout)
        self.assertIn("ROOT_READONLY", res.stdout)

    async def test_live_timeout_enforcement(self) -> None:
        runner = DockerSandboxRunner(config=SandboxConfig(timeout_seconds=1.5))
        res = await runner.execute("import time\ntime.sleep(10)")
        self.assertFalse(res.success)
        self.assertTrue(res.timed_out)

    async def test_live_container_cleanup(self) -> None:
        runner = DockerSandboxRunner()
        res = await runner.execute("print('cleanup check')")
        self.assertTrue(res.success)
        assert res.container_name is not None
        docker_bin = runner.get_docker_binary() or "docker"
        proc = await asyncio.create_subprocess_exec(
            docker_bin,
            "ps",
            "-a",
            "--filter",
            f"name=^{res.container_name}$",
            "--format",
            "{{.Names}}",
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
        )
        stdout, _ = await proc.communicate()
        self.assertEqual(stdout.decode().strip(), "")


if __name__ == "__main__":
    unittest.main()
