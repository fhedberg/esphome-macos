"""macOS change notifications for configured live entities.

This module also supplies field names at config time on non-Mac hosts.
macOS imports and observer registrations belong only in the watch process.
"""

from __future__ import annotations

import ctypes as ct
import json
import os

POWER_NOTIFICATIONS = (
    "com.apple.system.powersources",
    "com.apple.system.powersources.source",
)
POWER = {"external_power", "charging", "battery_level"}
SESSION = {"screen_locked", "console_user"}
NETWORK = {"network_interface", "ip_address"}
OUTPUT = {"volume_level", "muted"}
INPUT = {"microphone_active"}
CAMERA = {"camera_active"}
APP = {"active_app"}
EVENT_FIELDS = POWER | SESSION | NETWORK | OUTPUT | INPUT | CAMERA | APP


class Changes:
    """Read a related group together and publish only changed fields."""

    def __init__(self, fields, sample, emit):
        self.fields = set(fields)
        self.sample = sample
        self.emit = emit
        self.last = {}

    def refresh(self, fields, *, initial=False):
        selected = self.fields.intersection(fields)
        if not selected:
            return
        readings = self.sample(selected)
        delta = {
            key: readings.get(key)
            for key in selected
            if key not in self.last or readings.get(key) != self.last[key]
        }
        self.last.update(delta)
        if delta or initial:
            self.emit(delta)


def _emit(values, fallback=None):
    payload = {
        key: value[:240] if isinstance(value, str) else value
        for key, value in values.items()
    }
    message = {"operation": "watch", "values": payload}
    if fallback:
        message["polling"] = ", ".join(sorted(fallback))
    try:
        print(json.dumps(message, allow_nan=False), flush=True)
    except BrokenPipeError:
        os._exit(0)


class MediaListeners:
    """Track changes to default devices, reattaching listeners after a switch."""

    def __init__(self, probes, group, invalidate, dispatch):
        self.probes = probes
        self.group = group
        self.camera = group == CAMERA
        self.invalidate = invalidate
        self.dispatch = dispatch
        self.selector = (
            b"dev#" if self.camera else b"dIn " if group == INPUT else b"dOut"
        )
        lib = probes.media_library(self.camera)
        prefix = "CMIO" if self.camera else "Audio"
        self.add = getattr(lib, prefix + "ObjectAddPropertyListener")
        self.remove = getattr(lib, prefix + "ObjectRemovePropertyListener")
        self.has_property = getattr(lib, prefix + "ObjectHasProperty")
        self.has_property.restype = ct.c_bool
        self.attached = []
        # The C callbacks may arrive from arbitrary CoreAudio/CMIO threads.
        # Keep them alive and move all reads and device changes to the main loop.
        callback = ct.CFUNCTYPE(
            ct.c_int32, ct.c_uint32, ct.c_uint32, ct.c_void_p, ct.c_void_p
        )
        self.callback = callback(self._changed)
        if self.add(1, probes.media_address(self.selector), self.callback, None):
            raise OSError("Device list notifications unavailable")

    def _changed(self, device, _count, _addresses, _context):
        self.dispatch(self.rebind if device == 1 else self.invalidate)
        return 0

    def rebind(self):
        for device, address in self.attached:
            self.remove(device, address, self.callback, None)
        self.attached.clear()
        covered = set()
        try:
            devices = self.probes.media_read(self.camera, 1, self.selector)
            for device in filter(None, devices):
                listening = set()
                if self.group == OUTPUT:
                    # Virtual main volume or per-channel volume/mute on external devices.
                    properties = [(b"vmvc", b"outp", 0, "volume_level")]
                    for element in (0, 1, 2):
                        properties.extend(
                            [
                                (b"volm", b"outp", element, "volume_level"),
                                (b"mute", b"outp", element, "muted"),
                            ]
                        )
                else:
                    properties = [(b"gone", b"glob", 0, next(iter(self.group)))]
                for selector, scope, element, key in properties:
                    address = self.probes.media_address(selector, scope, element)
                    if (
                        self.has_property(device, address)
                        and self.add(device, address, self.callback, None) == 0
                    ):
                        self.attached.append((device, address))
                        listening.add(key)
                # All cameras contribute to the combined activity flag.
                if self.camera and not listening:
                    covered.clear()
                    break
                covered.update(listening)
        except self.probes.PROBE_ERRORS:
            pass
        self.invalidate(covered)


