# SPDX-License-Identifier: GPL-3.0-only
import faulthandler
import atexit
from collections import deque
import logging
from logging.handlers import RotatingFileHandler
import os
from pathlib import Path
import re
import sys
import threading
import time
import traceback

_ready=False
_fault_file=None
_startup_complete=threading.Event()
_events=None


class EventBuffer:
    """Keep transient UI data bounded. Flush as one record off the UI thread."""
    def __init__(self):
        self.pending = deque(maxlen=256)
        self.started = time.monotonic()
        self.stop = threading.Event()
        self.thread = threading.Thread(target=self._run, name='InteractionLog', daemon=True)
        self.thread.start()

    def _run(self):
        while True:
            done = self.stop.wait(.2)
            count = len(self.pending)
            if count:
                # Only this thread removes items. Producers may overwrite the oldest entry.
                batch = [self.pending.popleft() for _ in range(count)]
                lines = [f'+{stamp:.3f}s ' + (message % args) for stamp, message, args in batch]
                if count == self.pending.maxlen:
                    lines.insert(0, 'Queue saturated, earlier events may be missing')
                logging.info('UI %s', '\n    '.join(lines))
            if done:
                return

    def close(self):
        self.stop.set()
        self.thread.join(timeout=1.)


def trace(message, *args):
    if _events is not None:
        _events.pending.append((time.monotonic() - _events.started, message, args))


class PreviewStats:
    """Aggregate request latency, superseded responses and pending playback ticks."""
    def __init__(self, window):
        self.window = window
        self.started = self.last = time.monotonic()
        self.requested = 0.
        self.reset()
        if _events is not None:
            from PySide6.QtCore import QTimer
            self.timer = QTimer(window)
            self.timer.timeout.connect(self.pulse)
            self.timer.start(1000)

    def reset(self):
        self.requests = self.frames = self.stale = self.pending_ticks = 0
        self.total = self.peak = 0.

    def request(self):
        self.requests += 1
        self.requested = time.monotonic()

    def ready(self, current):
        if not current:
            self.stale += 1
        elif self.requested:
            elapsed = time.monotonic() - self.requested
            self.total += elapsed
            self.peak = max(self.peak, elapsed)
            self.frames += 1
            self.requested = 0.

    def pulse(self):
        now = time.monotonic()
        if now - self.last > 1.75:
            trace('Timer gap=%.3fs frame=%s running=%s job=%s', now-self.last,
                  self.window.doc.state.position, self.window.transport.running, bool(self.window.job))
        self.last = now
        if now - self.started >= 10:
            self.flush()

    def flush(self):
        now = time.monotonic()
        if self.requests or self.frames or self.stale or self.pending_ticks:
            cache = self.window.frame_cache
            trace('Preview span=%.2fs requests=%d ready=%d stale=%d waiting_ticks=%d '
                  'latency_ms_avg=%.2f peak=%.2f frame=%d cache_MiB=%.1f/%.1f',
                  now-self.started, self.requests, self.frames, self.stale, self.pending_ticks,
                  1000*self.total/max(self.frames, 1), 1000*self.peak, self.window.doc.state.position,
                  cache.bytes/1048576, cache.budget/1048576)
            self.reset()
        self.started = now

class DiagnosticFormatter(logging.Formatter):
    def __init__(self):
        super().__init__('%(asctime)s %(levelname)s [%(process)d:%(threadName)s] %(message)s')
        profile = str(Path.home()).rstrip('\\/')
        self.profile = re.compile(
            re.escape(profile).replace(r'\\', r'[\\/]') + r'(?=[\\/])', re.IGNORECASE
        ) if profile else None

    def format(self, record):
        message = super().format(record)
        return self.profile.sub('~', message) if self.profile else message

class DiagnosticHandler(RotatingFileHandler):
    def doRollover(self):
        try: super().doRollover()
        except OSError:
            # Another Cadence process may keep the current Windows log open.
            if self.stream is None: self.stream=self._open()

