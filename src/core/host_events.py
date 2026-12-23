"""Deliver native service callbacks onto the owning aiohttp loop."""
import asyncio

class Event:
    def __init__(self, queued=False):
        self.loop = asyncio.get_running_loop() if queued else None
        self.listeners = []

    def connect(self, fn): self.listeners.append(fn)

    def emit(self, *args):
        for fn in tuple(self.listeners):
            if self.loop is None: fn(*args)
            elif not self.loop.is_closed(): self.loop.call_soon_threadsafe(fn, *args)

class Timer:
    def __init__(self):
        self.timeout = Event()
        self.handle = None
        self.once = False
        self.interval = 0

    def setSingleShot(self, once): self.once = once
    def setInterval(self, ms): self.interval = ms
    def isActive(self): return self.handle is not None

    def start(self, ms=None):
        self.stop()
        if ms is not None: self.interval = ms
        self.handle = asyncio.get_running_loop().call_later(self.interval / 1000, self.tick)

    def tick(self):
        self.handle = None
        if not self.once: self.start()
        self.timeout.emit()

    def stop(self):
        if self.handle: self.handle.cancel()
        self.handle = None
