# -*- coding: UTF-8 -*-
from __future__ import annotations

import queue
import threading
import time
from collections import OrderedDict, deque
from dataclasses import dataclass
from typing import Optional, Sequence

import addonHandler
import serial
from autoSettingsUtils.driverSetting import BooleanDriverSetting, DriverSetting
from autoSettingsUtils.utils import StringParameterInfo
from logHandler import log
from speech.commands import (
	BreakCommand,
	CharacterModeCommand,
	EndUtteranceCommand,
	IndexCommand,
	LangChangeCommand,
	PitchCommand,
)
from synthDriverHandler import SynthDriver as BaseSynthDriver, VoiceInfo, synthDoneSpeaking, synthIndexReached

from .formants import (
	FORMANT_DELTA_HARD_MAX as _FORMANT_DELTA_HARD_MAX,
	FORMANT_DELTA_HARD_MIN as _FORMANT_DELTA_HARD_MIN,
	get_formant_commands_from_deltas,
	get_formant_diff_commands,
)
from .connection import find_apollo, port_sort_key
from .languages import get_charset, get_language
from .indexing import decode_swapped_hex_byte, is_index_counter, remaining_marks
from .protocol import (
	CR as _CR,
	INDEX_ENABLE_COMMAND,
	INDEX_MARK_COMMAND,
	INDEX_QUERY_COMMAND,
	MUTE as _MUTE,
	NAK as _NAK,
)
from .text import POLISH_CHARSET, encode_text, sanitize_text

addonHandler.initTranslation()

try:
	import languageHandler  # type: ignore[import-not-found]
except ImportError:
	languageHandler = None  # type: ignore[assignment]


# The manual describes 4 slots, but the unit this was measured on lists 7 entries.
_ROM_SLOTS = ("1", "2", "3", "4", "5", "6", "7")
_AUTO_PORT = "auto"
_AUTO_SETTING = "auto"
_PRESERVE_SETTING = "preserve"
_DEFAULT_BAUD_RATE = 9600
# Apollo is most stable (and power-up defaults) at 9600 baud. We intentionally only support 9600
# to avoid probing/operating at other rates which can cause false negatives and unstable behavior
# on some USB-serial adapters / firmware variants.
_SUPPORTED_BAUD_RATES = (9600,)
# How long we wait for a valid indexing probe when NVDA switches to this synth.
# If the configured port is wrong (or the device is missing), failing fast prevents NVDA
# from going silent and lets it keep using the previously selected synthesizer.
_INITIAL_CONNECT_MAX_SECONDS = 4.0
# Pause between an index reply and the next query. Waiting for the reply, instead of using a fixed
# schedule, adapts to adapters with very different latency.
_INDEX_POLL_INTERVAL_SECONDS = 0.06
_FLUENT_POLL_INTERVAL_SECONDS = 0.02
_INDEX_STALL_MIN_SECONDS = 12.0
_INDEX_REPLY_TIMEOUT_SECONDS = 0.25
# Give up on a connection which stopped answering in the middle of speech (device switched off).
_UNANSWERED_POLLS_LIMIT = 12
# An idle report straight after sending text means "not started yet", not "finished".
_SPEECH_START_GRACE_SECONDS = 0.35
_ROM_INFO_REQUEST_MIN_INTERVAL_SECONDS = 5.0
_ROM_INFO_REQUEST_TIMEOUT_SECONDS = 2.0
_ROM_CONFIRM_TIMEOUT_SECONDS = 0.25
_ROM_RETRY_GRACE_SECONDS = 0.05
_ROM_INFO_CONNECT_TIMEOUT_SECONDS = 0.6
# Repeated scans must not keep unrelated serial devices busy while Apollo is switched off.
_CONNECT_BACKOFF_MAX_SECONDS = 3.0
# Smaller chunks improve responsiveness when cancelling speech (more frequent generation checks)
# while staying well within typical USB-serial driver buffering.
_WRITE_CHUNK_SIZE = 64
_OFFLINE_WRITE_MAX_AGE_SECONDS = 10.0
_OFFLINE_WRITE_RETRY_INTERVAL_SECONDS = 0.25
_SETTINGS_SYNC_DEBOUNCE_SECONDS = 0.05


# Serial-port enumeration can block for seconds on Windows when a device/driver is unhealthy.
# Keep it off NVDA's main thread and reuse a recent or still-running enumeration so repeated
# settings/synth operations don't start a pile of SetupAPI scans.
_PORT_ENUMERATION_TIMEOUT_SECONDS = 0.30
_PORT_ENUMERATION_CACHE_SECONDS = 5.0
_portEnumerationStateLock = threading.Lock()
_portEnumerationDone: Optional[threading.Event] = None
_portEnumerationResult: tuple[tuple[str, str], ...] = ()
_portEnumerationError: Optional[str] = None
_portEnumerationCompletedAt = 0.0


def _enumerateWindowsSerialPortsRegistry() -> tuple[tuple[str, str], ...]:
	"""Best-effort fast Windows fallback when pySerial/SetupAPI enumeration stalls."""
	try:
		import winreg  # type: ignore[import-not-found]
	except ImportError:
		return ()
	devices: list[tuple[str, str]] = []
	try:
		with winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE, r"HARDWARE\DEVICEMAP\SERIALCOMM") as key:
			index = 0
			while True:
				try:
					_name, value, _valueType = winreg.EnumValue(key, index)
				except OSError:
					break
				index += 1
				if isinstance(value, str) and value.strip():
					devices.append((value.strip(), ""))
	except OSError:
		return ()
	seen: set[str] = set()
	result: list[tuple[str, str]] = []
	for device, description in devices:
		key = device.casefold()
		if key in seen:
			continue
		seen.add(key)
		result.append((device, description))
	return tuple(result)


def _enumerateSerialPortsBounded(
	*, timeout: float = _PORT_ENUMERATION_TIMEOUT_SECONDS
) -> tuple[Optional[tuple[tuple[str, str], ...]], str]:
	"""Enumerate serial ports without allowing SetupAPI to freeze NVDA's main thread.

	Returns ``(entries, source)``. ``entries`` is ``None`` only when both pySerial enumeration
	and the Windows registry fallback are unavailable. A timed-out worker is reused by later
	calls until it finishes, rather than starting another concurrent enumeration.
	"""
	global _portEnumerationDone
	global _portEnumerationResult
	global _portEnumerationError
	global _portEnumerationCompletedAt

	now = time.monotonic()
	startWorker = False
	with _portEnumerationStateLock:
		done = _portEnumerationDone
		if (
			done is not None
			and done.is_set()
			and _portEnumerationCompletedAt > 0
			and now - _portEnumerationCompletedAt <= _PORT_ENUMERATION_CACHE_SECONDS
		):
			if _portEnumerationError is None:
				return _portEnumerationResult, "cache"
			# A recent failed enumeration can still use the registry fallback below.
			done = None
		if done is None or done.is_set():
			done = threading.Event()
			_portEnumerationDone = done
			_portEnumerationResult = ()
			_portEnumerationError = None
			_portEnumerationCompletedAt = 0.0
			startWorker = True

	if startWorker:
		doneForWorker = done

		def worker() -> None:
			global _portEnumerationResult
			global _portEnumerationError
			global _portEnumerationCompletedAt
			try:
				try:
					from serial.tools import list_ports  # type: ignore[import-not-found]
				except ImportError:
					from .cserial.tools import list_ports  # type: ignore[no-redef]
				entries: list[tuple[str, str]] = []
				for portInfo in list_ports.comports():
					device = (getattr(portInfo, "device", "") or "").strip()
					if not device:
						continue
					description = (getattr(portInfo, "description", "") or "").strip()
					entries.append((device, description))
				error: Optional[str] = None
			except Exception as e:
				entries = []
				error = f"{type(e).__name__}: {e}"
			with _portEnumerationStateLock:
				if _portEnumerationDone is doneForWorker:
					_portEnumerationResult = tuple(entries)
					_portEnumerationError = error
					_portEnumerationCompletedAt = time.monotonic()
			doneForWorker.set()

		threading.Thread(target=worker, name="apolloPortEnumeration", daemon=True).start()

	if done.wait(max(0.01, timeout)):
		with _portEnumerationStateLock:
			result = _portEnumerationResult
			error = _portEnumerationError
		if error is None:
			return result, "pyserial"
		registryResult = _enumerateWindowsSerialPortsRegistry()
		if registryResult:
			return registryResult, "registry-after-error"
		return None, f"error: {error}"

	# The worker may still complete later and its result will be reused on the next call.
	# Registry lookup avoids losing auto-detection on Windows while keeping the main thread responsive.
	registryResult = _enumerateWindowsSerialPortsRegistry()
	if registryResult:
		return registryResult, "registry-after-timeout"
	return None, "timeout"
_CONNECT_BACKOFF_ON_WRITE_TIMEOUT_SECONDS = 2.0

_MIN_RATE = 1
_MAX_RATE = 9
_MIN_PITCH = 0
_MAX_PITCH = 15
_MIN_VOLUME = 0
_MAX_VOLUME = 15
_MIN_INFLECTION = 0
_MAX_INFLECTION = 7
_MIN_VOICING = 1
_MAX_VOICING = 8
_MIN_SENTENCE_PAUSE = 0
_MAX_SENTENCE_PAUSE = 15
_MIN_WORD_PAUSE = 0
_MAX_WORD_PAUSE = 9
_MIN_MARK_SPACE_RATIO = 0
_MAX_MARK_SPACE_RATIO = 0x3F
_FORMANT_DELTA_UI_DEFAULT_MAX_ABS = 50
# Apply formant tweaks as soon as possible. A previous debounce here made adjustments feel
# inconsistent (the spoken value could be rendered before the new setting took effect) and could
# temporarily stall speech while the write thread waited for the debounce window.
_FORMANT_SYNC_DEBOUNCE_SECONDS = 0.0
_DELAYED_CHARACTER_DESCRIPTION_BREAK_MS = 1000
_DRIVER_CONFIG_VERSION = 3

_INTERNAL_DONE_INDEX = -1
_NVDA_STARTUP_ANNOUNCE_WINDOW_SECONDS = 30.0
_nvdaStartupAnnounced = False


# Commands are bytes, text is paired with its expansion setting, None is a mark.
# Encode only after the actual port, command variant and ROM have been selected.
_SpeechPart = bytes | tuple[str, bool, Optional[str]] | None


@dataclass(frozen=True)
class _WriteItem:
	data: bytes
	indexes: tuple[int, ...] = ()
	generation: int = 0
	createdAt: float = 0.0
	includesSettings: bool = False
	cancelable: bool = True
	isSettingsSync: bool = False
	isFormantSync: bool = False
	isMute: bool = False
	hasText: bool = False
	parts: tuple[_SpeechPart, ...] = ()
	isPoll: bool = False


@dataclass(frozen=True)
class _RomSlotInfo:
	slot: str
	languageCode: Optional[str]
	extension: Optional[str]
	engineVersion: bytes
	languageVersion: bytes
	nvdaLanguage: Optional[str]


def _normalizeNvdaLang(lang: str) -> str:
	lang = (lang or "").strip()
	lang = lang.replace("-", "_")
	if not lang:
		return ""
	parts = lang.split("_")
	if len(parts) == 1:
		return parts[0].lower()
	return f"{parts[0].lower()}_{parts[1].upper()}"


def _getLanguageDisplayName(nvdaLanguage: Optional[str], fallback: str) -> str:
	if nvdaLanguage and languageHandler:
		try:
			return languageHandler.getLanguageDescription(nvdaLanguage)
		except Exception:
			pass
	return nvdaLanguage or fallback


def _hexDigit(value: int) -> str:
	return f"{value:X}"


