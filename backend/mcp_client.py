"""FastMCP 4 stdio client manager with timeouts, crash-recovery reconnect, and out-of-band MCP JWT injection."""

import asyncio
import json
import os
import re
import sys
import time
from collections.abc import Callable
from contextlib import AsyncExitStack
from dataclasses import asdict, dataclass, is_dataclass
from typing import Any, Literal

from fastmcp import Client
from fastmcp.client.transports import StdioTransport
from fastmcp.exceptions import McpError, ToolError

from shared.config import PROJECT_ROOT, settings
from shared.security import create_mcp_token, get_logger

logger = get_logger("mcp_client")

FORBIDDEN_IDENTITY_KEYS = frozenset({"cif_number", "customer_id", "cif", "user_id", "sub"})
_PYDANTIC_URL_RE = re.compile(r"\s*For further information visit https://errors\.pydantic\.dev/\S+", re.IGNORECASE)


@dataclass(frozen=True)
class MCPToolResult:
    server: Literal["fx", "account"]
    tool_name: str
    ok: bool
    data: dict[str, Any] | None
    error_code: str | None
    error_message: str | None
    latency_ms: float


def _build_stdio_transport(
    module_name: str,
    env_overrides: dict[str, str] | None = None,
) -> StdioTransport:
    """Build a stdio transport spawning the target MCP server module as an isolated child process."""
    env = os.environ.copy()
    env.setdefault("DATABASE_PATH", str(settings.get_database_path()))
    env.setdefault("FX_STATE_PATH", str(settings.resolve_path(settings.fx_state_path)))
    env.setdefault("MCP_AUDIT_LOG_PATH", str(settings.resolve_path(settings.mcp_audit_log_path)))
    env["PYTHONIOENCODING"] = "utf-8"
    if env_overrides:
        env.update(env_overrides)

    server_label: Literal["fx", "account"] = "fx" if "fx_server" in module_name else "account"
    stderr_dir_override = env.get("MCP_STDERR_DIR")
    if stderr_dir_override:
        stderr_log = settings.resolve_path(stderr_dir_override) / f"mcp_{server_label}_stderr.log"
    else:
        stderr_log = settings.get_mcp_stderr_path(server_label)
    stderr_log.parent.mkdir(parents=True, exist_ok=True)

    return StdioTransport(
        command=sys.executable,
        args=["-m", module_name],
        env=env,
        cwd=str(PROJECT_ROOT),
        keep_alive=False,
        log_file=stderr_log,
    )


def _extract_result_payload(result: Any) -> dict[str, Any]:
    sc = getattr(result, "structured_content", None)
    if isinstance(sc, dict):
        return sc
    data = getattr(result, "data", None)
    if data is not None:
        if isinstance(data, dict):
            return data
        if hasattr(data, "model_dump"):
            return data.model_dump()
        if is_dataclass(data):
            return asdict(data)
    content = getattr(result, "content", None) or []
    for block in content:
        text = getattr(block, "text", None)
        if text:
            try:
                parsed = json.loads(text)
                if isinstance(parsed, dict):
                    return parsed
                return {"result": parsed}
            except json.JSONDecodeError:
                return {"text": text}
    return {}


def _sanitize_error_text(raw: str) -> str:
    cleaned = _PYDANTIC_URL_RE.sub("", raw or "")
    cleaned = re.sub(r"\s+", " ", cleaned).strip()
    return cleaned or "MCP tool execution failed."


def _extract_error_text(result: Any) -> str:
    content = getattr(result, "content", None) or []
    parts = [getattr(block, "text", "") for block in content if getattr(block, "text", None)]
    return _sanitize_error_text(" ".join(parts))


