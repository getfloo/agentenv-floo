# /// script
# requires-python = ">=3.11.4"
# dependencies = ["agentenv-floo==0.0.1"]
# ///
"""Deploy a word-count agent to floo and verify its reply."""
import asyncio
import os
from pathlib import Path
import secrets
import tempfile
import tomllib
import uuid

import httpx
from agent_env.a2a_agent import A2AAgent
from agent_env.artifact.artifacts.docker_image import DockerImageArtifact

HERE = Path(__file__).resolve().parent


async def run():
    config_path = HERE / "config.toml"
    config = tomllib.loads(config_path.read_text())["sandbox"]["providers"]["floo"]["config"]
    os.environ["AGENT_ENV_CONFIG"] = str(config_path)
    os.environ.setdefault("FLOO_API_URL", "https://api.getfloo.com")
    if not all(os.environ.get(k) for k in ("FLOO_API_KEY", "FLOO_ORG_ID")):
        raise SystemExit("Set FLOO_API_KEY and FLOO_ORG_ID to run this example.")

    image = DockerImageArtifact(
        id="hello-python", version=1, description="Python for the word counter",
        image_name=config["image_name"], image_digest=config["image_digest"],
    )
    agent = A2AAgent("word-counter", 1, image, metadata={"takes_credentials": False})
    token = secrets.token_urlsafe(32)
    try:
        async with asyncio.timeout(120):
            deployment = await agent.deploy(
                cpu=2, memory=2048, disk_size_gb=8, a2a_port=8765, ttl_seconds=180,
                env_vars={"AGENT_PROGRAM": (HERE / "agent.py").read_text(), "TASK_TOKEN": token},
            )
        message = {
            "kind": "message", "role": "user", "messageId": str(uuid.uuid4()),
            "parts": [{"kind": "text", "text": "hello from floo"}],
        }
        async with httpx.AsyncClient(timeout=30) as client:
            response = await client.post(
                deployment.a2a_url + "/a2a",
                headers={"Authorization": f"Bearer {token}"},
                json={"jsonrpc": "2.0", "id": 1, "method": "message/send",
                      "params": {"message": message, "configuration": {"blocking": True}}},
            )
            response.raise_for_status()
        task = response.json().get("result", {})
        status = task.get("status", {})
        parts = status.get("message", {}).get("parts", [])
        if status.get("state") != "completed" or [p.get("text") for p in parts] != ["3 words"]:
            raise RuntimeError(f"Unexpected word-count result: {status!r}")
        print("Word counter returned: 3 words")
    finally:
        await agent.close()


if __name__ == "__main__":
    with tempfile.TemporaryDirectory(prefix="agentenv-hello-") as state:
        os.environ["XDG_STATE_HOME"] = state
        asyncio.run(run())