class SynthDriver(BaseSynthDriver):
	name = "apollo2"
	description = "Dolphin Apollo 2 (modern)"

	supportedSettings = (
		BaseSynthDriver.VoiceSetting(),
		BaseSynthDriver.RateSetting(minStep=13),
		BaseSynthDriver.PitchSetting(minStep=7),
		BaseSynthDriver.VolumeSetting(minStep=7),
		BaseSynthDriver.InflectionSetting(minStep=15),
		DriverSetting(
			"formantDeltaUiRange",
			# Translators: Label for an advanced setting controlling the size of formant tuning lists.
			_("Advanced: Formant tuning &range"),
			availableInSettingsRing=False,
			defaultVal=str(_FORMANT_DELTA_UI_DEFAULT_MAX_ABS),
		),
		# Advanced: formant adjustments. These use relative +/- commands (@u…hh+/-), so they are applied
		# deterministically by doing a soft reset (@J) during settings sync when any of them are non-zero.
		DriverSetting(
			"formantFnDelta",
			# Translators: Label for an advanced setting in the voice settings dialog.
			_("Advanced: Fn (nasal formant frequency) delta"),
			availableInSettingsRing=False,
			defaultVal="0",
		),
		DriverSetting(
			"formantF1Delta",
			# Translators: Label for an advanced setting in the voice settings dialog.
			_("Advanced: F1 (first formant frequency) delta"),
			availableInSettingsRing=False,
			defaultVal="0",
		),
		DriverSetting(
			"formantF2Delta",
			# Translators: Label for an advanced setting in the voice settings dialog.
			_("Advanced: F2 (second formant frequency) delta"),
			availableInSettingsRing=False,
			defaultVal="0",
		),
		DriverSetting(
			"formantF3Delta",
			# Translators: Label for an advanced setting in the voice settings dialog.
			_("Advanced: F3 (third formant frequency) delta"),
			availableInSettingsRing=False,
			defaultVal="0",
		),
		DriverSetting(
			"formantAlfDelta",
			# Translators: Label for an advanced setting in the voice settings dialog.
			_("Advanced: ALF (low frequency amplitude) delta"),
			availableInSettingsRing=False,
			defaultVal="0",
		),
		DriverSetting(
			"formantA1Delta",
			# Translators: Label for an advanced setting in the voice settings dialog.
			_("Advanced: A1 (first formant amplitude) delta"),
			availableInSettingsRing=False,
			defaultVal="0",
		),
		DriverSetting(
			"formantA2Delta",
			# Translators: Label for an advanced setting in the voice settings dialog.
			_("Advanced: A2 (second formant amplitude) delta"),
			availableInSettingsRing=False,
			defaultVal="0",
		),
		DriverSetting(
			"formantA3Delta",
			# Translators: Label for an advanced setting in the voice settings dialog.
			_("Advanced: A3 (third formant amplitude) delta"),
			availableInSettingsRing=False,
			defaultVal="0",
		),
		DriverSetting(
			"formantA4Delta",
			# Translators: Label for an advanced setting in the voice settings dialog.
			_("Advanced: A4 (fourth formant amplitude) delta"),
			availableInSettingsRing=False,
			defaultVal="0",
		),
		DriverSetting(
			"formantIvDelta",
			# Translators: Label for an advanced setting in the voice settings dialog.
			_("Advanced: IV (degree of voicing) delta"),
			availableInSettingsRing=False,
			defaultVal="0",
		),
		BooleanDriverSetting(
			"resetFormantTuning",
			# Translators: Label for an advanced setting in the voice settings dialog.
			_("Advanced: Reset formant tuning to defaults"),
			availableInSettingsRing=False,
			defaultVal=False,
		),
		BooleanDriverSetting(
			"punctuation",
			# Translators: Label for a setting in the voice settings dialog.
			_("&Punctuation"),
			defaultVal=False,
		),
		BooleanDriverSetting(
			"spellMode",
			# Translators: Label for a setting in the voice settings dialog.
			_("&Spell mode"),
			defaultVal=False,
		),
		BooleanDriverSetting(
			"hypermode",
			# Translators: Label for a setting in the voice settings dialog. Speaks only content words,
			# as in a telegram. Measured to work with English and German ROMs, but not with Polish.
			_("&Hypermode (content words only, depends on ROM)"),
			defaultVal=False,
		),
		BooleanDriverSetting(
			"phoneticMode",
			# Translators: Label for a setting in the voice settings dialog.
			_("P&honetic mode"),
			defaultVal=False,
		),
		BooleanDriverSetting(
			"ignoreDelayedCharacterDescriptionPause",
			# Translators: Label for an advanced setting in the voice settings dialog.
			_("Advanced: Ignore pause before character descriptions"),
			availableInSettingsRing=False,
			defaultVal=True,
		),
		BooleanDriverSetting(
			"expandNumbers",
			# Translators: Label for a setting in the voice settings dialog.
			_("Expand &numbers to words"),
			defaultVal=False,
		),
		DriverSetting(
			"markSpaceRatio",
			# Translators: Label for a setting in the voice settings dialog.
			_("&Mark-space ratio"),
			defaultVal="22",
		),
		DriverSetting(
			"speakerTable",
			# Translators: Label for a setting in the voice settings dialog.
			_("Speaker &table"),
			defaultVal=_AUTO_SETTING,
		),
		DriverSetting(
			"voiceFilter",
			# Translators: Label for a setting in the voice settings dialog.
			_("Voice source/&filter"),
			defaultVal=_AUTO_SETTING,
		),
		DriverSetting(
			"rom",
			# Translators: Label for a setting in the voice settings dialog.
			_("&ROM slot"),
			defaultVal=_AUTO_SETTING,
		),
		BooleanDriverSetting(
			"fluentReading",
			# Translators: Label for a setting in the voice settings dialog.
			_("F&luent continuous reading (experimental)"),
			defaultVal=False,
		),
		DriverSetting(
			"sentencePause",
			# Translators: Label for a setting in the voice settings dialog.
			_("&Sentence pause"),
			defaultVal="11",
		),
		DriverSetting(
			"wordPause",
			# Translators: Label for a setting in the voice settings dialog.
			_("&Word pause"),
			defaultVal="0",
		),
		DriverSetting(
			"voicing",
			# Translators: Label for a setting in the voice settings dialog.
			_("&Voicing"),
			defaultVal="8",
		),
		DriverSetting(
			"port",
			# Translators: Label for a setting in the voice settings dialog.
			_("Serial &port"),
			defaultVal=_AUTO_PORT,
		),
		DriverSetting(
			"baudRate",
			# Translators: Label for a setting in the voice settings dialog.
			_("Serial &baud rate"),
			defaultVal=str(_DEFAULT_BAUD_RATE),
		),
		BooleanDriverSetting(
			"announceNvdaStartup",
			# Translators: Label for a setting in the voice settings dialog.
			_("Announce NVDA &startup message"),
			defaultVal=True,
		),
	)
	supportedCommands = {
		IndexCommand,
		LangChangeCommand,
		BreakCommand,
		CharacterModeCommand,
		EndUtteranceCommand,
		PitchCommand,
	}
	supportedNotifications = {synthIndexReached, synthDoneSpeaking}

	@classmethod
	def check(cls):
		return True

	def __init__(self):
		super().__init__()

		self._port: str = _AUTO_PORT
		self._baudRate: int = _DEFAULT_BAUD_RATE
		self._serial: Optional[serial.Serial] = None  # type: ignore[misc]
		self._serialLock = threading.Lock()
		# Needs to be re-entrant because `_disconnect()` may be called from within a write while this
		# lock is already held.
		self._serialIoLock = threading.RLock()
		self._writeStateLock = threading.Lock()
		self._isWritingSpeech = False
		self._connectLock = threading.Lock()
		self._probeStop = threading.Event()
		self._connectThread: Optional[threading.Thread] = None
		self._lastConnectErrorLogTime = 0.0
		self._lastConnectFailureReason = ""
		self._connectBackoffUntil = 0.0
		self._connectFailureCount = 0
		self._serialWriteTimeoutCount = 0
		# Use digit 1 only when the letter I did not work during detection.
		self._indexQueryCommand = INDEX_QUERY_COMMAND
		self._indexEnableCommand = INDEX_ENABLE_COMMAND
		self._indexMarkCommand = INDEX_MARK_COMMAND

		self._settingsRevision = 0
		self._settingsLastChangedAt = 0.0
		self._settingsSyncQueued = False
		self._needsSettingsSync = True
		self._needsRomSwitch = False
		self._formantSyncQueued = False
		self._formantRevision = 0
		self._formantSyncDueAt = 0.0

		self._writeQueue: queue.Queue[Optional[_WriteItem]] = queue.Queue()
		self._stopEvent = threading.Event()
		self._cancelGeneration = 0

		self._indexLock = threading.RLock()
		self._failedGeneration: Optional[int] = None
		self._idleReports = 0
		self._progressDeadline = 0.0
		self._trailingMarks = 1
		self._pendingIndexes: deque[int] = deque()
		self._polledForSpeech = False
		self._isSpeaking = False
		self._pollReply = threading.Event()
		self._unansweredPolls = 0
		self._speechStartGraceUntil = 0.0

		self._pollSuspendLock = threading.Lock()
		self._pollSuspendUntil = 0.0

		self._romInfoLock = threading.Lock()
		self._romInfoBySlot: dict[str, _RomSlotInfo] = {}
		self._romInfoLastRequest = 0.0
		self._romQueryPending = False
		self._activeRom: Optional[str] = None
		# Last ROM queued on the wire. An empty string forces reselection.
		self._speechRom: Optional[str] = None
		self._romRejected = False
		self._romReply = threading.Event()
		self._romListStarted = threading.Event()

		self._rate = 3
		self._pitch = 8
		self._volume = 0xA
		self._inflection = 3
		self._voicing = 8
		self._sentencePause = 0xB
		self._wordPause = 0
		self._voice = "1"
		self._punctuation = False
		self._spellMode = False
		self._hypermode = False
		self._phoneticMode = False
		self._ignoreDelayedCharacterDescriptionPause = True
		self._expandNumbers = False
		self._markSpaceRatio = 0x16
		self._speakerTable = _AUTO_SETTING
		self._voiceFilter = _AUTO_SETTING
		self._formantDeltaUiRange = str(_FORMANT_DELTA_UI_DEFAULT_MAX_ABS)
		self._formantDeltas = [0] * 10
		self._formantDeltasApplied = [0] * 10
		self._needsSoftReset = True
		# Revision marker for soft reset requests to avoid races between the UI thread (changing settings)
		# and the write thread clearing the flag after a sync.
		self._softResetRequestedRevision = 0
		self._rom = _AUTO_SETTING
		self._fluentReading = False
		self._announceNvdaStartup = True
		self._driverInitTime = time.monotonic()
		self._didInitialConnectCheck = False
		self._profileEpoch = 0
		self._lastDetectedPort: Optional[str] = None
		self._lastRtsMode: Optional[str] = None
		self._isLoadingSettings = False

		self._writeThread = threading.Thread(
			target=self._writeLoop,
			name="apolloSynthWrite",
			daemon=True,
		)
		self._writeThread.start()

		self._readThread = threading.Thread(
			target=self._readLoop,
			name="apolloSynthRead",
			daemon=True,
		)
		self._readThread.start()

		self._indexPollThread = threading.Thread(
			target=self._pollLoop,
			name="apolloSynthIndexPoll",
			daemon=True,
		)
		self._indexPollThread.start()

	def initSettings(self):
		# NVDA saves defaults instead of calling loadSettings on the very first use.
		# Probe in both paths and stop our threads if NVDA must fall back to another synth.
		self._isLoadingSettings = True
		try:
			super().initSettings()
			if not self._didInitialConnectCheck:
				self.loadSettings()
		except Exception:
			self.terminate()
			raise
		finally:
			self._isLoadingSettings = False

	def loadSettings(self, onlyChanged: bool = False):
		# While NVDA is applying profile values, suppress background connection attempts and serial writes.
		# This prevents a failed synth switch (wrong port/device missing) from leaving background threads
		# attempting to connect and holding the COM port.
		self._isLoadingSettings = True
		try:
			self._profileEpoch += 1
			super().loadSettings(onlyChanged=onlyChanged)
			# Load a cached auto-detect hint (if present). This lets "Auto (detect)" avoid scanning.
			try:
				import config  # type: ignore[import-not-found]

				speechSection = config.conf.get("speech") if hasattr(config, "conf") else None
				driverSection = speechSection.get(self.name) if speechSection else None
				# One-time config migrations.
				if driverSection is not None:
					try:
						configVersionRaw = driverSection.get("driverConfigVersion", 0)
						configVersion = int(configVersionRaw) if configVersionRaw is not None else 0
					except Exception:
						configVersion = 0

					if configVersion < 2:
						# Migration: older versions stored `voiceFilter = 0` (male default) by default.
						# This effectively disables voice differentiation and makes preset voice selection
						# feel like "3 voices that sound the same".
						#
						# If the user explicitly wants `voiceFilter=0`, they can re-select it after the upgrade.
						if str(self._voiceFilter).strip() == "0":
							log.info("Apollo: migrating legacy voiceFilter=0 to auto for better voice selection.")
							self._voiceFilter = _AUTO_SETTING
							try:
								driverSection["voiceFilter"] = _AUTO_SETTING
							except Exception:
								pass

					if configVersion < _DRIVER_CONFIG_VERSION:
						try:
							driverSection["driverConfigVersion"] = str(_DRIVER_CONFIG_VERSION)
						except Exception:
							pass

				cachedPort = driverSection.get("lastDetectedPort") if driverSection else None
				self._lastDetectedPort = str(cachedPort) if cachedPort else None
				cachedMode = driverSection.get("lastRtsMode") if driverSection else None
				self._lastRtsMode = str(cachedMode) if cachedMode else None
			except Exception:
				pass
		finally:
			self._isLoadingSettings = False

		# Safety: perform a bounded connection attempt during synth switch/startup.
		# If we can't talk to Apollo quickly (wrong port/device missing), fail so NVDA can keep
		# speaking via the previously active synthesizer.
		if not self._didInitialConnectCheck:
			self._didInitialConnectCheck = True
			if not self._ensureConnected(maxDuration=_INITIAL_CONNECT_MAX_SECONDS):
				reason = (self._lastConnectFailureReason or "").strip()
				diagnostic = f" Last error: {reason}" if reason else ""
				raise RuntimeError(
						f"Apollo not detected (port={self._port}, baud={self._baudRate}).{diagnostic} "
						"Tip: use NVDA+Shift+P to configure the serial port (without switching synth), "
						"then NVDA+Shift+A to test and safely switch to Apollo."
					)

		# NVDA can call `loadSettings()` after some initial speech has already been queued during startup.
		# Ensure Apollo is re-synced to the loaded profile values even if the Voice Settings dialog is
		# never opened.
		self._requireSettingsSync()
		# Connect in the background so opening the Voice Settings dialog never blocks the UI.
		self._startBackgroundConnect()
		self._queueSettingsSync()

	def _touchSettingsRevision(self) -> None:
		self._settingsRevision += 1
		self._settingsLastChangedAt = time.monotonic()

	def _requireSettingsSync(self) -> None:
		self._needsSettingsSync = True

	def _startBackgroundConnect(self) -> None:
		if self._stopEvent.is_set():
			return
		if self._isLoadingSettings:
			return
		now = time.monotonic()
		if now < self._connectBackoffUntil:
			return
		if self._getSerial() is not None:
			return
		thread = self._connectThread
		if thread is not None and thread.is_alive():
			return
		self._connectThread = threading.Thread(
			target=self._ensureConnected,
			name="apolloSynthConnect",
			daemon=True,
		)
		self._connectThread.start()

	def _queueWrite(
		self,
		data: bytes,
		indexes: tuple[int, ...] = (),
		*,
		includesSettings: bool = False,
		cancelable: bool = True,
		isSettingsSync: bool = False,
		isFormantSync: bool = False,
		isMute: bool = False,
		hasText: bool = False,
		parts: tuple[_SpeechPart, ...] = (),
		isPoll: bool = False,
	) -> None:
		if not self._stopEvent.is_set():
			self._writeQueue.put(
				_WriteItem(
					data=data,
					indexes=indexes,
					generation=self._cancelGeneration,
					createdAt=time.monotonic(),
					includesSettings=includesSettings,
					cancelable=cancelable,
					isSettingsSync=isSettingsSync,
					isFormantSync=isFormantSync,
					isMute=isMute,
					hasText=hasText,
					parts=parts,
					isPoll=isPoll,
				),
			)

	def _getSerial(self) -> Optional[serial.Serial]:  # type: ignore[misc]
		with self._serialLock:
			return self._serial

	def _disconnect(self, expected=None) -> None:
		# An error from a closing handle must not take down its replacement.
		with self._serialIoLock:
			with self._serialLock:
				ser = self._serial
				if expected is not None and ser is not expected:
					return
				self._serial = None
				self._probeStop.set()
				self._probeStop = threading.Event()
				with self._romInfoLock:
					self._romInfoBySlot.clear()
					self._activeRom = None
					self._speechRom = None
					self._romRejected = False
					self._romQueryPending = False
					self._romInfoLastRequest = 0.0
				self._romReply.set()
				self._needsSoftReset = True
				self._formantDeltasApplied = [0] * 10
				self._requireSettingsSync()
			with self._indexLock:
				interrupted = self._cancelGeneration if self._pendingIndexes else None
				self._clearIndexes()
		if interrupted is not None:
			self._failSpeech(interrupted)
		if ser is not None:
			# Abort any in-flight I/O so close doesn't block and pending writes don't delay later speech.
			try:
				cancelWrite = getattr(ser, "cancel_write", None)
				if callable(cancelWrite):
					cancelWrite()
			except Exception:
				pass
			try:
				cancelRead = getattr(ser, "cancel_read", None)
				if callable(cancelRead):
					cancelRead()
			except Exception:
				pass
			try:
				ser.close()
			except Exception:
				log.debugWarning("Failed to close Apollo serial port", exc_info=True)

	@staticmethod
	def _writeFull(ser, data: bytes) -> None:
		if ser.write(data) != len(data):
			raise OSError("Incomplete serial write to Apollo")

	def _initPort(self, ser) -> None:
		self._indexQueryCommand = ser.index_query
		self._indexEnableCommand = self._indexMarkCommand = ser.index_query[:2] + b"+ "
		self._writeFull(ser, _MUTE)
		self._writeFull(ser, self._indexEnableCommand)

	def _queueSettingsSync(self) -> None:
		if self._stopEvent.is_set() or not self._needsSettingsSync:
			return
		if self._isLoadingSettings:
			return
		if self._settingsSyncQueued:
			return
		self._settingsSyncQueued = True
		# Queue a placeholder sync item. The write thread will generate the settings bytes just-in-time
		# and will ensure special commands (like @J) are sent in separate writes.
		self._queueWrite(
			b"",
			includesSettings=True,
			cancelable=False,
			isSettingsSync=True,
		)

	def _queueFormantSync(self) -> None:
		if self._stopEvent.is_set():
			return
		if self._isLoadingSettings:
			return
		if self._formantSyncQueued:
			return
		self._formantSyncQueued = True
		self._queueWrite(b"", cancelable=False, isFormantSync=True)

	def _getCandidatePorts(self) -> list[tuple[str, str]]:
		"""Return (port, description) pairs worth checking."""
		requested = (self._port or "").strip() or _AUTO_PORT
		started = time.monotonic()
		entries, source = _enumerateSerialPortsBounded()
		log.info(
			f"Apollo: serial-port enumeration took {time.monotonic() - started:.3f}s via {source}; "
			f"{'unavailable' if entries is None else len(entries)}"
		)
		if requested != _AUTO_PORT:
			# A manual choice is a restriction, not a hint. Preserve the adapter description.
			return [(requested, dict(entries or ()).get(requested, ""))]
		if entries is None:
			return [(self._lastDetectedPort, "")] if self._lastDetectedPort else []
		return list(entries)

	def _rememberConnection(self, ser, profileEpoch: int) -> None:
		"""Update only the current profile, without forcing a global NVDA save."""
		def remember():
			if self._getSerial() is not ser or profileEpoch != self._profileEpoch or self._stopEvent.is_set():
				return
			try:
				import config  # type: ignore[import-not-found]

				section = config.conf["speech"][self.name]
				if (ser.port, ser.rts_mode) != (section.get("lastDetectedPort"), section.get("lastRtsMode")):
					section["lastDetectedPort"] = ser.port
					section["lastRtsMode"] = ser.rts_mode
				self._lastDetectedPort = ser.port
				self._lastRtsMode = ser.rts_mode
			except Exception:
				log.debugWarning("Apollo: could not remember the detected port", exc_info=True)

		if threading.current_thread() is threading.main_thread():
			remember()
		else:
			try:
				import queueHandler
			except ImportError:
				remember()
			else:
				queueHandler.queueFunction(queueHandler.eventQueue, remember)

	def _ensureConnected(self, *, maxDuration: Optional[float] = None) -> bool:
		with self._connectLock:
			if self._getSerial() is not None:
				return True
			if time.monotonic() < self._connectBackoffUntil or self._stopEvent.is_set():
				return False

			with self._serialLock:
				probeStop = self._probeStop
				profileEpoch = self._profileEpoch
				requested = self._port
			ports = self._getCandidatePorts()
			if probeStop.is_set():
				return False
			# Bounds how long `_serialIoLock` can block other threads, while a whole chunk still fits.
			writeTimeout = (_WRITE_CHUNK_SIZE * 10) / _DEFAULT_BAUD_RATE + 0.2
			result = find_apollo(
				ports,
				baudrate=_DEFAULT_BAUD_RATE,
				write_timeout=writeTimeout,
				max_duration=maxDuration or _INITIAL_CONNECT_MAX_SECONDS,
				preferred_port=self._lastDetectedPort,
				preferred_mode=self._lastRtsMode,
				stop_event=probeStop,
				log=log,
			)
			ser = result.serial
			if probeStop.is_set() or self._stopEvent.is_set() or (ser and requested not in (_AUTO_PORT, result.port)):
				if ser is not None:
					ser.close()
				return False
			if ser is None:
				self._connectFailureCount += 1
				self._lastConnectFailureReason = result.describe()
				if maxDuration is None:
					delay = min(_CONNECT_BACKOFF_MAX_SECONDS, 0.5 * 2 ** min(self._connectFailureCount - 1, 8))
					self._connectBackoffUntil = time.monotonic() + delay
				# Avoid log spam while the device is switched off.
				now = time.monotonic()
				if now - self._lastConnectErrorLogTime > 5.0:
					self._lastConnectErrorLogTime = now
					log.error(f"Apollo connection failed (port={self._port}): {self._lastConnectFailureReason}")
				return False

			try:
				self._initPort(ser)
				roms = self._readRomInfo(ser, probeStop)
			except Exception:
				log.debugWarning("Apollo port initialization failed", exc_info=True)
				ser.close()
				return False
			with self._serialLock:
				if self._stopEvent.is_set() or probeStop.is_set() or self._port != requested:
					ser.close()
					return False
				with self._romInfoLock:
					self._romInfoBySlot = roms
					self._romQueryPending = False
					self._activeRom = None
					self._romInfoLastRequest = 0.0
					self._romReply.clear()
				self._connectFailureCount = 0
				self._connectBackoffUntil = 0.0
				self._unansweredPolls = 0
				self._needsRomSwitch = True
				self._requireSettingsSync()
				self._serial = ser
			log.info(f"Apollo connected on {result.port}, RTS mode {ser.rts_mode}")
			if not probeStop.is_set():
				self._rememberConnection(ser, profileEpoch)
			return True

	def _readRomInfo(self, ser: serial.Serial, stopped: threading.Event) -> dict[str, _RomSlotInfo]:
		"""Read afresh from this handle only. A bare @L can consume the next command."""
		ser.reset_input_buffer()
		self._writeFull(ser, b"@L\r")
		deadline = time.monotonic() + _ROM_INFO_CONNECT_TIMEOUT_SECONDS
		while time.monotonic() < deadline and not stopped.is_set() and not self._stopEvent.is_set():
			if ser.read(1) == b"L":
				roms, following = self._parseLanguageList(ser, deadline)
				while following == b"L" and not stopped.is_set():
					roms, following = self._parseLanguageList(ser, deadline)
				return roms
		return {}

	def _suspendPolling(self, seconds: float) -> None:
		if seconds <= 0:
			return
		until = time.monotonic() + seconds
		with self._pollSuspendLock:
			self._pollSuspendUntil = max(self._pollSuspendUntil, until)

	def _suspendPollingAfterWrite(self, byteCount: int) -> None:
		# Serial line time ≈ bytes * (start + 8 data + stop) / baud.
		# Add a small safety margin to avoid polling before the synth has received the whole chunk.
		ser = self._getSerial()
		baud = getattr(ser, "baudrate", None) if ser is not None else None
		seconds = (byteCount * 10) / (baud or _DEFAULT_BAUD_RATE) + 0.05
		until = time.monotonic() + seconds
		with self._pollSuspendLock:
			self._pollSuspendUntil = max(self._pollSuspendUntil, until)

	def _writeLoop(self) -> None:
		def writeBytes(
			ser: serial.Serial,  # type: ignore[misc]
			data: bytes,
			*,
			cancelable: bool,
			generation: int,
			flush: bool = False,
		) -> bool:
			if not data:
				return True
			try:
				for offset in range(0, len(data), _WRITE_CHUNK_SIZE):
					with self._serialIoLock:
						if self._getSerial() is not ser or self._stopEvent.is_set():
							return False
						if cancelable and generation != self._cancelGeneration:
							return False
						chunk = data[offset : offset + _WRITE_CHUNK_SIZE]
						self._writeFull(ser, chunk)
						if flush and offset + len(chunk) == len(data):
							ser.flush()
					if data != self._indexQueryCommand:
						self._suspendPollingAfterWrite(len(chunk))
			except Exception as error:
				if cancelable and generation != self._cancelGeneration:
					# cancel_write can return a short count; the queued mute clears it.
					return False
				if isinstance(error, (TimeoutError, serial.SerialTimeoutException)):
					self._serialWriteTimeoutCount = min(self._serialWriteTimeoutCount + 1, 5)
					backoff = _CONNECT_BACKOFF_ON_WRITE_TIMEOUT_SECONDS * 2 ** (self._serialWriteTimeoutCount - 1)
					self._connectBackoffUntil = time.monotonic() + min(30.0, backoff)
				log.debugWarning("Apollo serial write failed", exc_info=True)
				self._disconnect(ser)
				return False
			return True

		def confirmRom(ser: serial.Serial) -> bool:
			# Retry early but leave a full reply window after the second query.
			# A late reply remains valid on this handle; never repeat the selection.
			with self._serialLock:
				if self._serial is not ser:
					return False
				with self._romInfoLock:
					self._romReply.clear()
					self._romQueryPending = True
			for timeout in (_ROM_CONFIRM_TIMEOUT_SECONDS / 2, _ROM_CONFIRM_TIMEOUT_SECONDS):
				if not writeBytes(ser, b"@=? ", cancelable=False, generation=0):
					return False
				if self._romReply.wait(timeout):
					return ser is self._getSerial()
			with self._romInfoLock:
				if self._romQueryPending:
					self._romInfoLastRequest = time.monotonic()
					log.info("Apollo: ROM not confirmed (@=?); retrying when idle")
			return ser is self._getSerial()

		def recoverRom() -> bool:
			"""Retry only the missing read. Return True if Auto now needs a settings sync."""
			# Only the writer runs this, so another speech write cannot race the
			# idle check. A late list must not switch ROMs and wipe pending marks.
			with self._indexLock:
				if self._pendingIndexes:
					return False
			with self._serialLock:
				ser = self._serial
				if ser is None or self._needsSettingsSync:
					return False
				with self._romInfoLock:
					if self._activeRom is not None:
						return False
					missingList = not self._romInfoBySlot
					pending = self._romQueryPending
					firstRetry = not self._romInfoLastRequest
					if missingList or pending:
						now = time.monotonic()
						elapsed = now - self._romInfoLastRequest
						if not firstRetry and elapsed < _ROM_INFO_REQUEST_MIN_INTERVAL_SECONDS:
							return False
						self._romInfoLastRequest = now
						if missingList:
							self._romListStarted.clear()
			# Apollo is half duplex. Leave RTS low for the reply before writing
			# another utterance, but don't wait for an entire list if none starts.
			if pending:
				if writeBytes(ser, b"@=? ", cancelable=False, generation=0):
					self._romReply.wait(_ROM_RETRY_GRACE_SECONDS)
				return False
			if missingList:
				if not writeBytes(ser, b"@L\r", cancelable=False, generation=0):
					return False
				if not firstRetry and not self._romListStarted.wait(_ROM_RETRY_GRACE_SECONDS):
					return False
				if not self._romReply.wait(_ROM_CONFIRM_TIMEOUT_SECONDS) or self._getSerial() is not ser:
					return False
			# The list arrived after the initial sync. A manual selection has
			# already been sent; only a newly matched automatic choice needs one.
			if self._rom == _AUTO_SETTING and self._getEffectiveRom():
				self._needsRomSwitch = True
				self._requireSettingsSync()
				return True
			_ = confirmRom(ser)
			return False

		while True:
			# No queued retries to survive a cancel or a change of port.
			waitingForRom = self._activeRom is None and not self._needsSettingsSync
			try:
				item = self._writeQueue.get(timeout=0.1 if waitingForRom else None)
			except queue.Empty:
				if recoverRom():
					self._queueSettingsSync()
				continue
			if item is None:
				return
			if item.cancelable and (item.generation != self._cancelGeneration or item.generation == self._failedGeneration):
				continue

			if item.isMute:
				ser = self._getSerial()
				if ser is None:
					continue
				with self._serialIoLock:
					try:
						ser.reset_output_buffer()
					except Exception:
						pass
					try:
						if self._speechRom is not None:
							self._speechRom = ""
						self._writeFull(ser, _MUTE + self._indexEnableCommand)
						ser.flush()
					except Exception:
						log.debugWarning("Apollo serial mute failed", exc_info=True)
						self._disconnect(ser)
						continue
				self._suspendPollingAfterWrite(len(item.data))
				continue

			# Say All can feed the next utterance before the queue times out.
			# Retry at a safe boundary too, keeping this item in order.
			if item.isSettingsSync or (item.indexes and self._activeRom is None and recoverRom()):
				try:
					while self._needsSettingsSync and not self._stopEvent.is_set():
						# Coalesce rapid setting changes (e.g. scrolling through formant tuning values)
						# so we don't flood the serial link with redundant full syncs and soft resets.
						lastChangedAt = self._settingsLastChangedAt
						if lastChangedAt:
							dueAt = lastChangedAt + _SETTINGS_SYNC_DEBOUNCE_SECONDS
							now = time.monotonic()
							if now < dueAt:
								time.sleep(min(0.05, dueAt - now))
								continue

						# Do not let an offline settings item monopolize the queue.
						revision = self._settingsRevision
						if not self._ensureConnected():
							if revision != self._settingsRevision:
								continue
							break
						ser = self._getSerial()
						if ser is None:
							break

						startRevision = self._settingsRevision

						# Selecting a ROM may reset the synth; apply ROM selection before syncing settings.
						if self._needsRomSwitch:
							with self._romInfoLock:
								hasList = bool(self._romInfoBySlot)
							if hasList or self._rom != _AUTO_SETTING:
								rom = self._getEffectiveRom()
								log.info(f"Apollo: ROM target: {rom or 'unchanged'}")
								if rom and not writeBytes(
									ser, f"@={rom}, ".encode("ascii") + _CR,
									cancelable=False, generation=item.generation, flush=True,
								):
									break
								if hasList and not confirmRom(ser):
									break
								if rom:
									self._speechRom = None
							self._needsRomSwitch = False
							if not hasList:
								log.info("Apollo: ROM not confirmed (missing @L); retrying when idle")

						formantDeltasSnapshot = list(self._formantDeltas)
						needsSoftReset = self._needsSoftReset
						if needsSoftReset:
							formantCommands = self._getFormantCommandsFromDeltas(formantDeltasSnapshot)
						else:
							formantCommands = self._getFormantDiffCommands(
								formantDeltasSnapshot,
								self._formantDeltasApplied,
							)
						if needsSoftReset:
							log.debug("Apollo: sending @J (soft reset) before applying formant deltas.")
							# Must be a separate write (some firmware drops bytes following @J).
							if not writeBytes(
								ser,
								b"@J " + _CR,
								cancelable=False,
								generation=item.generation,
								flush=True,
							):
								break
						if formantCommands:
							log.debug(f"Apollo: applying formant deltas: {''.join(formantCommands).strip()}")

						if not writeBytes(
							ser,
							self._settingsPrefix(formantCommands=formantCommands) + _CR,
							cancelable=False,
							generation=item.generation,
							flush=True,
						):
							break

						# Clear the soft reset flag only if no newer setting change requested another reset.
						# Otherwise, the UI thread may set `_needsSoftReset = True` while a sync is in-flight,
						# and we must not clobber it here (it would re-enable diff-based @u updates, causing
						# path-dependent tuning again).
						if self._softResetRequestedRevision <= startRevision:
							self._needsSoftReset = False
						self._formantDeltasApplied = list(formantDeltasSnapshot)
						self._needsSettingsSync = self._settingsRevision != startRevision

						# Avoid busy-looping if the user is changing settings continuously.
						if self._needsSettingsSync:
							time.sleep(0.01)
				finally:
					# Allow a new sync item to be queued if needed.
					if item.isSettingsSync:
						self._settingsSyncQueued = False
				if item.isSettingsSync:
					continue

			if item.isFormantSync:
				try:
					while not self._stopEvent.is_set():
						# Settings sync already includes formant deltas.
						if self._needsSettingsSync:
							break

						ser = self._getSerial()
						if ser is None:
							break

						startRevision = self._formantRevision
						settingsRevisionSnapshot = self._settingsRevision
						desiredSnapshot = list(self._formantDeltas)

						needsSoftReset = self._needsSoftReset
						if needsSoftReset:
							log.debug("Apollo: sending @J (soft reset) before applying formant deltas.")
							# Must be a separate write (some firmware drops bytes following @J).
							if not writeBytes(
								ser,
								b"@J " + _CR,
								cancelable=False,
								generation=item.generation,
								flush=True,
							):
								break

						if needsSoftReset:
							commands = self._getFormantCommandsFromDeltas(desiredSnapshot)
						else:
							commands = self._getFormantDiffCommands(desiredSnapshot, self._formantDeltasApplied)

						if commands:
							log.debug(f"Apollo: applying formant deltas: {''.join(commands).strip()}")
							if not writeBytes(
								ser,
								"".join(commands).encode("ascii", "ignore"),
								cancelable=False,
								generation=item.generation,
								flush=True,
							):
								break

							if self._softResetRequestedRevision <= settingsRevisionSnapshot:
								self._needsSoftReset = False
						self._formantDeltasApplied = list(desiredSnapshot)
						if self._formantRevision == startRevision:
							break
						# Avoid busy-looping if the user is changing sliders continuously.
						time.sleep(0.01)
				finally:
					# Allow a new formant sync item to be queued if needed.
					self._formantSyncQueued = False
				continue

			ser = self._getSerial()
			if item.indexes and time.monotonic() - item.createdAt > _OFFLINE_WRITE_MAX_AGE_SECONDS:
				self._failSpeech(item.generation)
				continue
			if ser is None:
				if not item.indexes:
					continue
				if not self._ensureConnected():
					self._stopEvent.wait(_OFFLINE_WRITE_RETRY_INTERVAL_SECONDS)
				self._queueSettingsSync()
				self._writeQueue.put(item)
				continue
			if item.indexes and self._needsSettingsSync:
				self._queueSettingsSync()
				self._writeQueue.put(item)
				continue
			if item.isPoll:
				with self._indexLock:
					if item.generation != self._cancelGeneration or not self._pendingIndexes:
						continue
					self._polledForSpeech = True
			if item.indexes:
				with self._indexLock:
					self._polledForSpeech = False
				with self._writeStateLock:
					self._isWritingSpeech = True
			try:
				if item.indexes:
					data, finalSlot = self._encodeSpeech(item.parts)
				else:
					data = item.data
				written = writeBytes(
					ser, data, cancelable=item.cancelable, generation=item.generation, flush=not item.cancelable,
				)
				if not item.indexes:
					continue
				# The port may have gone away after the last write but before registering marks.
				with self._serialIoLock:
					if not written or ser is not self._getSerial():
						# A timed-out or short write can have spoken a prefix. Never replay it.
						self._failSpeech(item.generation)
						continue
					with self._indexLock:
						if item.generation != self._cancelGeneration or self._failedGeneration == item.generation:
							continue
						self._speechRom = finalSlot
						self._serialWriteTimeoutCount = 0
						self._pendingIndexes.extend(item.indexes)
						self._isSpeaking = True
						self._idleReports = 0
						self._trailingMarks = 1
						for part in reversed(item.parts[:-1]):
							if part is not None:
								break
							self._trailingMarks += 1
						now = time.monotonic()
						self._speechStartGraceUntil = now + _SPEECH_START_GRACE_SECONDS if item.hasText else 0.0
						# Allow long utterances, but do not wait forever for a frozen counter.
						self._progressDeadline = max(now, self._progressDeadline) + _INDEX_STALL_MIN_SECONDS + len(data) / 3
			except Exception:
				log.debugWarning("Could not prepare Apollo speech", exc_info=True)
				if item.indexes:
					self._failSpeech(item.generation)
			finally:
				if item.indexes:
					with self._writeStateLock:
						self._isWritingSpeech = False

	def _encodeSpeech(self, parts: tuple[_SpeechPart, ...]) -> tuple[bytes, Optional[str]]:
		with self._romInfoLock:
			base = self._romInfoBySlot.get(self._activeRom)
			languageRoms = self._languageRoms(base)
			if self._romRejected:
				if self._speechRom is not None:
					self._speechRom = ""
				self._romRejected = False
			finalSlot = self._speechRom

		def forLanguage(language: Optional[str]) -> Optional[_RomSlotInfo]:
			if not language or base is None:
				return base
			wanted = _normalizeNvdaLang(language)
			if wanted in languageRoms:
				return languageRoms[wanted]
			root = wanted.split("_")[0]
			return next((rom for name, rom in languageRoms.items() if name.split("_")[0] == root), base)

		data = bytearray()
		first = next((forLanguage(part[2]) for part in parts if isinstance(part, tuple)), None)
		queuedSlot = base.slot if finalSlot is None and base else finalSlot
		if first is not None and queuedSlot != first.slot:
			# The previous write ended the line. Select before any leading indexes.
			data.extend(f"@={first.slot}, ".encode("ascii"))
			finalSlot = first.slot
		current = first
		for part in parts:
			if part is None:
				data.extend(self._indexMarkCommand)
			elif isinstance(part, bytes):
				data.extend(part)
			else:
				text, expand, language = part
				rom = forLanguage(language)
				if rom is not None and rom != current:
					# Without CR, Apollo can lose the text after a ROM change.
					data.extend(_CR + f"@={rom.slot}, ".encode("ascii"))
					finalSlot = rom.slot
					current = rom
				polish = rom is not None and rom.nvdaLanguage == "pl_PL"
				data.extend(encode_text(
					text,
					expand_numbers=expand and polish,
					apply_polish_digit_fixes=polish,
					charset=get_charset(rom.languageCode) if rom else POLISH_CHARSET,
				))
		return bytes(data) + _CR, finalSlot

	def _failSpeech(self, generation: int) -> None:
		"""Drop an interrupted NVDA utterance without inventing a reached index.

		Done alone cannot release SpeechManager's pending index. Run the public
		cancellation on the NVDA event queue, never on a serial worker and never
		after an explicit stop or a switch to another synthesizer.
		"""
		with self._indexLock:
			if self._stopEvent.is_set() or generation != self._cancelGeneration or generation == self._failedGeneration:
				return
			self._failedGeneration = generation
			self._clearIndexes()
			self._pollReply.set()

		def recover():
			if self._stopEvent.is_set() or self._cancelGeneration != generation:
				return
			try:
				import speech
				from synthDriverHandler import getSynth

				if getSynth() is self:
					speech.cancelSpeech()
			finally:
				if self._cancelGeneration == generation:
					self.cancel()

		try:
			import queueHandler

			queueHandler.queueFunction(queueHandler.eventQueue, recover)
		except (ImportError, AttributeError):
			# Standalone tests / NVDA shutdown: clean up only this driver.
			if self._cancelGeneration == generation:
				self.cancel()

	def _pollLoop(self) -> None:
		while not self._stopEvent.is_set():
			with self._pollSuspendLock:
				suspendUntil = self._pollSuspendUntil
			now = time.monotonic()
			if now < suspendUntil:
				self._stopEvent.wait(min(0.05, suspendUntil - now))
				continue

			ser = self._getSerial()
			with self._indexLock:
				generation = self._cancelGeneration
				shouldPoll = bool(self._pendingIndexes)
				stalled = shouldPoll and now > self._progressDeadline

			if not shouldPoll or ser is None or not self._writeQueue.empty():
				self._stopEvent.wait(0.02)
				continue
			if not stalled:
				with self._indexLock:
					if generation != self._cancelGeneration or not self._pendingIndexes:
						continue
					self._pollReply.clear()
					self._queueWrite(self._indexQueryCommand, isPoll=True)
				replied = self._pollReply.wait(_INDEX_REPLY_TIMEOUT_SECONDS)
				with self._indexLock:
					if generation != self._cancelGeneration or not self._pendingIndexes:
						continue
					self._unansweredPolls = 0 if replied else self._unansweredPolls + 1
					stalled = self._unansweredPolls >= _UNANSWERED_POLLS_LIMIT
			if stalled:
				log.warning("Apollo indexing stalled; reconnecting")
				self._disconnect(ser)
				self._startBackgroundConnect()
				self._queueSettingsSync()
			self._stopEvent.wait(_FLUENT_POLL_INTERVAL_SECONDS if self._fluentReading else _INDEX_POLL_INTERVAL_SECONDS)

	def _readLoop(self) -> None:
		previousSerial = None
		nextByte = b""
		while not self._stopEvent.is_set():
			ser = self._getSerial()
			if ser is not previousSerial:
				nextByte = b""
				previousSerial = ser
			if ser is None:
				time.sleep(0.1)
				continue
			try:
				first = nextByte or ser.read(1)
				nextByte = b""
			except Exception:
				log.debugWarning("Apollo serial read failed", exc_info=True)
				self._disconnect(ser)
				self._stopEvent.wait(0.05)
				continue

			if first == _NAK:
				# NAK has no command ID. Invalidate an inline selection even if
				# the writer is still sending the rest of the utterance.
				with self._serialLock:
					if self._serial is ser:
						with self._romInfoLock:
							self._romRejected = True
				continue
			if not first:
				continue

			if first == b"I":
				try:
					digits = ser.read(2)
					if not is_index_counter(digits):
						continue
					status = ser.read(1)
					if status not in (b"T", b"t", b"M", b"m"):
						nextByte = status
						continue
					self._handleIndexReply(ser, digits, status)
				except Exception:
					log.debugWarning("Apollo index reply could not be handled", exc_info=True)
					self._disconnect(ser)
				continue

			if first == b"=":
				# One USB read may contain only the first digit. Do not eat the
				# start of a new frame if the original reply was cut short.
				digits = bytearray()
				deadline = time.monotonic() + _ROM_CONFIRM_TIMEOUT_SECONDS
				try:
					while len(digits) < 2 and time.monotonic() < deadline and ser is self._getSerial():
						byte = ser.read(1)
						if not byte:
							continue
						if not byte.isdigit():
							nextByte = byte
							break
						digits.extend(byte)
				except Exception:
					self._disconnect(ser)
					continue
				if len(digits) != 2:
					continue
				slot = str(decode_swapped_hex_byte(bytes(digits)))
				with self._serialLock:
					if self._serial is not ser:
						continue
					with self._romInfoLock:
						info = self._romInfoBySlot.get(slot)
						if not self._romQueryPending or info is None:
							continue
						self._activeRom = slot
						self._romQueryPending = False
						self._romReply.set()
				log.info(f"Apollo: confirmed ROM {slot}, language code {info.languageCode}")
			elif first == b"L":
				if ser is not self._getSerial():
					continue
				self._romListStarted.set()
				try:
					deadline = time.monotonic() + _ROM_INFO_REQUEST_TIMEOUT_SECONDS
					roms, nextByte = self._parseLanguageList(ser, deadline)
				except Exception:
					self._disconnect(ser)
					continue
				if roms:
					with self._serialLock:
						if self._serial is not ser:
							continue
						with self._romInfoLock:
							# Ignore duplicates. Only the writer may select a ROM,
							# and only when no speech indexes are outstanding.
							if not self._romInfoBySlot:
								self._romInfoBySlot = roms
								self._romReply.set()

	def _clearIndexes(self) -> None:
		with self._indexLock:
			self._pendingIndexes.clear()
			self._polledForSpeech = False
			self._isSpeaking = False
			self._unansweredPolls = 0
			self._idleReports = 0
			self._progressDeadline = 0.0

	def _handleIndexReply(self, ser, digits: bytes, status: bytes) -> None:
		with self._indexLock:
			if ser is not self._getSerial() or not self._polledForSpeech or not self._pendingIndexes:
				return
			# Consume just one complete reply per query, not unsolicited/duplicate data.
			self._polledForSpeech = False
			self._pollReply.set()
			generation = self._cancelGeneration
			if status.lower() == b"t":
				self._speechStartGraceUntil = 0.0
				self._idleReports = 0
			else:
				self._idleReports = self._idleReports + 1 if digits in (b"00", b"10", b"01") else 0
			remaining = remaining_marks(
				digits, status, len(self._pendingIndexes), trailing_marks=self._trailingMarks,
				confirmed_idle=self._idleReports >= 2 and time.monotonic() >= self._speechStartGraceUntil,
			)
			reached = []
			while remaining < len(self._pendingIndexes):
				reached.append(self._pendingIndexes.popleft())
			done = self._isSpeaking and not self._pendingIndexes
			if done:
				self._isSpeaking = False
				self._progressDeadline = 0.0
		for index in reached:
			if index >= 0 and generation == self._cancelGeneration:
				synthIndexReached.notify(synth=self, index=index)
		if done and generation == self._cancelGeneration:
			synthDoneSpeaking.notify(synth=self)

	def _getAvailableVoices(self):
		voices = OrderedDict()
		# Manual: voices 1-3 are male-based, 4-6 are non-male-based.
		#
		# In "auto" voice filter mode, we map each voice to a distinct voice source/filter (`@$o`)
		# so the Voice selection yields clearly different timbres on ROMs where @V voices are similar.
		voices["1"] = VoiceInfo("1", _("Voice 1 (male default)"))
		voices["2"] = VoiceInfo("2", _("Voice 2 (male spike)"))
		voices["3"] = VoiceInfo("3", _("Voice 3 (male reduced high-frequency filter)"))
		voices["4"] = VoiceInfo("4", _("Voice 4 (female default)"))
		voices["5"] = VoiceInfo("5", _("Voice 5 (female spike)"))
		voices["6"] = VoiceInfo("6", _("Voice 6 (female reduced high-frequency filter)"))
		return voices

	def _get_availablePorts(self):
		ports: "OrderedDict[str, StringParameterInfo]" = OrderedDict()
		ports[_AUTO_PORT] = StringParameterInfo(_AUTO_PORT, _("Auto (detect)"))
		started = time.monotonic()
		portEntries, enumerationSource = _enumerateSerialPortsBounded()
		elapsed = time.monotonic() - started
		if portEntries is not None:
			log.debug(
				f"Apollo settings port list obtained in {elapsed:.3f}s via {enumerationSource}; "
				f"{len(portEntries)} port(s)"
			)
			for device, description in sorted(portEntries, key=lambda entry: port_sort_key(entry[0])):
				displayName = f"{device} - {description}" if description else device
				ports[device] = StringParameterInfo(device, displayName)
		else:
			log.warning(
				f"Apollo settings port enumeration unavailable after {elapsed:.3f}s "
				f"(source={enumerationSource}); using known ports only"
			)
			cached = (self._lastDetectedPort or "").strip()
			if cached:
				ports[cached] = StringParameterInfo(cached, cached)

		current = self.port
		if current and current not in ports:
			ports[current] = StringParameterInfo(current, current)
		return ports

	def _get_availableBaudrates(self):
		rates: "OrderedDict[str, StringParameterInfo]" = OrderedDict()
		for rate in _SUPPORTED_BAUD_RATES:
			key = str(rate)
			display = f"{rate}"
			if rate == _DEFAULT_BAUD_RATE:
				# Translators: Shown after the baud rate that Apollo uses after power-up.
				label = _("default")
				display = f"{rate} ({label})"
			rates[key] = StringParameterInfo(key, display)
		current = self.baudRate
		if current and current not in rates:
			rates[current] = StringParameterInfo(current, current)
		return rates

	def _get_availableBaudRates(self):
		return self._get_availableBaudrates()

	def _get_port(self) -> str:
		return self._port

	def _set_port(self, value: str) -> None:
		value = (value or "").strip()
		if not value:
			value = _AUTO_PORT
		if value == self._port:
			return
		self._port = value
		# A previous scan may still own the settings item, in which case it must retry.
		self._touchSettingsRevision()
		self._disconnect()
		self._connectBackoffUntil = 0.0
		self._queueSettingsSync()

	def _get_baudRate(self) -> str:
		return str(int(self._baudRate or _DEFAULT_BAUD_RATE))

	def _set_baudRate(self, value: str | int) -> None:
		try:
			baudRate = int(value)
		except Exception:
			baudRate = _DEFAULT_BAUD_RATE
		if baudRate not in _SUPPORTED_BAUD_RATES:
			baudRate = _DEFAULT_BAUD_RATE
		if baudRate == self._baudRate:
			return
		self._baudRate = baudRate
		self._disconnect()
		self._startBackgroundConnect()
		self._queueSettingsSync()

	def _sendSettingCommand(self, command: str) -> None:
		if self._getSerial() is None:
			self._requireSettingsSync()
			self._queueSettingsSync()
			return
		# Ensure the next text doesn't accidentally join the command stream.
		self._queueWrite((command + " ").encode("ascii", "ignore"), cancelable=False)

	def _get_announceNvdaStartup(self) -> bool:
		return self._announceNvdaStartup

	def _set_announceNvdaStartup(self, value: bool) -> None:
		self._announceNvdaStartup = bool(value)

	def _get_voice(self) -> str:
		return self._voice

	def _set_voice(self, value: str) -> None:
		if value == self._voice:
			return
		self._voice = value
		self._touchSettingsRevision()
		if any(self._formantDeltas):
			# Switching preset voices may reset underlying formant parameters; force re-apply.
			self._needsSoftReset = True
			self._formantDeltasApplied = [0] * 10
			self._softResetRequestedRevision = self._settingsRevision
		# Selecting a preset voice can implicitly reset other voice parameters on some firmware.
		# Always re-sync the full settings prefix to keep state deterministic (speaker table, filter,
		# formant deltas, etc.).
		self._requireSettingsSync()
		self._queueSettingsSync()

	def _get_rate(self) -> int:
		return self._paramToPercent(self._rate, _MIN_RATE, _MAX_RATE)

	def _set_rate(self, value: int) -> None:
		rate = self._percentToParam(value, _MIN_RATE, _MAX_RATE)
		if rate == self._rate:
			return
		self._rate = rate
		self._touchSettingsRevision()
		self._sendSettingCommand(f"@W{rate}")

	def _get_pitch(self) -> int:
		return self._paramToPercent(self._pitch, _MIN_PITCH, _MAX_PITCH)

	def _set_pitch(self, value: int) -> None:
		pitch = self._percentToParam(value, _MIN_PITCH, _MAX_PITCH)
		if pitch == self._pitch:
			return
		self._pitch = pitch
		self._touchSettingsRevision()
		self._sendSettingCommand(f"@F{_hexDigit(pitch)}")

	def _get_volume(self) -> int:
		return self._paramToPercent(self._volume, _MIN_VOLUME, _MAX_VOLUME)

	def _set_volume(self, value: int) -> None:
		volume = self._percentToParam(value, _MIN_VOLUME, _MAX_VOLUME)
		if volume == self._volume:
			return
		self._volume = volume
		self._touchSettingsRevision()
		self._sendSettingCommand(f"@A{_hexDigit(volume)}")

	def _get_inflection(self) -> int:
		return self._paramToPercent(self._inflection, _MIN_INFLECTION, _MAX_INFLECTION)

	def _set_inflection(self, value: int) -> None:
		inflection = self._percentToParam(value, _MIN_INFLECTION, _MAX_INFLECTION)
		if inflection == self._inflection:
			return
		self._inflection = inflection
		self._touchSettingsRevision()
		self._sendSettingCommand(f"@R{inflection}")

	def _get_punctuation(self) -> bool:
		return self._punctuation

	def _set_punctuation(self, value: bool) -> None:
		punctuation = bool(value)
		if punctuation == self._punctuation:
			return
		self._punctuation = punctuation
		self._touchSettingsRevision()
		self._sendSettingCommand(f"@P{1 if punctuation else 0}")

	def _get_spellMode(self) -> bool:
		return self._spellMode

	def _set_spellMode(self, value: bool) -> None:
		spellMode = bool(value)
		if spellMode == self._spellMode:
			return
		self._spellMode = spellMode
		self._touchSettingsRevision()
		self._sendSettingCommand(f"@S{1 if spellMode else 0}")

	def _get_hypermode(self) -> bool:
		return self._hypermode

	def _set_hypermode(self, value: bool) -> None:
		hypermode = bool(value)
		if hypermode == self._hypermode:
			return
		self._hypermode = hypermode
		self._touchSettingsRevision()
		self._sendSettingCommand(f"@H{1 if hypermode else 0}")

	def _get_phoneticMode(self) -> bool:
		return self._phoneticMode

	def _set_phoneticMode(self, value: bool) -> None:
		phoneticMode = bool(value)
		if phoneticMode == self._phoneticMode:
			return
		self._phoneticMode = phoneticMode
		self._touchSettingsRevision()
		self._sendSettingCommand(f"@X{1 if phoneticMode else 0}")

	def _get_expandNumbers(self) -> bool:
		return bool(self._expandNumbers)

	def _set_expandNumbers(self, value: bool) -> None:
		self._expandNumbers = bool(value)

	def _get_ignoreDelayedCharacterDescriptionPause(self) -> bool:
		return bool(self._ignoreDelayedCharacterDescriptionPause)

	def _set_ignoreDelayedCharacterDescriptionPause(self, value: bool) -> None:
		self._ignoreDelayedCharacterDescriptionPause = bool(value)

	def _coerceChoiceValueToParam(
		self,
		value: object,
		*,
		paramMin: int,
		paramMax: int,
		default: int,
	) -> int:
		if value is None:
			return default
		if isinstance(value, bool):
			return default
		if isinstance(value, (int, float)):
			percent = max(0, min(100, int(value)))
			return self._percentToParam(percent, paramMin, paramMax)

		text = str(value).strip()
		if not text:
			return default

		parsed: Optional[int] = None
		try:
			if text.lower().startswith("0x"):
				parsed = int(text, 16)
			else:
				parsed = int(text, 10)
		except Exception:
			parsed = None

		if parsed is None and len(text) == 1:
			try:
				parsed = int(text, 16)
			except Exception:
				parsed = None

		if parsed is None:
			return default
		if paramMin <= parsed <= paramMax:
			return parsed

		# Legacy configs may contain 0..100 "percent" values from older slider-based settings.
		if 0 <= parsed <= 100:
			return self._percentToParam(parsed, paramMin, paramMax)

		return max(paramMin, min(paramMax, parsed))

	def _get_availableMarkspaceratios(self):
		ratios: "OrderedDict[str, StringParameterInfo]" = OrderedDict()
		for ratio in range(_MIN_MARK_SPACE_RATIO, _MAX_MARK_SPACE_RATIO + 1):
			key = str(ratio)
			ratios[key] = StringParameterInfo(key, f"{ratio} (0x{ratio:02X})")

		current = self.markSpaceRatio
		if current and current not in ratios:
			ratios[current] = StringParameterInfo(current, current)
		return ratios

	def _get_markSpaceRatio(self) -> str:
		return str(self._markSpaceRatio)

	def _set_markSpaceRatio(self, value: str | int) -> None:
		markSpaceRatio = self._coerceChoiceValueToParam(
			value,
			paramMin=_MIN_MARK_SPACE_RATIO,
			paramMax=_MAX_MARK_SPACE_RATIO,
			default=self._markSpaceRatio,
		)
		if markSpaceRatio == self._markSpaceRatio:
			return
		self._markSpaceRatio = markSpaceRatio
		self._touchSettingsRevision()
		self._sendSettingCommand(f"@M{markSpaceRatio:02X}")

	def _get_availableSpeakertables(self):
		tables: "OrderedDict[str, StringParameterInfo]" = OrderedDict()
		tables[_AUTO_SETTING] = StringParameterInfo(_AUTO_SETTING, _("Auto (match Voice)"))
		tables["0"] = StringParameterInfo("0", _("Male"))
		tables["1"] = StringParameterInfo("1", _("Non-male"))
		current = self.speakerTable
		if current and current not in tables:
			tables[current] = StringParameterInfo(current, current)
		return tables

	def _get_speakerTable(self) -> str:
		return self._speakerTable

	def _set_speakerTable(self, value: str) -> None:
		value = (value or "").strip()
		if value not in (_AUTO_SETTING, "0", "1"):
			value = _AUTO_SETTING
		if value == self._speakerTable:
			return
		self._speakerTable = value
		self._touchSettingsRevision()
		if any(self._formantDeltas):
			self._needsSoftReset = True
			self._formantDeltasApplied = [0] * 10
			self._softResetRequestedRevision = self._settingsRevision
		self._requireSettingsSync()
		self._queueSettingsSync()

	def _get_availableVoicefilters(self):
		filters: "OrderedDict[str, StringParameterInfo]" = OrderedDict()
		filters[_AUTO_SETTING] = StringParameterInfo(_AUTO_SETTING, _("Auto (match Voice)"))
		filters[_PRESERVE_SETTING] = StringParameterInfo(
			_PRESERVE_SETTING,
			_("Preserve ROM defaults (do not override)"),
		)
		filters["0"] = StringParameterInfo("0", _("Male (default)"))
		filters["1"] = StringParameterInfo("1", _("Female (default)"))
		filters["2"] = StringParameterInfo("2", _("Male (spike)"))
		filters["3"] = StringParameterInfo("3", _("Female (spike)"))
		filters["4"] = StringParameterInfo("4", _("Male (cut-down default)"))
		filters["5"] = StringParameterInfo("5", _("Female (cut-down default)"))
		filters["6"] = StringParameterInfo("6", _("Male (reduced high-frequency filter)"))
		filters["7"] = StringParameterInfo("7", _("Female (reduced high-frequency filter)"))
		current = self.voiceFilter
		if current and current not in filters:
			filters[current] = StringParameterInfo(current, current)
		return filters

	def _get_availableSpeakerTables(self):
		return self._get_availableSpeakertables()

	def _get_voiceFilter(self) -> str:
		return self._voiceFilter

	def _get_availableVoiceFilters(self):
		return self._get_availableVoicefilters()

	def _set_voiceFilter(self, value: str) -> None:
		value = (value or "").strip()
		if value not in (_AUTO_SETTING, _PRESERVE_SETTING, "0", "1", "2", "3", "4", "5", "6", "7"):
			value = _AUTO_SETTING
		if value == self._voiceFilter:
			return
		self._voiceFilter = value
		self._touchSettingsRevision()
		if any(self._formantDeltas):
			self._needsSoftReset = True
			self._formantDeltasApplied = [0] * 10
			self._softResetRequestedRevision = self._settingsRevision
		self._requireSettingsSync()
		self._queueSettingsSync()

	def _get_formantDeltaUiRange(self) -> str:
		return str(self._formantDeltaUiRange)

	def _set_formantDeltaUiRange(self, value: str) -> None:
		value = (value or "").strip()
		if value not in ("50", "255"):
			value = str(_FORMANT_DELTA_UI_DEFAULT_MAX_ABS)
		self._formantDeltaUiRange = value

	def _get_availableFormantdeltauiranges(self):
		ranges: "OrderedDict[str, StringParameterInfo]" = OrderedDict()
		ranges["50"] = StringParameterInfo("50", _("±50 (recommended, faster UI)"))
		ranges["255"] = StringParameterInfo("255", _("±255 (full range, slower UI)"))
		current = self.formantDeltaUiRange
		if current and current not in ranges:
			ranges[current] = StringParameterInfo(current, current)
		return ranges

	def _get_availableRoms(self):
		if self._getSerial() is None:
			# Never block the UI thread (Voice Settings dialog) on serial I/O.
			self._startBackgroundConnect()
		with self._romInfoLock:
			infoBySlot = dict(self._romInfoBySlot)

		slots: list[str]
		if infoBySlot:
			# Empty sockets are reported as copies of another language; do not offer those.
			slots = []
			known = set()
			for slot in sorted(infoBySlot, key=int):
				info = infoBySlot[slot]
				identity = (info.languageCode, info.extension, info.engineVersion, info.languageVersion)
				if identity not in known:
					known.add(identity)
					slots.append(slot)
		else:
			slots = ["1", "2", "3", "4"]

		current = self.rom
		if current != _AUTO_SETTING and current not in slots:
			slots.append(current)

		roms: "OrderedDict[str, StringParameterInfo]" = OrderedDict()
		# Translators: Choice in the ROM slot list: use the ROM which matches the language of NVDA.
		roms[_AUTO_SETTING] = StringParameterInfo(_AUTO_SETTING, _("Automatic (language of NVDA)"))
		for slot in slots:
			info = infoBySlot.get(slot)
			if info and info.languageCode:
				displayLang = _getLanguageDisplayName(info.nvdaLanguage, info.languageCode)
				roms[slot] = StringParameterInfo(
					slot,
					_("{slot}: {language}").format(slot=slot, language=displayLang),
				)
			else:
				roms[slot] = StringParameterInfo(slot, _("ROM {slot}").format(slot=slot))
		return roms

	def _get_rom(self) -> str:
		return self._rom

	def _set_rom(self, value: str) -> None:
		value = (value or "").strip()
		if value not in _ROM_SLOTS:
			value = _AUTO_SETTING
		if value == self._rom:
			return
		self._rom = value
		self._needsRomSwitch = True
		self._touchSettingsRevision()
		self._requireSettingsSync()
		self._disconnect()
		self._queueSettingsSync()

	def _getEffectiveRom(self) -> Optional[str]:
		"""Slot to select, or None to leave the device as it is."""
		with self._romInfoLock:
			known = set(self._romInfoBySlot)
		if self._rom in _ROM_SLOTS:
			return self._rom if not known or self._rom in known else None
		return self._getRomForNvdaLanguage(self._getNvdaLanguage())

	def _getNvdaLanguage(self) -> str:
		try:
			return languageHandler.getLanguage() or ""
		except Exception:
			return ""

	def _get_fluentReading(self) -> bool:
		return self._fluentReading

	def _set_fluentReading(self, value: bool) -> None:
		self._fluentReading = bool(value)

	def _get_availableSentencepauses(self):
		pauses: "OrderedDict[str, StringParameterInfo]" = OrderedDict()
		for pause in range(_MIN_SENTENCE_PAUSE, _MAX_SENTENCE_PAUSE + 1):
			key = str(pause)
			pauses[key] = StringParameterInfo(key, f"{pause} (0x{pause:X})")

		current = self.sentencePause
		if current and current not in pauses:
			pauses[current] = StringParameterInfo(current, current)
		return pauses

	def _get_sentencePause(self) -> str:
		return str(self._sentencePause)

	def _set_sentencePause(self, value: str | int) -> None:
		sentencePause = self._coerceChoiceValueToParam(
			value,
			paramMin=_MIN_SENTENCE_PAUSE,
			paramMax=_MAX_SENTENCE_PAUSE,
			default=self._sentencePause,
		)
		if sentencePause == self._sentencePause:
			return
		self._sentencePause = sentencePause
		self._touchSettingsRevision()
		self._sendSettingCommand(f"@D{_hexDigit(sentencePause)}")

	def _get_availableWordpauses(self):
		pauses: "OrderedDict[str, StringParameterInfo]" = OrderedDict()
		for pause in range(_MIN_WORD_PAUSE, _MAX_WORD_PAUSE + 1):
			key = str(pause)
			pauses[key] = StringParameterInfo(key, key)

		current = self.wordPause
		if current and current not in pauses:
			pauses[current] = StringParameterInfo(current, current)
		return pauses

	def _get_wordPause(self) -> str:
		return str(self._wordPause)

	def _set_wordPause(self, value: str | int) -> None:
		wordPause = self._coerceChoiceValueToParam(
			value,
			paramMin=_MIN_WORD_PAUSE,
			paramMax=_MAX_WORD_PAUSE,
			default=self._wordPause,
		)
		if wordPause == self._wordPause:
			return
		self._wordPause = wordPause
		self._touchSettingsRevision()
		self._sendSettingCommand(f"@Q{wordPause}")

	def _get_availableVoicings(self):
		voicings: "OrderedDict[str, StringParameterInfo]" = OrderedDict()
		for voicing in range(_MIN_VOICING, _MAX_VOICING + 1):
			key = str(voicing)
			voicings[key] = StringParameterInfo(key, key)

		current = self.voicing
		if current and current not in voicings:
			voicings[current] = StringParameterInfo(current, current)
		return voicings

	def _get_voicing(self) -> str:
		return str(self._voicing)

	def _set_voicing(self, value: str | int) -> None:
		voicing = self._coerceChoiceValueToParam(
			value,
			paramMin=_MIN_VOICING,
			paramMax=_MAX_VOICING,
			default=self._voicing,
		)
		if voicing == self._voicing:
			return
		self._voicing = voicing
		self._touchSettingsRevision()
		self._sendSettingCommand(f"@B{voicing}")

	def _getFormantCommandsFromDeltas(self, deltas: Sequence[int]) -> list[str]:
		return get_formant_commands_from_deltas(deltas)

	def _getFormantCommands(self) -> list[str]:
		return self._getFormantCommandsFromDeltas(self._formantDeltas)

	def _getFormantDiffCommands(self, desired: Sequence[int], applied: Sequence[int]) -> list[str]:
		return get_formant_diff_commands(desired, applied)

	def _getEffectiveSpeakerTable(self) -> str:
		if self._speakerTable in ("0", "1"):
			return self._speakerTable
		try:
			voice = int(self._voice)
		except Exception:
			voice = 1
		# Manual: voices 1-3 are male-based; 4-6 are non-male-based.
		return "1" if voice >= 4 else "0"

	def _getEffectiveVoiceFilter(self) -> str:
		"""Return a voice filter value to apply, or an empty string.

		- If the user explicitly selects a filter (0..7), always apply it.
		- If set to "preserve", never apply `@$` (keeps ROM defaults / preset voice behaviour).
		- If set to "auto", map NVDA Voice (1..6) to distinct `@$o` variants so voice switching
		  yields audible differences on ROMs where @V voices are very similar.
		"""
		if self._voiceFilter in ("0", "1", "2", "3", "4", "5", "6", "7"):
			return self._voiceFilter
		if self._voiceFilter == _PRESERVE_SETTING:
			return ""
		try:
			voice = int(self._voice)
		except Exception:
			voice = 1
		# Prefer clearly distinct filters (default/spike/reduced-HF) for each speaker table.
		mapping = {
			1: "0",  # male default
			2: "2",  # male spike
			3: "6",  # male reduced high-frequency filter
			4: "1",  # female default
			5: "3",  # female spike
			6: "7",  # female reduced high-frequency filter
		}
		return mapping.get(voice, "0")

	def _settingsPrefix(self, *, rom: Optional[str] = None, formantCommands: Optional[list[str]] = None) -> bytes:
		if formantCommands is None:
			formantCommands = self._getFormantCommands()

		speakerTable = self._getEffectiveSpeakerTable()
		voiceFilter = self._getEffectiveVoiceFilter()

		log.debug(
			"Apollo settings sync: voice=%s speakerTable=%s voiceFilterSetting=%s voiceFilterApplied=%s",
			self._voice,
			speakerTable,
			self._voiceFilter,
			voiceFilter or "(none)",
		)

		commands: list[str] = []
		commands.append(f"@V{self._voice} ")
		commands.append(f"@K{speakerTable} ")
		if voiceFilter:
			commands.append(f"@${voiceFilter} ")

		commands.extend(
			(
				f"@P{1 if self._punctuation else 0} ",
				f"@S{1 if self._spellMode else 0} ",
				f"@H{1 if self._hypermode else 0} ",
				f"@X{1 if self._phoneticMode else 0} ",
				f"@M{self._markSpaceRatio:02X} ",
				f"@W{self._rate} ",
				f"@F{_hexDigit(self._pitch)} ",
				f"@A{_hexDigit(self._volume)} ",
				f"@R{self._inflection} ",
				f"@B{self._voicing} ",
				f"@D{_hexDigit(self._sentencePause)} ",
				f"@Q{self._wordPause} ",
			),
		)
		commands.extend(formantCommands)
		return "".join(commands).encode("ascii", "ignore")

	def _setFormantDelta(self, index: int, value: str | int) -> None:
		try:
			delta = int(value)
		except Exception:
			delta = 0
		delta = max(_FORMANT_DELTA_HARD_MIN, min(_FORMANT_DELTA_HARD_MAX, delta))
		if index < 0 or index >= len(self._formantDeltas):
			return
		if delta == self._formantDeltas[index]:
			return
		self._formantDeltas[index] = delta
		# These formant commands are relative (+/-) adjustments with no query API. Some ROM variants
		# appear to clamp internal parameters; using incremental diffs can therefore become path-dependent
		# (e.g. reaching the same displayed value via different routes yields different sound). To make
		# tuning deterministic, always re-baseline via @J and resend the full settings.
		self._needsSoftReset = True
		self._formantDeltasApplied = [0] * 10
		self._touchSettingsRevision()
		self._softResetRequestedRevision = self._settingsRevision
		self._requireSettingsSync()
		self._queueSettingsSync()
		return

	def _get_resetFormantTuning(self) -> bool:
		# Action setting (always off); checking it triggers a reset.
		return False

	def _set_resetFormantTuning(self, value: bool) -> None:
		if not value:
			return
		for i in range(len(self._formantDeltas)):
			self._formantDeltas[i] = 0

		# Always force a soft reset so the underlying parameters return to a known baseline, even if
		# deltas already read as 0 in NVDA (the hardware could still be modified from a previous session).
		self._needsSoftReset = True
		self._formantDeltasApplied = [0] * 10
		self._touchSettingsRevision()
		self._softResetRequestedRevision = self._settingsRevision
		self._requireSettingsSync()
		self._queueSettingsSync()

	def _getFormantDeltaUiMaxAbs(self) -> int:
		try:
			maxAbs = int(self._formantDeltaUiRange)
		except Exception:
			maxAbs = _FORMANT_DELTA_UI_DEFAULT_MAX_ABS
		if maxAbs not in (50, 255):
			maxAbs = _FORMANT_DELTA_UI_DEFAULT_MAX_ABS
		return maxAbs

	def _get_availableFormantDeltaValues(self, *, maxAbs: int):
		cache = getattr(self, "_availableFormantDeltaValuesCacheByMaxAbs", None)
		if cache is None:
			cache = {}
			setattr(self, "_availableFormantDeltaValuesCacheByMaxAbs", cache)
		cached = cache.get(maxAbs)
		if cached is not None:
			return cached

		values: "OrderedDict[str, StringParameterInfo]" = OrderedDict()
		for delta in range(-maxAbs, maxAbs + 1):
			key = str(delta)
			if delta > 0:
				display = f"+{delta}"
			elif delta == 0:
				# Translators: Displayed in formant tuning lists; indicates the default (no change).
				display = _("0 (default)")
			else:
				display = key
			values[key] = StringParameterInfo(key, display)

		cache[maxAbs] = values
		return values

	def _get_availableFormantDeltaValuesForIndex(self, index: int):
		maxAbs = self._getFormantDeltaUiMaxAbs()
		values = self._get_availableFormantDeltaValues(maxAbs=maxAbs)

		try:
			currentDelta = int(self._formantDeltas[index])
		except Exception:
			currentDelta = 0
		currentKey = str(currentDelta)
		if currentKey in values:
			return values

		if currentDelta > 0:
			display = f"+{currentDelta}"
		elif currentDelta == 0:
			display = _("0 (default)")
		else:
			display = currentKey

		extended = OrderedDict(values)
		extended[currentKey] = StringParameterInfo(currentKey, display)
		return extended

	def _get_availableFormantfndeltas(self):
		return self._get_availableFormantDeltaValuesForIndex(0)

	def _get_availableFormantf1deltas(self):
		return self._get_availableFormantDeltaValuesForIndex(1)

	def _get_availableFormantf2deltas(self):
		return self._get_availableFormantDeltaValuesForIndex(2)

	def _get_availableFormantf3deltas(self):
		return self._get_availableFormantDeltaValuesForIndex(3)

	def _get_availableFormantalfdeltas(self):
		return self._get_availableFormantDeltaValuesForIndex(4)

	def _get_availableFormanta1deltas(self):
		return self._get_availableFormantDeltaValuesForIndex(5)

	def _get_availableFormanta2deltas(self):
		return self._get_availableFormantDeltaValuesForIndex(6)

	def _get_availableFormanta3deltas(self):
		return self._get_availableFormantDeltaValuesForIndex(7)

	def _get_availableFormanta4deltas(self):
		return self._get_availableFormantDeltaValuesForIndex(8)

	def _get_availableFormantivdeltas(self):
		return self._get_availableFormantDeltaValuesForIndex(9)

	def _get_formantFnDelta(self) -> str:
		return str(int(self._formantDeltas[0]))

	def _set_formantFnDelta(self, value: str | int) -> None:
		self._setFormantDelta(0, value)

	def _get_formantF1Delta(self) -> str:
		return str(int(self._formantDeltas[1]))

	def _set_formantF1Delta(self, value: str | int) -> None:
		self._setFormantDelta(1, value)

	def _get_formantF2Delta(self) -> str:
		return str(int(self._formantDeltas[2]))

	def _set_formantF2Delta(self, value: str | int) -> None:
		self._setFormantDelta(2, value)

	def _get_formantF3Delta(self) -> str:
		return str(int(self._formantDeltas[3]))

	def _set_formantF3Delta(self, value: str | int) -> None:
		self._setFormantDelta(3, value)

	def _get_formantAlfDelta(self) -> str:
		return str(int(self._formantDeltas[4]))

	def _set_formantAlfDelta(self, value: str | int) -> None:
		self._setFormantDelta(4, value)

	def _get_formantA1Delta(self) -> str:
		return str(int(self._formantDeltas[5]))

	def _set_formantA1Delta(self, value: str | int) -> None:
		self._setFormantDelta(5, value)

	def _get_formantA2Delta(self) -> str:
		return str(int(self._formantDeltas[6]))

	def _set_formantA2Delta(self, value: str | int) -> None:
		self._setFormantDelta(6, value)

	def _get_formantA3Delta(self) -> str:
		return str(int(self._formantDeltas[7]))

	def _set_formantA3Delta(self, value: str | int) -> None:
		self._setFormantDelta(7, value)

	def _get_formantA4Delta(self) -> str:
		return str(int(self._formantDeltas[8]))

	def _set_formantA4Delta(self, value: str | int) -> None:
		self._setFormantDelta(8, value)

	def _get_formantIvDelta(self) -> str:
		return str(int(self._formantDeltas[9]))

	def _set_formantIvDelta(self, value: str | int) -> None:
		self._setFormantDelta(9, value)

	def _parseLanguageList(self, ser: serial.Serial, deadline: float) -> tuple[dict[str, _RomSlotInfo], bytes]:
		"""Return complete records only. Give a following reply back to the reader."""
		header = bytearray()
		data = bytearray()
		recordCount = recordSize = 0
		while time.monotonic() < deadline and ser.is_open and not self._stopEvent.is_set():
			byte = ser.read(1)
			if not byte:
				continue
			if not data and (byte == b"," or byte.isspace()):
				continue
			if len(header) < 4:
				if byte not in b"0123456789abcdefABCDEF":
					return {}, byte
				header.extend(byte)
				if len(header) == 4:
					recordCount = decode_swapped_hex_byte(bytes(header[:2]))
					recordSize = decode_swapped_hex_byte(bytes(header[2:]))
					if not 1 <= recordCount <= len(_ROM_SLOTS) or recordSize < 5:
						return {}, b""
				continue
			# Never pad a truncated list with a slot, index or subsequent list reply.
			if byte in (b"I", b"=", b"L") or not 32 <= byte[0] <= 126:
				return {}, byte
			if len(data) % recordSize < 5 and not byte.isdigit():
				return {}, b""
			data.extend(byte)
			if len(data) == recordCount * recordSize:
				break
		else:
			return {}, b""

		parsed: dict[str, _RomSlotInfo] = {}
		for index in range(recordCount):
			slot = str(index + 1)
			start = index * recordSize
			end = start + recordSize
			rec = bytes(data[start:end])

			languageCode = rec[:5].decode("ascii")

			extension = None
			if recordSize >= 6:
				ext = rec[5:6]
				if ext and 32 <= ext[0] <= 126:
					extension = ext.decode("ascii")

			engineVersion = rec[6:10] if recordSize >= 10 else b""
			languageVersion = rec[10:14] if recordSize >= 14 else b""
			nvdaLanguage = get_language(languageCode)

			parsed[slot] = _RomSlotInfo(
				slot=slot,
				languageCode=languageCode,
				extension=extension,
				engineVersion=engineVersion,
				languageVersion=languageVersion,
				nvdaLanguage=nvdaLanguage,
			)

		return parsed, b""

	def _getRomForNvdaLanguage(self, requestedLang: str) -> Optional[str]:
		requested = _normalizeNvdaLang(requestedLang)
		if not requested:
			return None
		with self._romInfoLock:
			infoBySlot = dict(self._romInfoBySlot)
		if not infoBySlot:
			return None

		requestedBase = requested.split("_")[0]
		fallback = None
		for slot, info in infoBySlot.items():
			candidate = _normalizeNvdaLang(info.nvdaLanguage or "")
			if not candidate or get_charset(info.languageCode) is None:
				continue
			if requested == candidate:
				return slot
			if not fallback and requestedBase == candidate.split("_")[0]:
				fallback = slot
		return fallback

	def _shouldApplyPolishDigitFixes(self) -> bool:
		with self._romInfoLock:
			info = self._romInfoBySlot.get(self._activeRom) if self._activeRom else None
		return bool(info and info.nvdaLanguage == "pl_PL")

	def _languageRoms(self, base: Optional[_RomSlotInfo]) -> dict[str, _RomSlotInfo]:
		"""Call with the ROM lock. Changing engine versions can reset Apollo."""
		if base is None:
			return {}
		roms: dict[str, _RomSlotInfo] = {}
		for rom in (base, *self._romInfoBySlot.values()):
			if rom.nvdaLanguage and get_charset(rom.languageCode) and (
				rom is base or (base.engineVersion.isdigit() and rom.engineVersion == base.engineVersion)
			):
				roms.setdefault(_normalizeNvdaLang(rom.nvdaLanguage), rom)
		return roms

	def _get_language(self) -> Optional[str]:
		with self._romInfoLock:
			base = self._romInfoBySlot.get(self._activeRom)
			return base.nvdaLanguage if base and get_charset(base.languageCode) else None

	def _get_availableLanguages(self) -> set[str]:
		with self._romInfoLock:
			roms = self._languageRoms(self._romInfoBySlot.get(self._activeRom))
			return {rom.nvdaLanguage for rom in roms.values() if rom.nvdaLanguage}

	def speak(self, speechSequence):
		# Some applications call NVDA's speech API repeatedly without cancelling the previous utterance.
		# Apollo has a sizeable internal speech buffer, so this would result in queued speech and poor
		# responsiveness during fast navigation (e.g. pressing Down Arrow while a long message is still
		# being spoken).
		#
		# To keep navigation responsive without breaking typed-character echo, automatically cancel
		# ongoing/queued speech when a new non-trivial utterance arrives.
		try:
			speechSequence = tuple(speechSequence)
		except Exception:
			pass
		else:
			textChars = 0
			shouldAutoCancel = False
			for item in speechSequence:
				if isinstance(item, str):
					textChars += len(item)
					if textChars > 1:
						shouldAutoCancel = True
						break

			# NVDA adds a terminal index and explicitly cancels when interrupting speech.
			# Its next utterance can arrive while only Apollo's private end marker remains.
			if shouldAutoCancel and not isinstance(speechSequence[-1], IndexCommand):
				with self._writeStateLock:
					inFlightSpeech = self._isWritingSpeech
				with self._indexLock:
					hasSpeech = self._isSpeaking or bool(self._pendingIndexes)
				if inFlightSpeech or hasSpeech or not self._writeQueue.empty():
					self.cancel()

		# Never block the UI thread on serial I/O. If we're disconnected, queue speech and
		# let the background write thread establish the connection.
		if self._getSerial() is None:
			self._startBackgroundConnect()

		indexes: list[int] = []
		outputParts: list[_SpeechPart] = []
		textBufferParts: list[str] = []
		charModeActive = False
		needSpaceBeforeNextText = False
		synthSpellMode = self._spellMode
		pendingPitchBytes: Optional[bytes] = None
		utteranceHasContent = False
		speechLanguage = None


		def flushText() -> None:
			nonlocal pendingPitchBytes
			nonlocal utteranceHasContent
			if not textBufferParts:
				return
			text = "".join(textBufferParts)
			textBufferParts.clear()
			if text:
				utteranceHasContent = True
				if pendingPitchBytes is not None:
					outputParts.append(pendingPitchBytes)
					pendingPitchBytes = None
				outputParts.append((text, self._expandNumbers and not (synthSpellMode or charModeActive), speechLanguage))

		if self._needsSettingsSync:
			self._queueSettingsSync()

		# Restore base rate at the start of each utterance.
		# Some operations (e.g. @J soft reset during formant tuning) can temporarily reset speed
		# to defaults if the device drops bytes or applies the reset asynchronously.
		outputParts.append(f"@W{self._rate} ".encode("ascii", "ignore"))

		# Restore base pitch at the start of each utterance.
		# Some Apollo firmware variants appear to only apply pitch at phrase boundaries.
		outputParts.append(f"@F{_hexDigit(self._pitch)} ".encode("ascii", "ignore"))

		global _nvdaStartupAnnounced
		if (
			self._announceNvdaStartup
			and not _nvdaStartupAnnounced
			and (time.monotonic() - self._driverInitTime) < _NVDA_STARTUP_ANNOUNCE_WINDOW_SECONDS
		):
			# Translators: Spoken by Apollo when NVDA starts.
			textBufferParts.append(sanitize_text(_("Loading NVDA")) + " ")
			_nvdaStartupAnnounced = True

		for item in speechSequence:
			if isinstance(item, str):
				sanitized = sanitize_text(item)
				if needSpaceBeforeNextText:
					if sanitized:
						if not synthSpellMode and sanitized[0].isalnum():
							textBufferParts.append(" ")
						needSpaceBeforeNextText = False
				textBufferParts.append(sanitized)
				if charModeActive:
					# NVDA doesn't always send CharacterModeCommand(False); apply it only to the
					# immediately following text chunk.
					flushText()
					charModeActive = False
					needSpaceBeforeNextText = True
			elif isinstance(item, IndexCommand):
				flushText()
				outputParts.append(None)
				indexes.append(item.index)
			elif isinstance(item, LangChangeCommand):
				if item.lang != speechLanguage:
					flushText()
					speechLanguage = item.lang
			elif isinstance(item, CharacterModeCommand):
				flushText()
				if item.state:
					charModeActive = True
				else:
					charModeActive = False
			elif isinstance(item, PitchCommand):
				flushText()
				basePitch = int(getattr(self, "pitch", 50) or 0)
				targetPitch = basePitch
				if getattr(item, "offset", None) is not None:
					targetPitch = basePitch + int(item.offset)
				elif getattr(item, "multiplier", None) is not None:
					targetPitch = int(round(basePitch * float(item.multiplier)))
				targetPitch = max(0, min(100, targetPitch))
				apolloPitch = self._percentToParam(targetPitch, _MIN_PITCH, _MAX_PITCH)
				pendingPitchBytes = f"@F{_hexDigit(apolloPitch)} ".encode("ascii", "ignore")
			elif isinstance(item, EndUtteranceCommand):
				flushText()
				charModeActive = False
				pendingPitchBytes = None
			elif isinstance(item, BreakCommand):
				flushText()
				if item.time and item.time > 0:
					# NVDA can insert a 1-second delay before character descriptions (e.g. "i … Irena")
					# using `BreakCommand(time=1000)` at the very start of an utterance.
					#
					# Some NVDA builds/configurations may not expose the toggle for this behaviour in
					# the UI. For Apollo, rendering this break makes phonetic character descriptions
					# feel sluggish compared to other synths.
					#
					# If enabled, skip long initial breaks so character descriptions are spoken
					# immediately.
					if (
						self._ignoreDelayedCharacterDescriptionPause
						and not utteranceHasContent
						and item.time >= _DELAYED_CHARACTER_DESCRIPTION_BREAK_MS
					):
						continue
					repeats = max(1, round(item.time / 100))
					# Delimit repeated @Tx commands so they don't eat the following text/commands.
					# Avoid literal spaces in spell/character mode (they may be spoken as "space").
					separator = b"" if (synthSpellMode or charModeActive) else b" "
					outputParts.append((b"@Tx" + separator) * repeats)

		if charModeActive:
			flushText()
			charModeActive = False
			needSpaceBeforeNextText = False
		flushText()
		# Always append a final index mark so we can reliably detect end of speech.
		outputParts.append(None)
		indexes.append(_INTERNAL_DONE_INDEX)
		self._queueWrite(b"", indexes=tuple(indexes), hasText=utteranceHasContent, parts=tuple(outputParts))

	def cancel(self):
		with self._indexLock:
			wasSpeaking = self._isSpeaking or self._failedGeneration == self._cancelGeneration
			if self._polledForSpeech:
				# Let the old reply drain without delaying mute or the next text write.
				self._suspendPolling(_INDEX_REPLY_TIMEOUT_SECONDS)
			self._cancelGeneration += 1
			self._failedGeneration = None
			self._clearIndexes()
			self._pollReply.set()
		with self._writeStateLock:
			inFlightSpeech = self._isWritingSpeech
		ser = self._getSerial()
		preserved: list[Optional[_WriteItem]] = []
		try:
			while True:
				item = self._writeQueue.get_nowait()
				# Keep non-cancelable items (e.g. settings sync / setting commands) so a cancel doesn't
				# desynchronize the synth and cause later "reverts".
				if item is None or (item is not None and not item.cancelable and not item.isMute):
					preserved.append(item)
		except queue.Empty:
			if ser is not None:
				# Always queue a mute when cancelling. Apollo's Control+X is documented to flush the
				# speech buffer and stop speech immediately; relying purely on index state can miss
				# small race windows during fast navigation.
				#
				# This write item clears the OS TX buffer and sends Control+X plus an indexing enable
				# command to keep Say All / index polling working.
				self._queueWrite(_MUTE + self._indexEnableCommand, cancelable=False, isMute=True)
		for item in preserved:
			self._writeQueue.put(item)

		if ser is not None:
			# Ask pyserial to cancel a potentially blocking speech write (if supported).
			# Don't cancel non-speech writes (settings sync), otherwise we may interrupt an in-flight
			# @J/settings update and leave the synth in a reset/default state.
			if inFlightSpeech:
				try:
					cancelWrite = getattr(ser, "cancel_write", None)
					if callable(cancelWrite):
						cancelWrite()
				except Exception:
					pass

		if wasSpeaking or inFlightSpeech:
			synthDoneSpeaking.notify(synth=self)

	def pause(self, switch):
		if switch:
			self.cancel()

	def terminate(self):
		self.cancel()
		self._stopEvent.set()
		self._writeQueue.put(None)
		self._disconnect()
		super().terminate()