def _classify_error_code(message: str) -> str:
    """Classify MCP error text safely: check schema validation errors BEFORE prefix-anchored domain codes."""
    stripped = (message or "").strip()
    upper = stripped.upper()
    # Check schema/input validation errors first so user-supplied values echoed inside Pydantic errors
    # (e.g. limit="UNAUTHORIZED") can NEVER spoof authorization or outage error codes
    if (
        upper.startswith("INVALID_PARAMS")
        or "VALIDATION ERROR" in upper
        or "UNEXPECTED_KEYWORD_ARGUMENT" in upper
        or "MISSING REQUIRED ARGUMENT" in upper
        or "EXTRA_FORBIDDEN" in upper
    ):
        return "INVALID_PARAMS"
    if upper.startswith("ACCESS_DENIED_OR_NOT_FOUND") or upper == "ACCESS_DENIED_OR_NOT_FOUND":
        return "ACCESS_DENIED_OR_NOT_FOUND"
    if upper.startswith("UNAUTHORIZED"):
        return "UNAUTHORIZED"
    if upper.startswith("FX_SERVICE_UNAVAILABLE"):
        return "FX_SERVICE_UNAVAILABLE"
    if upper.startswith("ACCOUNT_SERVICE_UNAVAILABLE"):
        return "ACCOUNT_SERVICE_UNAVAILABLE"
    if upper.startswith("INVALID_CURRENCY") or upper.startswith("UNSUPPORTED_CURRENCY"):
        return "INVALID_CURRENCY"
    if upper.startswith("INVALID_AMOUNT"):
        return "INVALID_AMOUNT"
    # Fallback for FastMCP-wrapped tool messages ("Error calling tool '...': CODE: ...")
    if "ACCESS_DENIED_OR_NOT_FOUND" in upper:
        return "ACCESS_DENIED_OR_NOT_FOUND"
    if "UNAUTHORIZED:" in upper:
        return "UNAUTHORIZED"
    if "FX_SERVICE_UNAVAILABLE:" in upper:
        return "FX_SERVICE_UNAVAILABLE"
    if "ACCOUNT_SERVICE_UNAVAILABLE:" in upper:
        return "ACCOUNT_SERVICE_UNAVAILABLE"
    if "INVALID_CURRENCY:" in upper or "UNSUPPORTED_CURRENCY:" in upper:
        return "INVALID_CURRENCY"
    if "INVALID_AMOUNT:" in upper:
        return "INVALID_AMOUNT"
    if "INVALID_PARAMS:" in upper:
        return "INVALID_PARAMS"
    return "MCP_TOOL_ERROR"


