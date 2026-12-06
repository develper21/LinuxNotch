"""The collapsed island: Mochi, clock, and battery status."""

from __future__ import annotations

import math
import time
from datetime import datetime

import cairo
import gi

gi.require_version("Gtk", "4.0")
from gi.repository import GLib, Gtk, Pango  # noqa: E402

from linux_notch.services.power import CHARGING, DISCHARGING, FULL  # noqa: E402
from linux_notch.services.spectrum import SpectrumSource  # noqa: E402
from linux_notch.ui.equalizer import BAR_COUNT, Equalizer  # noqa: E402
from linux_notch.ui.mochi import MochiWidget  # noqa: E402


STATUS_ROTATION_SECONDS = 5


def visualizer_capture_enabled(
    status: str,
    closed_visible: bool,
    mode: str,
) -> bool:
    return (
        status == "Playing"
        and closed_visible
        and mode in {"auto", "real"}
    )


def format_pill_status(now: datetime, clock_24h: bool, power=None,
                       show_battery: bool = False) -> str:
    if (
        show_battery
        and power is not None
        and power.available
        and power.percentage >= 0
    ):
        state = {
            CHARGING: "Charging",
            DISCHARGING: "On battery",
            FULL: "Full",
        }.get(power.state, "Battery")
        return f"{power.percentage:.0f}% · {state}"

    time_format = "%H:%M" if clock_24h else "%I:%M %p"
    return f"{now.strftime(time_format)} · {now.strftime('%b %d')}"


class UpdateIndicator(Gtk.DrawingArea):
    def __init__(self):
        super().__init__()
        self.set_content_width(18)
        self.set_content_height(18)
        self.set_size_request(18, 18)
        self.set_valign(Gtk.Align.CENTER)
        self.set_tooltip_text("Linux Notch update status")
        self._state = "idle"
        self._progress = 0.0
        self._version: str | None = None
        self._message: str | None = None
        self.set_draw_func(self._draw)
        click = Gtk.GestureClick()
        click.set_propagation_phase(Gtk.PropagationPhase.CAPTURE)
        click.connect("pressed", self._block_click)
        self.add_controller(click)
        self.set_visible(False)

    def set_update_state(
        self,
        state: str,
        version: str | None,
        progress: float,
        message: str | None,
    ) -> None:
        self._state = state
        self._version = version
        self._progress = min(1.0, max(0.0, progress))
        self._message = message
        self.set_visible(state != "idle")
        if state == "available":
            tooltip = f"Linux Notch v{version} update available. Use the tray menu to update."
        elif state == "downloading":
            tooltip = f"Downloading Linux Notch v{version}: {round(self._progress * 100)}%"
        elif state == "downloaded":
            tooltip = f"Linux Notch v{version} downloaded. Restart to install."
        elif state == "error":
            tooltip = f"Linux Notch update failed: {message or 'download error'}"
        else:
            tooltip = "Linux Notch update status"
        self.set_tooltip_text(tooltip)
        self.queue_draw()

    def _block_click(self, gesture, _presses: int, _x: float, _y: float) -> None:
        gesture.set_state(Gtk.EventSequenceState.CLAIMED)

    def _draw(self, _area, cr, width: int, height: int) -> None:
        center_x, center_y = width / 2, height / 2
        if self._state in {"downloading", "downloaded", "error"}:
            cr.set_line_width(1.8)
            cr.set_line_cap(cairo.LINE_CAP_ROUND)
            cr.set_source_rgba(0.18, 0.22, 0.20, 0.85)
            cr.arc(center_x, center_y, 7.2, 0, math.tau)
            cr.stroke()
            progress = 1.0 if self._state == "downloaded" else self._progress
            if self._state == "error":
                cr.set_source_rgb(0.92, 0.25, 0.28)
                progress = 1.0
            else:
                cr.set_source_rgb(0.22, 0.82, 0.48)
            if progress > 0:
                cr.arc(
                    center_x,
                    center_y,
                    7.2,
                    -math.pi / 2,
                    -math.pi / 2 + math.tau * progress,
                )
                cr.stroke()

        cr.set_source_rgb(0.95, 0.24, 0.27)
        cr.set_line_width(2.0)
        cr.set_line_cap(cairo.LINE_CAP_ROUND)
        cr.set_line_join(cairo.LINE_JOIN_ROUND)
        cr.move_to(center_x, 3.2)
        cr.line_to(center_x, 10.1)
        cr.move_to(center_x - 3.0, 7.6)
        cr.line_to(center_x, 10.6)
        cr.line_to(center_x + 3.0, 7.6)
        cr.move_to(center_x - 4.0, 13.1)
        cr.line_to(center_x + 4.0, 13.1)
        cr.stroke()


