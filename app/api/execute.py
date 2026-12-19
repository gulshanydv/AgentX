"""FastAPI endpoint for direct Python code generation and sandboxed execution (Phase 4)."""

from __future__ import annotations

from fastapi import APIRouter, Depends, Request
from pydantic import BaseModel, Field, field_validator

from app.api.llm import get_llm_client
from app.config import get_settings
from app.sandbox import DockerSandboxRunner, SandboxConfig
from app.tools import CodeExecutionResult, CodeExecutor, CodeGenerator

router = APIRouter(tags=["Code Execution"])


class ExecuteRequest(BaseModel):
    """Request payload for `POST /execute`."""

    task: str = Field(..., min_length=1, description="Programming task to solve and run in Python.")
    requirements: str | None = Field(
        default=None,
        description="Optional constraints or output requirements.",
    )

    @field_validator("task")
    @classmethod
    def task_must_not_be_blank(cls, value: str) -> str:
        stripped = value.strip()
        if not stripped:
            raise ValueError("Task must not be empty or whitespace.")
        return stripped


def get_code_executor(request: Request) -> CodeExecutor:
    """Return the shared CodeExecutor reusing the app's Phase 2 LLM client."""
    executor: CodeExecutor | None = getattr(request.app.state, "code_executor", None)
    if executor is None:
        settings = get_settings()
        llm_client = get_llm_client(request)
        generator = CodeGenerator(llm_client=llm_client)
        sandbox = DockerSandboxRunner(config=SandboxConfig.from_settings(settings))
        executor = CodeExecutor(
            code_generator=generator,
            sandbox_runner=sandbox,
            max_attempts=settings.CODE_EXEC_MAX_ATTEMPTS,
        )
        request.app.state.code_executor = executor
    return executor


@router.post("/execute", response_model=CodeExecutionResult)
async def execute_code(
    payload: ExecuteRequest,
    executor: CodeExecutor = Depends(get_code_executor),
) -> CodeExecutionResult:
    """Generate Python code using Qwen and execute it inside the isolated Docker sandbox."""
    return await executor.execute_task(
        payload.task,
        requirements=payload.requirements,
    )
