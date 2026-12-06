"""StatusNotifierItem and DBusMenu bridge for desktop panels."""

from __future__ import annotations

from typing import Any, Callable

BUS_WATCHER = "org.kde.StatusNotifierWatcher"
WATCHER_PATH = "/StatusNotifierWatcher"
WATCHER_INTERFACE = "org.kde.StatusNotifierWatcher"
ITEM_PATH = "/StatusNotifierItem"
ITEM_INTERFACE = "org.kde.StatusNotifierItem"
MENU_PATH = "/StatusNotifierItem/Menu"
MENU_INTERFACE = "com.canonical.dbusmenu"

INTROSPECTION_XML = """
<node>
  <interface name="org.kde.StatusNotifierItem">
    <method name="ContextMenu"><arg type="i" direction="in"/><arg type="i" direction="in"/></method>
    <method name="Activate"><arg type="i" direction="in"/><arg type="i" direction="in"/></method>
    <method name="SecondaryActivate"><arg type="i" direction="in"/><arg type="i" direction="in"/></method>
    <method name="Scroll"><arg type="i" direction="in"/><arg type="s" direction="in"/></method>
    <property name="Category" type="s" access="read"/>
    <property name="Id" type="s" access="read"/>
    <property name="Title" type="s" access="read"/>
    <property name="Status" type="s" access="read"/>
    <property name="WindowId" type="i" access="read"/>
    <property name="IconName" type="s" access="read"/>
    <property name="IconPixmap" type="a(iiay)" access="read"/>
    <property name="OverlayIconName" type="s" access="read"/>
    <property name="OverlayIconPixmap" type="a(iiay)" access="read"/>
    <property name="AttentionIconName" type="s" access="read"/>
    <property name="AttentionIconPixmap" type="a(iiay)" access="read"/>
    <property name="AttentionMovieName" type="s" access="read"/>
    <property name="ToolTip" type="(sa(iiay)ss)" access="read"/>
    <property name="ItemIsMenu" type="b" access="read"/>
    <property name="Menu" type="o" access="read"/>
    <signal name="NewTitle"/>
    <signal name="NewIcon"/>
    <signal name="NewToolTip"/>
    <signal name="NewStatus"><arg type="s"/></signal>
  </interface>
  <interface name="com.canonical.dbusmenu">
    <method name="GetLayout">
      <arg type="i" direction="in"/><arg type="i" direction="in"/>
      <arg type="as" direction="in"/>
      <arg type="u" direction="out"/><arg type="(ia{sv}av)" direction="out"/>
    </method>
    <method name="GetGroupProperties">
      <arg type="ai" direction="in"/><arg type="as" direction="in"/>
      <arg type="a(ia{sv})" direction="out"/>
      <arg type="ai" direction="out"/>
    </method>
    <method name="GetProperty">
      <arg type="i" direction="in"/><arg type="s" direction="in"/>
      <arg type="v" direction="out"/>
    </method>
    <method name="Event">
      <arg type="i" direction="in"/><arg type="s" direction="in"/>
      <arg type="v" direction="in"/><arg type="u" direction="in"/>
    </method>
    <method name="EventGroup">
      <arg type="a(isvu)" direction="in"/>
      <arg type="ai" direction="out"/>
    </method>
    <method name="AboutToShow">
      <arg type="i" direction="in"/><arg type="b" direction="out"/>
    </method>
    <method name="AboutToShowGroup">
      <arg type="ai" direction="in"/>
      <arg type="ai" direction="out"/><arg type="ai" direction="out"/>
    </method>
    <property name="Version" type="u" access="read"/>
    <property name="TextDirection" type="s" access="read"/>
    <property name="Status" type="s" access="read"/>
    <property name="IconThemePath" type="s" access="read"/>
    <signal name="ItemsPropertiesUpdated">
      <arg type="a(ia{sv})"/><arg type="a(ias)"/>
    </signal>
    <signal name="LayoutUpdated"><arg type="u"/><arg type="i"/></signal>
  </interface>
</node>
"""

MENU_ITEMS = (
    (1, "Open Linux Notch", "open"),
    (2, "Preferences", "preferences"),
    (3, "About", "about"),
    (4, "", "separator"),
    (7, "Quit", "quit"),
)