def watch(settings, probes):
    import CoreFoundation as cf
    import objc
    from AppKit import (
        NSWorkspace,
        NSWorkspaceDidActivateApplicationNotification,
        NSWorkspaceDidWakeNotification,
        NSWorkspaceSessionDidBecomeActiveNotification,
        NSWorkspaceSessionDidResignActiveNotification,
    )
    from Foundation import NSDistributedNotificationCenter, NSObject, NSTimer

    mode = cf.kCFRunLoopDefaultMode
    loop = cf.CFRunLoopGetCurrent()
    changes = Changes(
        settings["watch"], probes.live, lambda values: _emit(values, fallback)
    )
    fields = changes.fields
    fallback = set(fields)
    pending = set()
    retain = []
    timer = None

    def flush(_timer):
        nonlocal timer
        timer = None
        dirty = pending.copy()
        pending.clear()
        changes.refresh(dirty)

    def invalidate(group):
        nonlocal timer
        pending.update(fields.intersection(group))
        if pending and timer is None:
            timer = NSTimer.scheduledTimerWithTimeInterval_repeats_block_(
                0.08, False, flush
            )

    def dispatch(action):
        cf.CFRunLoopPerformBlock(loop, mode, lambda: action())
        cf.CFRunLoopWakeUp(loop)

    def listen(group, register):
        if not fields.intersection(group):
            return
        try:
            register()
        except (RuntimeError, objc.error, *probes.PROBE_ERRORS):
            return
        fallback.difference_update(group)

    def power():
        # IOKit's kIOPSNotifyAnyPowerSource covers charging changes while still on AC.
        # The source-specific notification also fires on plug/unplug transitions.
        center = cf.CFNotificationCenterGetDarwinNotifyCenter()
        observer = NSObject.new()

        @objc.callbackFor(cf.CFNotificationCenterAddObserver)
        def received(_center, _observer, _name, _object, _info):
            invalidate(POWER)

        retain.extend([observer, received])
        for name in POWER_NOTIFICATIONS:
            cf.CFNotificationCenterAddObserver(
                center,
                observer,
                received,
                name,
                None,
                cf.CFNotificationSuspensionBehaviorDeliverImmediately,
            )

    def network():
        import SystemConfiguration as sc

        store = sc.SCDynamicStoreCreate(
            None, "ESPHome Mac", lambda *_: invalidate(NETWORK), None
        )
        if not store or not sc.SCDynamicStoreSetNotificationKeys(
            store, ["State:/Network/Global/IPv4"], ["State:/Network/Interface/.*/IPv4"]
        ):
            raise OSError("Cannot subscribe to network state")
        source = sc.SCDynamicStoreCreateRunLoopSource(None, store, 0)
        if not source:
            raise OSError("Cannot create network source")
        cf.CFRunLoopAddSource(loop, source, mode)
        retain.extend([store, source])

    def observe(center, names, group):
        def changed(_note):
            dispatch(lambda: invalidate(group))

        for name in names:
            token = center.addObserverForName_object_queue_usingBlock_(
                name, None, None, changed
            )
            retain.append(token)

    def workspace(names, group):
        observe(NSWorkspace.sharedWorkspace().notificationCenter(), names, group)

    def session():
        observe(
            NSDistributedNotificationCenter.defaultCenter(),
            ["com.apple.screenIsLocked", "com.apple.screenIsUnlocked"],
            SESSION,
        )
        workspace(
            [
                NSWorkspaceSessionDidBecomeActiveNotification,
                NSWorkspaceSessionDidResignActiveNotification,
            ],
            SESSION | APP,
        )

    def media(group):
        def changed(covered=None):
            if covered is not None:
                fallback.update(group & fields)
                fallback.difference_update(covered)
            if changes.last:
                invalidate(group)

        try:
            listener = MediaListeners(probes, group, changed, dispatch)
        except (RuntimeError, objc.error, *probes.PROBE_ERRORS):
            return
        retain.append(listener)
        listener.rebind()

    listen(POWER, power)
    listen(NETWORK, network)
    listen(SESSION, session)
    listen(APP, lambda: workspace([NSWorkspaceDidActivateApplicationNotification], APP))
    for group in (OUTPUT, INPUT, CAMERA):
        if fields & group:
            media(group)
    try:
        workspace([NSWorkspaceDidWakeNotification], fields)
    except (RuntimeError, objc.error, *probes.PROBE_ERRORS):
        pass

    changes.refresh(fields, initial=True)
    interval = settings["update_ms"] / 1000

    def tick(_timer):
        if os.getppid() == 1:
            os._exit(0)
        _emit({})  # Heartbeat allows the host to recover a stalled run loop.

    retain.append(NSTimer.scheduledTimerWithTimeInterval_repeats_block_(30, True, tick))
    retain.append(
        NSTimer.scheduledTimerWithTimeInterval_repeats_block_(
            interval, True, lambda _: changes.refresh(fallback)
        )
    )
    while True:
        with objc.autorelease_pool():
            cf.CFRunLoopRunInMode(mode, 60, True)
