"""FastMCP 4 stdio client manager with timeouts, crash-recovery reconnect, and out-of-band MCP JWT injection."""

import asyncio
import json
import os
import re
import sys
import time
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
    upper = message.upper()
    if "ACCESS_DENIED_OR_NOT_FOUND" in upper:
        return "ACCESS_DENIED_OR_NOT_FOUND"
    if "UNAUTHORIZED" in upper:
        return "UNAUTHORIZED"
    if "FX_SERVICE_UNAVAILABLE" in upper:
        return "FX_SERVICE_UNAVAILABLE"
    if "ACCOUNT_SERVICE_UNAVAILABLE" in upper:
        return "ACCOUNT_SERVICE_UNAVAILABLE"
    if "INVALID_CURRENCY" in upper or "UNSUPPORTED_CURRENCY" in upper:
        return "INVALID_CURRENCY"
    if "INVALID_AMOUNT" in upper:
        return "INVALID_AMOUNT"
    if (
        "INVALID_PARAMS" in upper
        or "VALIDATION ERROR" in upper
        or "UNEXPECTED_KEYWORD_ARGUMENT" in upper
        or "MISSING REQUIRED ARGUMENT" in upper
        or "EXTRA_FORBIDDEN" in upper
    ):
        return "INVALID_PARAMS"
    return "MCP_TOOL_ERROR"


class MCPClientManager:
    """Manages FastMCP 4 stdio tool discovery and calls with timeouts, auto-reconnect, and out-of-band JWT auth."""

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
        self._clients: dict[str, Client] = {}
        self._stacks: dict[str, AsyncExitStack] = {}
        self._locks: dict[str, asyncio.Lock] = {}
        self._persistent: bool = False

    def _transport_for(self, server: Literal["fx", "account"]) -> StdioTransport:
        module = "mcp_servers.fx_server" if server == "fx" else "mcp_servers.account_server"
        return _build_stdio_transport(module, self._env_overrides)

    async def _connect_server(self, server: Literal["fx", "account"]) -> Client:
        stack = AsyncExitStack()
        await stack.__aenter__()
        try:
            client = Client(self._transport_for(server))
            entered = await asyncio.wait_for(stack.enter_async_context(client), timeout=self._timeout)
            self._stacks[server] = stack
            self._clients[server] = entered
            return entered
        except Exception:
            try:
                await stack.aclose()
            except Exception:
                pass
            raise

    async def _disconnect_server(self, server: Literal["fx", "account"]) -> None:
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
                await self._connect_server(server)
                started_servers.append(server)
            self._persistent = True
        except Exception:
            self._persistent = False
            for srv in reversed(started_servers):
                await self._disconnect_server(srv)
            self._locks.clear()
            raise

    async def close(self) -> None:
        """Gracefully close all persistent MCP server subprocesses while respecting per-server locks."""
        self._persistent = False
        for server in ("account", "fx"):
            lock = self._locks.get(server)
            if lock is not None:
                async with lock:
                    await self._disconnect_server(server)
            else:
                await self._disconnect_server(server)

    async def list_server_tools(self, server: Literal["fx", "account"]) -> list[dict[str, Any]]:
        """Discover live tool definitions and JSON schemas via MCP `list_tools`."""
        if self._persistent:
            async with self._locks[server]:
                if server not in self._clients:
                    await self._connect_server(server)
                try:
                    tools = await asyncio.wait_for(
                        self._clients[server].list_tools(),
                        timeout=self._timeout,
                    )
                except TimeoutError:
                    raise
                except Exception:
                    logger.warning("Reconnecting '%s' MCP server after list_tools failure", server)
                    await self._disconnect_server(server)
                    await self._connect_server(server)
                    tools = await asyncio.wait_for(
                        self._clients[server].list_tools(),
                        timeout=self._timeout,
                    )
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
        if self._persistent:
            async with self._locks[server]:
                if server not in self._clients:
                    await self._connect_server(server)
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
                except (McpError, ToolError, TimeoutError):
                    # Never retry application errors or timeouts (prevents 3x timeout amplification)
                    raise
                except Exception as first_exc:
                    logger.warning(
                        "MCP '%s' transport interrupted during %s (%s); attempting one-time reconnect.",
                        server,
                        name,
                        first_exc,
                    )
                    await self._disconnect_server(server)
                    await self._connect_server(server)
                    return await asyncio.wait_for(
                        self._clients[server].call_tool(
                            name,
                            arguments,
                            meta=meta,
                            raise_on_error=False,
                        ),
                        timeout=self._timeout,
                    )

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
