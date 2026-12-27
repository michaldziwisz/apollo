from __future__ import annotations

import threading
from typing import Optional

import addonHandler
from logHandler import log

addonHandler.initTranslation()

try:
	import config  # type: ignore[import-not-found]
	import gui  # type: ignore[import-not-found]
	import ui  # type: ignore[import-not-found]
	import wx  # type: ignore[import-not-found]
	import globalPluginHandler  # type: ignore[import-not-found]
	import synthDriverHandler  # type: ignore[import-not-found]
	from scriptHandler import script  # type: ignore[import-not-found]
except ImportError:
	# Not running under NVDA.
	config = None  # type: ignore[assignment]
	gui = None  # type: ignore[assignment]
	ui = None  # type: ignore[assignment]
	wx = None  # type: ignore[assignment]
	globalPluginHandler = object  # type: ignore[assignment]
	synthDriverHandler = None  # type: ignore[assignment]

	def script(*args, **kwargs):  # type: ignore[no-redef]
		def decorator(func):
			return func

		return decorator


_SYNTH_NAME = "apollo2"
_AUTO_PORT = "auto"
# Apollo is most stable (and power-up defaults) at 9600 baud. We intentionally only support 9600
# to avoid probing/operating at other rates which can cause false negatives and unstable behavior.
_SUPPORTED_BAUD_RATES = (9600,)
_NO_BRAILLE = "noBraille"


def _getComPorts() -> list[tuple[str, str]] | None:
	"""Use the driver's bounded enumeration, including the registry fallback."""
	try:
		from synthDrivers.apollo2.driver import _enumerateSerialPortsBounded

		entries, source = _enumerateSerialPortsBounded()
	except Exception:
		log.debugWarning("Could not enumerate Apollo ports", exc_info=True)
		return None
	if entries is None:
		log.info("Apollo: serial-port enumeration unavailable: %s", source)
		return None
	ports = [(_AUTO_PORT, _("Auto (detect)"))]
	for device, description in sorted(entries, key=lambda entry: (len(entry[0]), entry[0])):
		ports.append((device, f"{device} - {description}" if description else device))
	return ports


def _connectedPort() -> Optional[str]:
	"""Port used by the Apollo driver at this moment, if it is the active synthesizer."""
	try:
		synth = synthDriverHandler.getSynth()
		if synth is None or synth.name != _SYNTH_NAME:
			return None
		ser = synth._getSerial()
		return ser.port if ser is not None else None
	except Exception:
		return None


def _profileKey():
	conf = getattr(config, "conf", None)
	return id(conf), tuple(id(profile) for profile in getattr(conf, "profiles", ()))


def _currentSynth():
	try:
		return synthDriverHandler.getSynth()
	except Exception:
		return None


def _matchesPort(port: str, active: Optional[str]) -> bool:
	return bool(active and (port == _AUTO_PORT or port.casefold() == active.casefold()))


class _ConnectionTest:
	"""Snapshot the user's choices on the UI thread. The worker never writes settings."""

	def __init__(self, port: str, baud: int):
		self.port = port
		self.baud = baud
		self.stop = threading.Event()
		self.profile = _profileKey()
		self.synth = _currentSynth()
		self.active = _connectedPort()
		self.settings = _readCurrentPortAndBaud()
		self.preferred, self.mode = _readHint()
		self.hint: tuple[str, str] | None = None

	def isCurrent(self) -> bool:
		return (
			not self.stop.is_set()
			and self.profile == _profileKey()
			and self.synth is _currentSynth()
			and self.active == _connectedPort()
			and self.settings == _readCurrentPortAndBaud()
			and (self.preferred, self.mode) == _readHint()
		)


