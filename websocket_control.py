import json

from PySide6.QtCore import QObject, QUrl, Signal
from PySide6.QtNetwork import QHostAddress
from PySide6.QtWebSockets import QWebSocketServer

WEBSOCKET_PORT = 14023
LOCAL_HOSTS = ("localhost", "127.0.0.1")


class WebSocketControl(QObject):
    failed = Signal(str)

    def __init__(self, script_runner):
        super().__init__()
        self.script_runner = script_runner
        self.connections = set()
        self.server = QWebSocketServer("PipeMixer", QWebSocketServer.SslMode.NonSecureMode, self)
        self.server.newConnection.connect(self.accept_connection)

    def set_enabled(self, enabled):
        if not enabled:
            self.server.close()
            for connection in list(self.connections):
                connection.close()
        elif not self.server.listen(QHostAddress(QHostAddress.SpecialAddress.LocalHost), WEBSOCKET_PORT):
            self.failed.emit(f"Could not open the WebSocket on port {WEBSOCKET_PORT}: {self.server.errorString()}")

    def accept_connection(self):
        connection = self.server.nextPendingConnection()
        origin = connection.origin()
        is_foreign_website = bool(origin) and QUrl(origin).host() not in LOCAL_HOSTS
        if is_foreign_website:
            connection.abort()
            connection.deleteLater()
            return

        waiting_command_ids = set()

        def handle_message(message):
            request_id = None

            def send_reply(reply):
                if request_id is not None:
                    reply = {"id": request_id, **reply}
                connection.sendTextMessage(json.dumps(reply))

            try:
                request = json.loads(message)
                if not isinstance(request, dict) or not ("run" in request or "lua" in request):
                    raise ValueError('Send {"run": "script name"} or {"lua": "code"}')
                request_id = request.get("id")
                if "run" in request:
                    self.script_runner.run_by_name(request["run"])
                    send_reply({"error": None})
                    return
            except ValueError as error:
                send_reply({"error": str(error)})
                return

            command_id = self.script_runner.run_code(
                request["lua"],
                lambda text: send_reply({"output": text}),
                lambda error_message: send_reply({"error": error_message}),
            )
            if command_id in self.script_runner.commands:
                waiting_command_ids.add(command_id)

        def handle_disconnected():
            for command_id in waiting_command_ids:
                self.script_runner.cancel_command(command_id)
            self.connections.discard(connection)
            connection.deleteLater()

        self.connections.add(connection)
        connection.textMessageReceived.connect(handle_message)
        connection.disconnected.connect(handle_disconnected)
