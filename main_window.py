import ctypes
import subprocess
from pathlib import Path

from PySide6.QtCore import QEvent, QPoint, QSize, Qt, QTimer
from PySide6.QtGui import QActionGroup, QGuiApplication, QIcon, QRegion
from PySide6.QtWidgets import QApplication, QDialog, QHBoxLayout, QLabel, QMainWindow, QMenu, QMessageBox, QPushButton, QScrollArea, QSizePolicy, QSystemTrayIcon, QVBoxLayout, QWidget
from Xlib import X
from Xlib.display import Display

import hotkeys
from application_entry import quoted_launch_command
from card_controls import ReorderContainer
from device_widget import DeviceWidget
from device_dialog import DeviceDialog
from filters_window import FiltersWindow
from filters_manager_window import FiltersManagerWindow
from scripts import ScriptRunner
from scripts_window import ScriptsWindow
from store import write_file
from theme import theme
from websocket_control import WebSocketControl
from x11_window_watcher import X11WindowWatcher

STATUS_MESSAGE_MILLISECONDS = 10000
DEFAULT_WINDOW_SIZE = (900, 600)
MAXIMUM_SCREEN_PART = 0.9
STARTUP_ARGUMENT = "--startup"
THEME_CHOICES = {"system": "System", "light": "Light", "dark": "Dark"}
AUTOSTART_PATH = Path.home() / ".config" / "autostart" / "pipemixer.desktop"


class XcbClientMessage(ctypes.Structure):
    _fields_ = [
        ("response_type", ctypes.c_uint8),
        ("format", ctypes.c_uint8),
        ("sequence", ctypes.c_uint16),
        ("window", ctypes.c_uint32),
        ("type", ctypes.c_uint32),
        ("data", ctypes.c_uint32 * 5),
    ]


