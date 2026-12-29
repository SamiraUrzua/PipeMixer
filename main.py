import locale
import os
import sys
from pathlib import Path

from plugin_scan import SCAN_ARGUMENT, print_plugins

if sys.argv[1:] == [SCAN_ARGUMENT]:
    print_plugins()

os.environ.setdefault("OPENBLAS_NUM_THREADS", "1")

from PySide6.QtCore import QTimer
from PySide6.QtGui import QColor, QPalette
from PySide6.QtWidgets import QApplication, QMessageBox, QSystemTrayIcon

from remote_control import InstanceServer, run_command, show_running_instance

TRAY_WAIT_MILLISECONDS = 10000

if getattr(sys, "frozen", False):
    original_library_path = os.environ.pop("LD_LIBRARY_PATH_ORIG", None)
    os.environ.pop("LD_LIBRARY_PATH", None)
    if original_library_path:
        os.environ["LD_LIBRARY_PATH"] = original_library_path

arguments = sys.argv[1:]
if arguments and not arguments[0].startswith("-"):
    sys.exit(run_command(arguments))

application = QApplication(sys.argv)
locale.setlocale(locale.LC_NUMERIC, "C")
if show_running_instance():
    sys.exit()

instance_server = InstanceServer()

application.setStyle("Fusion")
palette = QPalette()
for color_role, color in (
    (QPalette.ColorRole.Window, "#0f1116"),
    (QPalette.ColorRole.WindowText, "#e8eaf0"),
    (QPalette.ColorRole.Base, "#181b23"),
    (QPalette.ColorRole.AlternateBase, "#222633"),
    (QPalette.ColorRole.Text, "#e8eaf0"),
    (QPalette.ColorRole.PlaceholderText, "#9aa2b5"),
    (QPalette.ColorRole.Button, "#222633"),
    (QPalette.ColorRole.ButtonText, "#e8eaf0"),
    (QPalette.ColorRole.BrightText, "#ffffff"),
    (QPalette.ColorRole.Light, "#414860"),
    (QPalette.ColorRole.Midlight, "#2b3040"),
    (QPalette.ColorRole.Mid, "#2c3140"),
    (QPalette.ColorRole.Dark, "#0b0d11"),
    (QPalette.ColorRole.Shadow, "#000000"),
    (QPalette.ColorRole.Highlight, "#8b93ff"),
    (QPalette.ColorRole.HighlightedText, "#0f1116"),
    (QPalette.ColorRole.ToolTipBase, "#222633"),
    (QPalette.ColorRole.ToolTipText, "#e8eaf0"),
    (QPalette.ColorRole.Link, "#8b93ff"),
):
    palette.setColor(color_role, QColor(color))
for color_role in (QPalette.ColorRole.WindowText, QPalette.ColorRole.Text, QPalette.ColorRole.ButtonText):
    palette.setColor(QPalette.ColorGroup.Disabled, color_role, QColor("#5d657a"))
application.setPalette(palette)
application.setStyleSheet(Path(__file__).with_name("style.qss").read_text())

try:
    from main_window import STARTUP_ARGUMENT, MainWindow
    from pipewire_manager import PipewireManager
except (ImportError, OSError) as error:
    QMessageBox.critical(None, "PipeMixer", f"PipeMixer needs a library that is missing:\n\n{error}")
    sys.exit(1)

pipewire_manager = PipewireManager()
main_window = MainWindow(pipewire_manager)
instance_server.start(main_window)
application.aboutToQuit.connect(pipewire_manager.close)
pipewire_manager.connect_to_pipewire()
if STARTUP_ARGUMENT in arguments and pipewire_manager.store.data["close_to_tray"]:
    QTimer.singleShot(
        TRAY_WAIT_MILLISECONDS, lambda: None if QSystemTrayIcon.isSystemTrayAvailable() else main_window.show()
    )
else:
    main_window.show()
sys.exit(application.exec())