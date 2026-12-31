from __future__ import print_function

import io
import json
import os
import shutil
import tempfile
import subprocess
import threading
import time
import unittest
from unittest import mock

import cli.cli as cli_module
from cli.cli import (
    DEFAULT_UPGRADE_TIMEOUT_SEC,
    LOCAL_API_REMOTE_ADDR,
    RouterCli,
    _HTTPAPIError,
    _RouterCliSessionManager,
    _upload_filename,
    _windows_drive_path_to_posix_mount,
)
from cli.command_surface import CommandSurface


class FakeBridge(object):
    def __init__(self, config_path=None, responder=None):
        self.ssh_bin = "ssh"
        self.devices = {
            "lab-a": {
                "device_ip": "192.0.2.10",
                "agent_user": "agent",
                "identity_file": "/tmp/device_key",
                "user": "adm",
                "pass": "secret",
                "port": 22,
            }
        }
        self.ssh_defaults = {
            "known_hosts_file": "/tmp/known_hosts",
            "control_path_dir": "/tmp/ssh-control",
            "control_persist_sec": 300,
            "command_timeout_sec": 30,
                "connect_timeout_sec": 10,
        }
        self._config = {
            "ssh_defaults": dict(self.ssh_defaults),
            "devices": {
                "lab-a": {
                    "device_ip": "192.0.2.10",
                    "agent_user": "agent",
                    "identity_file": "/tmp/device_key",
                    "public_key_file": "/tmp/device_key.pub",
                    "public_key": "ssh-ed25519 AAAAC3NzaC1lZDI1NTE5AAAAITest agent-cli",
                    "user": "adm",
                    "pass": "secret",
                    "port": 22,
                }
            },
        }
        self.config_path = config_path or "/tmp/agent-cli-config.json"
        self.calls = []
        self.responder = responder
        self.closed = False
        self.close_calls = 0
        self.bound_devices = []

    def has_device(self, device_id):
        return device_id in self.devices

    def get_device_ids(self):
        return ["lab-a"]

    def get_default_device_id(self):
        return "lab-a"

    def _ensure_binding(self, device_id):
        self.bound_devices.append(device_id)

    def execute(self, device_id, command=None, timeout_sec=None, **kwargs):
        call = {
            "device_id": device_id,
            "command": command,
            "timeout_sec": timeout_sec,
            "confirm_token": kwargs.get("confirm_token"),
        }
        self.calls.append(call)
        if self.responder is not None:
            response = self.responder(call)
            if response is not None:
                return response
        return {
            "device_id": device_id,
            "command": command,
            "ok": True,
            "ssh_exit_code": 0,
            "response": {"result": {"status": "ok"}},
            "stderr": None,
            "error": None,
        }

    def close(self):
        self.closed = True
        self.close_calls += 1


class FakeAuthBridge(object):
    def __init__(self):
        self.bound_devices = []
        self.closed = False

    def _ensure_binding(self, device_id):
        self.bound_devices.append(device_id)

    def close(self):
        self.closed = True


class FakeTunnel(object):
    def __init__(self):
        self.entered = False
        self.exited = False

    def __enter__(self):
        self.entered = True
        return self

    def __exit__(self, exc_type, exc, tb):
        del exc_type, exc, tb
        self.exited = True
        return False


class FakeHTTPResponse(object):
    def __init__(self, status, payload):
        self.status = status
        if isinstance(payload, bytes):
            self._payload = payload
        elif isinstance(payload, str):
            self._payload = payload.encode("utf-8")
        elif payload is None:
            self._payload = b""
        else:
            self._payload = json.dumps(payload).encode("utf-8")

    def read(self):
        return self._payload


class FakeHTTPConnection(object):
    def __init__(self, responses=None, send_error_on_call=None, send_error=None):
        self.responses = list(responses or [FakeHTTPResponse(200, {"result": "ok"})])
        self.send_error_on_call = send_error_on_call
        self.send_error = send_error or OSError("stream write failed")
        self.putrequest_calls = []
        self.putheaders = []
        self.request_calls = []
        self.sent_payloads = []
        self.closed = False
        self.endheaders_called = False
        self._send_calls = 0

    def putrequest(self, method, path, skip_host=False, skip_accept_encoding=False):
        self.putrequest_calls.append(
            {
                "method": method,
                "path": path,
                "skip_host": skip_host,
                "skip_accept_encoding": skip_accept_encoding,
            }
        )

    def putheader(self, name, value):
        self.putheaders.append((name, value))

    def endheaders(self):
        self.endheaders_called = True

    def send(self, payload):
        if self.send_error_on_call is not None and self._send_calls == self.send_error_on_call:
            raise self.send_error
        self.sent_payloads.append(payload)
        self._send_calls += 1

    def request(self, method, path, body=None, headers=None):
        self.request_calls.append(
            {
                "method": method,
                "path": path,
                "body": body,
                "headers": headers,
            }
        )

    def getresponse(self):
        if not self.responses:
            raise AssertionError("No fake HTTP responses remaining")
        return self.responses.pop(0)

    def close(self):
        self.closed = True


class FakeHTTPTunnel(object):
    def __init__(self, connection):
        self.connection = connection
        self.opened_timeouts = []

    def open_http_connection(self, timeout_sec):
        self.opened_timeouts.append(timeout_sec)
        return self.connection