class Pill(Gtk.Box):
    def __init__(self, cfg: dict, power=None, media=None,
                 weather=None, system=None, on_visualizer_status=None):
        super().__init__(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
        self.add_css_class("pill")
        self.set_size_request(240, 32)
        self.cfg = cfg
        self.power = power
        self.media = media
        self.weather = weather
        self.system = system
        self.on_visualizer_status = on_visualizer_status
        self._surface_visible = False
        self._spectrum_error = ""
        self.visualizer_status = "Real audio: waiting for local music playback"
        self._showing_battery = False
        self._last_status_change = 0.0
        self._status_index = 0
        self._status_timer = 0
        self._weather_temp = ""
        self._weather_desc = ""
        self._cpu_percent = 0
        self._ram_percent = 0
        self.mochi = MochiWidget(cfg)
        self.mochi.set_content_width(28)
        self.mochi.set_content_height(28)
        self.mochi.set_size_request(28, 28)
        self.status = Gtk.Label()
        self.status.add_css_class("pill-status")
        self.status.set_hexpand(True)
        self.status.set_halign(Gtk.Align.CENTER)
        self.status.set_ellipsize(Pango.EllipsizeMode.END)
        self.center = Gtk.Stack()
        self.center.set_hexpand(True)
        self.center.set_halign(Gtk.Align.FILL)
        self.center.set_valign(Gtk.Align.CENTER)
        self.center.add_named(self.status, "status")
        self.equalizer = Equalizer(on_idle=self._on_equalizer_idle)
        self.spectrum = SpectrumSource(
            BAR_COUNT,
            self._on_spectrum_levels,
            self._on_spectrum_failed,
        )
        self.center.add_named(self.equalizer, "equalizer")
        self.center.set_visible_child_name("status")
        self.update_indicator = UpdateIndicator()
        self.launcher = Gtk.Button()
        self.launcher.add_css_class("launcher-button")
        self.launcher.set_icon_name("view-grid-symbolic")
        self.launcher.set_tooltip_text("Open feature selector")

        self.append(self.mochi)
        self.append(self.center)
        self.append(self.update_indicator)
        self.append(self.launcher)
        self.connect("map", lambda *_: self._on_map())
        self.connect("unmap", lambda *_: self._on_unmap())
        if self.power is not None:
            self.power.connect("changed", lambda *_: self._refresh_status())
        if self.weather is not None:
            self.weather.connect("changed", self._on_weather_changed)
        if self.system is not None:
            self.system.connect("changed", self._on_system_changed)
        if self.media is not None:
            self.media.connect("changed", lambda *_: self.refresh_media())
            self.media.connect("art-ready", lambda *_: self.refresh_media())
        self._refresh_status()
        self.refresh_media()

    def _refresh_status(self) -> None:
        options = self._status_options()
        self._status_index %= len(options)
        selected = options[self._status_index]
        now = datetime.now()
        if selected == "battery":
            label = format_pill_status(
                now, self.cfg.get("clock_24h", True), self.power,
                show_battery=True)
        elif selected == "weather":
            if self._weather_temp and self._weather_temp != "—":
                label = f"{self._weather_temp} · {self._weather_desc}"
            else:
                label = self._weather_desc or "Weather loading"
        elif selected == "cpu":
            label = f"CPU {self._cpu_percent}%"
        elif selected == "ram":
            label = f"RAM {self._ram_percent}%"
        else:
            label = format_pill_status(
                now, self.cfg.get("clock_24h", True))
        self.status.set_label(label)

    def _status_options(self) -> list[str]:
        options = ["clock"]
        if (
            self.power is not None
            and self.power.available
            and self.power.percentage >= 0
        ):
            options.append("battery")
        if self.weather is not None:
            options.append("weather")
        if self.system is not None:
            options.extend(("cpu", "ram"))
        return options

    def _on_weather_changed(self, _service, temp: str, desc: str, _icon: str):
        self._weather_temp = temp
        self._weather_desc = desc
        self._refresh_status()

    def _on_system_changed(self, _service, cpu: int, ram: int, _ram_gib: float):
        self._cpu_percent = cpu
        self._ram_percent = ram
        self.mochi.set_system_load(cpu, ram)
        self._refresh_status()

    def _start_status_timer(self) -> None:
        if self._status_timer:
            return
        if self.weather is not None:
            self.weather.request()
        if self.system is not None:
            self.system.start()
        self._last_status_change = time.monotonic()
        self._refresh_status()
        self._status_timer = GLib.timeout_add_seconds(1, self._tick_status)
        self.update_visualizer()

    def _tick_status(self) -> bool:
        now = time.monotonic()
        if now - self._last_status_change >= STATUS_ROTATION_SECONDS:
            options = self._status_options()
            self._status_index = (self._status_index + 1) % len(options)
            self._showing_battery = options[self._status_index] == "battery"
            self._last_status_change = now
        self._refresh_status()
        return GLib.SOURCE_CONTINUE

    def _stop_status_timer(self) -> None:
        if self._status_timer:
            GLib.source_remove(self._status_timer)
            self._status_timer = 0
        if self.system is not None:
            self.system.stop()

    def _on_equalizer_idle(self) -> None:
        if self.equalizer.playback_status != "Playing":
            self.center.set_visible_child_name("status")

    def refresh_media(self) -> None:
        player = getattr(self.media, "active", None)
        status = player.status if player is not None else "Stopped"
        self.mochi.set_dancing(status == "Playing")
        self.equalizer.set_artwork(
            player.art_path if player is not None else None)
        show_equalizer = self.equalizer.set_playback_status(status)
        self.update_visualizer(status)
        self.center.set_visible_child_name(
            "equalizer" if show_equalizer else "status")

    def update_visualizer(self, status: str | None = None) -> None:
        player = getattr(self.media, "active", None)
        status = status or (player.status if player is not None else "Stopped")
        mode = self.cfg.get("viz_mode", "auto")
        if mode not in {"auto", "real", "synthetic"}:
            mode = "auto"
        should_run = visualizer_capture_enabled(
            status,
            self._surface_visible and self.get_mapped(),
            mode,
        )
        if should_run:
            if not self.spectrum.running:
                self._spectrum_error = ""
                self.equalizer.external = None
                self.spectrum.start()
            if self.spectrum.running and not self._spectrum_error:
                self._set_visualizer_status(
                    "Real audio: connecting; synthetic animation is active"
                )
            return

        self.spectrum.stop()
        self.equalizer.external = None
        if mode == "synthetic":
            message = "Real audio: synthetic mode selected"
        elif status == "Paused":
            message = "Real audio: stopped while music is paused"
        elif status == "Playing":
            message = "Real audio: stopped while the notch is open or hidden"
        else:
            message = "Real audio: waiting for local music playback"
        self._set_visualizer_status(message)

    def _on_spectrum_levels(self, levels: list[float]) -> None:
        if (
            not self._surface_visible
            or not self.get_mapped()
            or self.equalizer.playback_status != "Playing"
        ):
            return
        self.equalizer.external = levels
        self._spectrum_error = ""
        self._set_visualizer_status("Real audio: active")

    def _on_spectrum_failed(self, reason: str) -> None:
        self._spectrum_error = reason
        self.equalizer.external = None
        mode = self.cfg.get("viz_mode", "auto")
        self._set_visualizer_status(
            f"Real audio unavailable; synthetic fallback ({reason})"
            if mode != "synthetic"
            else "Real audio: synthetic mode selected"
        )

    def _set_visualizer_status(self, message: str) -> None:
        if message == self.visualizer_status:
            return
        self.visualizer_status = message
        if self.on_visualizer_status is not None:
            self.on_visualizer_status(message)

    def _on_map(self) -> None:
        self._start_status_timer()
        self.update_visualizer()

    def _on_unmap(self) -> None:
        self._stop_status_timer()
        self.spectrum.stop()
        self.equalizer.external = None
        self.update_visualizer()

    def stop_visualizer(self) -> None:
        self._surface_visible = False
        self.spectrum.stop()
        self.equalizer.external = None
        self.equalizer.set_surface_visible(False)
        self._stop_status_timer()

    def set_surface_visible(self, visible: bool) -> None:
        self._surface_visible = visible
        self.equalizer.set_surface_visible(visible)
        if visible:
            if self.weather is not None:
                self.weather.request()
            if self.system is not None:
                self.system.start()
            self.refresh_media()
        else:
            self._stop_status_timer()
            if self.system is not None:
                self.system.stop()
            self.update_visualizer()

    def show_activity(self, activity: dict | None):
        self.mochi.show_activity(activity)

    def set_update_state(
        self,
        state: str,
        version: str | None,
        progress: float,
        message: str | None,
    ) -> None:
        self.update_indicator.set_update_state(
            state, version, progress, message)
