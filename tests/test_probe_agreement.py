# -*- coding: UTF-8 -*-
"""Exercise the shared probe and wx callbacks, without loading NVDA or a serial backend."""

from __future__ import annotations

import importlib
import importlib.util
import logging
import queue
import sys
import threading
import time
import unittest
from pathlib import Path
from types import ModuleType, SimpleNamespace
from unittest.mock import Mock, patch

ADDON = Path(__file__).resolve().parents[1] / "addon"


class SerialStub:
	"""Stand in for pySerial below the real ApolloSerial, including software RTS."""

	def __init__(self, **options):
		vars(self).update(options)
		self.is_open = False
		self.closed = threading.Event()
		self.input = bytearray()
		self.out_waiting = 0
		self.rts = False
		self.sent = []

	def open(self):
		self.bus.opened.append(self)
		self.bus.on_open(self)
		self.is_open = True

	def close(self):
		self.is_open = False
		self.closed.set()

	def reset_input_buffer(self):
		self.input.clear()
		self.bus.on_reset(self)

	def reset_output_buffer(self):
		pass

	def write(self, data):
		self.sent.append((self.rts_mode, data, self.rts))
		self.input.extend(self.bus.reply(self, data))
		return len(data) if not self.bus.short_write else len(data) - 1

	def read(self, size):
		if not self.input:
			time.sleep(0.001)
		result = bytes(self.input[:size])
		del self.input[:size]
		return result

	@property
	def commands(self):
		return [data for mode, data, rts in self.sent]


class ProbeFixture(unittest.TestCase):
	def setUp(self):
		self.opened = []
		self.short_write = False
		self.on_open = self.on_reset = lambda ser: None
		self.reply = lambda ser, data: b"I00M" if data == b"@I?" else b""
		# An isolated package avoids importing the NVDA driver or touching other suites' modules.
		package = ModuleType("_probe_apollo")
		package.__path__ = [str(ADDON / "synthDrivers" / "apollo2")]
		backend = type("VirtualSerial", (SerialStub,), {"bus": self})
		self.enterContext(patch.dict(sys.modules, {
			package.__name__: package,
			"serial": SimpleNamespace(Serial=backend, SerialTimeoutException=TimeoutError),
			"_probe_apollo.cserial": ModuleType("cserial"),
			"_probe_apollo.cserial.rs485": SimpleNamespace(RS485Settings=object),
		}))
		self.connection = importlib.import_module("_probe_apollo.connection")
		self.reply_timeout = self.connection._REPLY_TIMEOUT
		self.connection._REPLY_TIMEOUT = self.connection._SPACED_TIMEOUT = 0.008
		self.connection._SHORT_TIMEOUT = 0.005
		self.log = logging.getLogger("test.probe")

	def scan(self, *names, **options):
		return self.connection.find_apollo(
			[(port, "") for port in names or ("COM3",)],
			baudrate=9600, write_timeout=0.3, max_duration=options.pop("duration", 2),
			log=self.log, **options,
		)