class RouterCliTests(unittest.TestCase):
    def setUp(self):
        self.temp_dir = tempfile.mkdtemp(prefix="agent-cli-test-")
        self.stdout = io.StringIO()
        self.stderr = io.StringIO()
        self.app = RouterCli(stdout=self.stdout, stderr=self.stderr)

    def tearDown(self):
        shutil.rmtree(self.temp_dir)

    def test_auth_writes_config_file(self):
        fake_bridge = FakeAuthBridge()

        with mock.patch("cli.cli.SSHBridge.from_config_data", return_value=fake_bridge):
            exit_code = self.app.run(
                [
                    "--runtime-dir",
                    self.temp_dir,
                    "auth",
                    "--device-ip",
                    "192.0.2.10",
                    "--pass",
                    "secret",
                    "--name",
                    "lab-a",
                ]
            )

        self.assertEqual(exit_code, 0)
        self.assertEqual(fake_bridge.bound_devices, ["lab-a"])
        self.assertTrue(fake_bridge.closed)

        config_path = os.path.join(self.temp_dir, "config.json")
        with open(config_path, "r") as handle:
            payload = json.load(handle)
        self.assertEqual(payload["devices"]["lab-a"]["device_ip"], "192.0.2.10")
        self.assertEqual(payload["devices"]["lab-a"]["pass"], "secret")
        self.assertEqual(
            payload["ssh_defaults"]["keys_base_dir"],
            os.path.join(self.temp_dir, "keys"),
        )

        result = json.loads(self.stdout.getvalue())
        self.assertTrue(result["ok"])
        self.assertEqual(result["device_id"], "lab-a")

    def test_auth_prompts_for_missing_values(self):
        fake_bridge = FakeAuthBridge()
        password_prompts = []
        app = RouterCli(
            stdout=self.stdout,
            stderr=self.stderr,
            stdin=io.StringIO("192.0.2.10\n\n\n\n"),
            password_reader=lambda prompt: password_prompts.append(prompt) or "secret",
        )

        with mock.patch("cli.cli.SSHBridge.from_config_data", return_value=fake_bridge):
            exit_code = app.run(
                [
                    "--runtime-dir",
                    self.temp_dir,
                    "auth",
                ]
            )

        self.assertEqual(exit_code, 0)
        self.assertEqual(fake_bridge.bound_devices, ["192.0.2.10"])
        self.assertTrue(fake_bridge.closed)
        self.assertEqual(password_prompts, ["Web login password: "])

        config_path = os.path.join(self.temp_dir, "config.json")
        with open(config_path, "r") as handle:
            payload = json.load(handle)

        self.assertEqual(payload["devices"]["192.0.2.10"]["device_ip"], "192.0.2.10")
        self.assertEqual(payload["devices"]["192.0.2.10"]["port"], 22)
        self.assertEqual(payload["devices"]["192.0.2.10"]["user"], "adm")
        self.assertEqual(payload["devices"]["192.0.2.10"]["pass"], "secret")
        self.assertIn("Device IP address:", self.stderr.getvalue())
        self.assertIn("SSH port [22]: ", self.stderr.getvalue())
        self.assertIn("Web login username [adm]: ", self.stderr.getvalue())
        self.assertIn("Device name [192.0.2.10]: ", self.stderr.getvalue())

        result = json.loads(self.stdout.getvalue())
        self.assertTrue(result["ok"])
        self.assertEqual(result["device_id"], "192.0.2.10")

    def test_auth_only_prompts_for_missing_values(self):
        fake_bridge = FakeAuthBridge()
        password_prompts = []
        app = RouterCli(
            stdout=self.stdout,
            stderr=self.stderr,
            stdin=io.StringIO("\n"),
            password_reader=lambda prompt: password_prompts.append(prompt) or "secret",
        )

        with mock.patch("cli.cli.SSHBridge.from_config_data", return_value=fake_bridge):
            exit_code = app.run(
                [
                    "--runtime-dir",
                    self.temp_dir,
                    "auth",
                    "--device-ip",
                    "192.0.2.10",
                    "--user",
                    "adm2",
                ]
            )

        self.assertEqual(exit_code, 0)
        self.assertEqual(fake_bridge.bound_devices, ["192.0.2.10"])
        self.assertEqual(password_prompts, ["Web login password: "])
        self.assertNotIn("Device IP address:", self.stderr.getvalue())
        self.assertNotIn("SSH port [22]: ", self.stderr.getvalue())
        self.assertNotIn("Web login username [adm]: ", self.stderr.getvalue())
        self.assertNotIn("Device name [", self.stderr.getvalue())

        config_path = os.path.join(self.temp_dir, "config.json")
        with open(config_path, "r") as handle:
            payload = json.load(handle)

        self.assertEqual(payload["devices"]["192.0.2.10"]["user"], "adm2")
        self.assertEqual(payload["devices"]["192.0.2.10"]["port"], 22)
        self.assertEqual(payload["devices"]["192.0.2.10"]["pass"], "secret")

    def test_general_help_includes_default_behaviors_and_topics(self):
        exit_code = self.app.run(["help"])

        self.assertEqual(exit_code, 0)
        output = self.stdout.getvalue()
        self.assertIn("status [<key>|list]", output)
        self.assertIn("tool <subcommand>", output)
        self.assertIn("`pass=` is visible in process arguments", output)
        self.assertIn("Topics:", output)
        self.assertIn("auth, status, config, log, schema, diag, tool, upgrade, reboot", output)
        self.assertNotIn("__sessiond", output)

    def test_dash_h_uses_same_output_as_help_command(self):
        help_stdout = io.StringIO()
        dash_h_stdout = io.StringIO()
        help_app = RouterCli(stdout=help_stdout, stderr=io.StringIO())
        dash_h_app = RouterCli(stdout=dash_h_stdout, stderr=io.StringIO())

        help_exit = help_app.run(["help"])
        dash_h_exit = dash_h_app.run(["-h"])

        self.assertEqual(help_exit, 0)
        self.assertEqual(dash_h_exit, 0)
        self.assertEqual(dash_h_stdout.getvalue(), help_stdout.getvalue())

    def test_dash_dash_help_uses_same_output_as_help_command(self):
        help_stdout = io.StringIO()
        long_help_stdout = io.StringIO()
        help_app = RouterCli(stdout=help_stdout, stderr=io.StringIO())
        long_help_app = RouterCli(stdout=long_help_stdout, stderr=io.StringIO())

        help_exit = help_app.run(["help"])
        long_help_exit = long_help_app.run(["--help"])

        self.assertEqual(help_exit, 0)
        self.assertEqual(long_help_exit, 0)
        self.assertEqual(long_help_stdout.getvalue(), help_stdout.getvalue())

    def test_subcommand_dash_h_uses_same_output_as_help_topic(self):
        topic_stdout = io.StringIO()
        dash_h_stdout = io.StringIO()
        topic_app = RouterCli(stdout=topic_stdout, stderr=io.StringIO())
        dash_h_app = RouterCli(stdout=dash_h_stdout, stderr=io.StringIO())

        topic_exit = topic_app.run(["help", "tool"])
        dash_h_exit = dash_h_app.run(["tool", "-h"])

        self.assertEqual(topic_exit, 0)
        self.assertEqual(dash_h_exit, 0)
        self.assertEqual(dash_h_stdout.getvalue(), topic_stdout.getvalue())

    def test_help_topic_dash_h_uses_same_output_as_help_topic(self):
        topic_stdout = io.StringIO()
        dash_h_stdout = io.StringIO()
        topic_app = RouterCli(stdout=topic_stdout, stderr=io.StringIO())
        dash_h_app = RouterCli(stdout=dash_h_stdout, stderr=io.StringIO())

        topic_exit = topic_app.run(["help", "status"])
        dash_h_exit = dash_h_app.run(["help", "status", "--help"])

        self.assertEqual(topic_exit, 0)
        self.assertEqual(dash_h_exit, 0)
        self.assertEqual(dash_h_stdout.getvalue(), topic_stdout.getvalue())

    def test_status_help_describes_aggregate_default(self):
        exit_code = self.app.run(["help", "status"])

        self.assertEqual(exit_code, 0)
        output = self.stdout.getvalue()
        self.assertIn("Usage:", output)
        self.assertIn("No subcommand reads the aggregated status view", output)
        self.assertIn("agent-cli status basic", output)
        self.assertIn("agent-cli status cellular", output)

    def test_config_help_describes_root_only_set_behavior(self):
        exit_code = self.app.run(["help", "config"])

        self.assertEqual(exit_code, 0)
        output = self.stdout.getvalue()
        self.assertIn("`config get <key>` accepts a query key such as `system.hostname`", output)
        self.assertIn("`config set <root> <json_payload>` only accepts a root key such as `system`", output)
        self.assertIn("agent-cli config set system {\"hostname\":\"lab-a\"}", output)

    def test_log_help_describes_default_message_log(self):
        exit_code = self.app.run(["help", "log"])

        self.assertEqual(exit_code, 0)
        output = self.stdout.getvalue()
        self.assertIn("With no service, `log` reads the default `message` log.", output)
        self.assertIn("agent-cli log --line 200", output)
        self.assertIn("agent-cli log NetworkManager --line 100", output)

    def test_schema_help_describes_root_only_validation(self):
        exit_code = self.app.run(["help", "schema"])

        self.assertEqual(exit_code, 0)
        output = self.stdout.getvalue()
        self.assertIn("schema <root> --validation", output)
        self.assertIn("nested paths such as `system.hostname` are not supported", output)
        self.assertIn("agent-cli schema system --validation", output)

    def test_diag_help_describes_list_and_show(self):
        exit_code = self.app.run(["help", "diag"])

        self.assertEqual(exit_code, 0)
        output = self.stdout.getvalue()
        self.assertIn("agent-cli diag list", output)
        self.assertIn("agent-cli diag show <name>", output)

    def test_diag_sends_list_and_show_to_the_device(self):
        public_outcome = {"ok": True, "device_id": "lab-a", "command": "x", "data": {}, "stderr": None, "error": None}
        for argv in (["diag", "list"], ["diag", "show", "cellular-troubleshooting"]):
            with mock.patch.object(self.app, "_open_bridge", return_value=FakeBridge()):
                with mock.patch.object(self.app, "_execute_validated_via_session", return_value=public_outcome) as session_mock:
                    self.assertEqual(self.app.run(argv), 0, argv)
            self.assertEqual(session_mock.call_args[0][2]["command"], " ".join(argv))

    def test_diag_help_lists_the_notes_of_the_device(self):
        data = {"result": {"notes": [{"name": "wan-troubleshooting", "description": "WAN"}], "truncated": False}}
        self.assertEqual(self.app._format_dynamic_list("diag", data), "Available diag:\n  wan-troubleshooting: WAN\n")

    def test_diag_refuses_other_subcommands(self):
        for argv in (["diag"], ["diag", "list", "x"], ["diag", "show"], ["diag", "show", "a", "b"], ["diag", "run"]):
            with mock.patch.object(self.app, "_open_bridge", return_value=FakeBridge()):
                with mock.patch.object(self.app, "_execute_validated_via_session") as session_mock:
                    self.assertEqual(self.app.run(argv), 4, argv)
            session_mock.assert_not_called()

    def test_tool_help_lists_known_tools_and_examples(self):
        exit_code = self.app.run(["help", "tool"])

        self.assertEqual(exit_code, 0)
        output = self.stdout.getvalue()
        self.assertIn("Current known tools are `ping`, `traceroute`, `tcpdump`, `iperf`, and `speedtest`.", output)
        self.assertIn("agent-cli tool traceroute {\"action\":\"start\",\"host\":\"8.8.8.8\"}", output)
        self.assertIn(
            "agent-cli tool tcpdump {\"action\":\"start\",\"capture_mode\":\"show\",\"capture_time\":300,\"local_iface\":[{\"interface\":\"wan1\",\"expert_options\":\"\"}]}",
            output,
        )
        self.assertIn("agent-cli tool iperf {\"action\":\"start\",\"role\":\"client\",\"command\":\"198.51.100.10\",\"capture_time\":10}", output)
        self.assertIn("agent-cli tool speedtest {\"action\":\"output\",\"start_line\":0}", output)

    def test_upgrade_help_describes_url_and_file_modes(self):
        exit_code = self.app.run(["help", "upgrade"])

        self.assertEqual(exit_code, 0)
        output = self.stdout.getvalue()
        self.assertIn("`--url` forwards a device-side firmware download URL", output)
        self.assertIn("`--file` is the agent-cli special case", output)
        self.assertIn(r"agent-cli upgrade --file C:\firmware\fw.bin", output)

    def test_status_help_appends_dynamic_list_without_losing_static_help(self):
        fake_bridge = FakeBridge()
        public_outcome = {
            "ok": True,
            "device_id": "lab-a",
            "command": "status list",
            "data": {
                "result": {
                    "status_keys": [
                        {"key": "basic", "description": "System basic info"},
                        {"key": "cellular", "description": "Cellular interface status"},
                    ]
                }
            },
            "stderr": None,
            "error": None,
        }

        with mock.patch.object(self.app, "_open_bridge", return_value=fake_bridge):
            with mock.patch.object(self.app, "_execute_validated_via_session", return_value=public_outcome):
                exit_code = self.app.run(["help", "status"])

        self.assertEqual(exit_code, 0)
        output = self.stdout.getvalue()
        self.assertIn("No subcommand reads the aggregated status view", output)
        self.assertIn("Available status:", output)
        self.assertIn("basic: System basic info", output)
        self.assertIn("cellular: Cellular interface status", output)

    def test_status_command_uses_bridge_and_emits_public_outcome(self):
        fake_bridge = FakeBridge()
        public_outcome = {
            "ok": True,
            "device_id": "lab-a",
            "command": "status basic",
            "data": {"result": {"status": "ok"}},
            "stderr": None,
            "error": None,
        }

        with mock.patch.object(self.app, "_open_bridge", return_value=fake_bridge):
            with mock.patch.object(self.app, "_execute_validated_via_session", return_value=public_outcome) as session_mock:
                exit_code = self.app.run(["status", "basic"])

        self.assertEqual(exit_code, 0)
        self.assertEqual(fake_bridge.calls, [])
        self.assertTrue(fake_bridge.closed)
        validated = session_mock.call_args[0][2]
        self.assertEqual(validated["command"], "status basic")

        result = json.loads(self.stdout.getvalue())
        self.assertTrue(result["ok"])
        self.assertEqual(result["device_id"], "lab-a")
        self.assertEqual(result["data"]["result"]["status"], "ok")

    def test_execute_validated_via_session_reuses_manager_and_cleans_up_after_idle(self):
        validation_bridge = FakeBridge(config_path=os.path.join(self.temp_dir, "config.json"))
        options = mock.Mock(runtime_dir=self.temp_dir, takeover=False)
        validated = {
            "device_id": "lab-a",
            "command": "status basic",
        }
        manager_bridges = []
        manager_threads = []

        def fake_start(paths, session_request):
            del session_request
            manager_bridge = FakeBridge(config_path=os.path.join(self.temp_dir, "manager-config.json"))
            manager = _RouterCliSessionManager(
                self.app,
                manager_bridge,
                paths.state_file,
                idle_timeout_sec=1,
            )
            thread = threading.Thread(target=manager.serve, daemon=True)
            manager_bridges.append(manager_bridge)
            manager_threads.append(thread)
            thread.start()

        with mock.patch.object(self.app, "_start_session_manager", side_effect=fake_start):
            first = self.app._execute_validated_via_session(options, validation_bridge, validated)
            second = self.app._execute_validated_via_session(options, validation_bridge, validated)

        self.assertEqual(len(manager_bridges), 1)
        self.assertTrue(first["ok"])
        self.assertTrue(second["ok"])
        self.assertEqual(validation_bridge.calls, [])
        self.assertEqual(len(manager_bridges[0].calls), 2)

        paths = self.app._build_session_paths(
            self.temp_dir,
            validation_bridge._config,
            "lab-a",
        )
        deadline = time.time() + 3
        while time.time() < deadline and not manager_bridges[0].closed:
            time.sleep(0.05)

        manager_threads[0].join(timeout=1)
        self.assertTrue(manager_bridges[0].closed)
        self.assertFalse(os.path.exists(paths.state_file))

    def test_start_session_manager_resets_pyinstaller_environment(self):
        paths = self.app._build_session_paths(
            self.temp_dir,
            {"ssh_defaults": {}, "devices": {"lab-a": {}}},
            "lab-a",
        )

        with mock.patch.object(self.app, "_build_session_manager_command", return_value=["agent-cli.exe", "__sessiond"]):
            with mock.patch("cli.cli.subprocess.Popen") as popen_mock:
                with mock.patch.object(cli_module.sys, "frozen", True, create=True):
                    self.app._start_session_manager(paths, {"runtime_dir": self.temp_dir})

        popen_kwargs = popen_mock.call_args.kwargs
        self.assertEqual(popen_kwargs["env"]["PYINSTALLER_RESET_ENVIRONMENT"], "1")

    def test_start_session_manager_hides_console_window_on_windows(self):
        paths = self.app._build_session_paths(
            self.temp_dir,
            {"ssh_defaults": {}, "devices": {"lab-a": {}}},
            "lab-a",
        )
        fake_startupinfo = mock.Mock(dwFlags=0, wShowWindow=1)

        with mock.patch.object(self.app, "_build_session_manager_command", return_value=["agent-cli.exe", "__sessiond"]):
            with mock.patch("cli.cli.subprocess.Popen") as popen_mock:
                with mock.patch.object(cli_module.os, "name", "nt"):
                    with mock.patch.object(cli_module.subprocess, "CREATE_NEW_PROCESS_GROUP", 0x200, create=True):
                        with mock.patch.object(cli_module.subprocess, "CREATE_NO_WINDOW", 0x08000000, create=True):
                            with mock.patch.object(cli_module.subprocess, "STARTF_USESHOWWINDOW", 0x1, create=True):
                                with mock.patch.object(cli_module.subprocess, "SW_HIDE", 0, create=True):
                                    with mock.patch.object(cli_module.subprocess, "STARTUPINFO", return_value=fake_startupinfo, create=True):
                                        self.app._start_session_manager(paths, {"runtime_dir": self.temp_dir})

        popen_kwargs = popen_mock.call_args.kwargs
        self.assertNotIn("start_new_session", popen_kwargs)
        self.assertEqual(
            popen_kwargs["creationflags"],
            0x200 | 0x08000000,
        )
        self.assertIs(popen_kwargs["startupinfo"], fake_startupinfo)
        self.assertEqual(fake_startupinfo.dwFlags, 0x1)
        self.assertEqual(fake_startupinfo.wShowWindow, 0)

    def test_upgrade_file_uploads_then_triggers_remote_upgrade(self):
        fake_bridge = FakeBridge()
        fake_tunnel = FakeTunnel()
        firmware_path = os.path.join(self.temp_dir, "fw.bin")
        with open(firmware_path, "wb") as handle:
            handle.write(b"firmware")

        with mock.patch.object(self.app, "_open_bridge", return_value=fake_bridge):
            with mock.patch.object(
                self.app,
                "_execute_validated_via_session",
                side_effect=lambda options, bridge, validated: self.app._execute_validated_public_call(bridge, validated),
            ):
                with mock.patch.object(self.app, "_open_api_tunnel", return_value=fake_tunnel) as tunnel_mock:
                    with mock.patch.object(self.app, "_api_login", return_value="token-123") as login_mock:
                        with mock.patch.object(self.app, "_api_upload_firmware", return_value={"result": "ok"}) as upload_mock:
                            with mock.patch.object(self.app, "_api_trigger_upgrade", return_value={"result": "ok"}) as upgrade_mock:
                                exit_code = self.app.run(["upgrade", "--file", firmware_path])

        self.assertEqual(exit_code, 0)
        self.assertEqual(fake_bridge.bound_devices, ["lab-a"])
        self.assertEqual(fake_bridge.calls, [])
        self.assertTrue(fake_tunnel.entered)
        self.assertTrue(fake_tunnel.exited)

        tunnel_mock.assert_called_once_with(fake_bridge, "lab-a", DEFAULT_UPGRADE_TIMEOUT_SEC)
        login_mock.assert_called_once_with(fake_tunnel, "192.0.2.10", "adm", "secret", DEFAULT_UPGRADE_TIMEOUT_SEC)
        upload_mock.assert_called_once_with(
            fake_tunnel,
            "192.0.2.10",
            "token-123",
            firmware_path,
            DEFAULT_UPGRADE_TIMEOUT_SEC,
        )
        upgrade_mock.assert_called_once_with(fake_tunnel, "192.0.2.10", "token-123", DEFAULT_UPGRADE_TIMEOUT_SEC)

        result = json.loads(self.stdout.getvalue())
        self.assertTrue(result["ok"])
        self.assertEqual(result["command"], "upgrade --file {0}".format(firmware_path))
        self.assertEqual(result["data"]["result"], "ok")

    def test_upgrade_url_uses_upgrade_default_timeout(self):
        fake_bridge = FakeBridge()

        with mock.patch.object(self.app, "_open_bridge", return_value=fake_bridge):
            with mock.patch.object(
                self.app,
                "_execute_validated_via_session",
                side_effect=lambda options, bridge, validated: self.app._execute_validated_public_call(bridge, validated),
            ):
                exit_code = self.app.run(["upgrade", "--url", "https://example/fw.bin"])

        self.assertEqual(exit_code, 0)
        self.assertEqual(fake_bridge.calls[0]["command"], "upgrade --url https://example/fw.bin")
        self.assertEqual(fake_bridge.calls[0]["timeout_sec"], DEFAULT_UPGRADE_TIMEOUT_SEC)

    def test_upgrade_timeout_accepts_values_up_to_1800(self):
        fake_bridge = FakeBridge()

        with mock.patch.object(self.app, "_open_bridge", return_value=fake_bridge):
            with mock.patch.object(
                self.app,
                "_execute_validated_via_session",
                side_effect=lambda options, bridge, validated: self.app._execute_validated_public_call(bridge, validated),
            ):
                exit_code = self.app.run(["--timeout-sec", "1800", "upgrade", "--url", "https://example/fw.bin"])

        self.assertEqual(exit_code, 0)
        self.assertEqual(fake_bridge.calls[0]["timeout_sec"], 1800)

    def test_upgrade_timeout_rejects_values_above_1800(self):
        fake_bridge = FakeBridge()

        with mock.patch.object(self.app, "_open_bridge", return_value=fake_bridge):
            exit_code = self.app.run(["--timeout-sec", "1801", "upgrade", "--url", "https://example/fw.bin"])

        self.assertEqual(exit_code, 4)
        self.assertIn("timeout_sec must be an integer between 1 and 1800", self.stderr.getvalue())

    def test_upgrade_file_stops_when_login_fails(self):
        fake_bridge = FakeBridge()
        fake_tunnel = FakeTunnel()
        firmware_path = os.path.join(self.temp_dir, "fw.bin")
        with open(firmware_path, "wb") as handle:
            handle.write(b"firmware")

        with mock.patch.object(self.app, "_open_bridge", return_value=fake_bridge):
            with mock.patch.object(
                self.app,
                "_execute_validated_via_session",
                side_effect=lambda options, bridge, validated: self.app._execute_validated_public_call(bridge, validated),
            ):
                with mock.patch.object(self.app, "_open_api_tunnel", return_value=fake_tunnel):
                    with mock.patch.object(
                        self.app,
                        "_api_login",
                        side_effect=_HTTPAPIError("unauthorized", "http_login_failed", "bad password"),
                    ):
                        with mock.patch.object(self.app, "_api_upload_firmware") as upload_mock:
                            with mock.patch.object(self.app, "_api_trigger_upgrade") as upgrade_mock:
                                exit_code = self.app.run(["upgrade", "--file", firmware_path])

        self.assertEqual(exit_code, 1)
        upload_mock.assert_not_called()
        upgrade_mock.assert_not_called()
        result = json.loads(self.stdout.getvalue())
        self.assertFalse(result["ok"])
        self.assertEqual(result["error"]["kind"], "http_login_failed")

    def test_upgrade_file_uses_translated_local_path_when_original_path_is_missing(self):
        fake_bridge = FakeBridge()
        fake_tunnel = FakeTunnel()
        firmware_path = os.path.join(self.temp_dir, "fw.bin")
        with open(firmware_path, "wb") as handle:
            handle.write(b"firmware")

        with mock.patch.object(self.app, "_resolve_local_upgrade_path", return_value=("/missing/fw.bin", firmware_path)):
            with mock.patch.object(self.app, "_open_bridge", return_value=fake_bridge):
                with mock.patch.object(
                    self.app,
                    "_execute_validated_via_session",
                    side_effect=lambda options, bridge, validated: self.app._execute_validated_public_call(bridge, validated),
                ):
                    with mock.patch.object(self.app, "_open_api_tunnel", return_value=fake_tunnel):
                        with mock.patch.object(self.app, "_api_login", return_value="token-123"):
                            with mock.patch.object(self.app, "_api_upload_firmware", return_value={"result": "ok"}) as upload_mock:
                                with mock.patch.object(self.app, "_api_trigger_upgrade", return_value={"result": "ok"}):
                                    exit_code = self.app.run(["upgrade", "--file", "C:\\firmware\\fw.bin"])

        self.assertEqual(exit_code, 0)
        upload_mock.assert_called_once_with(
            fake_tunnel,
            "192.0.2.10",
            "token-123",
            firmware_path,
            DEFAULT_UPGRADE_TIMEOUT_SEC,
        )

    def test_api_upload_firmware_sets_expected_headers(self):
        firmware_path = os.path.join(self.temp_dir, "fw.bin")
        with open(firmware_path, "wb") as handle:
            handle.write(b"firmware")

        connection = FakeHTTPConnection()
        tunnel = FakeHTTPTunnel(connection)
        payload = self.app._api_upload_firmware(
            tunnel,
            "192.0.2.10",
            "token-123",
            firmware_path,
            DEFAULT_UPGRADE_TIMEOUT_SEC,
        )

        self.assertEqual(payload["result"], "ok")
        self.assertEqual(tunnel.opened_timeouts, [DEFAULT_UPGRADE_TIMEOUT_SEC])
        self.assertTrue(connection.endheaders_called)
        self.assertEqual(
            connection.putrequest_calls,
            [
                {
                    "method": "POST",
                    "path": "/api/v1/import/firmware",
                    "skip_host": True,
                    "skip_accept_encoding": True,
                }
            ],
        )
        headers = dict(connection.putheaders)
        self.assertEqual(headers["Host"], "192.0.2.10")
        self.assertEqual(headers["Remote-Addr"], LOCAL_API_REMOTE_ADDR)
        self.assertEqual(headers["Accept"], "*/*")
        self.assertEqual(headers["Authorization"], "Bearer token-123")
        self.assertEqual(headers["Connection"], "keep-alive")
        self.assertEqual(headers["Origin"], "https://192.0.2.10")
        self.assertEqual(headers["Referer"], "https://192.0.2.10/")
        self.assertEqual(headers["X-Requested-With"], "XMLHttpRequest")

    def test_http_json_request_adds_upgrade_api_headers(self):
        connection = FakeHTTPConnection()
        tunnel = FakeHTTPTunnel(connection)

        payload = self.app._http_json_request(
            tunnel,
            "POST",
            "/api/v1/user/login",
            {"Host": "192.0.2.10"},
            {"username": "adm", "password": "secret"},
            DEFAULT_UPGRADE_TIMEOUT_SEC,
        )

        self.assertEqual(payload["result"], "ok")
        self.assertEqual(tunnel.opened_timeouts, [DEFAULT_UPGRADE_TIMEOUT_SEC])
        request_call = connection.request_calls[0]
        self.assertEqual(request_call["method"], "POST")
        self.assertEqual(request_call["path"], "/api/v1/user/login")
        self.assertEqual(request_call["headers"]["Accept"], "*/*")
        self.assertEqual(request_call["headers"]["Connection"], "keep-alive")
        self.assertEqual(request_call["headers"]["Remote-Addr"], LOCAL_API_REMOTE_ADDR)
        self.assertEqual(request_call["headers"]["X-Requested-With"], "XMLHttpRequest")
        self.assertEqual(request_call["headers"]["Origin"], "https://192.0.2.10")
        self.assertEqual(request_call["headers"]["Referer"], "https://192.0.2.10/")

    def test_api_upload_firmware_promotes_early_http_error_response(self):
        firmware_path = os.path.join(self.temp_dir, "fw.bin")
        with open(firmware_path, "wb") as handle:
            handle.write(b"firmware")

        connection = FakeHTTPConnection(
            responses=[FakeHTTPResponse(400, {"error": "bad firmware"})],
            send_error_on_call=1,
        )
        tunnel = FakeHTTPTunnel(connection)

        with self.assertRaises(_HTTPAPIError) as ctx:
            self.app._api_upload_firmware(
                tunnel,
                "192.0.2.10",
                "token-123",
                firmware_path,
                DEFAULT_UPGRADE_TIMEOUT_SEC,
            )

        self.assertEqual(ctx.exception.kind, "http_upload_failed")
        self.assertEqual(ctx.exception.code, "internal")
        self.assertEqual(ctx.exception.message, "bad firmware")

    # ---- two-step write confirmation (device 428, exit code 5)

    def test_confirm_option_prefixes_the_device_command(self):
        fake_bridge = FakeBridge()
        public_outcome = {"ok": True, "device_id": "lab-a", "command": "x", "data": {}, "stderr": None, "error": None}

        with mock.patch.object(self.app, "_open_bridge", return_value=fake_bridge):
            with mock.patch.object(self.app, "_execute_validated_via_session", return_value=public_outcome) as session_mock:
                exit_code = self.app.run(
                    ["--confirm", "arc5Fx-SRII_69.fj", "config", "set", "system", '{"hostname":"x"}']
                )

        self.assertEqual(exit_code, 0)
        validated = session_mock.call_args[0][2]
        # the command stays as validated; the token travels apart and is put in front when sent
        self.assertEqual(validated["command"], 'config set system {"hostname":"x"}')
        self.assertEqual(validated["confirm_token"], "arc5Fx-SRII_69.fj")

        bridge = FakeBridge()
        CommandSurface(bridge)._execute_validated_call(validated)
        self.assertEqual(bridge.calls[0]["command"], 'config set system {"hostname":"x"}')
        self.assertEqual(bridge.calls[0]["confirm_token"], "arc5Fx-SRII_69.fj")

    def test_confirm_option_applies_to_reboot_and_upgrade_url(self):
        public_outcome = {"ok": True, "device_id": "lab-a", "command": "x", "data": {}, "stderr": None, "error": None}
        for argv, expected in (
            (["--confirm", "tok", "reboot"], "reboot"),
            (["--confirm", "tok", "upgrade", "--url", "https://example.com/fw.bin"],
             "upgrade --url https://example.com/fw.bin"),
        ):
            with mock.patch.object(self.app, "_open_bridge", return_value=FakeBridge()):
                with mock.patch.object(self.app, "_execute_validated_via_session", return_value=public_outcome) as session_mock:
                    self.assertEqual(self.app.run(argv), 0)
            bridge = FakeBridge()
            CommandSurface(bridge)._execute_validated_call(session_mock.call_args[0][2])
            self.assertEqual(bridge.calls[0]["command"], expected)
            self.assertEqual(bridge.calls[0]["confirm_token"], "tok")

    def test_without_confirm_option_the_command_is_unchanged(self):
        public_outcome = {"ok": True, "device_id": "lab-a", "command": "x", "data": {}, "stderr": None, "error": None}
        with mock.patch.object(self.app, "_open_bridge", return_value=FakeBridge()):
            with mock.patch.object(self.app, "_execute_validated_via_session", return_value=public_outcome) as session_mock:
                self.app.run(["config", "set", "system", '{"hostname":"x"}'])
        validated = session_mock.call_args[0][2]
        self.assertNotIn("confirm_token", validated)
        bridge = FakeBridge()
        CommandSurface(bridge)._execute_validated_call(validated)
        self.assertEqual(bridge.calls[0]["command"], 'config set system {"hostname":"x"}')

    def test_confirm_option_rejects_a_token_that_would_change_the_command(self):
        for token in ("a b", "tok;reboot", "tok\nreboot", "", "x" * 33, "t\u00f6k"):
            fake_bridge = FakeBridge()
            with mock.patch.object(self.app, "_open_bridge", return_value=fake_bridge):
                with mock.patch.object(self.app, "_execute_validated_via_session") as session_mock:
                    exit_code = self.app.run(["--confirm", token, "reboot"])
            self.assertEqual(exit_code, 4, token)
            session_mock.assert_not_called()

    def test_confirm_option_is_refused_for_upgrade_file(self):
        with mock.patch.object(self.app, "_open_bridge", return_value=FakeBridge()):
            with mock.patch.object(self.app, "_execute_validated_via_session") as session_mock:
                exit_code = self.app.run(["--confirm", "tok", "upgrade", "--file", "fw.bin"])
        self.assertEqual(exit_code, 4)
        session_mock.assert_not_called()
        self.assertIn("upgrade --file", self.stderr.getvalue())

    def test_confirm_option_is_refused_for_auth_with_the_shared_message(self):
        with mock.patch.object(self.app, "_run_auth") as auth_mock:
            self.assertEqual(self.app.run(["--confirm", "tok", "auth"]), 4)
        auth_mock.assert_not_called()
        self.assertIn("--confirm only applies to", self.stderr.getvalue())

    def test_confirmation_required_keeps_details_and_exits_5(self):
        details = {
            "status": 428,
            "roots": ["system"],
            "consequence": "These roots carry the network ...",
            "confirm": {"token": "arc5FxFSRII69fjztBxd6ZrXcdOTnrPo", "expires_in": 300},
            "next": "... with --confirm arc5FxFSRII69fjztBxd6ZrXcdOTnrPo in front of it ...",
        }
        public_outcome = {
            "ok": False,
            "device_id": "lab-a",
            "command": 'config set system {"hostname":"x"}',
            "data": None,
            "stderr": None,
            "error": {"code": "5", "kind": "device_cli_error", "message": "Confirmation Required", "details": details},
        }
        with mock.patch.object(self.app, "_open_bridge", return_value=FakeBridge()):
            with mock.patch.object(self.app, "_execute_validated_via_session", return_value=public_outcome):
                exit_code = self.app.run(["config", "set", "system", '{"hostname":"x"}'])

        self.assertEqual(exit_code, 5)
        result = json.loads(self.stdout.getvalue())
        self.assertEqual(result["error"]["details"]["confirm"]["token"], "arc5FxFSRII69fjztBxd6ZrXcdOTnrPo")

    def test_public_outcome_keeps_device_error_details(self):
        bridge_error = {
            "kind": "device_cli_error",
            "code": "5",
            "message": "Confirmation Required",
            "details": {"confirm": {"token": "tok", "expires_in": 300}, "next": "n", "consequence": "c"},
        }
        public = CommandSurface(FakeBridge())._public_outcome(
            {"ok": False, "device_id": "lab-a", "command": "reboot", "response": None, "stderr": None, "error": bridge_error}
        )
        self.assertEqual(public["error"]["details"], bridge_error["details"])

    def test_bridge_decode_keeps_every_device_error_field(self):
        decode = cli_module.SSHBridge._decode_cli_error
        bridge = cli_module.SSHBridge.__new__(cli_module.SSHBridge)
        decoded = decode(bridge, {
            "ok": False,
            "error": {
                "code": "5",
                "message": "Confirmation Required",
                "status": 428,
                "roots": ["system"],
                "consequence": "c",
                "confirm": {"token": "tok", "expires_in": 300},
                "next": "n",
            },
        })
        self.assertEqual(decoded["code"], "5")
        self.assertEqual(decoded["message"], "Confirmation Required")
        self.assertEqual(decoded["details"]["confirm"], {"token": "tok", "expires_in": 300})
        self.assertEqual(decoded["details"]["next"], "n")
        self.assertEqual(decoded["details"]["roots"], ["system"])
        # code says it already; neither is repeated
        self.assertNotIn("status", decoded["details"])
        self.assertNotIn("code", decoded["details"])

        # what the device sends for an ordinary error keeps the shape it had
        plain = decode(bridge, {"ok": False, "error": {"code": "4", "message": "Invalid Parameter", "field": "hostname", "status": 400}})
        self.assertNotIn("details", plain)
        self.assertEqual(plain["field"], "hostname")

        bare = decode(bridge, {"ok": False, "error": {"code": "4", "message": "Invalid Parameter"}})
        self.assertNotIn("details", bare)

    def test_confirm_token_of_the_device_length_is_accepted(self):
        public_outcome = {"ok": True, "device_id": "lab-a", "command": "x", "data": {}, "stderr": None, "error": None}
        with mock.patch.object(self.app, "_open_bridge", return_value=FakeBridge()):
            with mock.patch.object(self.app, "_execute_validated_via_session", return_value=public_outcome) as session_mock:
                self.assertEqual(self.app.run(["--confirm", "a" * 32, "reboot"]), 0)
        self.assertEqual(session_mock.call_args[0][2]["confirm_token"], "a" * 32)

    def test_exit_status_5_without_a_json_error_still_exits_5(self):
        bridge = cli_module.SSHBridge.__new__(cli_module.SSHBridge)
        self.assertEqual(bridge._error_code_from_exit_code(5), "5")
        self.assertEqual(self.app._exit_code_from_error_code("5"), 5)

    def test_confirm_option_is_refused_for_read_only_commands(self):
        for argv in (["status", "basic"], ["log"], ["schema", "list"], ["diag", "list"]):
            with mock.patch.object(self.app, "_open_bridge", return_value=FakeBridge()):
                with mock.patch.object(self.app, "_execute_validated_via_session") as session_mock:
                    self.assertEqual(self.app.run(["--confirm", "tok"] + argv), 4, argv)
            session_mock.assert_not_called()

    def test_confirmed_call_hands_the_token_to_the_bridge(self):
        bridge = FakeBridge()
        CommandSurface(bridge)._execute_validated_call(
            {"device_id": "lab-a", "command": "reboot", "confirm_token": "tok"}
        )
        self.assertEqual(bridge.calls[0]["command"], "reboot")
        self.assertEqual(bridge.calls[0]["confirm_token"], "tok")

    def test_confirm_written_after_the_command_is_refused_locally(self):
        for argv in (["config", "set", "system", "{}", "--confirm", "tok"], ["tool", "list", "--confirm=tok"]):
            with mock.patch.object(self.app, "_open_bridge", return_value=FakeBridge()):
                with mock.patch.object(self.app, "_execute_validated_via_session") as session_mock:
                    self.assertEqual(self.app.run(argv), 4, argv)
            session_mock.assert_not_called()
            self.assertIn("--confirm goes before the command", self.stderr.getvalue())

    def _session_state(self):
        return {"host": "127.0.0.1", "port": 1, "token": "t"}

    def test_session_failure_before_sending_is_retryable(self):
        with mock.patch.object(cli_module.socket, "create_connection", side_effect=OSError("refused")):
            with self.assertRaises(cli_module._SessionUnavailableError) as ctx:
                cli_module._request_session_manager(self._session_state(), {"action": "execute"}, 5)
        self.assertNotIsInstance(ctx.exception, cli_module._SessionOutcomeUnknownError)

    def test_confirm_usage_errors_come_before_any_config_or_device_work(self):
        for argv, text in (
            (["--confirm", "tok", "status", "basic"], "--confirm only applies to"),
            (["config", "get", "system", "--confirm", "tok"], "--confirm goes before the command"),
        ):
            with mock.patch.object(self.app, "_open_bridge", side_effect=AssertionError("opened")) as open_mock:
                self.assertEqual(self.app.run(argv), 4, argv)
            open_mock.assert_not_called()
            self.assertIn(text, self.stderr.getvalue())

    def test_config_abbreviations_still_mean_config(self):
        for flag in ("--c", "--co", "--con", "--conf", "--confi", "--config"):
            options = cli_module.parse_args([flag, "/tmp/x.json", "status"])
            self.assertEqual(options.config, "/tmp/x.json", flag)
            self.assertIsNone(options.confirm, flag)
        self.assertEqual(cli_module.parse_args(["--confir", "tok", "reboot"]).confirm, "tok")

    def test_a_payload_piece_is_not_taken_for_a_confirm_option(self):
        public_outcome = {"ok": True, "device_id": "lab-a", "command": "x", "data": {}, "stderr": None, "error": None}
        with mock.patch.object(self.app, "_open_bridge", return_value=FakeBridge()):
            with mock.patch.object(self.app, "_execute_validated_via_session", return_value=public_outcome) as session_mock:
                # what a Windows shell can leave of {"description": "--confirm=x"}
                self.app.run(["config", "set", "system", '{description:', "--confirm=x}"])
        session_mock.assert_called_once()

    def test_session_failure_after_sending_is_outcome_unknown(self):
        connection = mock.Mock()
        connection.recv.side_effect = cli_module.socket.timeout()
        with mock.patch.object(cli_module.socket, "create_connection", return_value=connection):
            with self.assertRaises(cli_module._SessionOutcomeUnknownError):
                cli_module._request_session_manager(self._session_state(), {"action": "execute"}, 5)
        connection.sendall.assert_called_once()

    def test_token_travels_to_the_session_manager_in_front_of_the_command(self):
        validated = {"device_id": "lab-a", "command": 'config set system {"hostname":"x"}', "confirm_token": "tok"}
        wire = cli_module._validated_for_session_manager(validated)
        self.assertEqual(wire["command"], '--confirm tok config set system {"hostname":"x"}')
        self.assertNotIn("confirm_token", wire)
        self.assertEqual(cli_module._validated_from_session_request(wire), validated)
        plain = {"device_id": "lab-a", "command": "status"}
        self.assertIs(cli_module._validated_for_session_manager(plain), plain)
        self.assertIs(cli_module._validated_from_session_request(plain), plain)

    def test_an_older_session_manager_still_sends_the_confirmation(self):
        # an older manager hands the command it got to the bridge as it is
        wire = cli_module._validated_for_session_manager({"device_id": "lab-a", "command": "reboot", "confirm_token": "tok"})
        bridge = FakeBridge()
        CommandSurface(bridge)._execute_validated_call(wire)
        self.assertEqual(bridge.calls[0]["command"], "--confirm tok reboot")

    def test_session_manager_splits_the_token_off_again(self):
        manager = cli_module._RouterCliSessionManager(self.app, FakeBridge(), os.path.join(self.temp_dir, "s.json"), 5)
        wire = cli_module._validated_for_session_manager({"device_id": "lab-a", "command": "reboot", "confirm_token": "tok"})
        server, client = cli_module.socket.socketpair()
        with server, client:
            client.sendall((json.dumps({"token": "t", "action": "execute", "validated": wire}) + "\n").encode("utf-8"))
            with mock.patch.object(self.app, "_execute_validated_public_call", return_value={"ok": True}) as run_mock:
                manager._handle_connection(server, "t")
        local = run_mock.call_args[0][1]
        self.assertEqual(local["command"], "reboot")
        self.assertEqual(local["confirm_token"], "tok")

    def test_confirmed_command_over_the_wire_is_not_sent_twice(self):
        paths = mock.Mock()
        wire = cli_module._validated_for_session_manager({"device_id": "lab-a", "command": "reboot", "confirm_token": "tok"})
        with mock.patch.object(cli_module, "_load_session_state", return_value=self._session_state()):
            with mock.patch.object(cli_module, "_request_session_manager",
                                   side_effect=cli_module._SessionOutcomeUnknownError("reset")):
                with self.assertRaises(cli_module._SessionManagerError) as ctx:
                    self.app._request_existing_session(paths, {"action": "execute", "validated": wire}, 5)
        self.assertEqual(ctx.exception.kind, "session_outcome_unknown")

    def test_unconfirmed_command_keeps_the_old_retry_behaviour(self):
        paths = mock.Mock()
        payload = {"action": "execute", "validated": {"device_id": "lab-a", "command": "status"}}
        with mock.patch.object(cli_module, "_load_session_state", return_value=self._session_state()):
            with mock.patch.object(
                cli_module, "_request_session_manager", side_effect=cli_module._SessionOutcomeUnknownError("reset")
            ):
                with self.assertRaises(cli_module._SessionUnavailableError):
                    self.app._request_existing_session(paths, payload, 5)

    def test_outcome_unknown_for_a_confirmed_command_reaches_the_user(self):
        options = mock.Mock(runtime_dir=self.temp_dir, takeover=False)
        bridge = FakeBridge(config_path=os.path.join(self.temp_dir, "config.json"))
        validated = {"device_id": "lab-a", "command": "reboot", "confirm_token": "tok"}
        with mock.patch.object(
            self.app, "_request_existing_session",
            side_effect=cli_module._SessionManagerError("lost", kind="session_outcome_unknown"),
        ) as request_mock:
            with mock.patch.object(self.app, "_start_session_manager") as start_mock:
                outcome = self.app._execute_validated_via_session(options, bridge, validated)
        self.assertEqual(outcome["error"]["kind"], "session_outcome_unknown")
        self.assertEqual(request_mock.call_count, 1)
        start_mock.assert_not_called()

    def test_a_confirm_word_in_a_command_that_never_needs_it_goes_through(self):
        public_outcome = {"ok": True, "device_id": "lab-a", "command": "x", "data": {}, "stderr": None, "error": None}
        with mock.patch.object(self.app, "_open_bridge", return_value=FakeBridge()):
            with mock.patch.object(self.app, "_execute_validated_via_session", return_value=public_outcome) as session_mock:
                self.assertEqual(self.app.run(["log", "message", "--confirm"]), 0)
        self.assertEqual(session_mock.call_args[0][2]["command"], "log message --confirm")

    def test_a_malformed_answer_to_a_confirmed_command_is_not_resent(self):
        paths = mock.Mock()
        wire = cli_module._validated_for_session_manager({"device_id": "lab-a", "command": "reboot", "confirm_token": "tok"})
        for failure in (cli_module._SessionProtocolError("no ok flag"), {"ok": True, "outcome": "not a dict"}):
            kwargs = {"side_effect": failure} if isinstance(failure, Exception) else {"return_value": failure}
            with mock.patch.object(cli_module, "_load_session_state", return_value=self._session_state()):
                with mock.patch.object(cli_module, "_request_session_manager", **kwargs):
                    with self.assertRaises(cli_module._SessionManagerError) as ctx:
                        self.app._request_existing_session(paths, {"action": "execute", "validated": wire}, 5)
            self.assertEqual(ctx.exception.kind, "session_outcome_unknown")

    def test_a_malformed_answer_to_an_unconfirmed_command_keeps_the_old_behaviour(self):
        paths = mock.Mock()
        with mock.patch.object(cli_module, "_load_session_state", return_value=self._session_state()):
            with mock.patch.object(cli_module, "_request_session_manager", return_value={"ok": True, "outcome": "x"}):
                with self.assertRaises(cli_module._SessionProtocolError):
                    self.app._request_existing_session(paths, {"action": "execute", "validated": {"command": "status"}}, 5)

    def test_an_empty_misplaced_confirm_is_caught(self):
        with mock.patch.object(self.app, "_open_bridge", side_effect=AssertionError("opened")):
            self.assertEqual(self.app.run(["config", "set", "system", "{}", "--confirm="]), 4)
        self.assertIn("--confirm goes before the command", self.stderr.getvalue())

    def test_a_failed_send_of_a_confirmed_command_is_not_resent(self):
        connection = mock.Mock()
        connection.sendall.side_effect = cli_module.socket.timeout()
        with mock.patch.object(cli_module.socket, "create_connection", return_value=connection):
            with self.assertRaises(cli_module._SessionOutcomeUnknownError):
                cli_module._request_session_manager(self._session_state(), {"action": "execute"}, 5)

    def test_device_next_tells_to_keep_the_global_options(self):
        outcome = {"ok": False, "device_id": "lab-a", "command": "reboot", "data": None, "stderr": None,
                   "error": {"code": "5", "message": "Confirmation Required",
                             "details": {"next": "Run it again with --confirm tok in front of it.", "confirm": {"token": "tok"}}}}
        with mock.patch.object(self.app, "_open_bridge", return_value=FakeBridge()):
            with mock.patch.object(self.app, "_execute_validated_via_session", return_value=outcome):
                self.assertEqual(self.app.run(["--device-id", "lab-a", "reboot"]), 5)
        nxt = json.loads(self.stdout.getvalue())["error"]["details"]["next"]
        self.assertTrue(nxt.startswith("Run it again with --confirm tok in front of it."))
        self.assertIn("--device-id", nxt)
        plain = {"ok": True, "data": {}}
        self.assertIs(cli_module._for_cli_confirmation(plain), plain)
        no_token = {"ok": False, "error": {"code": "5", "details": {
            "next": "Run the same command again without --confirm, so that the file is uploaded again.",
            "confirm": {"staged": True, "token_refused": True}}}}
        nxt = cli_module._for_cli_confirmation(no_token)["error"]["details"]["next"]
        self.assertIn("without any --confirm and with every other option kept", nxt)
        self.assertNotIn("with --confirm <token>", nxt)

    def test_general_help_describes_confirmation(self):
        self.app.run(["help"])
        text = self.stdout.getvalue()
        self.assertIn("--confirm <token>", text)
        self.assertIn("5 confirmation required", text)
        self.assertIn("Confirm a config/tool/reboot/upgrade command", text)

    def test_windows_drive_path_helpers_handle_windows_style_paths(self):
        self.assertEqual(
            _windows_drive_path_to_posix_mount("C:\\firmware\\fw.bin"),
            "/mnt/c/firmware/fw.bin",
        )
        self.assertEqual(_upload_filename("C:\\firmware\\fw.bin"), "fw.bin")


if __name__ == "__main__":
    unittest.main()
