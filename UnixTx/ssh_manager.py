import shutil
from PySide6.QtCore import QObject, QProcess, Signal


class SSHManager(QObject):
    connected = Signal(dict)
    failed = Signal(dict, str)
    connecting = Signal(dict)
    disconnected = Signal()
    command_started = Signal(str)
    command_output = Signal(str)
    command_finished = Signal(int, str, str)

    def __init__(self, parent=None):
        super().__init__(parent)
        self.process = None
        self.device = None
        self.command_process = None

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


    def run_command(self, command):
        """Run one command on the currently connected SSH device."""
        if not self.device:
            self.command_finished.emit(-1, "", "Not connected to a device.")
            return False

        if not self.available():
            self.command_finished.emit(-1, "", "ssh executable was not found in PATH.")
            return False

        if self.command_process and self.command_process.state() != QProcess.ProcessState.NotRunning:
            self.command_finished.emit(-1, "", "Another SSH command is already running.")
            return False

        self.command_process = QProcess(self)
        self.command_process.setProcessChannelMode(
            QProcess.ProcessChannelMode.SeparateChannels
        )
        self.command_process.readyReadStandardOutput.connect(self._command_stdout)
        self.command_process.readyReadStandardError.connect(self._command_stderr)
        self.command_process.finished.connect(self._command_finished)
        self.command_process.errorOccurred.connect(self._command_error)

        target = f'{self.device["user"]}@{self.device["host"]}'
        args = [
            "-o", "ConnectTimeout=10",
            "-o", "BatchMode=yes",
            target,
            command,
        ]

        self.command_started.emit(command)
        self.command_process.start("ssh", args)
        return True

    def _command_stdout(self):
        if not self.command_process:
            return
        text = bytes(self.command_process.readAllStandardOutput()).decode(
            "utf-8", errors="replace"
        )
        if text:
            self.command_output.emit(text.rstrip())

    def _command_stderr(self):
        if not self.command_process:
            return
        text = bytes(self.command_process.readAllStandardError()).decode(
            "utf-8", errors="replace"
        )
        if text:
            self.command_output.emit(text.rstrip())

    def _command_finished(self, exit_code, _status):
        if not self.command_process:
            return
        stdout = bytes(self.command_process.readAllStandardOutput()).decode(
            "utf-8", errors="replace"
        ).strip()
        stderr = bytes(self.command_process.readAllStandardError()).decode(
            "utf-8", errors="replace"
        ).strip()
        self.command_finished.emit(exit_code, stdout, stderr)
        self.command_process.deleteLater()
        self.command_process = None

    def _command_error(self, error):
        self.command_finished.emit(-1, "", f"SSH process error: {error}")
        if self.command_process:
            self.command_process.deleteLater()
            self.command_process = None

    def _error(self, error):
        if self.device:
            self.failed.emit(
                self.device,
                f"SSH process error: {error}"
            )

    def disconnect_device(self):
        if self.command_process:
            if self.command_process.state() != QProcess.ProcessState.NotRunning:
                self.command_process.kill()
            self.command_process.deleteLater()
            self.command_process = None

        if self.process:
            if self.process.state() != QProcess.ProcessState.NotRunning:
                self.process.kill()
            self.process.deleteLater()
            self.process = None

        self.device = None
        self.disconnected.emit()
