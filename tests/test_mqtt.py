"""Host input checks and deterministic fault injection for the target runtime."""
from collections import deque
import contextlib
import io
import os
from pathlib import Path
import runpy
import signal
import socket
import subprocess
import sys
import tempfile
import time
import unittest
from unittest.mock import Mock, call, patch

from classe100x.firmware import FirmwareError
from test_mqtt_runtime import bridge, exact, Server, ACK, PRESS, RELEASE

ROOT = Path(__file__).resolve().parent.parent
configuration = runpy.run_path(str(ROOT / "payloads/mqtt/common.py"))["configuration"]


class InputsTests(unittest.TestCase):
    def test_cli_requires_private_inputs_before_download_or_build(self):
        from classe100x.__main__ import main
        old_umask = os.umask(0o077)
        self.addCleanup(os.umask, old_umask)
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "inputs.json"
            path.write_text('{"mqtt":{"password":"private-secret"}}')
            path.chmod(0o644)
            with patch.object(sys, "argv", ["c100x", "build-fw", "--stock", "c100x-1.5.8",
                                           "--inputs", str(path), "--output", str(path.parent / "output.fwz")]), \
                    patch("classe100x.download.fetch_stock") as fetch, patch("classe100x.builder.build") as build, \
                    patch("os.geteuid", return_value=501), contextlib.redirect_stderr(io.StringIO()) as errors:
                self.assertEqual(main(), 1)
                fetch.assert_not_called()
                build.assert_not_called()
            self.assertIn("private permissions", errors.getvalue())
            self.assertNotIn("private-secret", errors.getvalue())

    def test_credentials_roundtrip_without_interpolation_or_evaluation(self):
        values = dict(transport="plain", host="192.0.2.1", username=" user%#; ", password="$(no); ü#% ")
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "config.ini"
            path.write_bytes(configuration(values))
            decoded = bridge.configuration(str(path))
        self.assertEqual(decoded["username"], values["username"].encode())
        self.assertEqual(decoded["password"], values["password"].encode())
        self.assertEqual(decoded["prefix"], b"Bticino")

    def test_invalid_inputs_are_rejected_without_disclosure(self):
        valid = dict(transport="plain", host="192.0.2.1", username="fixture", password="private-secret")
        for name, value in (("host", "secret-host"), ("host", 1), ("host", "::1"),
                            ("port", True), ("port", 0), ("port", 65536),
                            ("prefix", "a/#"), ("prefix", "/a"), ("prefix", "a" * 129),
                            ("password", "secret\nvalue"), ("username", ""),
                            ("password", "x" * 513), ("transport", "tls"), ("unexpected", "secret")):
            with self.subTest(name=name, value=value), self.assertRaises(FirmwareError) as error:
                configuration(dict(valid, **{name: value}))
            self.assertNotIn("secret", str(error.exception))

    def test_video_target_is_optional_and_roundtrips_to_stream_request(self):
        base = dict(transport="plain", host="192.0.2.1", username="fixture", password="fixture")
        plain = configuration(base)
        self.assertNotIn(b"video", plain)
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "config.ini"
            path.write_bytes(plain)
            self.assertIsNone(bridge.configuration(str(path))["video"])
            path.write_bytes(configuration(dict(base, video_host="192.0.2.10", video_port=5602)))
            self.assertEqual(bridge.configuration(str(path))["video"], b"*7*300#192#0#2#10#5602#1*##")

    def test_invalid_video_inputs_are_rejected(self):
        valid = dict(transport="plain", host="192.0.2.1", username="fixture", password="fixture",
                     video_host="192.0.2.10", video_port=5602)
        for changes in (dict(video_host="127.0.0.1"), dict(video_host="224.0.0.1"),
                        dict(video_host="255.255.255.255"), dict(video_host="0.0.0.0"),
                        dict(video_host="ha.local"), dict(video_host=1), dict(video_port=80),
                        dict(video_port=65536), dict(video_port="5602"), dict(video_port=True),
                        dict(video_quality="high")):
            with self.subTest(changes=changes), self.assertRaises(FirmwareError):
                configuration(dict(valid, **changes))
        for missing in ("video_host", "video_port"):
            values = dict(valid)
            del values[missing]
            with self.subTest(missing=missing), self.assertRaisesRegex(FirmwareError, "requires video_host and video_port"):
                configuration(values)

    def test_transport_error_names_no_payload_version(self):
        with self.assertRaisesRegex(FirmwareError, "^MQTT requires explicit transport: plain$"):
            configuration(dict(transport="tls"))

    def test_stored_video_boundaries_are_accepted(self):
        base = configuration(dict(transport="plain", host="192.0.2.1",
                                  username="user", password="secret"))
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "config"
            for host, port, frame in ((b"10.0.0.255", b"1024", b"*7*300#10#0#0#255#1024#1*##"),
                                      (b"192.0.2.10", b"65535", b"*7*300#192#0#2#10#65535#1*##")):
                path.write_bytes(base + b"video_host=" + host + b"\nvideo_port=" + port + b"\n")
                with self.subTest(host=host, port=port):
                    self.assertEqual(bridge.configuration(str(path))["video"], frame)

    def test_invalid_stored_video_configuration_is_a_bridge_error(self):
        base = configuration(dict(transport="plain", host="192.0.2.1",
                                  username="user", password="secret"))
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "config"
            for video in (b"video_host=192.0.2.10\n", b"video_port=5602\n",
                          b"video_host=192.0.2.10\nvideo_port=abc\n",
                          b"video_host=192.0.2.10\nvideo_port=\n",
                          b"video_host=ha.local\nvideo_port=5602\n",
                          b"video_host=\nvideo_port=5602\n",
                          b"video_host=....\nvideo_port=5602\n",
                          b"video_host=1.2.3\nvideo_port=5602\n",
                          b"video_host=1.2.3.4.5\nvideo_port=5602\n",
                          b"video_host=192#0#2#10\nvideo_port=5602\n",
                          b"video_host=256.0.2.10\nvideo_port=5602\n",
                          b"video_host=192.0.2.010\nvideo_port=5602\n",
                          b"video_host=192.0.2.10\nvideo_port=-1\n",
                          b"video_host=192.0.2.10\nvideo_port=1023\n",
                          b"video_host=192.0.2.10\nvideo_port=65536\n"):
                path.write_bytes(base + video)
                with self.subTest(video=video), self.assertRaisesRegex(
                        bridge.BridgeError, "^invalid video configuration$"):
                    bridge.configuration(str(path))