class _PersistentServerWorker:
    """Owns one FastMCP stdio Client and its AnyIO task group strictly inside a single dedicated asyncio.Task.

    Entering, calling, reconnecting, timeout-recycling, and shutting down the MCP subprocess all run
    within this owner task, eliminating AnyIO cross-task cancel-scope RuntimeError completely.
    """

    def __init__(
        self,
        transport_factory: Callable[[], StdioTransport],
        timeout: float,
        server: Literal["fx", "account"],
    ) -> None:
        self._transport_factory = transport_factory
        self._timeout = timeout
        self._server = server
        self._queue: asyncio.Queue[tuple[str, tuple[Any, ...], asyncio.Future[Any]] | None] = asyncio.Queue()
        self._ready: asyncio.Future[None] = asyncio.get_running_loop().create_future()
        self._task: asyncio.Task[None] | None = None

    async def start(self) -> None:
        self._task = asyncio.create_task(self._run(), name=f"mcp-worker-{self._server}")
        await self._ready

    async def _run(self) -> None:
        stack: AsyncExitStack | None = None
        client: Client | None = None

        async def _open() -> Client:
            nonlocal stack, client
            s = AsyncExitStack()
            await s.__aenter__()
            try:
                c = await asyncio.wait_for(
                    s.enter_async_context(Client(self._transport_factory())),
                    timeout=self._timeout,
                )
                stack, client = s, c
                return c
            except Exception:
                try:
                    await s.aclose()
                except Exception:
                    pass
                raise

        async def _close() -> None:
            nonlocal stack, client
            client = None
            if stack is not None:
                s, stack = stack, None
                try:
                    await s.aclose()
                except Exception as exc:
                    logger.warning("Error closing MCP server '%s': %s", self._server, exc)

        try:
            await _open()
            if not self._ready.done():
                self._ready.set_result(None)
        except Exception as exc:
            if not self._ready.done():
                self._ready.set_exception(exc)
            return

        try:
            while True:
                item = await self._queue.get()
                if item is None:
                    break
                op, args, fut = item
                if fut.cancelled():
                    continue
                try:
                    if client is None:
                        await _open()
                    assert client is not None
                    if op == "list_tools":
                        res = await asyncio.wait_for(client.list_tools(), timeout=self._timeout)
                    else:
                        name, tool_args, meta = args
                        res = await asyncio.wait_for(
                            client.call_tool(name, tool_args, meta=meta, raise_on_error=False),
                            timeout=self._timeout,
                        )
                    if not fut.done():
                        fut.set_result(res)
                except TimeoutError as exc:
                    # Recycle wedged subprocess inside the same owner task without retrying the timed-out call
                    await _close()
                    if not fut.done():
                        fut.set_exception(exc)
                except (McpError, ToolError) as exc:
                    if not fut.done():
                        fut.set_exception(exc)
                except Exception as first_exc:
                    logger.warning(
                        "MCP '%s' transport interrupted during %s (%s); reconnecting inside owner task.",
                        self._server,
                        op,
                        first_exc,
                    )
                    try:
                        await _close()
                        await _open()
                        assert client is not None
                        if op == "list_tools":
                            res = await asyncio.wait_for(client.list_tools(), timeout=self._timeout)
                        else:
                            name, tool_args, meta = args
                            res = await asyncio.wait_for(
                                client.call_tool(name, tool_args, meta=meta, raise_on_error=False),
                                timeout=self._timeout,
                            )
                        if not fut.done():
                            fut.set_result(res)
                    except Exception as retry_exc:
                        await _close()
                        if not fut.done():
                            fut.set_exception(retry_exc)
        finally:
            await _close()

    async def request(self, op: str, *args: Any) -> Any:
        fut: asyncio.Future[Any] = asyncio.get_running_loop().create_future()
        await self._queue.put((op, args, fut))
        return await fut

    async def stop(self) -> None:
        if self._task is not None and not self._task.done():
            await self._queue.put(None)
            try:
                await self._task
            except Exception as exc:
                logger.warning("MCP worker '%s' exited with error: %s", self._server, exc)
        self._task = None


