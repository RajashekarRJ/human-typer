"""Persistent Windows tray icon on its own STA message-loop thread."""
from __future__ import annotations

import ctypes
import logging
import queue
import threading

from . import logo

log = logging.getLogger(__name__)


class TrayIcon:
    def __init__(self, on_action):
        self.on_action = on_action
        self.commands = queue.Queue()
        self.ready = threading.Event()
        self.thread = None
        self.error = None
        self._available = False
        self._start_lock = threading.Lock()

    @property
    def available(self):
        return bool(self._available and self.thread and self.thread.is_alive())

    def start(self):
        with self._start_lock:
            if self.thread is None:
                self.thread = threading.Thread(target=self._run, daemon=True, name="system-tray")
                self.thread.start()
        self.ready.wait(3)
        return self.available

    def notify(self, title, message):
        if self.available:
            self.commands.put(("notify", title, message))

    def close(self):
        if self.thread and self.thread.is_alive():
            self.commands.put(("exit",))
            if threading.current_thread() is not self.thread:
                self.thread.join(2)

    def _run(self):
        ole = ctypes.WinDLL("ole32")
        ole.CoInitializeEx.argtypes = (ctypes.c_void_p, ctypes.c_uint32)
        ole.CoInitializeEx.restype = ctypes.c_long
        initialized = False
        icon = image = stream = menu = timer = context = None
        try:
            result = ole.CoInitializeEx(None, 2)
            if result < 0:
                raise OSError("Could not initialize the tray thread")
            initialized = True
            import clr
            clr.AddReference("System.Windows.Forms")
            clr.AddReference("System.Drawing")
            from System import Array, Byte
            from System.IO import MemoryStream
            from System.Drawing import Icon
            from System.Windows.Forms import (Application, ApplicationContext, ContextMenuStrip,
                                              MouseButtons, NotifyIcon, Timer, ToolTipIcon)

            context = ApplicationContext()
            stream = MemoryStream(Array[Byte](logo.ico()))
            image = Icon(stream)
            menu = ContextMenuStrip()
            open_item = menu.Items.Add("Open Human Typer")
            exit_item = menu.Items.Add("Exit")
            def open_window(sender, event):
                self.on_action("show")
            def exit_app(sender, event):
                self.on_action("exit")
            def clicked(sender, event):
                if event.Button == MouseButtons.Left:
                    self.on_action("show")
            open_item.Click += open_window
            exit_item.Click += exit_app
            icon = NotifyIcon()
            icon.Icon = image
            icon.Text = "Human Typer — running in background"
            icon.ContextMenuStrip = menu
            icon.MouseClick += clicked
            icon.Visible = True

            def tick(sender, event):
                try:
                    while True:
                        command = self.commands.get_nowait()
                        if command[0] == "exit":
                            timer.Stop()
                            context.ExitThread()
                            return
                        if command[0] == "notify":
                            try:
                                # None avoids replacing the NotifyIcon artwork
                                # with Windows' generic blue information glyph.
                                icon.ShowBalloonTip(
                                    8000,
                                    command[1][:63],
                                    command[2][:255],
                                    getattr(ToolTipIcon, "None"),
                                )
                            except Exception:
                                log.exception("Could not show tray notification")
                except queue.Empty:
                    pass
            timer = Timer()
            timer.Interval = 50
            timer.Tick += tick
            timer.Start()
            self._available = True
            log.info("Tray icon ready")
            self.ready.set()
            Application.Run(context)
        except Exception as exc:
            self.error = str(exc)
            log.exception("System tray unavailable")
        finally:
            self._available = False
            self.ready.set()
            if timer is not None:
                timer.Stop()
                timer.Dispose()
            if icon is not None:
                icon.Visible = False
                icon.Dispose()
            if menu is not None:
                menu.Dispose()
            if image is not None:
                image.Dispose()
            if stream is not None:
                stream.Dispose()
            if context is not None:
                context.Dispose()
            if initialized:
                ole.CoUninitialize()
