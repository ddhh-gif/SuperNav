"""Run Pi Core with the benchmark's Responses transport and MCP session."""

from __future__ import annotations

import asyncio
import json
import shutil
import sys
from pathlib import Path
from xml.sax.saxutils import escape

import httpx

from supernav.runtime.responses_agent import ResponsesAgent, record, request_response
from supernav.runtime.skill_runtime import skill_read_tool
from supernav.runtime.streams import tool_result_payload


def _format_skills_prompt(skills: list[tuple[str, str, Path]]) -> str:
    if not skills:
        return ""
    lines = [
        "The following skills provide specialized instructions for specific tasks.",
        "Use the read tool to load a skill's file when the task matches its description.",
        "When a skill file references a relative path, resolve it against the skill "
        "directory (parent of SKILL.md / dirname of the path) and use that absolute "
        "path in tool commands.",
        "",
        "<available_skills>",
    ]
    for name, description, location in skills:
        lines.extend(
            [
                "  <skill>",
                f"    <name>{escape(name)}</name>",
                f"    <description>{escape(description)}</description>",
                f"    <location>{escape(str(location))}</location>",
                "  </skill>",
            ]
        )
    lines.append("</available_skills>")
    return "\n".join(lines)


def _retryable_stream_failure(response):
    if b"event: response.failed" not in response and b"event: error" not in response:
        return False
    for line in response.splitlines():
        if not line.startswith(b"data: {"):
            continue
        event = json.loads(line[6:])
        if event.get("type") == "response.failed":
            return (event["response"].get("error") or {}).get("code") == "upstream_error"
        if event.get("type") == "error":
            return event.get("code") == "upstream_http2_stream_error"
    return False


async def _request_pi_turn(client, base_url, body, capture, turn):
    timeout = httpx.Timeout(180, connect=30)
    attempt = 0
    delay = 2
    try:
        async with asyncio.timeout(None) as retry_window:
            while True:
                attempt_capture = capture
                if attempt:
                    attempt_capture = capture / f"retry-{attempt}"
                    attempt_capture.mkdir(exist_ok=True)
                try:
                    response = await request_response(
                        client, base_url, body, attempt_capture, turn, timeout=timeout
                    )
                except (httpx.TimeoutException, httpx.NetworkError, httpx.RemoteProtocolError) as error:
                    failure = type(error).__name__
                else:
                    if response.status_code in {429, 500, 502, 503, 504}:
                        failure = f"HTTP {response.status_code}"
                    elif _retryable_stream_failure(response.content):
                        failure = "upstream stream failure"
                    else:
                        return response

                if attempt == 0:
                    retry_window.reschedule(asyncio.get_running_loop().time() + 30 * 60)
                attempt += 1
                print(f"Pi model turn {turn}: {failure}; retry {attempt} in {delay}s", file=sys.stderr)
                # The failed response stays outside Pi, so no tool call can be replayed.
                await asyncio.sleep(delay)
                delay = min(delay * 2, 30)
    except TimeoutError as error:
        if not retry_window.expired():
            raise
        raise RuntimeError(f"Pi model turn {turn}: 30-minute retry window expired after {failure}") from error


class PiAgent(ResponsesAgent):
    name = "pi"

    def prepare_project(self, *, run_dir, workspace_root, config, arm_cfg, agent_cfg, model_cfg):
        super().prepare_project(
            run_dir=run_dir, workspace_root=workspace_root, config=config, arm_cfg=arm_cfg,
            agent_cfg=agent_cfg, model_cfg=model_cfg,
        )
        self.node = agent_cfg["node_command"]
        self.modules = Path(agent_cfg["module_root"]).expanduser()
        self.thinking = model_cfg["reasoning_effort"]
        self.context_window = agent_cfg["context_window"]
        self.max_tokens = agent_cfg["max_tokens"]
        self.skill_catalog = ""
        self.skill_read_tool = None
        self.skill_files = {}
        if str(arm_cfg.get("skill_mode") or "").lower() == "native":
            snapshot = Path(arm_cfg["_skill_snapshot_root"])
            manifest = json.loads((snapshot / "manifest.json").read_text(encoding="utf-8"))
            descriptions = {row["name"]: row["description"] for row in manifest["skills"]}
            names = list(dict.fromkeys([arm_cfg["skill_name"], *(arm_cfg.get("skill_names") or [])]))
            missing = set(names) - descriptions.keys()
            if missing:
                raise ValueError(f"Selected skills missing from snapshot: {', '.join(sorted(missing))}")
            directories = [snapshot / "skills" / name for name in names]
            self.skill_read_tool, self.skill_files = skill_read_tool(
                path for directory in directories for path in sorted(directory.rglob("*.md"))
            )
            self.skill_catalog = _format_skills_prompt(
                [
                    (name, descriptions[name], directory / "SKILL.md")
                    for name, directory in zip(names, directories)
                ]
            )
        return run_dir

    async def _run_turns(self, client, base_url, model, prompt, schemas, tools, session, capture, events, deadline):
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
        try:
            await send({
                "baseUrl": base_url, "model": model, "prompt": prompt,
                "tools": [*schemas, self.skill_read_tool] if self.skill_read_tool else schemas,
                "skillCatalog": self.skill_catalog,
                "thinking": self.thinking,
                "contextWindow": self.context_window,
                "maxTokens": self.max_tokens,
            })
            while line := await process.stdout.readline():
                message = json.loads(line)
                kind = message["type"]
                if kind == "model":
                    turn += 1
                    body = message["body"].encode()
                    response = await _request_pi_turn(client, base_url, body, capture, turn)
                    await send({
                        "status": response.status_code,
                        "contentType": response.headers.get("content-type", "text/event-stream"),
                        "body": response.content.decode("utf-8"),
                    })
                elif kind == "tool":
                    name, arguments = message["name"], message["arguments"]
                    if name == "read" and self.skill_files:
                        path = arguments.get("path") if isinstance(arguments, dict) else None
                        allowed = (
                            isinstance(path, str)
                            and set(arguments) == {"path"}
                            and path in self.skill_files
                        )
                        text = (
                            self.skill_files[path].read_text(encoding="utf-8")
                            if allowed
                            else "Read outside the skill bundle is not allowed."
                        )
                        record(events, "skill_read", name=name, input=arguments)
                        record(events, "skill_result", name=name, content=text, isError=not allowed)
                        await send({"content": [{"type": "text", "text": text}], "isError": not allowed})
                        continue
                    if name not in tools:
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
                    if (
                        name == "hab_close_session"
                        and not result.isError
                        and tool_result_payload({"content": tool_text}).get("closed") is True
                    ):
                        deadline.reschedule(None)
                        return
                    await send({"content": content, "isError": result.isError})
                elif kind == "assistant_text":
                    record(events, "assistant_text", text=message["text"])
                elif kind == "error":
                    raise RuntimeError(message["message"])
            code = await process.wait()
            if code:
                raise RuntimeError((await process.stderr.read()).decode(errors="replace"))
            raise RuntimeError("Pi ended the episode without a successful hab_close_session")
        finally:
            if process.returncode is None:
                process.kill()
                await process.wait()
