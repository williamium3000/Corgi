"""Optional Claude Code CLI smoke test. A loopback fixture returns a fixed response, no remote model."""

import json
import os
import shlex
import shutil
import subprocess
import sys
import tempfile
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
PLUGIN = ROOT / "plugins" / "autoresearch"


class Messages(BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def do_POST(self):
        raw = self.rfile.read(int(self.headers["Content-Length"]))
        if not self.path.startswith("/v1/messages"):
            self.send_error(404)
            return
        if "count_tokens" in self.path:
            self.send_response(200)
            self.send_header("content-type", "application/json")
            self.end_headers()
            self.wfile.write(b'{"input_tokens": 30}')
            return
        req = json.loads(raw)
        self.server.inputs.append(json.dumps(req, ensure_ascii=False))
        tool = self.server.pending_tool
        if tool and not any(t["name"] == tool[0] for t in req.get("tools", [])):
            tool = None
        if tool:
            self.server.pending_tool = None
        msg = {
            "id": "msg_test",
            "type": "message",
            "role": "assistant",
            "model": req["model"],
            "content": [],
            "stop_reason": None,
            "stop_sequence": None,
            "usage": {"input_tokens": 12, "output_tokens": 0},
        }
        self.send_response(200)
        self.send_header("Content-Type", "text/event-stream")
        self.end_headers()
        for event in [
            {"type": "message_start", "message": msg},
            {
                "type": "content_block_start",
                "index": 0,
                "content_block": (
                    {"type": "tool_use", "name": tool[0], "id": "toolu_fixture", "input": {}}
                    if tool
                    else {"type": "text", "text": ""}
                ),
            },
            {
                "type": "content_block_delta",
                "index": 0,
                "delta": (
                    {"type": "input_json_delta", "partial_json": json.dumps(tool[1])}
                    if tool
                    else {"type": "text_delta", "text": "offline-ok"}
                ),
            },
            {"type": "content_block_stop", "index": 0},
            {
                "type": "message_delta",
                "delta": {"stop_reason": "tool_use" if tool else "end_turn", "stop_sequence": None},
                "usage": {"output_tokens": 2},
            },
            {"type": "message_stop"},
        ]:
            self.wfile.write(f"event: {event['type']}\ndata: {json.dumps(event)}\n\n".encode())


def test_client(cli, tmp, server):
    repo = tmp / "project"
    repo.mkdir()
    env = {
        "HOME": str(tmp),
        "PATH": os.environ["PATH"],
        "CLAUDE_CONFIG_DIR": str(tmp / "cc"),
        "TMPDIR": str(tmp),
        "CLAUDE_CODE_DISABLE_NONESSENTIAL_TRAFFIC": "1",
        "DISABLE_AUTOUPDATER": "1",
        "ANTHROPIC_API_KEY": "local-fixture-only",
        "ANTHROPIC_BASE_URL": f"http://127.0.0.1:{server.server_port}",
        "NO_PROXY": "localhost,127.0.0.1",
        "LANG": "C.UTF-8",
    }

    def invoke(*args):
        return subprocess.run(
            args,
            env=env,
            cwd=repo,
            check=True,
            text=True,
            stdout=subprocess.PIPE,
            stdin=subprocess.DEVNULL,
            timeout=40,
        ).stdout

    invoke("git", "init", "-q", "-b", "main")
    invoke(sys.executable, PLUGIN / "scripts/ar.py", "init", "--apply")
    invoke(cli, "plugin", "install", "autoresearch", "--marketplace", ROOT, "--json")
    (installed,) = (tmp / "cc/plugins/cache/research-tools/autoresearch").glob("*/scripts/ar.py")
    cmd = shlex.join(["python3", "-B", str(installed), "resume"])
    markers = {
        "research": "Name the strongest rival explanation",
        "experiment": "Check for overlap",
        "memory": "Read only the relevant material",
        "verify": "Identify the exact claim",
    }
    for skill, marker in markers.items():
        server.inputs.clear()
        server.pending_tool = ("Bash", {"command": cmd}) if skill == "memory" else None
        tools = (
            ["--tools", "Bash", "--allowedTools", f"Bash({cmd})"]
            if server.pending_tool
            else ["--tools", ""]
        )
        raw = invoke(
            cli,
            "--print",
            "--verbose",
            "--no-session-persistence",
            "--strict-mcp-config",
            *tools,
            "--output-format",
            "stream-json",
            "--include-hook-events",
            "--max-turns",
            "2",
            f"/autoresearch:{skill} check fixture",
        )
        events = [json.loads(line) for line in raw.splitlines() if line.startswith("{")]
        payload = "\n".join(server.inputs)
        loaded = marker in payload
        start = "AutoResearch handoff." in payload
        hooks = {e.get("hook_event") for e in events if e.get("subtype") == "hook_response"}
        print(
            skill,
            "expanded",
            loaded,
            "start_context",
            start,
            "hooks",
            sorted(str(x) for x in hooks),
        )
        assert loaded and start and "offline-ok" in raw
        assert {"SessionStart", "Stop"}.issubset(hooks)
        if skill == "memory":
            assert (
                server.pending_tool is None
                and "Local snapshot only. Reconcile live issues" in payload
            ), raw[-2400:]
            print("Installed memory helper returned live fixture state via Claude Code Bash")

    # Script the model's selection only. The actual CLI discovers the installed
    # metadata and handles Skill tool calls for prompts without slash commands.
    prompts = {
        "memory": "接手这个项目，找出上次失败的原因和还在运行的作业。",
        "experiment": "把第 37 组实验交给外部团队，写清复现条件。",
        "verify": "核对现有实验的对照条件和独立评测签名。",
        "research": "根据已有证据，选下一条最值得检验的科研假设。",
    }
    descriptions = [
        (PLUGIN / "skills" / s / "SKILL.md").read_text().split("description: ")[1].splitlines()[0]
        for s in markers
    ]
    for skill, prompt in prompts.items():
        server.inputs.clear()
        name = f"autoresearch:{skill}"
        server.pending_tool = ("Skill", {"skill": name})
        answer = invoke(
            cli,
            "--print",
            "--no-session-persistence",
            "--strict-mcp-config",
            "--tools",
            "Skill",
            "--allowedTools",
            f"Skill({name})",
            "--max-turns",
            "3",
            prompt,
        )
        first = next(raw for raw in server.inputs if prompt in raw)
        assert all(f"autoresearch:{s}" in first for s in markers)
        assert all(desc in first for desc in descriptions)
        assert not any(marker in first for marker in markers.values())
        assert server.pending_tool is None and "offline-ok" in answer
        assert markers[skill] in "\n".join(server.inputs[1:])
        print(name, "discoverable without a slash command and loaded on selection")

    def startup(expected):
        server.inputs.clear()
        server.pending_tool = None
        invoke(
            cli,
            "--print",
            "--no-session-persistence",
            "--strict-mcp-config",
            "--tools",
            "",
            "--max-turns",
            "1",
            "Check project state",
        )
        assert expected in "\n".join(server.inputs), expected

    home = repo / "research/README.md"
    home.write_text(home.read_text().replace("Paused: no", "Paused: yes"))
    startup("Pause is active.")
    pending = repo / ".research-local/ar-stage-smoke/pending.json"
    pending.parent.mkdir(parents=True)
    pending.write_text("[]")
    startup("Inspect the project locally with repair before resuming.")
    print("New model requests received pause and interrupted-write warnings")


if __name__ == "__main__":
    executable = shutil.which(sys.argv[1] if len(sys.argv) > 1 else "claude")
    if not executable:
        raise SystemExit("Provide a Claude Code CLI path")
    folder = ROOT / ".research-local"
    folder.mkdir(exist_ok=True)
    with (
        ThreadingHTTPServer(("127.0.0.1", 0), Messages) as server,
        tempfile.TemporaryDirectory(dir=folder) as tmp,
    ):
        server.inputs = []
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            test_client(executable, Path(tmp), server)
        finally:
            server.shutdown()
            thread.join()
