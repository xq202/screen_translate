"""Single-instance IPC over QLocalServer / QLocalSocket."""

from __future__ import annotations

import os
from PyQt6.QtCore import QObject, pyqtSignal
from PyQt6.QtNetwork import QLocalServer, QLocalSocket


def get_server_name() -> str:
    uid = os.getuid() if hasattr(os, "getuid") else 0
    return f"screen-translate-ipc-{uid}"


def send_ipc_command(command: str, timeout_ms: int = 800) -> bool:
    """Send a command to a running daemon instance. Returns True if delivered."""
    socket = QLocalSocket()
    socket.connectToServer(get_server_name())
    if not socket.waitForConnected(timeout_ms):
        return False
    socket.write((command.strip() + "\n").encode("utf-8"))
    socket.flush()
    socket.waitForBytesWritten(timeout_ms)
    socket.waitForReadyRead(timeout_ms)
    socket.disconnectFromServer()
    return True


class IpcServer(QObject):
    """Receives commands from CLI trigger invocations."""

    command_received = pyqtSignal(str)

    def __init__(self, parent: QObject | None = None) -> None:
        super().__init__(parent)
        self._server = QLocalServer(self)
        self._server.newConnection.connect(self._on_new_connection)

    def start(self) -> bool:
        name = get_server_name()
        if self._server.listen(name):
            return True
        # Clean up stale socket if previous process crashed
        QLocalServer.removeServer(name)
        return self._server.listen(name)

    def stop(self) -> None:
        self._server.close()

    def _on_new_connection(self) -> None:
        while self._server.hasPendingConnections():
            sock = self._server.nextPendingConnection()
            if sock is None:
                continue
            sock.readyRead.connect(lambda s=sock: self._read_socket(s))
            sock.disconnected.connect(sock.deleteLater)

    def _read_socket(self, sock: QLocalSocket) -> None:
        raw = bytes(sock.readAll()).decode("utf-8", errors="ignore")
        for line in raw.splitlines():
            cmd = line.strip().upper()
            if cmd:
                self.command_received.emit(cmd)
        sock.write(b"OK\n")
        sock.flush()
        sock.disconnectFromServer()