class StatusNotifier:
    """Exports a small SNI item and menu when a panel watcher is available."""

    def __init__(
        self,
        on_open: Callable[[], None],
        on_preferences: Callable[[], None],
        on_about: Callable[[], None],
        on_update: Callable[[], None],
        on_quit: Callable[[], None],
    ) -> None:
        import gi

        gi.require_version("Gio", "2.0")
        from gi.repository import Gio, GLib

        self._gio = Gio
        self._glib = GLib
        self._actions = {
            "open": on_open,
            "preferences": on_preferences,
            "about": on_about,
            "update": on_update,
            "quit": on_quit,
        }
        self._connection: Any | None = None
        self._node_info = Gio.DBusNodeInfo.new_for_xml(INTROSPECTION_XML)
        self._registration_ids: list[int] = []
        self._watch_id = 0
        self._registered = False
        self._registering = False
        self._menu_revision = 1
        self._update_state = "idle"
        self._update_version: str | None = None
        self._update_progress = 0.0

    def set_update_state(
        self, state: str, version: str | None, progress: float,
    ) -> None:
        if state not in {"idle", "available", "downloading", "downloaded", "error"}:
            raise ValueError(f"Unknown update state: {state}")
        values = (state, version, progress)
        if values == (self._update_state, self._update_version, self._update_progress):
            return
        self._update_state, self._update_version, self._update_progress = values
        self._menu_revision += 1
        if self._connection is not None:
            self._connection.emit_signal(
                None,
                MENU_PATH,
                MENU_INTERFACE,
                "LayoutUpdated",
                self._glib.Variant("(ui)", (self._menu_revision, 0)),
            )

    def start(self) -> None:
        if self._connection is not None:
            return
        try:
            self._connection = self._gio.bus_get_sync(
                self._gio.BusType.SESSION, None)
        except self._glib.Error as error:
            raise RuntimeError(
                f"Could not connect Linux Notch to the session bus: {error}") from error

        for path, interface_name in (
            (ITEM_PATH, ITEM_INTERFACE),
            (MENU_PATH, MENU_INTERFACE),
        ):
            try:
                interface = next(
                    item for item in self._node_info.interfaces
                    if item.name == interface_name
                )
                registration_id = self._connection.register_object(
                    path, interface, self._on_method_call,
                    self._on_get_property, None,
                )
            except self._glib.Error as error:
                self.stop()
                raise RuntimeError(
                    f"Could not export desktop tray interface {interface_name}: {error}"
                ) from error
            if not registration_id:
                self.stop()
                raise RuntimeError(
                    f"Could not export desktop tray interface {interface_name}")
            self._registration_ids.append(registration_id)

        self._watch_id = self._gio.bus_watch_name_on_connection(
            self._connection,
            BUS_WATCHER,
            self._gio.BusNameWatcherFlags.NONE,
            self._on_watcher_appeared,
            self._on_watcher_vanished,
        )

    def _on_watcher_appeared(self, _connection: Any, _name: str, _owner: str) -> None:
        if self._connection is None or self._registered or self._registering:
            return
        self._registering = True
        self._connection.call(
            BUS_WATCHER,
            WATCHER_PATH,
            WATCHER_INTERFACE,
            "RegisterStatusNotifierItem",
            self._glib.Variant("(s)", (ITEM_PATH,)),
            None,
            self._gio.DBusCallFlags.NONE,
            3000,
            None,
            self._on_registration_complete,
            None,
        )

    def _on_registration_complete(
        self, connection: Any, result: Any, _user_data: Any,
    ) -> None:
        self._registering = False
        try:
            connection.call_finish(result)
        except self._glib.Error as error:
            print(f"[linux-notch] Could not register tray icon: {error}", flush=True)
            return
        self._registered = True

    def _on_watcher_vanished(self, _connection: Any, _name: str) -> None:
        self._registered = False
        self._registering = False

    def _on_get_property(
        self,
        _connection: Any,
        _sender: str,
        _object_path: str,
        interface_name: str,
        property_name: str,
    ) -> Any:
        if interface_name == ITEM_INTERFACE:
            properties = {
                "Category": ("s", "ApplicationStatus"),
                "Id": ("s", "linux-notch"),
                "Title": ("s", "Linux Notch"),
                "Status": ("s", "Active"),
                "WindowId": ("i", 0),
                "IconName": ("s", "linux-notch"),
                "IconPixmap": ("a(iiay)", []),
                "OverlayIconName": ("s", ""),
                "OverlayIconPixmap": ("a(iiay)", []),
                "AttentionIconName": ("s", ""),
                "AttentionIconPixmap": ("a(iiay)", []),
                "AttentionMovieName": ("s", ""),
                "ToolTip": (
                    "(sa(iiay)ss)",
                    ("linux-notch", [], "Linux Notch", "Open or manage Linux Notch"),
                ),
                "ItemIsMenu": ("b", False),
                "Menu": ("o", MENU_PATH),
            }
        elif interface_name == MENU_INTERFACE:
            properties = {
                "Version": ("u", 3),
                "TextDirection": ("s", "ltr"),
                "Status": ("s", "normal"),
                "IconThemePath": ("s", ""),
            }
        else:
            raise KeyError(f"Unknown interface {interface_name}")
        signature, value = properties[property_name]
        return self._glib.Variant(signature, value)

    def _menu_items(self) -> tuple[tuple[int, str, str], ...]:
        items = list(MENU_ITEMS[:4])
        if self._update_state != "idle":
            if self._update_state == "downloading":
                label = f"Downloading update ({round(self._update_progress * 100)}%)"
            elif self._update_state == "downloaded":
                label = f"Update v{self._update_version} downloaded - restart to install"
            elif self._update_state == "error":
                label = "Retry update download"
            else:
                label = f"Update to v{self._update_version}"
            items.extend(((5, label, "update"), (6, "", "separator")))
        items.append(MENU_ITEMS[-1])
        return tuple(items)

    def _menu_properties(self, item_id: int) -> dict[str, Any]:
        if item_id == 0:
            return {
                "children-display": self._glib.Variant("s", "submenu"),
            }
        _item_id, label, action = next(
            item for item in self._menu_items() if item[0] == item_id)
        if action == "separator":
            return {
                "type": self._glib.Variant("s", "separator"),
                "visible": self._glib.Variant("b", True),
            }
        enabled = action != "update" or self._update_state in ("available", "error")
        return {
            "label": self._glib.Variant("s", label),
            "enabled": self._glib.Variant("b", enabled),
            "visible": self._glib.Variant("b", True),
        }

    def _menu_layout(self, parent_id: int, depth: int) -> tuple[int, dict, list[Any]]:
        children = []
        if parent_id == 0 and depth != 0:
            for item_id, _label, _action in self._menu_items():
                children.append(self._glib.Variant(
                    "(ia{sv}av)",
                    (item_id, self._menu_properties(item_id), []),
                ))
        return parent_id, {}, children

    def _activate_menu_item(self, item_id: int, event_id: str) -> None:
        if event_id != "clicked":
            return
        for candidate_id, _label, action in self._menu_items():
            if candidate_id == item_id:
                if action == "update" and self._update_state not in {
                    "available", "error",
                }:
                    return
                callback = self._actions.get(action)
                if callback is not None:
                    callback()
                return

    def _on_method_call(
        self,
        _connection: Any,
        _sender: str,
        object_path: str,
        interface_name: str,
        method_name: str,
        parameters: Any,
        invocation: Any,
    ) -> None:
        if interface_name == ITEM_INTERFACE:
            if method_name in {"Activate", "SecondaryActivate"}:
                self._actions["open"]()
            invocation.return_value(None)
            return

        if object_path != MENU_PATH or interface_name != MENU_INTERFACE:
            invocation.return_dbus_error(
                "org.freedesktop.DBus.Error.UnknownMethod",
                f"Unknown method {method_name}",
            )
            return

        values = parameters.unpack()
        if method_name == "GetLayout":
            parent_id, _depth, _properties = values
            invocation.return_value(self._glib.Variant(
                "(u(ia{sv}av))",
                (self._menu_revision, self._menu_layout(parent_id, _depth)),
            ))
        elif method_name == "GetGroupProperties":
            ids, _requested = values
            items = [
                (item_id, self._menu_properties(item_id))
                for item_id in ids
                if item_id in {row[0] for row in self._menu_items()}
            ]
            invocation.return_value(self._glib.Variant("(a(ia{sv})ai)", (items, [])))
        elif method_name == "GetProperty":
            item_id, name = values
            properties = self._menu_properties(item_id)
            if name not in properties:
                invocation.return_dbus_error(
                    "com.canonical.dbusmenu.Error.NotFound",
                    f"Unknown menu property {name}",
                )
                return
            invocation.return_value(self._glib.Variant("(v)", (properties[name],)))
        elif method_name == "Event":
            item_id, event_id, _data, _timestamp = values
            self._activate_menu_item(item_id, event_id)
            invocation.return_value(None)
        elif method_name == "EventGroup":
            events, = values
            for item_id, event_id, _data, _timestamp in events:
                self._activate_menu_item(item_id, event_id)
            invocation.return_value(self._glib.Variant("(ai)", ([],)))
        elif method_name == "AboutToShow":
            invocation.return_value(self._glib.Variant("(b)", (False,)))
        elif method_name == "AboutToShowGroup":
            invocation.return_value(self._glib.Variant("(aiai)", ([], [])))
        else:
            invocation.return_dbus_error(
                "org.freedesktop.DBus.Error.UnknownMethod",
                f"Unknown method {method_name}",
            )

    def stop(self) -> None:
        if self._connection is not None:
            for registration_id in self._registration_ids:
                self._connection.unregister_object(registration_id)
            self._registration_ids.clear()
        if self._watch_id:
            self._gio.bus_unwatch_name(self._watch_id)
            self._watch_id = 0
        self._connection = None
        self._registered = False
        self._registering = False