def _testApolloConnection(
	*, port: str, baud: int, test: _ConnectionTest | None = None
) -> tuple[Optional[str], str]:
	"""Return (port with an Apollo or None, message for the user). Can take a few seconds."""
	# Delay the import until NVDA has finished loading add-ons and their module paths.
	from synthDrivers.apollo2 import connection

	port = (port or "").strip() or _AUTO_PORT
	if test is None:
		test = _ConnectionTest(port, baud)
	active = test.active
	if _matchesPort(port, active):
		# The driver holds the port open, so an independent check would only find it busy.
		return active, _("Apollo is already in use on {port}.").format(port=active)

	if port != _AUTO_PORT:
		ports = [(port, "")]
	else:
		entries = _getComPorts()
		if entries is None:
			ports = [(test.preferred, "")] if test.preferred else []
		else:
			ports = [entry for entry in entries if entry[0] != _AUTO_PORT]
	result = connection.find_apollo(
		ports,
		baudrate=baud,
		write_timeout=0.3,
		max_duration=4.0,
		preferred_port=test.preferred,
		preferred_mode=test.mode,
		stop_event=test.stop,
		log=log,
	)
	if result.serial is not None:
		try:
			test.hint = (result.port, result.serial.rts_mode)
		finally:
			result.serial.close()
		return result.port, _("Apollo found on {port}.").format(port=result.port)

	reasons = result.failures
	log.info("Apollo connection test failed: %s", result.describe())
	if not reasons or all(reason == connection.MISSING for reason in reasons.values()):
		return None, _(
			"No serial port found. Check that the USB adapter is plugged in and its driver is installed."
		)
	silent = [name for name, reason in reasons.items() if reason in (connection.SILENT, connection.TIMEOUT)]
	busy = [name for name, reason in reasons.items() if reason == connection.BUSY]
	message = _("Apollo not found.")
	if silent:
		message += " " + _(
			"No answer on {ports}. Check that Apollo is switched on and the cable is connected."
		).format(ports=", ".join(silent))
	if busy:
		message += " " + _(
			"Used by another program: {ports}. Close it, or turn off automatic braille display detection."
		).format(ports=", ".join(busy))
	if not silent and not busy:
		message += " " + _("Windows could not open: {ports}.").format(ports=", ".join(reasons))
	return None, message


def _testInBackground(test: _ConnectionTest, whenDone) -> None:
	"""Do the I/O in a worker; verify ownership again in the queued UI callback."""

	def run() -> None:
		if test.stop.is_set():
			return
		try:
			outcome = _testApolloConnection(port=test.port, baud=test.baud, test=test)
		except Exception:
			log.error("Apollo connection test failed", exc_info=True)
			outcome = None, _("Apollo not found.")
		if not test.stop.is_set():
			wx.CallAfter(whenDone, test, *outcome)

	ui.message(_("Looking for Apollo, please wait."))
	threading.Thread(target=run, name="apolloConnectionTest", daemon=True).start()


def _getSpeechSection():
	if config is None:
		return None
	try:
		return config.conf.get("speech")
	except Exception:
		return None


def _ensureSpeechSynthSection():
	if config is None:
		return None
	speechSection = _getSpeechSection()
	if speechSection is None:
		try:
			config.conf["speech"] = {}
			speechSection = config.conf.get("speech")
		except Exception:
			return None
	if speechSection is None:
		return None
	driverSection = speechSection.get(_SYNTH_NAME)
	if driverSection is None:
		try:
			speechSection[_SYNTH_NAME] = {}
		except Exception:
			pass
		driverSection = speechSection.get(_SYNTH_NAME)
	return driverSection


def _readSettings():
	# Opening or cancelling a dialog must not even create a missing config section.
	try:
		speech = _getSpeechSection()
		section = speech.get(_SYNTH_NAME) if speech is not None else None
		return section if section is not None else {}
	except Exception:
		return {}


def _readCurrentPortAndBaud() -> tuple[str, int]:
	return str(_readSettings().get("port") or _AUTO_PORT).strip() or _AUTO_PORT, 9600


def _readHint():
	section = _readSettings()
	return section.get("lastDetectedPort"), section.get("lastRtsMode")


def _rememberHint(hint: tuple[str, str] | None) -> None:
	if hint is None:
		return
	try:
		section = _ensureSpeechSynthSection()
		if section is not None:
			section["lastDetectedPort"], section["lastRtsMode"] = hint
	except Exception:
		log.debugWarning("Could not remember the Apollo port", exc_info=True)


def _writePortAndBaud(*, port: str, baud: int, hint: tuple[str, str] | None = None) -> bool:
	driverSection = _ensureSpeechSynthSection()
	if driverSection is None:
		return False
	try:
		driverSection["port"] = (port or "").strip() or _AUTO_PORT
		driverSection["baudRate"] = "9600"
		_rememberHint(hint)
		config.conf.save()
		return True
	except Exception:
		return False


def _setNoBraille() -> bool:
	"""Disable braille auto-detection by switching braille display to 'noBraille'."""
	if config is None:
		return False
	try:
		brailleSection = config.conf.get("braille") if hasattr(config, "conf") else None
		if brailleSection is None:
			config.conf["braille"] = {}
			brailleSection = config.conf.get("braille")
		if brailleSection is None:
			return False
		brailleSection["display"] = _NO_BRAILLE
		try:
			config.conf.save()
		except Exception:
			pass

		# Apply immediately if possible (best effort, API differs by NVDA version).
		try:
			import braille  # type: ignore[import-not-found]

			handler = getattr(braille, "handler", None)
			if handler is not None:
				for name in ("setDisplayByName", "setDisplay", "_switchDisplay"):
					fn = getattr(handler, name, None)
					if callable(fn):
						try:
							fn(_NO_BRAILLE)
							break
						except Exception:
							pass
		except Exception:
			pass
		return True
	except Exception:
		return False