class LifecycleTests(unittest.TestCase):
    def tearDown(self):
        bridge.STOP = False

    def generation(self, commands):
        mqtt = Mock(subscribed=True, commands=deque(commands))
        mqtt.step.side_effect = [None, bridge.BridgeError("connection lost")]
        return mqtt

    def test_expired_commands_discarded_and_remaining_queue_cleared_on_failure(self):
        mqtt = self.generation([(0, PRESS), (10, RELEASE)])
        with patch.object(bridge, "clock", return_value=10), patch.object(bridge, "open_monitor"), \
                patch.object(bridge.select, "select", return_value=([], [], [])), patch.object(bridge, "Command") as command:
            with self.assertRaisesRegex(bridge.BridgeError, "connection lost"):
                bridge.generation(mqtt, Mock(), b"started")
        command.assert_not_called()
        self.assertFalse(mqtt.commands)
        self.assertFalse(mqtt.accepting)

    def test_uncertain_command_is_not_retried_and_discards_pending_commands(self):
        mqtt = self.generation([(10, PRESS), (10, RELEASE)])
        command = Mock()
        command.step.side_effect = bridge.BridgeError("uncertain")
        with patch.object(bridge, "clock", return_value=10), patch.object(bridge, "open_monitor"), \
                patch.object(bridge.select, "select", return_value=([], [], [])), \
                patch.object(bridge, "Command", return_value=command) as factory:
            with self.assertRaisesRegex(bridge.BridgeError, "uncertain"):
                bridge.generation(mqtt, Mock(), b"started")
        factory.assert_called_once_with(PRESS)
        command.close.assert_called_once()
        self.assertFalse(mqtt.commands)

    def test_monitor_loss_prevents_queued_command(self):
        mqtt = self.generation([(10, PRESS)])
        monitor = Mock()
        monitor.recv.return_value = b""
        with patch.object(bridge, "open_monitor", return_value=monitor), \
                patch.object(bridge.select, "select", return_value=([monitor], [], [])), \
                patch.object(bridge, "Command") as command:
            with self.assertRaisesRegex(bridge.BridgeError, "monitor disconnected"):
                bridge.generation(mqtt, Mock(), b"started")
        command.assert_not_called()
        monitor.close.assert_called_once()

    def test_repeated_video_start_within_cooldown_requests_one_copy(self):
        # Real loopback sockets for the monitor and bt_av_media control port.
        video = b"*7*300#192#0#2#10#5602#1*##"
        received = []

        def monitor(server):
            stream = server.accept()
            stream.sendall(ACK)
            self.assertEqual(exact(stream, 7), b"*99*1##")
            stream.sendall(ACK + bridge.VIDEO_STARTED)
            stream.sendall(bridge.VIDEO_STARTED)  # repeated within the interval: ignored
            time.sleep(0.5)
            stream.shutdown(socket.SHUT_RDWR)

        def av_media(server):
            stream = server.accept()
            received.append(exact(stream, len(video)))
            stream.sendall(ACK)
            self.assertEqual(stream.recv(1), b"")

        monitor_server, av_server = Server(monitor), Server(av_media)
        self.addCleanup(monitor_server.close)
        self.addCleanup(av_server.close)
        mqtt = Mock(subscribed=True, commands=deque())
        with patch.object(bridge, "MONITOR", monitor_server.address), \
                patch.object(bridge, "AV_MEDIA", av_server.address):
            with self.assertRaisesRegex(bridge.BridgeError, "monitor disconnected"):
                bridge.generation(mqtt, Mock(), b"started", video)
        self.assertEqual(received, [video])
        self.assertIn(call("video", b"requested"), mqtt.publish.call_args_list)
        self.assertEqual(monitor_server.errors + av_server.errors, [])

    def test_failed_video_request_is_reported_without_ending_generation(self):
        monitor = Mock()
        monitor.recv.return_value = bridge.VIDEO_STARTED
        video = b"*7*300#192#0#2#10#5602#1*##"
        rejected = Mock()
        rejected.step.side_effect = bridge.BridgeError("local command not acknowledged")
        for exchange in (OSError("refused"), rejected):
            mqtt = self.generation([(10, PRESS)])
            door = Mock()
            door.step.return_value = True
            with self.subTest(exchange=exchange), patch.object(bridge, "clock", return_value=10), \
                    patch.object(bridge, "open_monitor", return_value=monitor), \
                    patch.object(bridge.select, "select", return_value=([monitor], [], [])), \
                    patch.object(bridge, "Command", side_effect=[exchange, door]) as command:
                with self.assertRaisesRegex(bridge.BridgeError, "connection lost"):
                    bridge.generation(mqtt, Mock(), b"started", video)
                self.assertEqual(command.call_args_list, [call(video, bridge.AV_MEDIA), call(PRESS)])
                mqtt.publish.assert_any_call("video", b"failed")
                door.step.assert_called_once_with()
                door.close.assert_called_once_with()
        rejected.close.assert_called_once_with()

    def test_without_video_target_call_video_is_only_forwarded(self):
        monitor = Mock()
        monitor.recv.return_value = bridge.VIDEO_STARTED
        mqtt = self.generation([])
        with patch.object(bridge, "open_monitor", return_value=monitor), \
                patch.object(bridge.select, "select", return_value=([monitor], [], [])), \
                patch.object(bridge, "Command") as command:
            with self.assertRaisesRegex(bridge.BridgeError, "connection lost"):
                bridge.generation(mqtt, Mock(), b"started")
        command.assert_not_called()
        mqtt.publish.assert_any_call("tx", bridge.VIDEO_STARTED)

    def test_command_partial_write_timeout_never_resends_prefix(self):
        stream = Mock()
        stream.connect_ex.return_value = 0
        stream.getsockopt.return_value = 0
        stream.send.side_effect = [3, len(PRESS) - 3]
        with patch.object(bridge.socket, "socket", return_value=stream), \
                patch.object(bridge, "clock", return_value=0) as clock, \
                patch.object(bridge.select, "select", return_value=([], [stream], [])):
            command = bridge.Command(PRESS)
            self.assertFalse(command.step())
            self.assertFalse(command.step())
            self.assertEqual([c.args[0] for c in stream.send.call_args_list], [PRESS, PRESS[3:]])
            clock.return_value = 3
            with self.assertRaisesRegex(bridge.BridgeError, "uncertain"):
                command.step()
            command.close()
        self.assertEqual(stream.send.call_count, 2)

    def test_retry_delays_and_generation_destruction(self):
        library = Mock()
        library.mosquitto_lib_init.return_value = 0
        delays = []

        def pause(delay):
            delays.append(delay)
            if len(delays) == 7:
                bridge.STOP = True

        with patch.object(bridge.C, "CDLL", return_value=library), \
                patch.object(bridge, "MQTT") as mqtt, patch.object(bridge, "pause", side_effect=pause), \
                patch.object(bridge, "generation", side_effect=bridge.BridgeError("lost")):
            bridge.worker({}, Mock())
        self.assertEqual(delays, [1, 2, 4, 8, 16, 30, 30])
        self.assertEqual(mqtt.return_value.close.call_count, 7)

    def test_publication_backlog_is_bounded_before_calling_native_library(self):
        mqtt = bridge.MQTT.__new__(bridge.MQTT)
        mqtt.pending = {i: 0 for i in range(64)}
        with self.assertRaisesRegex(bridge.BridgeError, "backlog"):
            mqtt.publish("tx", PRESS)

    def test_process_supervision_restarts_worker_and_releases_single_instance_lock(self):
        # Actual fork, signal and flock; worker is a local fixture with no network.
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            (root / "config").write_bytes(configuration(dict(transport="plain", host="192.0.2.1",
                                                             username="fixture", password="fixture")))
            runner = root / "runner.py"
            runner.write_text("import sys, os, time\n"
                              f"sys.path.insert(0, {str(ROOT / 'payloads/mqtt/files')!r})\n"
                              "import bridge\n"
                              f"bridge.STATE={str(root / 'state')!r}\nbridge.CONFIG={str(root / 'config')!r}\n"
                              "def worker(config, log):\n"
                              f"    with open({str(root / 'workers')!r}, 'a') as f: f.write(str(os.getpid())+'\\n')\n"
                              "    while bridge.running(): time.sleep(.02)\n"
                              "bridge.worker=worker\nbridge.main('start')\n")
            process = subprocess.Popen([sys.executable, str(runner)], stderr=subprocess.PIPE)
            try:
                def workers(count):
                    deadline = time.monotonic() + 5
                    while time.monotonic() < deadline:
                        if (root / "workers").exists():
                            pids = (root / "workers").read_text().splitlines()
                            if len(pids) >= count:
                                return [int(pid) for pid in pids]
                        time.sleep(.02)
                    self.fail("worker fixture timeout")

                pid = workers(1)[0]
                duplicate = subprocess.run([sys.executable, str(runner)], timeout=2, capture_output=True)
                self.assertEqual(duplicate.returncode, 0)
                os.kill(pid, signal.SIGKILL)
                workers(2)
                process.terminate()
                _, stderr = process.communicate(timeout=8)
                self.assertEqual(process.returncode, 0, stderr)
                import fcntl
                with (root / "state/lock").open() as lock:
                    fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
                for path in (root / "state").iterdir():
                    self.assertEqual(path.stat().st_mode & 0o077, 0)
            finally:
                if process.poll() is None:
                    process.terminate()
                    process.communicate(timeout=8)