class MCPClientManager:
    """Manages FastMCP 4 stdio tool discovery and calls with AnyIO-safe owner tasks, timeouts, and JWT auth."""

    def __init__(
        self,
        env_overrides: dict[str, str] | None = None,
        call_timeout_seconds: float | None = None,
    ) -> None:
        self._env_overrides = env_overrides or {}
        self._timeout = (
            call_timeout_seconds
            if call_timeout_seconds is not None
            else settings.mcp_call_timeout_seconds
        )
        self._workers: dict[str, _PersistentServerWorker] = {}
        # Retained for unit-test client injection compatibility
        self._clients: dict[str, Client] = {}
        self._stacks: dict[str, AsyncExitStack] = {}
        self._locks: dict[str, asyncio.Lock] = {}
        self._persistent: bool = False

    def _transport_for(self, server: Literal["fx", "account"]) -> StdioTransport:
        module = "mcp_servers.fx_server" if server == "fx" else "mcp_servers.account_server"
        return _build_stdio_transport(module, self._env_overrides)

    async def _disconnect_server(self, server: Literal["fx", "account"]) -> None:
        worker = self._workers.pop(server, None)
        if worker is not None:
            await worker.stop()
        self._clients.pop(server, None)
        stack = self._stacks.pop(server, None)
        if stack is not None:
            try:
                await stack.aclose()
            except Exception as exc:
                logger.warning("Error closing MCP server '%s': %s", server, exc)

    async def start(self) -> None:
        """Open isolated persistent stdio sessions for FX and Account MCP servers with atomic rollback."""
        if self._persistent:
            return
        started_servers: list[Literal["fx", "account"]] = []
        try:
            for server in ("fx", "account"):
                self._locks[server] = asyncio.Lock()
                worker = _PersistentServerWorker(
                    lambda srv=server: self._transport_for(srv),
                    self._timeout,
                    server,
                )
                await worker.start()
                self._workers[server] = worker
                started_servers.append(server)
            self._persistent = True
        except Exception:
            self._persistent = False
            for srv in reversed(started_servers):
                await self._disconnect_server(srv)
            self._locks.clear()
            raise

    async def close(self) -> None:
        """Gracefully close all persistent MCP server owner tasks."""
        self._persistent = False
        for server in ("account", "fx"):
            await self._disconnect_server(server)

    async def list_server_tools(self, server: Literal["fx", "account"]) -> list[dict[str, Any]]:
        """Discover live tool definitions and JSON schemas via MCP `list_tools`."""
        if self._persistent and server in self._workers:
            tools = await self._workers[server].request("list_tools")
        elif self._persistent and server in self._clients:
            async with self._locks[server]:
                tools = await asyncio.wait_for(self._clients[server].list_tools(), timeout=self._timeout)
        else:
            async with AsyncExitStack() as stack:
                client = await asyncio.wait_for(
                    stack.enter_async_context(Client(self._transport_for(server))),
                    timeout=self._timeout,
                )
                tools = await asyncio.wait_for(client.list_tools(), timeout=self._timeout)

        return [
            {
                "name": tool.name,
                "description": tool.description or "",
                "input_schema": tool.input_schema,
                "output_schema": getattr(tool, "output_schema", None),
                "server": server,
            }
            for tool in tools
        ]

    async def _invoke(
        self,
        server: Literal["fx", "account"],
        name: str,
        arguments: dict[str, Any],
        meta: dict[str, Any],
    ) -> Any:
        if self._persistent and server in self._workers:
            return await self._workers[server].request("call_tool", name, arguments, meta)

        if self._persistent and server in self._clients:
            async with self._locks[server]:
                try:
                    return await asyncio.wait_for(
                        self._clients[server].call_tool(
                            name,
                            arguments,
                            meta=meta,
                            raise_on_error=False,
                        ),
                        timeout=self._timeout,
                    )
                except TimeoutError:
                    self._clients.pop(server, None)
                    raise

        async with AsyncExitStack() as stack:
            client = await asyncio.wait_for(
                stack.enter_async_context(Client(self._transport_for(server))),
                timeout=self._timeout,
            )
            return await asyncio.wait_for(
                client.call_tool(name, arguments, meta=meta, raise_on_error=False),
                timeout=self._timeout,
            )

    async def call_fx_tool(
        self,
        name: str,
        arguments: dict[str, Any],
        trace_id: str,
    ) -> MCPToolResult:
        """Invoke a tool on the FX MCP server with timeout and structured error classification."""
        started = time.perf_counter()
        try:
            result = await self._invoke("fx", name, arguments, {"trace_id": trace_id})
            elapsed = (time.perf_counter() - started) * 1000.0
            if result.is_error:
                err_msg = _extract_error_text(result)
                return MCPToolResult(
                    server="fx",
                    tool_name=name,
                    ok=False,
                    data=None,
                    error_code=_classify_error_code(err_msg),
                    error_message=err_msg,
                    latency_ms=elapsed,
                )
            return MCPToolResult(
                server="fx",
                tool_name=name,
                ok=True,
                data=_extract_result_payload(result),
                error_code=None,
                error_message=None,
                latency_ms=elapsed,
            )
        except (McpError, ToolError) as exc:
            elapsed = (time.perf_counter() - started) * 1000.0
            err_msg = _sanitize_error_text(str(exc))
            return MCPToolResult(
                server="fx",
                tool_name=name,
                ok=False,
                data=None,
                error_code=_classify_error_code(err_msg),
                error_message=err_msg,
                latency_ms=elapsed,
            )
        except TimeoutError:
            elapsed = (time.perf_counter() - started) * 1000.0
            logger.error("FX MCP tool '%s' timed out after %.1fs", name, self._timeout)
            return MCPToolResult(
                server="fx",
                tool_name=name,
                ok=False,
                data=None,
                error_code="FX_SERVICE_UNAVAILABLE",
                error_message="FX service timed out.",
                latency_ms=elapsed,
            )
        except Exception as exc:
            elapsed = (time.perf_counter() - started) * 1000.0
            logger.error("FX MCP transport failure for %s: %s", name, exc)
            return MCPToolResult(
                server="fx",
                tool_name=name,
                ok=False,
                data=None,
                error_code="FX_SERVICE_UNAVAILABLE",
                error_message="FX service temporarily unreachable.",
                latency_ms=elapsed,
            )

    async def call_account_tool(
        self,
        name: str,
        arguments: dict[str, Any],
        cif_number: str,
        trace_id: str,
    ) -> MCPToolResult:
        """Invoke a read-only Account MCP tool with out-of-band signed MCP JWT injection."""
        started = time.perf_counter()
        rogue_keys = [k for k in arguments if str(k).lower() in FORBIDDEN_IDENTITY_KEYS]
        if rogue_keys:
            elapsed = (time.perf_counter() - started) * 1000.0
            logger.warning(
                "Rejected adversarial account tool argument(s) %s for tool=%s cif=%s",
                rogue_keys,
                name,
                cif_number,
            )
            return MCPToolResult(
                server="account",
                tool_name=name,
                ok=False,
                data=None,
                error_code="ACCESS_DENIED_OR_NOT_FOUND",
                error_message="ACCESS_DENIED_OR_NOT_FOUND",
                latency_ms=elapsed,
            )

        mcp_jwt = create_mcp_token(cif_number=cif_number, trace_id=trace_id)
        meta = {"auth_token": mcp_jwt, "trace_id": trace_id}

        try:
            result = await self._invoke("account", name, arguments, meta)
            elapsed = (time.perf_counter() - started) * 1000.0
            if result.is_error:
                err_msg = _extract_error_text(result)
                return MCPToolResult(
                    server="account",
                    tool_name=name,
                    ok=False,
                    data=None,
                    error_code=_classify_error_code(err_msg),
                    error_message=err_msg,
                    latency_ms=elapsed,
                )
            return MCPToolResult(
                server="account",
                tool_name=name,
                ok=True,
                data=_extract_result_payload(result),
                error_code=None,
                error_message=None,
                latency_ms=elapsed,
            )
        except (McpError, ToolError) as exc:
            elapsed = (time.perf_counter() - started) * 1000.0
            err_msg = _sanitize_error_text(str(exc))
            return MCPToolResult(
                server="account",
                tool_name=name,
                ok=False,
                data=None,
                error_code=_classify_error_code(err_msg),
                error_message=err_msg,
                latency_ms=elapsed,
            )
        except TimeoutError:
            elapsed = (time.perf_counter() - started) * 1000.0
            logger.error("Account MCP tool '%s' timed out after %.1fs", name, self._timeout)
            return MCPToolResult(
                server="account",
                tool_name=name,
                ok=False,
                data=None,
                error_code="ACCOUNT_SERVICE_UNAVAILABLE",
                error_message="Account service timed out.",
                latency_ms=elapsed,
            )
        except Exception as exc:
            elapsed = (time.perf_counter() - started) * 1000.0
            logger.error("Account MCP transport failure for %s: %s", name, exc)
            return MCPToolResult(
                server="account",
                tool_name=name,
                ok=False,
                data=None,
                error_code="ACCOUNT_SERVICE_UNAVAILABLE",
                error_message="Account service temporarily unreachable.",
                latency_ms=elapsed,
            )