if wx is not None and gui is not None and config is not None:

	class _SerialConfigDialog(wx.Dialog):  # type: ignore[misc]
		def __init__(self, parent):
			super().__init__(parent, title=_("Apollo 2: Serial connection"))

			currentPort, _currentBaud = _readCurrentPortAndBaud()
			portChoices = _getComPorts() or [(_AUTO_PORT, _("Auto (detect)"))]
			# Keep a manually chosen port selectable even while its adapter is unplugged.
			values = [value.casefold() for value, label in portChoices]
			if currentPort.casefold() not in values:
				portChoices.append((currentPort, currentPort))
				values.append(currentPort.casefold())
			self._portValues = [value for value, label in portChoices]
			self._portChoice = wx.Choice(self, choices=[label for value, label in portChoices])
			self._portChoice.SetSelection(values.index(currentPort.casefold()))

			baudLabels = [str(b) for b in _SUPPORTED_BAUD_RATES]
			self._baudLabel = wx.StaticText(self, label=baudLabels[0] if baudLabels else "9600")

			sizer = wx.BoxSizer(wx.VERTICAL)
			form = wx.FlexGridSizer(cols=2, hgap=10, vgap=8)
			form.AddGrowableCol(1, 1)

			form.Add(wx.StaticText(self, label=_("Serial port:")), 0, wx.ALIGN_CENTER_VERTICAL)
			form.Add(self._portChoice, 1, wx.EXPAND)

			form.Add(wx.StaticText(self, label=_("Baud rate:")), 0, wx.ALIGN_CENTER_VERTICAL)
			form.Add(self._baudLabel, 0, wx.ALIGN_CENTER_VERTICAL)

			sizer.Add(form, 1, wx.ALL | wx.EXPAND, 12)

			self._disableBrailleAutoDetectCheck = wx.CheckBox(
				self,
				label=_("Disable braille auto-detection (set display to No braille)"),
			)
			sizer.Add(self._disableBrailleAutoDetectCheck, 0, wx.LEFT | wx.RIGHT | wx.BOTTOM, 12)

			self._test: _ConnectionTest | None = None
			self._tested: _ConnectionTest | None = None
			self._testButton = wx.Button(self, label=_("Test connection"))
			sizer.Add(self._testButton, 0, wx.LEFT | wx.RIGHT | wx.BOTTOM, 12)

			buttons = wx.StdDialogButtonSizer()
			buttons.AddButton(wx.Button(self, wx.ID_OK))
			buttons.AddButton(wx.Button(self, wx.ID_CANCEL))
			buttons.Realize()
			sizer.Add(buttons, 0, wx.ALL | wx.EXPAND, 12)
			self.SetSizerAndFit(sizer)

			self._testButton.Bind(wx.EVT_BUTTON, self._onTest)
			self._portChoice.Bind(wx.EVT_CHOICE, self._invalidateTest)
			self.Bind(wx.EVT_CLOSE, self._invalidateTest)

		def _invalidateTest(self, evt=None):
			if self._test is not None:
				self._test.stop.set()
				self._test = None
			self._tested = None
			if evt is not None:
				evt.Skip()

		def _onTest(self, evt):
			if self._test is not None:
				return
			port, baud, _disableBraille = self.getValues()
			# The button stays enabled: disabling it would take keyboard focus away.
			self._tested = None
			self._test = _ConnectionTest(port, baud)
			_testInBackground(self._test, self._onTestDone)

		def _onTestDone(self, test: _ConnectionTest, detectedPort: Optional[str], message: str):
			if not self or test is not self._test:
				return
			self._test = None
			if not test.isCurrent() or self.getValues()[:2] != (test.port, test.baud):
				return
			# Detection is only a hint, never a request to change the selection.
			if detectedPort:
				self._tested = test
			ui.message(message)

		def getHint(self) -> tuple[str, str] | None:
			test = self._tested
			if test is not None and test.isCurrent() and self.getValues()[:2] == (test.port, test.baud):
				return test.hint
			return None

		def getValues(self) -> tuple[str, int, bool]:
			port = _AUTO_PORT
			baud = 9600
			disableBrailleAutoDetect = False
			try:
				port = self._portValues[self._portChoice.GetSelection()]
			except Exception:
				port = _AUTO_PORT
			try:
				disableBrailleAutoDetect = bool(self._disableBrailleAutoDetectCheck.GetValue())
			except Exception:
				disableBrailleAutoDetect = False
			return port, baud, disableBrailleAutoDetect


	class GlobalPlugin(globalPluginHandler.GlobalPlugin):  # type: ignore[misc]
		scriptCategory = _("Apollo 2")

		def __init__(self):
			super().__init__()
			self._terminated = False
			self._switchTest: _ConnectionTest | None = None
			self._dialog: _SerialConfigDialog | None = None
			self._menuItem: Optional[int] = None
			try:
				tray = gui.mainFrame.sysTrayIcon  # type: ignore[union-attr]
				menu = getattr(tray, "preferencesMenu", None) or getattr(tray, "toolsMenu", None)
				if menu is not None:
					self._menuItem = menu.Append(wx.ID_ANY, _("Apollo 2: Serial connection…")).GetId()
					tray.Bind(wx.EVT_MENU, self._onMenu, id=self._menuItem)
			except Exception:
				self._menuItem = None

		def _cancelSwitch(self):
			if self._switchTest is not None:
				self._switchTest.stop.set()
				self._switchTest = None

		def terminate(self):
			self._terminated = True
			self._cancelSwitch()
			if self._dialog:
				self._dialog._invalidateTest()
				self._dialog.EndModal(wx.ID_CANCEL)
			try:
				if self._menuItem is not None:
					tray = gui.mainFrame.sysTrayIcon  # type: ignore[union-attr]
					menu = getattr(tray, "preferencesMenu", None) or getattr(tray, "toolsMenu", None)
					if menu is not None:
						menu.Remove(self._menuItem)
			except Exception:
				pass
			super().terminate()

		def _onMenu(self, evt):
			self.script_configureSerial(None)

		@script(
			description=_("Disable braille auto-detection (set display to No braille)"),
			category=_("Apollo 2"),
		)
		def script_disableBrailleAutoDetect(self, gesture):
			if _setNoBraille():
				try:
					ui.message(_("Braille auto-detection disabled (No braille)."))
				except Exception:
					pass
			else:
				try:
					ui.message(_("Failed to change braille settings."))
				except Exception:
					pass

		@script(
			description=_("Configure Apollo 2 serial connection"),
			category=_("Apollo 2"),
			gesture="kb:NVDA+shift+p",
		)
		def script_configureSerial(self, gesture):
			self._cancelSwitch()
			wx.CallAfter(self._showSerialConfig)

		def _showSerialConfig(self):
			if self._terminated or self._dialog is not None:
				return
			self._cancelSwitch()
			profile = _profileKey()
			settings = _readCurrentPortAndBaud()
			parent = gui.mainFrame
			parent.prePopup()
			try:
				dlg = _SerialConfigDialog(parent)
				self._dialog = dlg
				try:
					if dlg.ShowModal() != wx.ID_OK:
						return
					port, baud, disableBrailleAutoDetect = dlg.getValues()
					hint = dlg.getHint()
				finally:
					dlg._invalidateTest()
					self._dialog = None
					dlg.Destroy()
			finally:
				parent.postPopup()

			if self._terminated or profile != _profileKey() or settings != _readCurrentPortAndBaud():
				return
			if _writePortAndBaud(port=port, baud=baud, hint=hint):
				try:
					ui.message(_("Apollo 2 settings saved."))
				except Exception:
					pass
			else:
				try:
					ui.message(_("Failed to save Apollo 2 settings."))
				except Exception:
					pass

			if disableBrailleAutoDetect:
				self.script_disableBrailleAutoDetect(None)

		@script(
			description=_("Test Apollo 2 connection and switch synthesizer"),
			category=_("Apollo 2"),
			gesture="kb:NVDA+shift+a",
		)
		def script_switchToApollo2(self, gesture):
			if self._terminated or self._dialog is not None or synthDriverHandler is None:
				return
			if self._switchTest is not None:
				if self._switchTest.isCurrent():
					return
				self._cancelSwitch()
			port, baud = _readCurrentPortAndBaud()
			if _matchesPort(port, _connectedPort()):
				ui.message(_("Apollo 2 active."))
				return
			self._switchTest = _ConnectionTest(port, baud)
			_testInBackground(self._switchTest, self._onSwitchTestDone)

		def _onSwitchTestDone(self, test: _ConnectionTest, detectedPort: Optional[str], message: str):
			if self._terminated or test is not self._switchTest:
				return
			self._switchTest = None
			if not test.isCurrent():
				return
			if not detectedPort:
				ui.message(message)
				return
			_rememberHint(test.hint)
			try:
				switched = synthDriverHandler.setSynth(_SYNTH_NAME)
			except Exception:
				log.error("Could not switch to Apollo 2", exc_info=True)
				switched = False
			ui.message(_("Apollo 2 active.") if switched else _("Failed to switch synthesizer to Apollo 2."))

else:

	class GlobalPlugin:  # type: ignore[misc]
		pass
