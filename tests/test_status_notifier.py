import unittest
from unittest.mock import Mock

from gi.repository import Gio, GLib

from linux_notch.services.status_notifier import (
    INTROSPECTION_XML,
    ITEM_INTERFACE,
    MENU_INTERFACE,
    MENU_ITEMS,
    MENU_PATH,
    StatusNotifier,
)


class StatusNotifierTests(unittest.TestCase):
    def setUp(self):
        self.actions = {
            "open": Mock(),
            "preferences": Mock(),
            "about": Mock(),
            "update": Mock(),
            "quit": Mock(),
        }
        self.notifier = StatusNotifier(
            self.actions["open"],
            self.actions["preferences"],
            self.actions["about"],
            self.actions["update"],
            self.actions["quit"],
        )

    def test_dbus_interfaces_and_menu_layout_are_valid(self):
        node = Gio.DBusNodeInfo.new_for_xml(INTROSPECTION_XML)
        self.assertEqual(
            {interface.name for interface in node.interfaces},
            {ITEM_INTERFACE, MENU_INTERFACE},
        )

        menu = GLib.Variant(
            "(u(ia{sv}av))",
            (1, self.notifier._menu_layout(0, -1)),
        )
        _revision, (root_id, _properties, children) = menu.unpack()
        self.assertEqual(root_id, 0)
        self.assertEqual(len(children), len(MENU_ITEMS))
        self.assertEqual(
            [child[1]["label"] for child in children if "label" in child[1]],
            ["Open Linux Notch", "Preferences", "About", "Quit"],
        )

    def test_status_item_properties_use_protocol_signatures(self):
        self.assertEqual(
            self.notifier._on_get_property(
                None, "", "", ITEM_INTERFACE, "ToolTip").get_type_string(),
            "(sa(iiay)ss)",
        )
        self.assertEqual(
            self.notifier._on_get_property(
                None, "", "", ITEM_INTERFACE, "Menu").unpack(),
            MENU_PATH,
        )

    def test_menu_events_dispatch_to_requested_actions(self):
        class Invocation:
            def return_value(self, value):
                self.value = value

        invocation = Invocation()
        for item_id, action in (
            (1, "open"), (2, "preferences"), (3, "about"), (7, "quit"),
        ):
            self.notifier._on_method_call(
                None,
                "",
                MENU_PATH,
                MENU_INTERFACE,
                "Event",
                GLib.Variant(
                    "(isvu)",
                    (item_id, "clicked", GLib.Variant("s", ""), 0),
                ),
                invocation,
            )
            self.actions[action].assert_called_once()
            self.actions[action].reset_mock()

    def test_update_menu_item_only_appears_when_available_and_dispatches(self):
        self.assertNotIn(
            5,
            [item[0] for item in self.notifier._menu_items()],
        )
        self.notifier.set_update_state("available", "0.2.0", 0.0)
        item = next(
            item for item in self.notifier._menu_items() if item[0] == 5)
        self.assertEqual(item[1], "Update to v0.2.0")
        self.notifier._activate_menu_item(5, "clicked")
        self.actions["update"].assert_called_once()

    def test_update_menu_item_is_disabled_after_download(self):
        self.notifier.set_update_state("downloaded", "0.2.0", 1.0)
        enabled = self.notifier._menu_properties(5)["enabled"].unpack()
        self.assertFalse(enabled)

    def test_update_state_notifies_open_menu_to_refresh_its_layout(self):
        connection = Mock()
        self.notifier._connection = connection
        self.notifier.set_update_state("available", "0.2.0", 0.0)
        connection.emit_signal.assert_called_once_with(
            None,
            MENU_PATH,
            MENU_INTERFACE,
            "LayoutUpdated",
            GLib.Variant("(ui)", (2, 0)),
        )

    def test_tray_activation_opens_the_island(self):
        class Invocation:
            def return_value(self, value):
                self.value = value

        invocation = Invocation()
        self.notifier._on_method_call(
            None,
            "",
            "/StatusNotifierItem",
            ITEM_INTERFACE,
            "Activate",
            GLib.Variant("(ii)", (0, 0)),
            invocation,
        )
        self.actions["open"].assert_called_once()


if __name__ == "__main__":
    unittest.main()
