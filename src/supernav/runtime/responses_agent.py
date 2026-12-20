"""Run a Habitat episode through the Responses API and local MCP tools."""

from __future__ import annotations

import asyncio
import json
import os
import time
import traceback
from datetime import datetime, timezone

from supernav.runtime.agents import AgentResult, model_name
from supernav.runtime.mcp import resolve_mcp_spec
from supernav.runtime.providers import configured_provider
from supernav.runtime.streams import iter_json_lines, tool_result_payload


def provider_settings(agent_cfg):
    provider = configured_provider(agent_cfg)
    if provider is None:
        raise ValueError("Specify the API provider in the experiment configuration")
    return provider["base_url"].rstrip("/"), provider["env_key"]


def record(file, event_type, **fields):
    file.write(json.dumps({
        "type": event_type,
        "timestamp": datetime.now(timezone.utc).isoformat(),
        **fields,
    }, ensure_ascii=False) + "\n")


async def request_response(client, base_url, body, capture, turn, **request_options):
    stem = capture / f"{turn:04d}"
    stem.with_suffix(".request").write_bytes(body)
    metadata = {
        "seq": turn, "method": "POST", "path": "/v1/responses",
        "time": datetime.now(timezone.utc).isoformat(), "complete": False,
    }
    try:
        response = await client.post(
            f"{base_url}/responses", content=body, headers={"Content-Type": "application/json"},
            **request_options,
        )
        stem.with_suffix(".response").write_bytes(response.content)
        metadata.update(status=response.status_code, complete=True)
        return response
    finally:
        stem.with_suffix(".json").write_text(json.dumps(metadata), encoding="utf-8")