class MainWindow(QMainWindow):
    close_request_atoms = None

    def __init__(self, pipewire_manager):
        super().__init__()
        self.setObjectName("mainWindow")
        self.setWindowTitle("PipeMixer")
        self.pipewire_manager = pipewire_manager
        self.device_widgets = {}
        self.column_layouts = {}
        self.scroll_areas = []
        self.window_watcher = None
        if QGuiApplication.platformName() == "xcb":
            self.window_watcher = X11WindowWatcher(self)
            self.window_watcher.changed.connect(self.pause_unseen_meters)
            display = Display()
            self.close_request_atoms = (display.intern_atom("WM_PROTOCOLS"), display.intern_atom("WM_DELETE_WINDOW"))
            display.close()

        self.menuBar().setNativeMenuBar(False)
        settings_menu = self.menuBar().addMenu("Settings")
        settings_menu.setObjectName("settingsMenu")
        for setting_name, label, available in (
            ("show_peaks", "Show peak meters", True),
            ("allow_volume_boost", "Allow volume above 100%", True),
            ("hide_offline_devices", "Hide offline devices", True),
            ("close_to_tray", "Close to tray", QSystemTrayIcon.isSystemTrayAvailable()),
            ("websocket_control", "Allow control over WebSocket", True),
        ):
            setting_action = settings_menu.addAction(label)
            setting_action.setCheckable(True)
            setting_action.setChecked(pipewire_manager.store.data[setting_name])
            setting_action.setVisible(available)
            setting_action.toggled.connect(
                lambda checked, setting_name=setting_name: self.change_setting(setting_name, checked)
            )

        theme_menu = settings_menu.addMenu("Theme")
        theme_menu.setObjectName("settingsMenu")
        theme_actions = QActionGroup(self)
        for choice, label in THEME_CHOICES.items():
            theme_action = theme_menu.addAction(label)
            theme_action.setCheckable(True)
            theme_action.setChecked(pipewire_manager.store.data["theme"] == choice)
            theme_action.triggered.connect(lambda _, choice=choice: self.change_theme(choice))
            theme_actions.addAction(theme_action)

        self.autostart_action = settings_menu.addAction("Open on system startup")
        self.autostart_action.setCheckable(True)
        self.autostart_action.setChecked(AUTOSTART_PATH.exists())
        self.autostart_action.triggered.connect(self.change_autostart)
        settings_menu.addAction("Restart PipeWire").triggered.connect(self.restart_pipewire)

        windows_menu = self.menuBar().addMenu("Windows")
        windows_menu.setObjectName("windowsMenu")
        windows_menu.addAction("Manage filters").triggered.connect(self.manage_filters)
        windows_menu.addAction("Scripts and hotkeys").triggered.connect(self.edit_scripts)

        QApplication.setQuitOnLastWindowClosed(False)
        logo_icon = QIcon(str(Path(__file__).with_name("icons") / "logo.svg"))
        QApplication.setWindowIcon(logo_icon)
        self.tray_icon = QSystemTrayIcon(logo_icon, self)
        self.tray_icon.setToolTip("PipeMixer")
        self.tray_icon.activated.connect(
            lambda reason: self.bring_to_front() if reason == QSystemTrayIcon.ActivationReason.Trigger else None
        )
        tray_menu = QMenu(self)
        tray_menu.addAction(logo_icon, "Show PipeMixer").triggered.connect(self.bring_to_front)
        tray_menu.addAction("Quit").triggered.connect(self.quit_application)
        self.tray_icon.setContextMenu(tray_menu)

        status_bar = self.statusBar()
        status_bar.setSizeGripEnabled(False)
        status_bar.messageChanged.connect(lambda message: status_bar.setVisible(bool(message)))
        status_bar.hide()
        pipewire_manager.problem.connect(self.report)

        central_widget = QWidget()
        columns_layout = QHBoxLayout(central_widget)
        self.setCentralWidget(central_widget)

        for column_name, title, button_text, add_handler in (
            ("sources", "Sources", "+ Add source", self.add_source),
            ("outputs", "Outputs", "+ Add output", self.add_output),
        ):
            column_layout = QVBoxLayout()

            header_row = QHBoxLayout()
            title_label = QLabel(title)
            title_label.setObjectName(f"{column_name}Title")
            add_button = QPushButton(button_text)
            add_button.setObjectName(f"{column_name}AddButton")
            add_button.setProperty("role", "primary")
            add_button.clicked.connect(add_handler)
            header_row.addWidget(title_label)
            header_row.addStretch()
            header_row.addWidget(add_button)
            column_layout.addLayout(header_row)

            scroll_area = QScrollArea()
            scroll_area.setObjectName(f"{column_name}ScrollArea")
            scroll_area.setWidgetResizable(True)
            scroll_area.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
            # Ignore the content's preferred width so both columns share the window equally
            scroll_area.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Expanding)
            cards_container = ReorderContainer(scroll_area, self.move_device)
            cards_container.cards_layout.setSpacing(10)
            cards_container.cards_layout.addStretch()
            cards_container.setObjectName(f"{column_name}Container")
            scroll_area.setWidget(cards_container)
            column_layout.addWidget(scroll_area)
            scroll_area.verticalScrollBar().valueChanged.connect(self.pause_unseen_meters)
            scroll_area.verticalScrollBar().rangeChanged.connect(self.pause_unseen_meters)

            self.scroll_areas.append(scroll_area)
            self.column_layouts[column_name] = cards_container.cards_layout
            columns_layout.addLayout(column_layout, 1)

        window_size = QSize(*(pipewire_manager.store.data["window_size"] or DEFAULT_WINDOW_SIZE))
        self.resize(window_size.boundedTo(self.screen().availableGeometry().size() * MAXIMUM_SCREEN_PART))
        if pipewire_manager.store.data["window_maximized"]:
            self.setWindowState(Qt.WindowState.WindowMaximized)

        pipewire_manager.changed.connect(self.refresh)
        self.refresh()

        self.script_runner = ScriptRunner(pipewire_manager)
        self.websocket_control = WebSocketControl(self.script_runner)
        self.websocket_control.failed.connect(self.report)
        self.websocket_control.set_enabled(pipewire_manager.store.data["websocket_control"])
        self.hotkeys = hotkeys.create()
        self.hotkeys.activated.connect(self.script_runner.press)
        self.hotkeys.released.connect(self.script_runner.release)
        self.script_runner.failed.connect(self.report)
        self.hotkeys.failed.connect(self.report)
        QApplication.instance().aboutToQuit.connect(self.hotkeys.close)
        self.bind_hotkeys()
        self.filters_manager_window = FiltersManagerWindow(pipewire_manager)
        self.scripts_window = ScriptsWindow(pipewire_manager, self.script_runner, self.bind_hotkeys)

    def refresh(self):
        if ReorderContainer.drag_in_progress:
            self.pipewire_manager.refresh_ui()
            return

        store = self.pipewire_manager.store
        self.tray_icon.setVisible(store.data["close_to_tray"])

        for item_id in list(self.device_widgets):
            if item_id not in store.items:
                removed_widget = self.device_widgets.pop(item_id)
                removed_widget.peak_meter.set_target(None)
                removed_widget.hide()
                removed_widget.deleteLater()

        for column_name, column_items in (("sources", store.sources), ("outputs", store.outputs)):
            cards_layout = self.column_layouts[column_name]
            for position, item_id in enumerate(column_items):
                device_widget = self.device_widgets.get(item_id)
                if device_widget is None:
                    device_widget = DeviceWidget(self.pipewire_manager, item_id)
                    cards_layout.insertWidget(position, device_widget)
                    self.device_widgets[item_id] = device_widget
                else:
                    if cards_layout.indexOf(device_widget) != position:
                        cards_layout.removeWidget(device_widget)
                        cards_layout.insertWidget(position, device_widget)
                    device_widget.refresh()

                device_widget.setVisible(
                    not store.data["hide_offline_devices"] or bool(self.pipewire_manager.nodes_for_item(item_id))
                )

        QTimer.singleShot(0, self.equalize_columns)

    def report(self, message):
        print(message)
        self.statusBar().showMessage(message, STATUS_MESSAGE_MILLISECONDS)
        self.tray_icon.showMessage("PipeMixer", message)

    def bind_hotkeys(self, recording=False):
        if recording:
            self.hotkeys.bind([])  # released so that the editor can record them
            return

        self.hotkeys.bind([(script["id"], script["name"], script["hotkey"], script["hotkey_code"],
                            script["blocks_input"])
                           for script in self.pipewire_manager.store.scripts if script["hotkey_code"]])

    def edit_scripts(self):
        self.show_window(self.scripts_window)

    def manage_filters(self):
        self.show_window(self.filters_manager_window)

    def move_device(self, item_id, position):
        self.pipewire_manager.store.move_item(item_id, position)
        self.refresh()

    def change_setting(self, setting_name, value):
        self.pipewire_manager.store.set_setting(setting_name, value)
        if setting_name == "websocket_control":
            self.websocket_control.set_enabled(value)
        self.pipewire_manager.refresh_ui()

    def change_theme(self, choice):
        self.pipewire_manager.store.set_setting("theme", choice)
        theme.choose(choice)

    def change_autostart(self, enabled):
        try:
            if enabled:
                write_file(
                    AUTOSTART_PATH,
                    "[Desktop Entry]\nType=Application\nName=PipeMixer\n"
                    f"Exec={quoted_launch_command(STARTUP_ARGUMENT)}\n",
                )
            else:
                AUTOSTART_PATH.unlink(missing_ok=True)
        except OSError as error:
            self.autostart_action.setChecked(AUTOSTART_PATH.exists())
            self.report(f"Could not change the startup setting: {error}")

    def show_window(self, window):
        window.setWindowState(window.windowState() & ~Qt.WindowState.WindowMinimized)
        window.show()
        window.raise_()
        window.activateWindow()

    def bring_to_front(self):
        self.show_window(self)

    def remember_window_size(self):
        self.pipewire_manager.store.set_setting("window_maximized", self.isMaximized())
        if not self.isMaximized():
            self.pipewire_manager.store.set_setting("window_size", [self.width(), self.height()])

    def quit_application(self):
        self.remember_window_size()
        QApplication.exit()

    def pause_unseen_meters(self):
        window_handle = self.windowHandle()
        window_unseen = self.isMinimized() or window_handle is None or not window_handle.isExposed()
        covering_region = QRegion()
        if self.window_watcher is not None and not window_unseen:
            covering_region = self.window_watcher.covering_region(self)
            window_unseen = covering_region is None

        for device_widget in self.device_widgets.values():
            peak_meter = device_widget.peak_meter
            shown_region = peak_meter.visibleRegion().translated(peak_meter.mapTo(self, QPoint(0, 0)))
            peak_meter.set_paused(window_unseen or shown_region.subtracted(covering_region).isEmpty())

    def showEvent(self, event):
        super().showEvent(event)
        self.windowHandle().installEventFilter(self)

    def eventFilter(self, watched, event):
        if event.type() == QEvent.Type.Expose and watched is self.windowHandle():
            self.pause_unseen_meters()
        return super().eventFilter(watched, event)

    def changeEvent(self, event):
        super().changeEvent(event)
        if event.type() == QEvent.Type.WindowStateChange:
            self.pause_unseen_meters()

    def equalize_columns(self):
        width = max(
            area.widget().minimumSizeHint().width()
            + area.verticalScrollBar().sizeHint().width()
            + 2 * area.frameWidth()
            for area in self.scroll_areas
        )
        for area in self.scroll_areas:
            area.setMinimumWidth(width)
        self.pause_unseen_meters()

    def add_source(self):
        dialog = DeviceDialog(self.pipewire_manager, "sources", self)
        if dialog.exec() and dialog.selected_device() is not None:
            node_id, _ = dialog.selected_device()
            self.pipewire_manager.add_item(node_id, "sources")

    def add_output(self):
        dialog = DeviceDialog(self.pipewire_manager, "outputs", self)
        if not dialog.exec():
            return

        virtual_mic_name = dialog.virtual_mic_name()
        if virtual_mic_name:
            self.pipewire_manager.add_virtual_mic(virtual_mic_name)
        elif dialog.selected_device() is not None:
            node_id, port_name = dialog.selected_device()
            self.pipewire_manager.add_item(node_id, "outputs", port_name)

    def restart_pipewire(self):
        answer = QMessageBox.question(
            self,
            "Restart PipeWire",
            "Restart PipeWire?\n\n"
            "All sound and recording will be interrupted, including calls and streams. "
            "Some apps may stay silent or lose their microphone until you restart them.\n\n"
            "PipeMixer will reconnect automatically.",
        )
        if answer != QMessageBox.StandardButton.Yes:
            return

        try:
            self.pipewire_manager.restart_pipewire()
        except (OSError, subprocess.SubprocessError) as error:
            details = getattr(error, "stderr", None) or str(error)
            QMessageBox.warning(self, "Restart PipeWire", f"Could not restart PipeWire:\n{details}")

    def nativeEvent(self, event_type, message):
        if self.close_request_atoms is not None:
            client_message = XcbClientMessage.from_address(int(message))
            is_client_message = client_message.response_type & 0x7F == X.ClientMessage
            if is_client_message and (client_message.type, client_message.data[0]) == self.close_request_atoms:
                for widget in QApplication.topLevelWidgets():
                    if isinstance(widget, QDialog) and widget.isModal() and widget.isVisible():
                        widget.reject()
        return False, 0

    def closeEvent(self, event):
        self.remember_window_size()
        for window in (FiltersWindow.current, self.filters_manager_window, self.scripts_window):
            if window is not None and window.isVisible():
                window.close()

        if self.pipewire_manager.store.data["close_to_tray"] and QSystemTrayIcon.isSystemTrayAvailable():
            event.ignore()
            self.hide()
            return

        if self.filters_manager_window.busy:
            event.ignore()
            self.report("Wait until the plugins finish installing or uninstalling, then close PipeMixer")
            return

        super().closeEvent(event)
        QApplication.exit()