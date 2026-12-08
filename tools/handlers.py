"""Validated tool handlers for the agents (DEC-036, DEC-042).

The LLM's tool arguments go through one Pydantic model per tool before the
tool runs: types are checked and every path is resolved inside the
workspace. Invalid arguments return an error string and the tool is not
called. The lab functions in file_io.py and code_executor.py stay
unconfined, so their tests keep calling them with any path.

dispatch_tool is the single entry point for the agents: it never raises and
always returns a ToolOutcome, whose observation goes back to the LLM
(DEC-062) and whose execution carries the structured result of exec_python
(DEC-063). It never runs a script that starts a web server (DEC-116).

Attributes:
    CODER_WORKSPACE_DIR: Absolute path of the Coder's working directory,
        from the CODER_WORKSPACE_DIR environment variable resolved against
        the repo root (DEC-045, DEC-140, DEC-151).
    TOOL_HANDLERS: Tool name to validated handler.

Typical usage example:

    from tools import dispatch_tool
    outcome = dispatch_tool("write_file", {"path": "hello.py", "content": "print(1)"})
    print(outcome.observation)
"""

import os
import re
from collections.abc import Mapping
from contextvars import ContextVar
from pathlib import Path
from typing import Callable, TypeVar

from dotenv import load_dotenv
from pydantic import BaseModel, ConfigDict, Field, ValidationError, field_validator

from orchestration.error_handling import call_resilient

from .code_executor import ExecutionResult, exec_python, run_python
from .file_io import read_file, write_file

T = TypeVar("T")

load_dotenv()

# DEC-045: resolved against the repo root, whatever directory the agent
# is started from.
_REPO_ROOT = Path(__file__).resolve().parent.parent


def _coder_workspace_dir(env: Mapping[str, str]) -> Path:
    """Returns the Coder's working directory from the environment.

    Args:
        env: Environment variables, usually ``os.environ``.

    Returns:
        ``CODER_WORKSPACE_DIR`` (default ``workspace_coder``) resolved against
        the repo root.

    Raises:
        ValueError: If ``CODER_WORKSPACE_DIR`` is empty, or if the old
            ``WORKSPACE_DIR`` is set without ``CODER_WORKSPACE_DIR``.
    """
    # DEC-151: an old .env must stop the program, never be ignored silently.
    if "WORKSPACE_DIR" in env and "CODER_WORKSPACE_DIR" not in env:
        raise ValueError(
            "WORKSPACE_DIR was renamed to CODER_WORKSPACE_DIR; "
            "rename it in your .env"
        )
    setting = env.get("CODER_WORKSPACE_DIR", "workspace_coder")
    if not setting.strip():
        raise ValueError("CODER_WORKSPACE_DIR must not be empty")
    return (_REPO_ROOT / setting).resolve()


CODER_WORKSPACE_DIR = _coder_workspace_dir(os.environ)


def resolve_in_workspace(path: str) -> str:
    """Resolves a path inside the workspace.

    Args:
        path: Path sent by the LLM. Relative paths go under CODER_WORKSPACE_DIR.

    Returns:
        The resolved absolute path.

    Raises:
        ValueError: If the path is empty or ends up outside the workspace.
    """
    # DEC-036, DEC-042: relative paths go under the workspace; anything that
    # ends up outside it (../, absolute path, symlink) is rejected.
    if not path.strip():
        raise ValueError("path must not be empty")
    candidate = Path(path)
    if not candidate.is_absolute():
        candidate = CODER_WORKSPACE_DIR / candidate
    resolved = candidate.resolve()
    if not resolved.is_relative_to(CODER_WORKSPACE_DIR):
        raise ValueError(
            f"path '{path}' is outside the workspace; "
            "use a path relative to the workspace"
        )
    return str(resolved)


