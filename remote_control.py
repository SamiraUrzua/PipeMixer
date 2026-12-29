import json
import os
import signal
import sys
import time
from pathlib import Path

from PySide6.QtCore import QCoreApplication, QObject, QStandardPaths
from PySide6.QtNetwork import QLocalServer, QLocalSocket

SERVER_NAME = str(
    Path(QStandardPaths.writableLocation(QStandardPaths.StandardLocation.RuntimeLocation)) / "pipemixer.socket"
)
SOCKET_TIMEOUT_MILLISECONDS = 500
REPLY_TIMEOUT_MILLISECONDS = 5000
NO_TIMEOUT = -1
USAGE = """Usage:
  pipemixer run "script name"   Run a saved script
  pipemixer lua "code"          Run Lua code, with the names of your devices as inputs
  pipemixer lua -               Run Lua code from the standard input

Example:
  pipemixer lua 'input.device("Firefox").volume = 50'"""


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
    if len(arguments) != 2 or arguments[0] not in ("run", "lua"):
        return USAGE

    command, argument = arguments
    if command == "lua" and argument == "-":
        argument = sys.stdin.read()
    signal.signal(signal.SIGINT, signal.SIG_DFL)
    application = QCoreApplication([])
    connection = connect_to_running_instance()
    if connection is None:
        return "PipeMixer is not running"

    connection.write(f"{json.dumps({command: argument})}\n".encode())
    connection.waitForBytesWritten(SOCKET_TIMEOUT_MILLISECONDS)
    reply_timeout = NO_TIMEOUT if command == "lua" else REPLY_TIMEOUT_MILLISECONDS
    while True:
        while not connection.canReadLine():
            if not connection.waitForReadyRead(reply_timeout):
                return "PipeMixer did not answer"
        reply = json.loads(bytes(connection.readLine()).decode())
        if "error" in reply:
            return reply["error"]
        print(reply["output"], flush=True)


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
        deadline = time.monotonic() + SOCKET_TIMEOUT_MILLISECONDS / 1000
        while not connection.canReadLine() and time.monotonic() < deadline:
            if not connection.waitForReadyRead(SOCKET_TIMEOUT_MILLISECONDS):
                break
        try:
            request = json.loads(bytes(connection.readLine()).decode() or "{}")
        except ValueError:
            request = None
        if not isinstance(request, dict):
            connection.abort()
            connection.deleteLater()
            return

        if "lua" in request:
            def send_reply(reply):
                connection.write(f"{json.dumps(reply)}\n".encode())
                connection.flush()

            def finish(error_message):
                send_reply({"error": error_message})
                connection.disconnectFromServer()

            script_runner = self.main_window.script_runner
            connection.disconnected.connect(connection.deleteLater)
            command_id = script_runner.run_code(request["lua"], lambda text: send_reply({"output": text}), finish)
            connection.disconnected.connect(lambda: script_runner.cancel_command(command_id))
            return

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