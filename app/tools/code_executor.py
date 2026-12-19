"""Orchestrates LLM Python code generation, Docker execution, and error correction."""

from __future__ import annotations

import logging

from pydantic import BaseModel, Field

from app.llm import LLMError
from app.sandbox import DockerSandboxRunner, DockerUnavailableError
from app.tools.code_generator import CodeGenerationError, CodeGenerator, GeneratedCode

logger = logging.getLogger(__name__)

MAX_ALLOWED_ATTEMPTS = 3


class ExecutionAttempt(BaseModel):
    """Audit record for a single code generation / execution attempt."""

    attempt_number: int
    code: str = ""
    stdout: str = ""
    stderr: str = ""
    exit_code: int | None = None
    execution_time: float = 0.0
    timed_out: bool = False
    error: str | None = None
    created_files: list[str] = Field(default_factory=list)


class CodeExecutionResult(BaseModel):
    """Structured final result returned by `CodeExecutor` and `POST /execute`."""

    success: bool
    generated_code: str = ""
    stdout: str = ""
    stderr: str = ""
    attempts: int = 0
    execution_time: float = 0.0
    error: str | None = None
    exit_code: int | None = None
    timed_out: bool = False
    created_files: list[str] = Field(default_factory=list)
    attempt_history: list[ExecutionAttempt] = Field(default_factory=list)


class CodeExecutor:
    """Generates, validates, executes, and auto-corrects Python code inside Docker."""

    def __init__(
        self,
        code_generator: CodeGenerator,
        sandbox_runner: DockerSandboxRunner | None = None,
        *,
        max_attempts: int = MAX_ALLOWED_ATTEMPTS,
    ) -> None:
        self.code_generator = code_generator
        self.sandbox_runner = sandbox_runner or DockerSandboxRunner()
        self.max_attempts = max(1, min(max_attempts, MAX_ALLOWED_ATTEMPTS))

    async def execute_task(
        self,
        task: str,
        *,
        requirements: str | None = None,
    ) -> CodeExecutionResult:
        """Run up to `max_attempts` (max 3) generate -> validate -> execute -> fix cycles."""
        cleaned_task = task.strip()
        if not cleaned_task:
            return CodeExecutionResult(
                success=False,
                attempts=0,
                error="Task description must not be empty.",
            )

        history: list[ExecutionAttempt] = []
        total_time = 0.0
        last_code = ""
        last_error = ""
        last_exit_code: int | None = None

        for attempt in range(1, self.max_attempts + 1):
            # Step 1: Generate initial code or ask Qwen to fix the previous failure.
            generated: GeneratedCode
            try:
                if attempt == 1:
                    generated = await self.code_generator.generate_code(
                        cleaned_task,
                        requirements=requirements,
                    )
                else:
                    generated = await self.code_generator.fix_code(
                        cleaned_task,
                        failed_code=last_code,
                        error_output=last_error,
                        exit_code=last_exit_code,
                        requirements=requirements,
                    )
            except LLMError as exc:
                error_msg = f"LLM API error during code generation: {exc.message}"
                logger.warning("Attempt %d/%d LLM error: %s", attempt, self.max_attempts, error_msg)
                history.append(
                    ExecutionAttempt(
                        attempt_number=attempt,
                        code=last_code,
                        stderr=error_msg,
                        error=error_msg,
                    )
                )
                return CodeExecutionResult(
                    success=False,
                    generated_code=last_code,
                    stderr=error_msg,
                    attempts=len(history),
                    execution_time=round(total_time, 4),
                    error=error_msg,
                    attempt_history=history,
                )
            except CodeGenerationError as exc:
                last_error = str(exc)
                last_exit_code = None
                logger.warning("Attempt %d/%d code extraction failed: %s", attempt, self.max_attempts, last_error)
                history.append(
                    ExecutionAttempt(
                        attempt_number=attempt,
                        code=last_code,
                        stderr=last_error,
                        error=last_error,
                    )
                )
                continue

            last_code = generated.code

            # Step 2: Syntax validity check (NOT a security boundary — Docker isolates execution).
            if not generated.syntax_valid:
                last_error = generated.syntax_error or "Syntax validation failed."
                last_exit_code = 1
                logger.info("Attempt %d/%d syntax error: %s", attempt, self.max_attempts, last_error)
                history.append(
                    ExecutionAttempt(
                        attempt_number=attempt,
                        code=last_code,
                        stderr=last_error,
                        exit_code=1,
                        error=last_error,
                    )
                )
                continue

            # Step 3: Execute inside the isolated Docker sandbox.
            try:
                sandbox_result = await self.sandbox_runner.execute(last_code)
            except DockerUnavailableError as exc:
                error_msg = str(exc)
                logger.error("Docker sandbox unavailable: %s", error_msg)
                history.append(
                    ExecutionAttempt(
                        attempt_number=attempt,
                        code=last_code,
                        stderr=error_msg,
                        error=error_msg,
                    )
                )
                return CodeExecutionResult(
                    success=False,
                    generated_code=last_code,
                    stderr=error_msg,
                    attempts=len(history),
                    execution_time=round(total_time, 4),
                    error=error_msg,
                    attempt_history=history,
                )

            total_time += sandbox_result.execution_time
            history.append(
                ExecutionAttempt(
                    attempt_number=attempt,
                    code=last_code,
                    stdout=sandbox_result.stdout,
                    stderr=sandbox_result.stderr,
                    exit_code=sandbox_result.exit_code,
                    execution_time=sandbox_result.execution_time,
                    timed_out=sandbox_result.timed_out,
                    error=sandbox_result.error,
                    created_files=sandbox_result.created_files,
                )
            )

            if sandbox_result.success:
                return CodeExecutionResult(
                    success=True,
                    generated_code=last_code,
                    stdout=sandbox_result.stdout,
                    stderr=sandbox_result.stderr,
                    attempts=len(history),
                    execution_time=round(total_time, 4),
                    error=None,
                    exit_code=sandbox_result.exit_code,
                    timed_out=False,
                    created_files=sandbox_result.created_files,
                    attempt_history=history,
                )

            last_error = sandbox_result.stderr or sandbox_result.error or "Execution failed."
            last_exit_code = sandbox_result.exit_code
            logger.info(
                "Attempt %d/%d failed (exit_code=%s, timed_out=%s)",
                attempt,
                self.max_attempts,
                last_exit_code,
                sandbox_result.timed_out,
            )

        final_attempt = history[-1] if history else ExecutionAttempt(attempt_number=0, error="No attempts executed.")
        return CodeExecutionResult(
            success=False,
            generated_code=last_code,
            stdout=final_attempt.stdout,
            stderr=final_attempt.stderr,
            attempts=len(history),
            execution_time=round(total_time, 4),
            error=final_attempt.error or last_error or "Code execution failed after maximum attempts.",
            exit_code=final_attempt.exit_code,
            timed_out=final_attempt.timed_out,
            created_files=final_attempt.created_files,
            attempt_history=history,
        )
