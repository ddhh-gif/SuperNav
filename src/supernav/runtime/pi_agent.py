"""Run Pi Core with the benchmark's Responses transport and MCP session."""

from __future__ import annotations

import asyncio
import json
import shutil
from pathlib import Path

from supernav.runtime.responses_agent import ResponsesAgent, record, request_response
from supernav.runtime.streams import tool_result_payload


class PiAgent(ResponsesAgent):
    name = "pi"

    def prepare_project(self, *, run_dir, workspace_root, config, arm_cfg, agent_cfg, model_cfg):
        super().prepare_project(
            run_dir=run_dir, workspace_root=workspace_root, config=config, arm_cfg=arm_cfg,
            agent_cfg=agent_cfg, model_cfg=model_cfg,
        )
        runtime = Path.home() / "runtime"
        self.node = str(agent_cfg.get("node_command") or shutil.which("node") or runtime / "node/bin/node")
        self.modules = Path(agent_cfg.get("module_root") or runtime / "pi-agent").expanduser()
        self.thinking = str(agent_cfg.get("thinking_level") or "medium")
        return run_dir

    async def _run_turns(self, client, base_url, model, prompt, schemas, tools, session, capture, events):
        worker = Path(__file__).with_name("pi_episode.mjs")
        process = await asyncio.create_subprocess_exec(
            self.node, str(worker), str(self.modules),
            stdin=asyncio.subprocess.PIPE,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
            limit=64 * 1024 * 1024,
        )

        async def send(message):
            process.stdin.write((json.dumps(message, ensure_ascii=False) + "\n").encode())
            await process.stdin.drain()

        turn = 0
        closed = False
        try:
            await send({
                "baseUrl": base_url, "model": model, "prompt": prompt,
                "tools": schemas, "thinking": self.thinking,
            })
            while line := await process.stdout.readline():
                message = json.loads(line)
                kind = message["type"]
                if kind == "model":
                    turn += 1
                    response = await request_response(
                        client, base_url, message["body"].encode(), capture, turn
                    )
                    await send({
                        "status": response.status_code,
                        "contentType": response.headers.get("content-type", "text/event-stream"),
                        "body": response.content.decode("utf-8"),
                    })
                elif kind == "tool":
                    name, arguments = message["name"], message["arguments"]
                    if closed or name not in tools:
                        raise ValueError(f"MCP call outside the active tool whitelist: {name}")
                    record(events, "tool_call", name=name, input=arguments)
                    result = await session.call_tool(name, arguments)
                    content = [
                        part.model_dump(include={"type", "text", "data", "mimeType"})
                        for part in result.content
                        if part.type in {"text", "image"}
                    ]
                    tool_text = "\n".join(part["text"] for part in content if part["type"] == "text")
                    record(events, "tool_result", name=name, content=tool_text)
                    closed = (
                        name == "hab_close_session"
                        and not result.isError
                        and tool_result_payload({"content": tool_text}).get("closed") is True
                    )
                    await send({"content": content, "isError": result.isError, "closed": closed})
                elif kind == "assistant_text":
                    record(events, "assistant_text", text=message["text"])
                elif kind == "error":
                    raise RuntimeError(message["message"])
            code = await process.wait()
            if code:
                raise RuntimeError((await process.stderr.read()).decode(errors="replace"))
            if not closed:
                raise RuntimeError("Pi ended the episode without a successful hab_close_session")
        finally:
            if process.returncode is None:
                process.kill()
                await process.wait()
