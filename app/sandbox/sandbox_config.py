"""Security and resource-limit configuration for the AgentX Docker sandbox."""

from __future__ import annotations

from pydantic import BaseModel, Field, field_validator

from app.config import Settings, get_settings


class SandboxConfig(BaseModel):
    """Hardened container runtime settings for isolated Python execution."""

    image: str = Field(default="python:3.12-slim", min_length=1)
    timeout_seconds: float = Field(default=15.0, gt=0.0, le=120.0)
    memory_limit: str = Field(default="256m", min_length=2)
    cpu_limit: float = Field(default=0.5, gt=0.0, le=4.0)
    pids_limit: int = Field(default=64, ge=8, le=1024)
    nofile_limit: int = Field(default=64, ge=16, le=1024)
    max_file_size_bytes: int = Field(default=10 * 1024 * 1024, ge=1024, le=100 * 1024 * 1024)
    tmpfs_size: str = Field(default="64m", min_length=2)
    container_user: str = Field(default="65534:65534", min_length=1)
    workdir: str = Field(default="/workspace", min_length=1)
    script_filename: str = Field(default="main.py", min_length=1)
    network_mode: str = Field(default="none", min_length=1)
    read_only_root: bool = Field(default=True)
    drop_all_capabilities: bool = Field(default=True)
    no_new_privileges: bool = Field(default=True)
    max_output_bytes: int = Field(default=65536, ge=1024, le=1048576)
    max_created_files: int = Field(default=20, ge=0, le=200)
    docker_binary: str = Field(default="docker", min_length=1)

    @field_validator("network_mode")
    @classmethod
    def forbid_host_network(cls, value: str) -> str:
        cleaned = value.strip().lower()
        if cleaned != "none":
            raise ValueError("Sandbox network_mode must be 'none' to enforce network isolation.")
        return cleaned

    @field_validator("container_user")
    @classmethod
    def forbid_root_user(cls, value: str) -> str:
        cleaned = value.strip()
        if cleaned in ("0", "0:0", "root", "root:root"):
            raise ValueError("Sandbox container_user must not run as root.")
        return cleaned

    @classmethod
    def from_settings(cls, settings: Settings | None = None) -> SandboxConfig:
        """Build a SandboxConfig from application Settings."""
        cfg = settings or get_settings()
        return cls(
            image=cfg.DOCKER_IMAGE,
            timeout_seconds=cfg.SANDBOX_TIMEOUT,
            memory_limit=cfg.SANDBOX_MEMORY_LIMIT,
            cpu_limit=cfg.SANDBOX_CPU_LIMIT,
            pids_limit=cfg.SANDBOX_PIDS_LIMIT,
        )