class ResponsesAgent:
    name = "responses"

    def prepare_project(self, *, run_dir, workspace_root, config, arm_cfg, agent_cfg, model_cfg):
        self.reasoning_effort = model_cfg["reasoning_effort"]
        self.spec = resolve_mcp_spec(workspace_root=workspace_root, config=config, arm_cfg=arm_cfg)
        self.whitelist = set(arm_cfg.get("tool_whitelist") or ())
        self.benchmark_environment = dict(arm_cfg.get("_benchmark_process_environment") or {})
        if (
            self.spec.transport != "stdio"
            or self.spec.environment.get("HAB_MCP_GLOBAL_TASK") != "1"
            or not {"hab_init_scene", "hab_close_session"} <= self.whitelist
        ):
            raise ValueError("responses requires Habitat global-task stdio MCP and an episode tool whitelist")
        return run_dir

    def validate_environment(self, *, agent_cfg):
        _, env_key = provider_settings(agent_cfg)
        if not os.environ.get(env_key, "").strip():
            raise ValueError(f"Responses API requires {env_key}")

    def run(self, *, prompt, run_dir, project_dir, agent_cfg, model_cfg, timeout_s):
        started = time.monotonic()
        raw_path = run_dir / "raw.jsonl"
        stderr = run_dir / "stderr.log"
        error = None
        timed_out = False
        with raw_path.open("w", encoding="utf-8", buffering=1) as events, stderr.open(
            "w", encoding="utf-8"
        ) as errors:
            try:
                asyncio.run(self._episode(prompt, run_dir, agent_cfg, model_cfg, timeout_s, events, errors))
            except TimeoutError:
                error = f"{self.name} episode exceeded {timeout_s} seconds"
                timed_out = True
            except Exception as exc:
                error = f"{type(exc).__name__}: {exc}"
                traceback.print_exception(exc, file=errors)
            if error:
                print(error, file=errors)
        return AgentResult(
            returncode=124 if timed_out else int(error is not None),
            duration_s=time.monotonic() - started,
            command=[self.name],
            raw_path=raw_path,
            stderr_path=stderr,
            export_path=run_dir / "capture",
            timed_out=timed_out,
            error=error,
        )

    async def _episode(self, prompt, run_dir, agent_cfg, model_cfg, timeout_s, events, errors):
        import httpx
        from mcp import ClientSession, StdioServerParameters
        from mcp.client.stdio import stdio_client

        base_url, env_key = provider_settings(agent_cfg)
        model = model_name(model_cfg)
        if not model:
            raise ValueError("Responses API requires model.name")
        capture = run_dir / "capture"
        capture.mkdir(exist_ok=True)
        params = StdioServerParameters(
            command=self.spec.command,
            args=list(self.spec.args),
            env={
                **os.environ,
                **self.spec.environment,
                **self.benchmark_environment,
            },
        )
        async with asyncio.timeout(timeout_s) as deadline, httpx.AsyncClient(
            headers={"Authorization": f"Bearer {os.environ[env_key]}", "Accept-Encoding": "identity"},
            timeout=None,
        ) as client, stdio_client(params, errlog=errors) as (reader, writer), ClientSession(
            reader, writer
        ) as session:
            await session.initialize()
            tools = {}
            cursor = None
            while True:
                available = await session.list_tools(cursor=cursor)
                tools.update((tool.name, tool) for tool in available.tools if tool.name in self.whitelist)
                cursor = available.nextCursor
                if cursor is None:
                    break
            if missing := self.whitelist - tools.keys():
                raise ValueError(f"MCP tools unavailable: {', '.join(sorted(missing))}")
            schemas = [
                {"type": "function", "name": tool.name, "description": tool.description or "",
                 "parameters": tool.inputSchema, "strict": False}
                for tool in tools.values()
            ]
            await self._run_turns(
                client, base_url, model, prompt, schemas, tools, session, capture, events, deadline
            )

    async def _run_turns(self, client, base_url, model, prompt, schemas, tools, session, capture, events, deadline):
        history = [{"role": "user", "content": prompt}]
        turn = 0
        while True:
            turn += 1
            body = json.dumps({
                "model": model,
                "reasoning": {"effort": self.reasoning_effort},
                "input": history,
                "tools": schemas,
                "parallel_tool_calls": False,
                "store": False,
                "include": ["reasoning.encrypted_content"],
            }, ensure_ascii=False).encode("utf-8")
            result = await request_response(client, base_url, body, capture, turn)
            result.raise_for_status()
            response = result.json()
            if response.get("status") in {"failed", "incomplete"}:
                raise RuntimeError(f"Responses API ended with status {response['status']}")
            output = response["output"]
            history.extend(output)
            called = False
            for item in output:
                if item["type"] == "message":
                    for part in item.get("content", []):
                        if part.get("type") == "output_text":
                            record(events, "assistant_text", text=part["text"])
                if item["type"] != "function_call":
                    continue
                name = item["name"]
                if name not in tools:
                    raise ValueError(f"MCP call outside the active tool whitelist: {name}")
                arguments = json.loads(item["arguments"])
                record(events, "tool_call", name=name, input=arguments)
                result = await session.call_tool(name, arguments)
                content = []
                for part in result.content:
                    if part.type == "text":
                        content.append({"type": "input_text", "text": part.text})
                    elif part.type == "image":
                        content.append({
                            "type": "input_image",
                            "image_url": f"data:{part.mimeType};base64,{part.data}",
                            "detail": "auto",
                        })
                event = {"content": "\n".join(
                    part["text"] for part in content if part["type"] == "input_text"
                )}
                record(events, "tool_result", name=name, **event)
                if (
                    name == "hab_close_session"
                    and not result.isError
                    and tool_result_payload(event).get("closed") is True
                ):
                    deadline.reschedule(None)
                    return
                history.append({
                    "type": "function_call_output", "call_id": item["call_id"], "output": content,
                })
                called = True
            if not called:
                raise RuntimeError("Agent ended the episode without a successful hab_close_session")

    def parse(self, raw_path, out_path):
        return list(iter_json_lines(raw_path))