class _PathArgs(BaseModel):
    """Arguments shared by every tool: a path confined to the workspace.

    Validation is strict: no type coercion and no extra arguments (DEC-042).

    Attributes:
        path: Absolute path inside CODER_WORKSPACE_DIR, resolved by the validator.
    """
    # strict: "10" is not an int and 1 is not a path; extra arguments are errors.
    model_config = ConfigDict(extra="forbid", strict=True)

    path: str

    @field_validator("path")
    @classmethod
    def _confine(cls, path: str) -> str:
        """Resolves the path inside the workspace.

        Args:
            path: Path sent by the LLM.

        Returns:
            The resolved absolute path.

        Raises:
            ValueError: If the path is empty or outside the workspace.
        """
        return resolve_in_workspace(path)


class ReadFileArgs(_PathArgs):
    """Arguments of read_file."""


class WriteFileArgs(_PathArgs):
    """Arguments of write_file.

    Attributes:
        content: Full text content to write.
    """
    content: str


class ExecPythonArgs(_PathArgs):
    """Arguments of exec_python.

    Attributes:
        timeout: Seconds to allow, at least 1. None lets exec_python use
            EXEC_TIMEOUT (DEC-037).
    """
    timeout: int | None = Field(default=None, ge=1)


def _describe(error: ValidationError) -> str:
    """Formats a validation error for the LLM.

    Args:
        error: The Pydantic validation error.

    Returns:
        One "field: message" item per problem, separated by "; ".
    """
    return "; ".join(
        f"{'.'.join(str(part) for part in err['loc']) or 'arguments'}: {err['msg']}"
        for err in error.errors()
    )


def _validate(
    model: type[BaseModel], tool_name: str, kwargs: dict
) -> BaseModel | str:
    """Validates the LLM's arguments for one tool.

    Args:
        model: Pydantic model that validates the tool's arguments.
        tool_name: Name of the tool, used in the error message.
        kwargs: Arguments sent by the LLM.

    Returns:
        The validated model, or an error string for the LLM if the
        arguments are invalid.
    """
    try:
        return model.model_validate(kwargs)
    except ValidationError as e:
        return f"Error: invalid arguments for {tool_name}: {_describe(e)}"


def _validated(model: type[BaseModel], tool: Callable[..., str]) -> Callable[..., str]:
    """Wraps a tool so its arguments are validated before it runs.

    Args:
        model: Pydantic model that validates the tool's arguments.
        tool: Lab tool function to call with the validated arguments.

    Returns:
        A handler that takes the LLM's arguments as keyword arguments.
    """
    def handler(**kwargs) -> str:
        """Validates the LLM's arguments and calls the tool.

        Args:
            **kwargs: Arguments sent by the LLM.

        Returns:
            The tool's result, or an error string without calling the tool
            if the arguments are invalid.
        """
        args = _validate(model, tool.__name__, kwargs)
        if isinstance(args, str):
            return args
        return tool(**args.model_dump())

    handler.__name__ = tool.__name__
    return handler


TOOL_HANDLERS = {
    "read_file": _validated(ReadFileArgs, read_file),
    "write_file": _validated(WriteFileArgs, write_file),
    "exec_python": _validated(ExecPythonArgs, exec_python),
}


# DEC-116: names bound to a Flask app, and the calls that start a server.
_FLASK_APP = re.compile(r"^\s*(\w+)\s*=\s*(?:flask\.)?Flask\(", re.MULTILINE)
_SERVER_CALL = re.compile(r"\buvicorn\.run\(|\.serve_forever\(")


def _server_start(path: str) -> str | None:
    """Returns the call that makes a script start a web server, if any (DEC-116).

    Args:
        path: Absolute path of the script, already confined to the workspace.

    Returns:
        The matching call text, e.g. ``"app.run("``; None when the script
        does not start a server or cannot be read (exec_python then reports
        the problem itself).
    """
    try:
        source = Path(path).read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError):
        return None
    for name in _FLASK_APP.findall(source):
        match = re.search(rf"\b{re.escape(name)}\.run\(", source)
        if match:
            return match.group(0)
    match = _SERVER_CALL.search(source)
    return match.group(0).lstrip(".") if match else None


