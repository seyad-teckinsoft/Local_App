import shutil
from PySide6.QtCore import QObject, QProcess, Signal


class SSHManager(QObject):
    connected = Signal(dict)
    failed = Signal(dict, str)
    connecting = Signal(dict)
    disconnected = Signal()

    def __init__(self, parent=None):
        super().__init__(parent)
        self.process = None
        self.device = None

    @staticmethod
    def available():
        return shutil.which("ssh") is not None

    def connect_device(self, device):
        if not self.available():
            self.failed.emit(device, "ssh executable was not found in PATH.")
            return

        self.disconnect_device()

        self.device = device
        self.connecting.emit(device)

        self.process = QProcess(self)
        self.process.setProcessChannelMode(
            QProcess.ProcessChannelMode.SeparateChannels
        )
        self.process.finished.connect(self._finished)
        self.process.errorOccurred.connect(self._error)

        target = f'{device["user"]}@{device["host"]}'
        args = [
            "-o", "ConnectTimeout=5",
            "-o", "BatchMode=yes",
            target,
            "echo", "CONNECTED",
        ]
        self.process.start("ssh", args)

    def _finished(self, exit_code, _status):
        if not self.process:
            return

        stdout = bytes(self.process.readAllStandardOutput()).decode(
            "utf-8", errors="replace"
        )
        stderr = bytes(self.process.readAllStandardError()).decode(
            "utf-8", errors="replace"
        )

        if exit_code == 0 and "CONNECTED" in stdout:
            self.connected.emit(self.device)
        else:
            self.failed.emit(
                self.device,
                stderr.strip() or stdout.strip() or "SSH connection failed."
            )

    def _error(self, error):
        if self.device:
            self.failed.emit(
                self.device,
                f"SSH process error: {error}"
            )

    def disconnect_device(self):
        if self.process:
            if self.process.state() != QProcess.ProcessState.NotRunning:
                self.process.kill()
            self.process.deleteLater()
            self.process = None

        self.device = None
        self.disconnected.emit()
