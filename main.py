import os
import sys
from pathlib import Path

from PySide6.QtWidgets import QApplication, QMessageBox

from remote_control import InstanceServer, run_command, show_running_instance

if getattr(sys, "frozen", False):
    original_library_path = os.environ.pop("LD_LIBRARY_PATH_ORIG", None)
    os.environ.pop("LD_LIBRARY_PATH", None)
    if original_library_path:
        os.environ["LD_LIBRARY_PATH"] = original_library_path

arguments = sys.argv[1:]
if arguments and not arguments[0].startswith("-"):
    sys.exit(run_command(arguments))

application = QApplication(sys.argv)
if show_running_instance():
    sys.exit()

instance_server = InstanceServer()

application.setStyle("Fusion")
application.setStyleSheet(Path(__file__).with_name("style.qss").read_text())

try:
    from main_window import MainWindow
    from pipewire_manager import PipewireManager
except (ImportError, OSError) as error:
    QMessageBox.critical(None, "PipeMixer", f"PipeMixer needs a library that is missing:\n\n{error}")
    sys.exit(1)

pipewire_manager = PipewireManager()
main_window = MainWindow(pipewire_manager)
instance_server.start(main_window)
application.aboutToQuit.connect(pipewire_manager.close)
pipewire_manager.connect_to_pipewire()
main_window.show()
sys.exit(application.exec())