def _server_refusal(path: str, call: str) -> str:
    """Returns the observation for a script that starts a server and was not run.

    Args:
        path: Absolute path of the script.
        call: The call that starts the server.

    Returns:
        An "Error: ..." message that says what to do instead.
    """
    name = Path(path).name
    return (
        f"Error: {name} starts a web server ({call}...), which never ends, so it was "
        f"not run. Keep that call inside `if __name__ == \"__main__\":` in {name}, "
        "then write a separate check script that imports it and calls it in-process "
        "(for Flask, app.test_client()), and run the check script."
    )


current_writes: ContextVar[list[str] | None] = ContextVar("current_writes", default=None)
"""Paths ``write_file`` wrote in the current Coder pass, in order (DEC-252).

None outside a pass: ``dispatch_tool`` then records nothing. The Coder node
sets a new list at the start of each pass and reads it when the pass fails
before ``Finish``.
"""


class ToolOutcome(BaseModel):
    """Result of one tool call made through dispatch_tool (DEC-067).

    Attributes:
        observation: Text returned to the LLM; never empty (DEC-062).
        execution: Structured result when exec_python ran the script
            (DEC-063); None for any other tool or when the call was rejected
            before running.
    """
    model_config = ConfigDict(frozen=True)

    observation: str
    execution: ExecutionResult | None = None


def _infrastructure_retried(name: str, call: Callable[[], T]) -> T:
    """Returns the result of a tool call, retried when it raises (DEC-220, DEC-255).

    An exception that escapes the tool is retried like a model call's:
    ``transient`` (an ``OSError``) and ``unknown`` (anything unexpected), up
    to ``RETRY_MAX`` times. A tool's own result (a script that fails, an
    "Error: ..." text) is not an exception, so it is never repeated. Local
    tools have no breaker (DEC-243).

    Args:
        name: Tool name, for the log.
        call: The tool call.

    Returns:
        What the tool returns.

    Raises:
        StructuredError: When the call fails for good.
    """
    return call_resilient(name, call, breaker=False)  # DEC-255: transient and unknown


def dispatch_tool(name: str, args: object) -> ToolOutcome:
    """Runs a tool requested by the LLM without ever raising (DEC-062).

    Args:
        name: Tool name chosen by the LLM.
        args: Arguments already parsed from the LLM's JSON. Anything that is
            not a dict is rejected; missing, extra or mistyped arguments are
            rejected by the Pydantic wrappers (DEC-042).

    Returns:
        A ToolOutcome. Unknown tools, non-object arguments, invalid arguments,
        a script that starts a web server (DEC-116) and unexpected errors
        give an "Error: ..." observation and no execution.
    """
    try:
        if name not in TOOL_HANDLERS:
            return ToolOutcome(
                observation=(
                    f"Error: unknown tool '{name}'. "
                    f"Available tools: {', '.join(TOOL_HANDLERS)}"
                )
            )
        if not isinstance(args, dict):
            return ToolOutcome(
                observation=(
                    f"Error: arguments for {name} must be a JSON object, "
                    f"got {type(args).__name__}"
                )
            )
        if name == "exec_python":
            # DEC-063: same validation as the wrapper, but keep the
            # structured result for the agent's loop.
            parsed = _validate(ExecPythonArgs, name, args)
            if isinstance(parsed, str):
                return ToolOutcome(observation=parsed)
            call = _server_start(parsed.path)
            if call is not None:  # DEC-116: a server never ends; it is not run
                return ToolOutcome(observation=_server_refusal(parsed.path, call))
            execution = _infrastructure_retried(name, lambda: run_python(**parsed.model_dump()))
            return ToolOutcome(observation=execution.output, execution=execution)
        observation = _infrastructure_retried(name, lambda: TOOL_HANDLERS[name](**args))
        writes = current_writes.get()
        if name == "write_file" and writes is not None and not observation.startswith("Error"):
            writes.append(args["path"])  # DEC-252: known even if the agent never finishes
        return ToolOutcome(observation=observation)
    except Exception as e:
        return ToolOutcome(observation=f"Error: tool '{name}' failed: {e}")
