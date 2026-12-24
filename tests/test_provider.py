import asyncio
from importlib.metadata import entry_points
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest

from agent_env.providers.sandbox_providers.sandbox import NetworkMode, NetworkPolicy, NetworkPolicyUnsupportedError
from floo_agentenv.provider import DEV_API, FlooProvider
import floo_agentenv.provider as module

DIGEST = "sha256:" + "a" * 64


def provider():
    return FlooProvider("example.test/agent", DIGEST, ["python", "-m", "agent"])


@pytest.fixture
def target(monkeypatch):
    monkeypatch.setenv("FLOO_API_URL", DEV_API)
    monkeypatch.setenv("FLOO_API_KEY", "test-key")
    monkeypatch.setenv("FLOO_ORG_ID", "test-org")


def fake_sdk(monkeypatch):
    sandbox = SimpleNamespace(object_id="sb-test")
    sandbox.tunnels = SimpleNamespace(aio=AsyncMock(return_value={9000: SimpleNamespace(url="https://example.test")}))
    sandbox.terminate = SimpleNamespace(aio=AsyncMock())
    create = AsyncMock(return_value=sandbox)
    lookup = AsyncMock(return_value=object())
    monkeypatch.setattr(module.floo.App, "lookup", SimpleNamespace(aio=lookup))
    monkeypatch.setattr(module.floo.Sandbox, "create", SimpleNamespace(aio=create))
    return sandbox, create


async def test_create_pins_image_and_maps_resources_and_policy(target, monkeypatch):
    sandbox, create = fake_sdk(monkeypatch)
    policy = NetworkPolicy(NetworkMode.ALLOWLIST)
    result = await provider().create_sandbox(image_name="example.test/agent", port=9000,
        env={"RUN": "1"}, cpu=1, memory=512, disk_size_gb=10, timeout=60, network_policy=policy)
    kwargs = create.await_args.kwargs
    assert kwargs["cpu"] == 4 and kwargs["memory"] == 4096
    assert kwargs["encrypted_ports"] == [9000] and kwargs["env"] == {"RUN": "1"}
    assert kwargs["block_network"] is True
    assert DIGEST in module.floo.image.dockerfile(kwargs["image"])
    assert result.tunnel_urls == {9000: "https://example.test"}
    await result.terminate()
    sandbox.terminate.aio.assert_awaited_once()


async def test_bad_requests_do_not_create(target, monkeypatch):
    _, create = fake_sdk(monkeypatch)
    p = provider()
    for changes in ({"image_name": "wrong"}, {"memory": 8192}, {"disk_size_gb": 17}):
        args = dict(image_name="example.test/agent", port=9000, env={}, memory=512, disk_size_gb=4)
        args.update(changes)
        with pytest.raises(ValueError):
            await p.create_sandbox(**args)
    create.assert_not_awaited()


async def test_dev_guard(monkeypatch):
    monkeypatch.setenv("FLOO_API_URL", "https://api.getfloo.com")
    with pytest.raises(ValueError, match="dev-only"):
        await provider().create_sandbox(image_name="example.test/agent", port=9000, env={})


async def test_cancelled_creation_cleans_up(target, monkeypatch):
    sandbox, create = fake_sdk(monkeypatch)
    started, release = asyncio.Event(), asyncio.Event()
    async def delayed(*args, **kwargs):
        started.set()
        await release.wait()
        return sandbox
    create.side_effect = delayed
    task = asyncio.create_task(provider().create_sandbox(image_name="example.test/agent", port=9000,
        env={}, memory=512, disk_size_gb=4))
    await started.wait()
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    release.set()
    for _ in range(10):
        await asyncio.sleep(0)
    sandbox.terminate.aio.assert_awaited_once()


async def test_no_tunnel_cleans_up(target, monkeypatch):
    sandbox, _ = fake_sdk(monkeypatch)
    sandbox.tunnels.aio.return_value = {}
    with pytest.raises(RuntimeError, match="No tunnel"):
        await provider().create_sandbox(image_name="example.test/agent", port=9000,
            env={}, memory=512, disk_size_gb=4)
    sandbox.terminate.aio.assert_awaited_once()


