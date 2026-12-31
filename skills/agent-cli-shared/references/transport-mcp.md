# MCP Transport

Use this reference when the current agent environment exposes the native agent-cli MCP tools.

## Exposed Tool Names

The MCP server exposes these top-level tools:

```text
status
config
log
schema
diag
tool
upgrade
reboot
```

## Device Selection

- If the MCP server exposes exactly one configured device, omit `device_id`.
- If multiple devices are configured, pass the real configured `device_id`.
- Do not invent placeholders such as `default`.

## Subcommand-Based Tools

These tools take a `subcommand` string:

- `status`
- `config`
- `log`
- `schema`
- `diag`
- `tool`

Leave the tool name out of `subcommand`; the server adds it. Examples, by tool:

```text
status  {"subcommand":"list"}
config  {"subcommand":"get system.hostname"}
schema  {"subcommand":"system --validation"}
diag    {"subcommand":"show cellular-troubleshooting"}
tool    {"subcommand":"speedtest {\"action\":\"servers\"}"}
```

## Dedicated Mutating Tools

`upgrade` and `reboot` have dedicated MCP tool inputs.

Upgrade uses:

```json
{"source_type":"url","url":"https://example.test/fw.bin"}
```

or:

```json
{"source_type":"file","file_path":"/tmp/fw.bin"}
```

## Confirming a Refused Command

The `config`, `tool`, `reboot`, and `upgrade` tools take an optional `confirm` string. Use it only when the device refused a call with `error.code` `"5"` (`Confirmation Required`), and only after the user agreed to `error.details.consequence`: call the same tool with the same arguments plus `"confirm"` set to `error.details.confirm.token`.

```json
{"device_id":"lab-a","subcommand":"set system {\"hostname\":\"edge-a\"}","confirm":"<token>"}
```

See [error-recovery.md](error-recovery.md) section 8. `confirm` is refused for `upgrade` with `source_type` `file`.

## Fixed Resources

When the MCP environment exposes fixed read-only resource URIs, use them as cheap discovery entry points:

```text
device://<device_id>/status/basic
device://<device_id>/status/list
device://<device_id>/config/list
device://<device_id>/schema/list
device://<device_id>/log/list
device://<device_id>/tool/list
```

- Always use the real configured `device_id`. Do not invent placeholders such as `default`.
- An `Unknown resource uri` error means the `device_id` was wrong. Retry with the real `device_id` or fall back to the normal tool path.

## Transport Choice

- Prefer MCP for read-only inspection because the tool schema is structured and explicit.
- Do not invent extra MCP arguments beyond the exposed tool contract.
