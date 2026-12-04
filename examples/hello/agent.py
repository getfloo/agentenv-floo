"""The A2A agent that runs on floo."""
import os
import secrets

import uvicorn
from agentenv_protocol.a2a_agent import (
    AgentEnvAgent, AgentIdentity, TaskRequest, TaskResult, a2a_agent,
)
from starlette.middleware.base import BaseHTTPMiddleware
from starlette.responses import Response


@a2a_agent(identity=AgentIdentity(name="Word counter", description="Counts words", version="1"))
class WordCounter(AgentEnvAgent):
    async def run(self, request: TaskRequest) -> TaskResult:
        text = request.parts[0].text
        return TaskResult.text(f"{len(text.split())} words")


app = WordCounter().create_app()

async def restrict_endpoint(request, call_next):
    if request.url.path in {"/.well-known/agent.json", "/.well-known/agent-card.json", "/health"}:
        return await call_next(request)
    if request.url.path != "/a2a":
        return Response(status_code=404)
    token = request.headers.get("Authorization", "").encode()
    expected = ("Bearer " + os.environ["TASK_TOKEN"]).encode()
    if not secrets.compare_digest(token, expected):
        return Response(status_code=403)
    return await call_next(request)


app.add_middleware(BaseHTTPMiddleware, dispatch=restrict_endpoint)
uvicorn.run(app, host="0.0.0.0", port=int(os.environ["A2A_PORT"]))
