# floo for AgentEnv

Run a container-mode AgentEnv agent on floo using its pinned public image and startup command.

```sh
python -m pip install agentenv-floo
agent-env plugin show agentenv-floo
```

Set `FLOO_API_KEY` to your floo API key, `FLOO_ORG_ID` to your org ID, and `FLOO_API_URL` to `https://api.getfloo.com`. Keep the API key in the process environment.

In `.agentenv/config.toml`, set `agent_default = "floo"` under `[sandbox]`. Under `[sandbox.providers.floo.config]`, set `image_name` to your registered agent's public registry image, `image_digest` to its exact SHA-256 digest, and `command` to the argument list that starts its A2A server. Set `allow_production = true` to use the prod API.

When deploying the agent, request a supported size explicitly. For example, request 2 vCPU, 2048 MiB of memory and 8 GiB of disk. The largest size is 4 vCPU, 4096 MiB and 16 GiB. AgentEnv's 8192 MiB memory default exceeds that size.

The provider supports an HTTPS port, command execution, file writes, lookup and termination. URL and object imports accept up to 8 MiB per file. Outbound networking can be open or fully blocked. Use a public image pinned by digest and supply its command explicitly. VM-mode tasks, image builds, private registries and partial outbound allowlists are outside this release.

[AgentEnv provider configuration](https://www.agentenvframework.com/docs/sandboxes)