async def test_image_digest_checked():
    p = provider()
    await p.prepare_image(SimpleNamespace(image_name="example.test/agent", image_digest=DIGEST))
    with pytest.raises(ValueError):
        await p.prepare_image(SimpleNamespace(image_name="example.test/agent", image_digest=None))


def test_plugin_entry_point():
    ep = next(ep for ep in entry_points(group="agent_env.sandbox_providers") if ep.name == "floo")
    assert ep.load() is FlooProvider


async def test_real_sdk_accepts_provider_arguments(target, monkeypatch):
    calls = {}

    class Client:
        def create(self, app_id, image, **kwargs):
            calls.update(kwargs)
            return "sb-local"

        def session(self, sandbox_id):
            return SimpleNamespace(mounts={})

        def tunnels(self, sandbox_id):
            return {9000: ("sandbox.example.test", 443)}

    client = Client()
    app = SimpleNamespace(app_id="ap-local", _client=client)
    monkeypatch.setattr(module.floo.App, "lookup", SimpleNamespace(aio=AsyncMock(return_value=app)))
    result = await provider().create_sandbox(image_name="example.test/agent", port=9000,
        env={"RUN": "1"}, cpu=1, memory=512, disk_size_gb=4, timeout=60)
    assert result.tunnel_urls == {9000: "https://sandbox.example.test"}
    assert calls["command"] == ["python", "-m", "agent"]
    assert calls["ports"] == [9000] or calls["ports"] == (9000,)

@pytest.mark.parametrize("hosts,cidrs", [(("example.com",), ()), ((), ("192.0.2.0/24",))])
async def test_refuses_partial_egress_before_allocation(target, monkeypatch, hosts, cidrs):
    _, create = fake_sdk(monkeypatch)
    p = provider()
    policy = NetworkPolicy(NetworkMode.ALLOWLIST, hosts, cidrs)
    assert not p.supports_network_policy(policy)
    with pytest.raises(NetworkPolicyUnsupportedError):
        await p.create_sandbox(image_name="example.test/agent", port=9000, env={},
                               memory=512, disk_size_gb=4, network_policy=policy)
    create.assert_not_awaited()


async def test_sandbox_transport_uses_supported_wire(target, monkeypatch):
    from floo_sandbox import carrier, wire

    # Keep the SDK intact through request serialization and stub the HTTP response.
    monkeypatch.setattr(module, "DEV_API", "http://127.0.0.1:1")
    monkeypatch.setenv("FLOO_API_URL", module.DEV_API)
    request = MagicMock()
    monkeypatch.setattr(carrier.Kept, "answer", request)
    response = request.return_value.__enter__.return_value
    response.status = 200
    answers = {
        "app": carrier.packed({"app_id": "app-test"}),
        "create": carrier.packed({"sandbox_id": "sb-test"}),
        "session": carrier.packed({}),
        "tunnels": carrier.packed({"tunnels": {"9000": {"host": "agent.example.test", "port": 443}}}),
        "terminate": carrier.packed({"exit_code": 0}),
        "direct": carrier.packed({}),
    }
    response.read.side_effect = lambda: answers[request.call_args.args[0].rsplit("/", 1)[-1]]
    sandbox = await provider().create_sandbox(
        image_name="example.test/agent", port=9000, env={},
        cpu=1, memory=512, disk_size_gb=10, timeout=60,
    )
    try:
        assert sandbox.tunnel_urls == {9000: "https://agent.example.test"}
    finally:
        await sandbox.terminate()

    assert [c.args[0].split("/")[-1] for c in request.call_args_list] == [
        "app", "create", "session", "tunnels", "direct", "terminate",
    ]
    for call in request.call_args_list:
        version = call.args[2]["Floo-Sandbox-Wire"]
        wire.served(version)
        assert int(version) >= 2
