"""Application configuration powered by Pydantic Settings."""

from functools import lru_cache
from pathlib import Path

from pydantic import Field
from pydantic_settings import BaseSettings, SettingsConfigDict

BASE_DIR = Path(__file__).resolve().parent.parent


class Settings(BaseSettings):
    """Centralized configuration loaded from environment variables and `.env`."""

    model_config = SettingsConfigDict(
        env_file=BASE_DIR / ".env",
        env_file_encoding="utf-8",
        case_sensitive=True,
        extra="ignore",
    )

    # Hugging Face Inference API settings
    HF_TOKEN: str = Field(default="", repr=False)
    HF_MODEL_ID: str = "Qwen/Qwen2.5-Coder-7B-Instruct"
    HF_API_URL: str = "https://router.huggingface.co/v1"
    HF_PROVIDER: str = ""

    # Model generation settings
    MODEL_TEMPERATURE: float = Field(default=0.2, ge=0.0, le=2.0)
    MODEL_MAX_TOKENS: int = Field(default=1024, ge=1, le=32768)
    MODEL_TIMEOUT: float = Field(default=60.0, gt=0.0, le=600.0)
    MODEL_MAX_RETRIES: int = Field(default=2, ge=0, le=10)

    # Application settings
    APP_NAME: str = "AgentX"
    BACKEND_HOST: str = "127.0.0.1"
    BACKEND_PORT: int = Field(default=8000, ge=1, le=65535)
    CORS_ORIGINS: str = "http://localhost:8501,http://127.0.0.1:8501"
    BACKEND_TIMEOUT: float = Field(default=90.0, gt=0.0, le=600.0)

    @property
    def cors_origins_list(self) -> list[str]:
        """Parse comma-separated CORS origins into a clean list."""
        origins = [item.strip() for item in self.CORS_ORIGINS.split(",") if item.strip()]
        return origins or ["http://localhost:8501", "http://127.0.0.1:8501"]

    # Docker Sandbox & Code Execution settings
    DOCKER_IMAGE: str = "python:3.12-slim"
    SANDBOX_TIMEOUT: float = Field(default=15.0, gt=0.0, le=120.0)
    SANDBOX_MEMORY_LIMIT: str = "256m"
    SANDBOX_CPU_LIMIT: float = Field(default=0.5, gt=0.0, le=4.0)
    SANDBOX_PIDS_LIMIT: int = Field(default=64, ge=8, le=1024)
    CODE_EXEC_MAX_ATTEMPTS: int = Field(default=3, ge=1, le=3)

    # Storage paths
    GENERATED_FILES_DIR: str = "generated_files"
    UPLOAD_DIR: str = "uploads"
    MAX_UPLOAD_SIZE_MB: int = Field(default=10, ge=1, le=100)

    @property
    def generated_files_path(self) -> Path:
        """Return the resolved path for generated output files."""
        path = Path(self.GENERATED_FILES_DIR)
        return path if path.is_absolute() else BASE_DIR / path

    @property
    def upload_path(self) -> Path:
        """Return the resolved path for uploaded input files."""
        path = Path(self.UPLOAD_DIR)
        return path if path.is_absolute() else BASE_DIR / path

    def ensure_directories(self) -> None:
        """Ensure required runtime storage directories exist."""
        self.generated_files_path.mkdir(parents=True, exist_ok=True)
        self.upload_path.mkdir(parents=True, exist_ok=True)


@lru_cache
def get_settings() -> Settings:
    """Return a cached Settings instance."""
    return Settings()


settings = get_settings()
