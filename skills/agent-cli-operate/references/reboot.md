# Reboot

Use this reference only when the user explicitly requests a reboot or confirms it as a recovery step.

## CLI

```bash
agent-cli reboot
```

## MCP

Use the dedicated `reboot` MCP tool with its standard input object for the selected device.

## Required Workflow

1. Confirm the target device.
2. Confirm the reboot intent explicitly.
3. Execute the reboot. If the device refuses it with `error.code` `"5"` (`Confirmation Required`), follow [error-recovery.md](../../agent-cli-shared/references/error-recovery.md) section 8: show the consequence and confirm with the token only after the user agrees. After a confirmed run, a failure without an answer from the device (as defined in error-recovery.md section 8) may mean it was carried out: check the device, do not run it again.
4. Wait for reconnect.
5. Verify `status basic` after the device returns.

## Note

`reboot` happens immediately. Do not hide that impact from the user.