class ProbeTests(ProbeFixture):
	def test_both_protocols_with_and_without_separator(self):
		for query in (b"@I?", b"@I? ", b"@1?", b"@1? "):
			with self.subTest(query=query):
				self.reply = lambda ser, data: b"IaFT" if data == query else b""
				result = self.scan()
				self.assertEqual(result.port, "COM3")
				self.assertEqual(result.failures, {})
				ser = result.serial
				self.assertEqual(ser.index_query, query)
				self.assertEqual(ser.commands[0], b"@I?")
				self.assertEqual(ser.commands[-1], query)
				self.assertNotIn(b"\x18", b"".join(ser.commands))
				self.assertNotIn(b"+", b"".join(ser.commands))
				if query.startswith(b"@I"):
					self.assertNotIn(b"@1", b"".join(ser.commands))
				self.assertTrue(ser.is_open)
				self.assertIsNone(ser.probe_stopped)
				ser.close()

	def test_delayed_first_answer_still_works_with_production_timeout(self):
		self.connection._REPLY_TIMEOUT = self.reply_timeout
		original = SerialStub.read

		def delayed_read(ser, size):
			if len(ser.input) == 4:
				time.sleep(0.17)
			return original(ser, size)

		with patch.object(SerialStub, "read", delayed_read):
			result = self.scan()
		self.assertEqual(result.serial.commands, [b"@I?"])
		result.serial.close()

	def test_pending_separator_never_eats_the_next_command(self):
		pending = bytearray()

		def reply(ser, data):
			pending.extend(data)
			if pending == b"@I? ":
				pending.clear()
				return b"I01M"
			return b""

		self.reply = reply
		result = self.scan()
		self.assertEqual(result.serial.index_query, b"@I? ")
		self.assertFalse(pending)
		result.serial.close()

	def test_voice_hint_wakes_device_but_cannot_identify_it(self):
		self.reply = lambda ser, data: b"V01" if data == b"@V? " else b""
		self.assertIsNone(self.scan().serial)
		self.assertIn(b"@V? ", self.opened[-1].commands)
		self.reply = lambda ser, data: (
			b"V01" if data == b"@V? " else b"I20T" if data == b"@I?" and b"@V? " in ser.commands else b""
		)
		result = self.scan()
		self.assertEqual(result.serial.index_query, b"@I?")
		result.serial.close()

	def test_reject_noise_echo_and_partial_frames(self):
		for answer in (
			b"DEVICE READY", b"INFO ID42\r", b"I00", b"I0", b"I00X", b"I0GM", b"i00M", b"I00t",
			b"xI00M", b"I00Mx", b"I00M\r", b"I00MI00M", b"@I?I00M", b"\x15\xff\x00", None,
		):
			with self.subTest(answer=answer):
				self.reply = lambda ser, data: answer if answer is not None else data
				result = self.scan()
				self.assertIsNone(result.serial)
				self.assertEqual(result.failures, {"COM3": self.connection.SILENT})
				self.assertTrue(self.opened[-1].closed.is_set())
				self.assertFalse(any(b"\x18" in command for command in self.opened[-1].commands))

	def test_short_write_is_not_confirmation(self):
		self.short_write = True
		self.assertIsNone(self.scan().serial)
		self.assertTrue(self.opened[0].closed.is_set())

	def test_software_rts_then_same_mode_first_on_remembered_port(self):
		self.reply = lambda ser, data: b"I00M" if ser.rts_mode == "software" and data == b"@I?" else b""
		ser = self.scan().serial
		self.assertEqual(ser.sent[0][:2], ("native", b"@I?"))
		self.assertEqual(ser.sent[-1], ("software", b"@I?", True))
		self.assertFalse(ser.rts)
		self.assertNotIn(b"@1", b"".join(ser.commands))
		ser.close()
		ser = self.scan("COM1", "COM3", preferred_port="com3", preferred_mode="software").serial
		self.assertEqual(ser.sent, [("software", b"@I?", True)])
		self.assertEqual([port.port for port in self.opened], ["COM3", "COM3"])
		ser.close()

	def test_software_rts_released_even_after_timeout(self):
		ser = self.connection.ApolloSerial("COM5", 9600, write_timeout=0.01)
		ser.set_rts_mode("software")
		ser.out_waiting = 1
		with self.assertRaises(TimeoutError):
			ser.write(b"@I?")
		self.assertFalse(ser.rts)
		ser.close()

	def test_busy_port_retried_and_duplicate_names_collapsed(self):
		def busy_once(ser):
			if len(self.opened) == 1:
				raise PermissionError()

		self.on_open = busy_once
		result = self.scan("COM3", "com3", "COM4", preferred_port="COM3")
		self.assertEqual(result.port, "COM3")
		self.assertEqual([ser.port for ser in self.opened], ["COM3", "COM3"])
		result.serial.close()

	def test_earlier_foreign_answer_does_not_win(self):
		foreign = threading.Event()

		def reply(ser, data):
			if ser.port == "COM1":
				foreign.set()
				return b"DEVICE READY"
			return b"I00M" if foreign.wait(1) else b""

		self.reply = reply
		result = self.scan("COM1", "COM7")
		self.assertEqual(result.port, "COM7")
		result.serial.close()
		self.assertTrue(next(ser for ser in self.opened if ser.port == "COM1").closed.wait(1))

	def test_winner_does_not_wait_for_blocked_write_and_loser_never_writes_again(self):
		blocked = threading.Event()
		release = threading.Event()

		def reply(ser, data):
			if ser.port == "COM2":
				blocked.set()
				release.wait(3)
				return b""
			return b"I00M" if blocked.wait(1) else b""

		self.reply = reply
		try:
			result = self.scan("COM2", "COM3")
			self.assertEqual(result.port, "COM3")
			result.serial.close()
		finally:
			release.set()
		loser = next(ser for ser in self.opened if ser.port == "COM2")
		self.assertTrue(loser.closed.wait(1))
		self.assertEqual(loser.commands, [b"@I?"])

	def test_cancel_before_open_and_between_reset_and_write(self):
		stop = threading.Event()
		stop.set()
		self.assertIsNone(self.scan(stop_event=stop).serial)
		self.assertEqual(self.opened, [])
		stop.clear()
		self.on_reset = lambda ser: stop.set() if ser.rts_mode else None
		self.assertIsNone(self.scan(stop_event=stop).serial)
		self.assertEqual(self.opened[0].sent, [])
		self.assertTrue(self.opened[0].closed.wait(1))

	def test_cancel_while_raising_software_rts_drops_line_without_writing(self):
		stop = threading.Event()

		def set_rts(ser, high):
			ser.line = high
			if high:
				stop.set()

		with patch.object(SerialStub, "rts", property(lambda ser: ser.line, set_rts), create=True):
			result = self.scan(preferred_port="COM3", preferred_mode="software", stop_event=stop)
		self.assertIsNone(result.serial)
		self.assertTrue(self.opened[0].closed.wait(1))
		self.assertFalse(self.opened[0].line)
		self.assertEqual(self.opened[0].sent, [])

	def test_stalled_open_does_not_spawn_duplicate_or_transmit_after_deadline(self):
		release = threading.Event()
		self.on_open = lambda ser: release.wait(2)
		try:
			for name in ("COM5", "com5"):
				result = self.scan(name, duration=0.05)
				self.assertIsNone(result.serial)
				self.assertEqual(result.failures, {name: self.connection.TIMEOUT})
			self.assertEqual(len(self.opened), 1)
		finally:
			release.set()
		self.assertTrue(self.opened[0].closed.wait(1))
		self.assertEqual(self.opened[0].sent, [])


