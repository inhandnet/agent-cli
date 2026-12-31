# agent-cli

[![License: MIT](https://img.shields.io/badge/License-MIT-yellow.svg)](https://opensource.org/licenses/MIT)
[![Python Version](https://img.shields.io/badge/python-%3E%3D3.6-blue.svg)](https://www.python.org/)
[![MCP](https://img.shields.io/badge/MCP-stdio-purple.svg)](https://modelcontextprotocol.io/)

Host-side tooling that exposes a remote device's `agent_cli` service over SSH — built for humans and AI Agents. Inspect status, edit configuration, tail logs, run network diagnostics, push firmware, and reboot devices through a unified command surface, driven either from your shell or from an AI Agent via the bundled Claude skills.

[Install](#installation--quick-start) · [AI Agent Skills](#agent-skills) · [Devices](#device-configuration) · [Commands](#operations) · [Transport Options](#transport-options) · [Security](#security--risk-warnings-read-before-use) · [Contributing](#contributing)

## Why agent-cli?

- **Agent-Native Design** — Five structured [Skills](#agent-skills) out of the box. Claude Code and other AI Agents call `agent-cli` through the Bash tool with zero extra prompting.
- **Zero-Touch SSH Bootstrap** — First call generates keys, trusts the host, and reuses a persistent session. No manual `ssh-copy-id`, no per-call reconnect.
- **Schema-Backed Safety** — `config set` is preflighted against the device's own schema; destructive operations (`upgrade`, `reboot`) are isolated under a separate safety tier.
- **Multi-Device Out of the Box** — Repeat `--device` flags or point at a JSON config file to manage a fleet from one process.
- **Two Transports, One Backend** — Use the `agent-cli` shell command by default; switch to the `agent-mcp` MCP server when you want structured tool calls from an MCP-native client. Skills auto-detect which transport is available.

## Features

| Group     | Capabilities                                                                       |
| --------- | ---------------------------------------------------------------------------------- |
| `status`  | Read aggregated device status, list available keys, or query a single area         |
| `config`  | `config get` reads the running config; `config set` applies a root-level payload   |
| `log`     | Tail the default `message` log or read a named service log                         |
| `schema`  | List schema roots, fetch one root, or return validation rules for `config set`     |
| `diag`    | List or read the troubleshooting notes shipped in the device firmware              |
| `tool`    | Network diagnostics: `ping`, `traceroute`, `tcpdump`, `iperf`, `speedtest`         |
| `upgrade` | Firmware upgrade from URL or via local file upload                                 |
| `reboot`  | Immediate device reboot                                                            |

## Installation & Quick Start

### Requirements

Before you start, make sure you have:

- Python `3.6`+
- OpenSSH client tools on `PATH` (`ssh`, `ssh-keygen`, `ssh-keyscan`)
- `uv` / `uvx` ([install guide](https://docs.astral.sh/uv/getting-started/installation/))
- Device credentials (username and password used for first-time bootstrap)

On Windows, enable the built-in **OpenSSH Client** feature. If `uv` is missing:

```powershell
irm https://astral.sh/uv/install.ps1 | iex
```

### Quick Start (Human Users)

> **Note for AI assistants:** If you are an AI Agent helping the user with installation, jump directly to [Quick Start (AI Agent)](#quick-start-ai-agent).

#### Step 1 — Install CLI and Skills

```bash
# Install the agent-cli command
uv tool install --from git+https://github.com/inhandnet/agent-cli.git#subdirectory=cli agent-cli
uv tool update-shell    # only if agent-cli is not yet on PATH

# Install the Claude skills (teaches AI Agents how to drive agent-cli)
uvx --from git+https://github.com/inhandnet/agent-cli agent-cli-skills install
```

Skills are copied to `~/.claude/skills`; existing same-named directories are left untouched.

#### Step 2 — Configure a device

```bash
agent-cli auth          # interactive: prompts for IP / SSH port / web login user / password / device name
```

Example session:

```text
Set up access to a device. Use the same username and password you use
to log into the device's web admin page. agent-cli only uses them once
to install an SSH key, then connects as the agent user.

Device IP address: 192.168.2.1
SSH port [22]:
Web login username [adm]:
Web login password: ********
Device name [192.168.2.1]: lab-ir624
{"ok":true,"device_id":"lab-ir624","data":{"config_path":"~/.agent-cli/config.json", ...}}
```

The first auth call writes credentials to `~/.agent-cli/config.json`, generates an SSH keypair, and seeds `known_hosts`. Subsequent calls reuse the saved profile.

To skip the prompts, pass the flags directly:

```bash
agent-cli auth --device-ip 192.168.2.1 --name lab-ir624 --pass <password>
```

Manage saved devices later with:

```bash
agent-cli auth list                  # show saved devices (passwords are never returned)
agent-cli auth remove lab-ir624      # remove one or more
agent-cli auth remove --all          # wipe every saved device
```

Re-auth'ing an existing device name aborts unless you pass `--overwrite` (interactive runs ask first).

#### Step 3 — Start using

In your shell:

```bash
agent-cli status basic
agent-cli config get system.hostname
agent-cli log message --line 200
agent-cli schema system --validation
```

Or let Claude Code drive it — the bundled skills will invoke `agent-cli` for you:

> "Check whether `lab-ir624` is online and tail the last 100 lines of its message log."

### Quick Start (AI Agent)

> The following steps are for AI Agents installing `agent-cli` on behalf of a user.

**Step 1 — Install**

```bash
uv tool install --from git+https://github.com/inhandnet/agent-cli.git#subdirectory=cli agent-cli
uvx --from git+https://github.com/inhandnet/agent-cli agent-cli-skills install
```

**Step 2 — Collect device details from the user**

- `device_ip`: device IP address (required)
- `pass`: web login password (required)
- *(optional)* `name`: a friendly id (defaults to the device IP)
- *(optional)* `user`: web login username (default `adm`)
- *(optional)* `port`: SSH port (default `22`)

**Step 3 — Bootstrap**

```bash
agent-cli auth --device-ip <IP> --name <NAME>
# user supplies password at the prompt
```

**Step 4 — Verify**

```bash
agent-cli status basic
```

A `{"ok": true, ...}` response means SSH bootstrap completed and the session is reusable.

## Agent Skills

Skills are Claude Code playbooks that drive `agent-cli` (or `agent-mcp`) on your behalf. They are auto-discovered from `~/.claude/skills` after `agent-cli-skills install`.

| Skill                          | Description                                                                            |
| ------------------------------ | -------------------------------------------------------------------------------------- |
| `agent-cli-shared`             | Shared prompts, device selection, error recovery, transport auto-detection             |
| `agent-cli-inspect`            | Read-only inspection: status, config, log tailing                                       |
| `agent-cli-config`             | Schema-aware configuration changes with `config set` preflight                          |
| `agent-cli-device-diagnostics` | Cellular, cloud connection, and network diagnostics (`ping`, `traceroute`, `tcpdump`, `iperf`, `speedtest`) |
| `agent-cli-operate`            | Firmware upgrade and reboot (destructive — requires explicit human approval)            |

Each skill ships transport references for both [CLI](skills/agent-cli-shared/references/transport-cli.md) and [MCP](skills/agent-cli-shared/references/transport-mcp.md), and selects the one available in the current environment.

## Device Configuration

### Inline `--device` format

Used for the MCP server and one-off CLI calls:

```text
name=<id>,device_ip=<ip>,pass=<password>[,user=<web_user>][,port=<port>]
```

| Field        | Required | Default | Description                                              |
| ------------ |:--------:| ------- | -------------------------------------------------------- |
| `name`       | yes      | -       | Logical device id                                        |
| `device_ip`  | yes      | -       | Device IP address                                        |
| `pass`       | yes      | -       | Web login password (used once to install the SSH key)    |
| `user`       | no       | `adm`   | Web login username                                       |
| `port`       | no       | `22`    | SSH port                                                 |

Runtime directories: `~/.agent-cli/` for the CLI, `~/.agent-mcp/` for the MCP server. Generated keys, host metadata, and session state are written there on first use.

### JSON config file

```json
{
  "devices": {
    "lab-ir624": {
      "device_ip": "192.168.2.1",
      "user": "adm",
      "pass": "<your-device-password>"
    }
  }
}
```

```bash
agent-mcp --config /path/to/devices.json
```

`port` is optional and falls back to `22` when omitted.

## Operations

| Group     | Notes                                                               |
| --------- | ------------------------------------------------------------------- |
| `status`  | Read aggregated status, list keys, or query one area                |
| `config`  | `config get` is read-only; `config set` applies root-level payloads |
| `log`     | Reads the default `message` log or a named service                  |
| `schema`  | Lists schema roots, reads one root, or returns validation rules     |
| `diag`    | Lists or reads the troubleshooting notes shipped in the firmware    |
| `tool`    | Diagnostics: `ping`, `traceroute`, `tcpdump`, `iperf`, `speedtest`  |
| `upgrade` | Firmware upgrade from URL or local file upload                      |
| `reboot`  | Immediate device reboot                                             |

### Safety levels

| Level       | Operations                              | Notes                                            |
| ----------- | --------------------------------------- | ------------------------------------------------ |
| Read-only   | `status`, `config get`, `log`, `schema`, `diag` | Always safe                              |
| Diagnostic  | `tool`                                  | May consume bandwidth or CPU                     |
| Change      | `config set`                            | Validate with `schema <root> --validation` first |
| Destructive | `upgrade`, `reboot`                     | Use only with explicit approval                  |

### Device-side confirmation

Devices that support it refuse a command that can cut the network or the management access, or cannot be undone (writing such a config root, `reboot`, `upgrade --url`, ...), the first time: the result has `ok: false`, `error.code` `"5"` (exit code `5`), and `error.details` with what would happen (`consequence`) and a one-time token (`confirm.token`, valid for `confirm.expires_in` seconds). Show the consequence to the user, and only if the user explicitly agrees, run the very same invocation again with the token added, keeping its other global options (`--config`, `--device`, `--device-id`, ...) so that the same device gets it:

```bash
agent-cli config set system '{"hostname":"edge-a"}'
# => exit code 5, {"ok":false,"error":{"code":"5","message":"Confirmation Required","details":{"consequence":"...","confirm":{"token":"<token>","expires_in":300},...}}}
agent-cli --confirm <token> config set system '{"hostname":"edge-a"}'
```

Over MCP, pass the token as the `confirm` argument of the same tool call. `upgrade --file` goes through the device web API and is not confirmed this way.

## Transport Options

`agent-cli` ships two transports backed by the same SSH bridge and command surface. Pick the one that matches your AI client:

### CLI transport (default)

Skills invoke the `agent-cli` binary through Claude Code's Bash tool. This is the default — once Step 1 above is done, you're already on this path.

**Use it when:** You want a single binary on `PATH`, you switch between multiple AI tools, or your client has no MCP support.

### MCP transport (optional)

Register `agent-mcp` as a stdio MCP server so MCP-native clients call structured tools instead of shell commands.

```bash
claude mcp add --transport stdio --scope project agent-mcp -- \
  uvx --from git+https://github.com/inhandnet/agent-cli agent-mcp \
  --device name=odu12,device_ip=192.168.2.1,pass=<your-device-password>
```

Equivalent `.mcp.json`:

```json
{
  "mcpServers": {
    "agent-mcp": {
      "command": "uvx",
      "args": [
        "--from", "git+https://github.com/inhandnet/agent-cli",
        "agent-mcp",
        "--device", "name=odu12,device_ip=192.168.2.1,pass=<your-device-password>"
      ],
      "env": { "PYTHONUNBUFFERED": "1" }
    }
  }
}
```

The MCP server also exposes a fixed set of read-only resources:

```text
status/basic   status/list   config/list   schema/list   log/list   tool/list
```

By default the MCP server writes diagnostic events to stderr only (your MCP client captures them in its own log). To also persist them to `~/.agent-mcp/logs/agent-mcp.log`, pass `--log-file` or set `AGENT_MCP_LOG_FILE=1`:

```json
"env": { "AGENT_MCP_LOG_FILE": "1", "PYTHONUNBUFFERED": "1" }
```

**Use it when:** Your client (Claude Code, Cursor, Claude Desktop) supports MCP and you prefer structured tool calls and finer-grained permission prompts over shell invocation.

On Windows, `python mcp-server/install_claude_code_windows.py` will run `claude mcp add` for you and seed a starter `mcp-server/config/config.json` if none exists.

## Security & Risk Warnings (Read Before Use)

This tool can be invoked by AI Agents to operate remote network devices over SSH. AI Agents carry inherent risks such as model hallucinations, unpredictable execution, and prompt injection. Once you authorize `agent-cli` with device credentials, an Agent acts under your identity within the authorized scope, and may produce high-risk outcomes including configuration drift, loss of connectivity, or unintended firmware operations. Please use with caution.

To reduce these risks, `agent-cli` enables default protections at multiple layers — schema-backed preflight for `config set`, an explicit safety tier for `upgrade` / `reboot`, and a separation of read-only resources from mutating tools. However, these risks still exist. We strongly recommend that you:

- Treat `upgrade` and `reboot` as destructive operations and require explicit human approval at the Agent level.
- Validate every `config set` with `schema <root> --validation` first.
- Keep device credentials out of shell history and source control; prefer the JSON config file with appropriate file permissions.

Please fully understand the risks before use. By using this tool you are deemed to voluntarily assume all related responsibilities.

## Repository Layout

```text
agent-cli/
|-- cli/                    # agent-cli (CLI transport)
|   |-- cli.py
|   |-- command_surface.py
|   |-- ssh_bridge.py
|   |-- tests/
|   `-- README.md
|-- mcp-server/             # agent-mcp (MCP transport)
|   |-- server.py
|   |-- ssh_bridge.py
|   |-- skills_installer.py
|   |-- install_claude_code_windows.py
|   |-- config/
|   |-- tests/
|   `-- README.md
|-- skills/                 # Bundled Claude skills
|   |-- agent-cli-config/
|   |-- agent-cli-device-diagnostics/
|   |-- agent-cli-inspect/
|   |-- agent-cli-operate/
|   `-- agent-cli-shared/
|-- pyproject.toml
|-- setup.py
|-- LICENSE
`-- README.md
```

See [cli/README.md](cli/README.md) and [mcp-server/README.md](mcp-server/README.md) for component-level details.

## Contributing

Community contributions are welcome. If you find a bug or have a feature suggestion, please open an [Issue](https://github.com/inhandnet/agent-cli/issues) or [Pull Request](https://github.com/inhandnet/agent-cli/pulls). For major changes, we recommend opening an Issue first to discuss the approach.

## License

This project is licensed under the **MIT License** — see the [LICENSE](LICENSE) file for details.
