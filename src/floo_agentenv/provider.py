"""AgentEnv agent sandbox on floo, for a single pinned image and command."""

import asyncio
import contextlib
import os
import re

import floo_sandbox as floo
import httpx
from agent_env.config import get_config
from agent_env.providers.sandbox_providers.sandbox import NetworkPolicy, NetworkPolicyUnsupportedError, Sandbox
from agent_env.providers.sandbox_providers.sandbox_provider import (
    SANDBOX_MODE_CONTAINER,
    SandboxNotFoundError,
    SandboxProvider,
)

DEV_API = "https://api.dev.getfloo.com"
PROD_API = "https://api.getfloo.com"
MAX_ARTIFACT_BYTES = 8 * 1024 * 1024


class _Stream:
    def __init__(self, stream):
        self.stream = stream

    async def read(self):
        return await self.stream.read.aio()

    def __aiter__(self):
        return self.stream.__aiter__()


class _Process:
    def __init__(self, process):
        self.process = process
        self.stdout, self.stderr = _Stream(process.stdout), _Stream(process.stderr)

    async def wait(self):
        return await self.process.wait.aio()


class FlooSandbox(Sandbox):
    type = "floo"
    mode = SANDBOX_MODE_CONTAINER
    vnc_url = None

    def __init__(self, sandbox, tunnels, policy=None):
        self._sandbox = sandbox
        self.sandbox_id = sandbox.object_id
        self.tunnel_urls = tunnels
        self.network_policy = policy

    async def terminate(self):
        try:
            await self._sandbox.terminate.aio()
        except floo.exception.NotFoundError:
            pass

    async def exit_status(self):
        return await self._sandbox.poll.aio()

    async def exec(self, *command):
        return _Process(await self._sandbox.exec.aio(*command, text=False))

    async def write_file_from_text(self, content, destination_path):
        await self._sandbox.filesystem.write_text.aio(content, destination_path)

    async def write_file_from_object(self, object_url, destination_path):
        def read():
            with contextlib.closing(
                get_config().get_object_store_at(object_url).open(object_url)
            ) as body:
                return body.read(MAX_ARTIFACT_BYTES + 1)

        data = await asyncio.to_thread(read)
        if len(data) > MAX_ARTIFACT_BYTES:
            raise ValueError("Artifact exceeds the 8 MiB prototype limit")
        await self._sandbox.filesystem.write_bytes.aio(data, destination_path)

    async def write_file_from_url(self, url, destination_path):
        async with httpx.AsyncClient(follow_redirects=True, timeout=120) as client:
            async with client.stream("GET", url) as response:
                response.raise_for_status()
                data = bytearray()
                async for chunk in response.aiter_bytes():
                    data.extend(chunk)
                    if len(data) > MAX_ARTIFACT_BYTES:
                        raise ValueError("Artifact exceeds the 8 MiB prototype limit")
        await self._sandbox.filesystem.write_bytes.aio(data, destination_path)


class FlooProvider(SandboxProvider):
    """Run an explicitly pinned agent image and command on floo."""

    def __init__(
        self,
        image_name,
        image_digest,
        command,
        app_name="agentenv-test",
        allow_production=False,
    ):
        if (
            not image_name
            or not re.fullmatch(r"sha256:[0-9a-f]{64}", image_digest)
            or not command
        ):
            raise ValueError(
                "image_name, sha256 image_digest, and command are required"
            )
        if not isinstance(command, list) or not all(
            isinstance(x, str) and x for x in command
        ):
            raise ValueError("command must be a nonempty list of arguments")
        self.image_name, self.image_digest, self.command = (
            image_name,
            image_digest,
            command,
        )
        self.app_name = app_name
        self.allow_production = allow_production

    def _check_target(self):
        api_url = os.environ.get("FLOO_API_URL", "").rstrip("/")
        if api_url != DEV_API and not (
            self.allow_production is True and api_url == PROD_API
        ):
            raise ValueError(
                f"Set FLOO_API_URL={DEV_API}; production requires explicit opt-in (dev-only by default)"
            )
        if not os.environ.get("FLOO_API_KEY") or not os.environ.get("FLOO_ORG_ID"):
            raise ValueError("Set FLOO_API_KEY and FLOO_ORG_ID for the selected org")

    async def prepare_image(self, image, *, attribution=None):
        if (
            image.image_name != self.image_name
            or image.image_digest != self.image_digest
        ):
            raise ValueError("Agent image must match the configured name and digest")

    @classmethod
    def supports_network_policy(cls, policy):
        return policy is None or not policy.restricts_egress or policy.closed

    async def create_sandbox(
        self,
        *,
        image_name,
        port,
        env,
        cpu=1.0,
        memory=8192,
        disk_size_gb=10,
        timeout=7200,
        attribution=None,
        network_policy=None,
    ):
        self._check_target()
        if image_name != self.image_name:
            raise ValueError("Agent image does not match the configured image")
        if not 0 < port <= 65535 or not 0 < timeout <= 86400:
            raise ValueError("Invalid port or timeout")
        # The SDK fits a request to a fixed size; account for disk, not just CPU and RAM.
        sizes = [(1, 512, 4), (2, 2048, 8), (4, 4096, 16)]
        size = next(
            (
                s
                for s in sizes
                if s[0] >= cpu and s[1] >= memory and s[2] >= disk_size_gb
            ),
            None,
        )
        if size is None or cpu <= 0 or memory <= 0 or disk_size_gb <= 0:
            raise ValueError(
                "Requested resources exceed floo's supported sandbox sizes"
            )
        policy = network_policy or NetworkPolicy()
        if not self.supports_network_policy(policy):
            raise NetworkPolicyUnsupportedError("Host and CIDR allowlists are unsupported in this release")
        network = {"block_network": True} if policy.closed else {}
        app = await floo.App.lookup.aio(self.app_name, create_if_missing=True)
        creating = asyncio.create_task(
            floo.Sandbox.create.aio(
                *self.command,
                app=app,
                image=floo.Image.from_registry(f"{image_name}@{self.image_digest}"),
                env=env,
                cpu=size[0],
                memory=size[1],
                timeout=timeout,
                encrypted_ports=[port],
                **network,
            )
        )
        return await self._created(creating, port, policy)

    async def _created(self, creating, port, policy):
        try:
            sb = await asyncio.shield(creating)
        except asyncio.CancelledError:

            def cleanup(task):
                if not task.cancelled() and task.exception() is None:
                    asyncio.create_task(task.result().terminate.aio())

            creating.add_done_callback(cleanup)
            raise
        try:
            tunnels = await sb.tunnels.aio()
            if port not in tunnels:
                raise RuntimeError(f"No tunnel for port {port}")
            return FlooSandbox(sb, {port: tunnels[port].url}, policy)
        except BaseException:
            await sb.terminate.aio()
            raise

    async def get_sandbox(self, sandbox_id):
        self._check_target()
        try:
            sb = await floo.Sandbox.from_id.aio(sandbox_id)
            tunnels = await sb.tunnels.aio()
        except floo.exception.NotFoundError as error:
            raise SandboxNotFoundError(sandbox_id) from error
        return FlooSandbox(sb, {p: tunnel.url for p, tunnel in tunnels.items()})
