import json
import os
from pathlib import Path

from PySide6.QtCore import QCoreApplication, QObject, QStandardPaths
from PySide6.QtNetwork import QLocalServer, QLocalSocket

SERVER_NAME = str(
    Path(QStandardPaths.writableLocation(QStandardPaths.StandardLocation.RuntimeLocation)) / "pipemixer.socket"
)
SOCKET_TIMEOUT_MILLISECONDS = 500
REPLY_TIMEOUT_MILLISECONDS = 5000


def connect_to_running_instance():
    connection = QLocalSocket()
    connection.connectToServer(SERVER_NAME)
    return connection if connection.waitForConnected(SOCKET_TIMEOUT_MILLISECONDS) else None


def show_running_instance():
    connection = connect_to_running_instance()
    if connection is None:
        return False

    request = {"activation_token": os.environ.get("XDG_ACTIVATION_TOKEN", "")}
    connection.write(f"{json.dumps(request)}\n".encode())
    connection.waitForBytesWritten(SOCKET_TIMEOUT_MILLISECONDS)
    return True


def run_command(arguments):
    if len(arguments) != 2 or arguments[0] != "run":
        return 'Usage: pipemixer run "script name"'

    application = QCoreApplication([])
    connection = connect_to_running_instance()
    if connection is None:
        return "PipeMixer is not running"

    connection.write(f"{json.dumps({'run': arguments[1]})}\n".encode())
    connection.waitForBytesWritten(SOCKET_TIMEOUT_MILLISECONDS)
    while not connection.canReadLine() and connection.waitForReadyRead(REPLY_TIMEOUT_MILLISECONDS):
        pass
    reply = bytes(connection.readLine()).decode()
    return json.loads(reply)["error"] if reply else "PipeMixer did not answer"


class InstanceServer(QObject):
    def __init__(self):
        super().__init__()
        self.main_window = None
        QLocalServer.removeServer(SERVER_NAME)
        self.server = QLocalServer(self)
        self.server.listen(SERVER_NAME)

    def start(self, main_window):
        self.main_window = main_window
        self.server.newConnection.connect(self.handle_request)

    def handle_request(self):
        connection = self.server.nextPendingConnection()
        while not connection.canReadLine() and connection.waitForReadyRead(SOCKET_TIMEOUT_MILLISECONDS):
            pass
        request = json.loads(bytes(connection.readLine()).decode() or "{}")

        if "run" in request:
            error_message = None
            try:
                self.main_window.script_runner.run_by_name(request["run"])
            except ValueError as error:
                error_message = str(error)
            connection.write(f"{json.dumps({'error': error_message})}\n".encode())
            connection.waitForBytesWritten(SOCKET_TIMEOUT_MILLISECONDS)
        else:
            if request.get("activation_token"):
                os.environ["XDG_ACTIVATION_TOKEN"] = request["activation_token"]
            self.main_window.hide()
            self.main_window.bring_to_front()
        connection.deleteLater()