def log_directory():
    if os.environ.get('CADENCE_PREFS'): return Path(os.environ['CADENCE_PREFS']).parent/'logs'
    if os.environ.get('CADENCE_CACHE'): return Path(os.environ['CADENCE_CACHE']).parent/'logs'
    return Path(os.environ.get('LOCALAPPDATA',str(Path.home())))/'CadenceStudio-2'/'logs'

def _report_slow_start():
    # Inspect the Python thread with the GIL held. An asynchronous native stack
    # walk can interrupt Qt or a module import while its frame is changing.
    while not _startup_complete.wait(8):
        frame=sys._current_frames().get(threading.main_thread().ident)
        if frame is not None:
            logging.warning('Startup still in progress:\n%s',''.join(traceback.format_stack(frame)))
            del frame

def initialize(version=None, *, watch_startup=True):
    global _ready,_fault_file,_events
    if _ready: return
    directory=log_directory(); directory.mkdir(parents=True,exist_ok=True)
    handler=DiagnosticHandler(directory/'cadence.log',maxBytes=2*1024*1024,backupCount=3,encoding='utf-8')
    handler.setFormatter(DiagnosticFormatter())
    root=logging.getLogger(); root.setLevel(logging.INFO); root.addHandler(handler)
    logging.captureWarnings(True)
    sys.excepthook=lambda kind,value,tb:logging.critical('Unhandled exception',exc_info=(kind,value,tb))
    threading.excepthook=lambda args:logging.error('Thread failure: %s',args.thread.name if args.thread else '?',exc_info=(args.exc_type,args.exc_value,args.exc_traceback))
    sys.unraisablehook=lambda args:logging.error('Unraisable exception: %s',args.err_msg or repr(args.object),exc_info=(args.exc_type,args.exc_value,args.exc_traceback))
    faults=directory/f'faults-{os.getpid()}.log'
    _fault_file=faults.open('a',encoding='utf-8')
    faulthandler.enable(_fault_file,all_threads=True)
    if watch_startup:
        threading.Thread(target=_report_slow_start,name='StartupDiagnostics',daemon=True).start()
    session_start = time.monotonic()
    _events = EventBuffer()
    def close_faults():
        _events.close()
        logging.info('Session ended: runtime=%.1fs', time.monotonic()-session_start)
        _startup_complete.set()
        faulthandler.disable(); _fault_file.close()
        try:
            if faults.stat().st_size==0: faults.unlink()
        except OSError: pass
    atexit.register(close_faults)
    _ready=True
    os_version = sys.getwindowsversion().build if os.name == 'nt' else sys.platform
    logging.info('Startup process: Cadence=%s os=%s build=%s executable=%s frozen=%s Python=%s native_faults=%s',
                 version or 'unknown',sys.platform,os_version,sys.executable,getattr(sys,'frozen',False),
                 sys.version.split()[0],faults.name)

def startup_ready(start):
    if _ready: _startup_complete.set()
    logging.info('Startup event loop ready: %.3fs',time.perf_counter()-start)

class StartupTimer:
    def __init__(self): self.stamp=time.perf_counter()
    def checkpoint(self,name):
        now=time.perf_counter(); logging.info('Startup %s: %.3fs',name,now-self.stamp); self.stamp=now

def install_qt_logging():
    from PySide6 import __version__ as pyside_version
    from PySide6.QtCore import qInstallMessageHandler,QtMsgType,qVersion
    logging.info('GUI runtime: Qt=%s PySide=%s',qVersion(),pyside_version)
    levels={QtMsgType.QtWarningMsg:logging.WARNING,QtMsgType.QtCriticalMsg:logging.ERROR,QtMsgType.QtFatalMsg:logging.CRITICAL}
    def receive(kind,context,message):
        if kind in levels: logging.log(levels[kind],'Qt: %s',message)
    qInstallMessageHandler(receive)
