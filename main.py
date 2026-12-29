import locale
import os
import sys
import time
from pathlib import Path

from plugin_scan import SCAN_ARGUMENT, print_plugins

if sys.argv[1:] == [SCAN_ARGUMENT]:
    print_plugins()

os.environ.setdefault("OPENBLAS_NUM_THREADS", "1")

from PySide6.QtCore import QLockFile, QTimer
from PySide6.QtWidgets import QApplication, QMessageBox, QSystemTrayIcon

from application_entry import APPLICATION_ID, is_application_entry_installed
from remote_control import SERVER_NAME, InstanceServer, run_command, show_running_instance
from theme import theme

TRAY_WAIT_MILLISECONDS = 10000
OTHER_INSTANCE_WAIT_SECONDS = 5
SETTINGS_MESSAGE_VARIABLE = "PIPEMIXER_SETTINGS_MESSAGE"

if getattr(sys, "frozen", False):
    original_library_path = os.environ.pop("LD_LIBRARY_PATH_ORIG", None)
    os.environ.pop("LD_LIBRARY_PATH", None)
    if original_library_path:
        os.environ["LD_LIBRARY_PATH"] = original_library_path

arguments = sys.argv[1:]
if arguments and not arguments[0].startswith("-"):
    sys.exit(run_command(arguments))

if is_application_entry_installed():
    QApplication.setDesktopFileName(APPLICATION_ID)
application = QApplication(sys.argv)
locale.setlocale(locale.LC_NUMERIC, "C")
if show_running_instance():
    sys.exit()

instance_lock = QLockFile(f"{SERVER_NAME}.lock")
instance_lock.setStaleLockTime(0)
if not instance_lock.tryLock(0) and instance_lock.error() == QLockFile.LockError.LockFailedError:
    deadline = time.monotonic() + OTHER_INSTANCE_WAIT_SECONDS
    while not show_running_instance() and time.monotonic() < deadline:
        time.sleep(0.1)
    sys.exit()

instance_server = InstanceServer()

application.setStyle("Fusion")
application.styleHints().colorSchemeChanged.connect(theme.apply)
theme.apply()

try:
    from main_window import STARTUP_ARGUMENT, MainWindow
    from pipewire_manager import PipewireManager
    from store import STORE_PATH, replace_failed_settings
except (ImportError, OSError) as error:
    QMessageBox.critical(None, "PipeMixer", f"PipeMixer needs a library that is missing:\n\n{error}")
    sys.exit(1)

settings_message = os.environ.pop(SETTINGS_MESSAGE_VARIABLE, None)
try:
    pipewire_manager = PipewireManager()
    theme.choose(pipewire_manager.store.data["theme"])
    main_window = MainWindow(pipewire_manager)
except Exception as error:
    if not STORE_PATH.is_file():
        raise
    print(f"Could not open with the saved settings: {type(error).__name__}: {error}", flush=True)
    os.environ[SETTINGS_MESSAGE_VARIABLE] = replace_failed_settings()
    os.environ["PYINSTALLER_RESET_ENVIRONMENT"] = "1"
    instance_server.server.close()
    instance_lock.unlock()
    script_arguments = [] if getattr(sys, "frozen", False) else [str(Path(__file__).resolve())]
    os.execv(sys.executable, [sys.executable, *script_arguments, *arguments])

if settings_message:
    main_window.report(settings_message)
instance_server.start(main_window)
application.aboutToQuit.connect(pipewire_manager.close)
pipewire_manager.connect_to_pipewire()
try:
    pipewire_manager.store.back_up()
except OSError as error:
    main_window.report(f"Could not back up the settings: {error}")
if STARTUP_ARGUMENT in arguments and pipewire_manager.store.data["close_to_tray"]:
    QTimer.singleShot(
        TRAY_WAIT_MILLISECONDS, lambda: None if QSystemTrayIcon.isSystemTrayAvailable() else main_window.show()
    )
else:
    main_window.show()
sys.exit(application.exec())