class Widget:
	def __init__(self, *args, **kwargs):
		self.events = {}
		self.selection = 0
		self.enabled = True
		self.destroyed = False

	def Bind(self, event, callback):
		self.events[event] = callback

	def SetSelection(self, selection):
		self.selection = selection

	def GetSelection(self):
		return self.selection

	def GetValue(self):
		return False

	def Enable(self, value=True):
		self.enabled = value

	def Disable(self):
		self.enabled = False

	def SetSizerAndFit(self, sizer):
		pass

	def Destroy(self):
		self.destroyed = True

	def __bool__(self):
		return not self.destroyed


class Config(dict):
	def __init__(self):
		super().__init__(speech={"apollo2": {}})
		self.profiles = [object()]
		self.save = Mock()


class PanelTests(ProbeFixture):
	def setUp(self):
		super().setUp()
		self.callbacks = queue.Queue()
		self.messages = []
		self.conf = Config()
		self.settings = self.conf["speech"]["apollo2"]
		self.active = None
		self.switched = Mock(return_value=True)
		self.frame = Mock(sysTrayIcon=None)
		self.ports = [("COM3", "USB"), ("COM9", "Prolific")]
		wx = SimpleNamespace(
			Dialog=Widget, Choice=Widget, Button=Widget, CheckBox=Widget, StaticText=Widget,
			BoxSizer=lambda direction: Mock(), FlexGridSizer=Mock, StdDialogButtonSizer=Mock,
			EVT_BUTTON="click", EVT_CHOICE="select", EVT_CLOSE="close", ID_OK=1, ID_CANCEL=2,
			VERTICAL=0, ALIGN_CENTER_VERTICAL=0, ALL=0, EXPAND=0, LEFT=0, RIGHT=0, BOTTOM=0,
			CallAfter=lambda fn, *args: self.callbacks.put(lambda: fn(*args)),
		)
		self.enterContext(patch.dict(sys.modules, {
			"synthDrivers": ModuleType("synthDrivers"),
			"synthDrivers.apollo2": SimpleNamespace(connection=self.connection),
			"synthDrivers.apollo2.driver": SimpleNamespace(_enumerateSerialPortsBounded=lambda: (self.ports, "fake")),
			"addonHandler": SimpleNamespace(initTranslation=lambda: None),
			"logHandler": SimpleNamespace(log=self.log),
			"globalPluginHandler": SimpleNamespace(GlobalPlugin=type("Plugin", (), {"terminate": lambda obj: None})),
			"scriptHandler": SimpleNamespace(script=lambda **kwargs: lambda fn: fn),
			"synthDriverHandler": SimpleNamespace(getSynth=lambda: self.active, setSynth=self.switched),
			"config": SimpleNamespace(conf=self.conf),
			"ui": SimpleNamespace(message=self.messages.append),
			"gui": SimpleNamespace(mainFrame=self.frame),
			"wx": wx,
		}))
		spec = importlib.util.spec_from_file_location("_probe_plugin", ADDON / "globalPlugins" / "apollo2.py")
		self.panel = importlib.util.module_from_spec(spec)
		self.panel._ = str
		spec.loader.exec_module(self.panel)
		self.plugin = self.panel.GlobalPlugin()

	def next_callback(self):
		return self.callbacks.get(timeout=3)

	def show(self, interaction):
		with patch.object(self.panel._SerialConfigDialog, "ShowModal", interaction, create=True):
			self.plugin._showSerialConfig()
		self.frame.prePopup.assert_called_once()
		self.frame.postPopup.assert_called_once()

	def test_panel_accepts_only_confirmed_indexing_on_either_protocol(self):
		for query in (b"@I?", b"@1? ", b"@V? ", None):
			with self.subTest(query=query):
				self.reply = lambda ser, data: (
					b"DEVICE READY" if query is None else b"V01" if data == b"@V? " else b"I01M" if data == query else b""
				)
				port, message = self.panel._testApolloConnection(port="COM9", baud=9600)
				self.assertEqual(port, "COM9" if query in (b"@I?", b"@1? ") else None)
				self.assertIn("COM9", message)
				self.assertTrue(self.opened[-1].closed.is_set())
				self.assertEqual(self.settings, {})

	def test_active_port_only_shortcuts_auto_and_same_port(self):
		self.active = SimpleNamespace(name="apollo2", _getSerial=lambda: SimpleNamespace(port="COM9"))
		for port in ("auto", "com9"):
			found, message = self.panel._testApolloConnection(port=port, baud=9600)
			self.assertEqual(found, "COM9")
			self.assertIn("already in use", message)
		self.assertEqual(self.opened, [])
		found, message = self.panel._testApolloConnection(port="COM3", baud=9600)
		self.assertEqual(found, "COM3")
		self.assertEqual([ser.port for ser in self.opened], ["COM3"])

	def test_manual_port_missing_is_not_replaced_by_auto_or_active(self):
		self.settings.update(port="COM2", lastDetectedPort="COM9")
		self.active = SimpleNamespace(name="apollo2", _getSerial=lambda: SimpleNamespace(port="COM9"))

		def missing(ser):
			raise FileNotFoundError()

		self.on_open = missing
		dlg = self.panel._SerialConfigDialog(self.frame)
		self.assertEqual(dlg.getValues()[0], "COM2")
		dlg._onTest(None)
		self.next_callback()()
		self.assertIn("No serial port", self.messages[-1])
		self.plugin.script_switchToApollo2(None)
		self.next_callback()()
		self.switched.assert_not_called()
		self.assertEqual([ser.port for ser in self.opened], ["COM2", "COM2"])
		self.assertEqual(self.settings, {"port": "COM2", "lastDetectedPort": "COM9"})

	def test_auto_follows_adapter_but_stays_auto_and_only_ok_saves_mode(self):
		self.ports = [("COM9", "Prolific")]
		self.settings.update(port="auto", lastDetectedPort="COM3")
		self.reply = lambda ser, data: b"I00M" if ser.rts_mode == "software" and data == b"@I?" else b""

		def interaction(dlg):
			dlg._testButton.events["click"](None)
			dlg._onTest(None)
			self.assertTrue(dlg._testButton.enabled)
			self.assertIn("please wait", self.messages[-1])
			self.next_callback()()
			self.assertIn("found on COM9", self.messages[-1])
			self.assertEqual(dlg.getValues()[0], "auto")
			self.assertEqual(self.settings, {"port": "auto", "lastDetectedPort": "COM3"})
			return self.panel.wx.ID_OK

		self.show(interaction)
		self.assertEqual([ser.port for ser in self.opened], ["COM9"])
		self.assertEqual(self.settings, {
			"port": "auto", "baudRate": "9600", "lastDetectedPort": "COM9", "lastRtsMode": "software",
		})
		self.conf.save.assert_called_once()

	def test_auto_uses_remembered_port_when_enumeration_is_unavailable(self):
		self.ports = None
		self.settings.update(lastDetectedPort="COM9", lastRtsMode="software")
		found, message = self.panel._testApolloConnection(port="auto", baud=9600)
		self.assertEqual(found, "COM9")
		self.assertEqual(self.opened[0].sent, [("software", b"@I?", True)])

	def test_queued_result_cannot_undo_a_manual_change_or_finish_new_test(self):
		self.settings.update(port="COM3")
		dlg = self.panel._SerialConfigDialog(self.frame)
		dlg._onTest(None)
		stale = self.next_callback()
		dlg._portChoice.SetSelection(dlg._portValues.index("COM9"))
		dlg._portChoice.events["select"](Mock())
		dlg._onTest(None)
		current = self.next_callback()
		stale()
		self.assertEqual(dlg.getValues()[0], "COM9")
		self.assertIsNone(dlg.getHint())
		self.assertEqual(len(self.messages), 2)
		current()
		self.assertEqual(dlg.getHint(), ("COM9", "native"))
		self.assertIn("COM9", self.messages[-1])
		self.assertEqual(self.settings, {"port": "COM3"})

	def test_cancel_after_success_does_not_create_settings(self):
		self.conf.clear()
		self.ports = [("COM3", "")]

		def interaction(dlg):
			dlg._onTest(None)
			self.next_callback()()
			self.assertIsNotNone(dlg.getHint())
			return self.panel.wx.ID_CANCEL

		self.show(interaction)
		self.assertEqual(self.conf, {})
		self.conf.save.assert_not_called()

	def test_cancel_with_callback_already_queued_has_no_late_effect(self):
		self.settings.update(port="COM3")
		queued = []

		def interaction(dlg):
			dlg._onTest(None)
			queued.append(self.next_callback())
			return self.panel.wx.ID_CANCEL

		self.show(interaction)
		queued[0]()
		self.assertEqual(len(self.messages), 1)
		self.assertEqual(self.settings, {"port": "COM3"})
		self.conf.save.assert_not_called()

	def test_closing_while_open_is_blocked_prevents_transmission(self):
		self.settings.update(port="COM3")
		entered = threading.Event()
		release = threading.Event()

		def block(ser):
			entered.set()
			release.wait(2)

		self.on_open = block
		dlg = self.panel._SerialConfigDialog(self.frame)
		try:
			dlg._onTest(None)
			self.assertTrue(entered.wait(1))
			dlg.events["close"](Mock())
		finally:
			release.set()
		self.assertTrue(self.opened[0].closed.wait(1))
		self.assertEqual(self.opened[0].commands, [])
		self.assertEqual(self.settings, {"port": "COM3"})
		self.assertEqual(len(self.messages), 1)

	def test_single_switch_writes_hint_on_ui_thread_even_for_empty_section(self):
		self.ports = [("COM9", "")]
		self.plugin.script_switchToApollo2(None)
		self.plugin.script_switchToApollo2(None)
		finish = self.next_callback()
		self.assertEqual(self.settings, {})
		self.switched.assert_not_called()
		finish()
		self.assertEqual(self.settings, {"lastDetectedPort": "COM9", "lastRtsMode": "native"})
		self.switched.assert_called_once_with("apollo2")
		self.assertEqual(len(self.opened), 1)
		self.assertIn("active", self.messages[-1])

	def test_busy_port_and_failed_switch_keep_distinct_messages(self):
		self.settings.update(port="COM3")
		self.connection._BUSY_RETRY_SECONDS = 0
		self.on_open = Mock(side_effect=PermissionError())
		self.plugin.script_switchToApollo2(None)
		self.next_callback()()
		self.switched.assert_not_called()
		self.assertIn("another program: COM3", self.messages[-1])
		self.on_open = lambda ser: None
		self.switched.return_value = False
		self.plugin.script_switchToApollo2(None)
		self.next_callback()()
		self.switched.assert_called_once_with("apollo2")
		self.assertIn("Failed to switch", self.messages[-1])

	def test_no_queued_switch_after_change_or_termination(self):
		for change in ("profile", "synth", "port", "terminate"):
			with self.subTest(change=change):
				self.settings.update(port="COM3")
				self.plugin.script_switchToApollo2(None)
				finish = self.next_callback()
				if change == "profile":
					self.conf.profiles.append(object())
				elif change == "synth":
					self.active = SimpleNamespace(name="other")
				elif change == "port":
					self.settings.update(port="COM9")
				else:
					self.plugin.terminate()
				before = dict(self.settings)
				finish()
				self.switched.assert_not_called()
				self.assertEqual(self.settings, before)
				self.assertIn("please wait", self.messages[-1])


if __name__ == "__main__":
	unittest.main()
