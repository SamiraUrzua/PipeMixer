import os
import sys
from pathlib import Path

from PySide6.QtCore import QStandardPaths
from PySide6.QtNetwork import QLocalServer, QLocalSocket
from PySide6.QtWidgets import QApplication, QMessageBox

application = QApplication(sys.argv)

runtime_directory = Path(QStandardPaths.writableLocation(QStandardPaths.StandardLocation.RuntimeLocation))
server_name = str(runtime_directory / "pipemixer.socket")
running_instance = QLocalSocket()
running_instance.connectToServer(server_name)
if running_instance.waitForConnected(500):
    running_instance.write(f"{os.environ.get('XDG_ACTIVATION_TOKEN', '')}\n".encode())
    running_instance.waitForBytesWritten(500)
    sys.exit()

QLocalServer.removeServer(server_name)
instance_server = QLocalServer()
instance_server.listen(server_name)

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


def show_main_window():
    connection = instance_server.nextPendingConnection()
    connection.waitForReadyRead(500)
    activation_token = bytes(connection.readAll()).decode().strip()
    if activation_token:
        os.environ["XDG_ACTIVATION_TOKEN"] = activation_token
    main_window.hide()
    main_window.bring_to_front()


instance_server.newConnection.connect(show_main_window)
application.aboutToQuit.connect(pipewire_manager.close)
pipewire_manager.connect_to_pipewire()
main_window.show()
sys.exit(application.exec())
