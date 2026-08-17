import os
import shutil
from PySide6.QtCore import QObject, QProcess, Signal


class TransferManager(QObject):
    started = Signal(str, str)
    output = Signal(str)
    finished = Signal(bool, str)

    def __init__(self, parent=None):
        super().__init__(parent)
        self.process = None

    @staticmethod
    def available():
        return shutil.which("scp") is not None

    def transfer(self, source, device, remote_path):
        if not self.available():
            self.finished.emit(False, "scp executable was not found in PATH.")
            return False

        if self.process and self.process.state() != QProcess.ProcessState.NotRunning:
            self.finished.emit(False, "A transfer is already running.")
            return False

        target = f'{device["user"]}@{device["host"]}:{remote_path}'
        args = [
            "-o", "BatchMode=yes",
            "-o", "ConnectTimeout=10",
        ]

        if os.path.isdir(source):
            args.append("-r")

        args.extend([source, target])

        self.process = QProcess(self)
        self.process.setProcessChannelMode(
            QProcess.ProcessChannelMode.SeparateChannels
        )

        self.process.readyReadStandardError.connect(self._read_stderr)
        self.process.finished.connect(
            lambda code, status: self._finished(code, source, target)
        )
        self.process.errorOccurred.connect(self._error)

        self.started.emit(source, target)
        self.process.start("scp", args)
        return True

    def _read_stderr(self):
        if not self.process:
            return

        text = bytes(
            self.process.readAllStandardError()
        ).decode("utf-8", errors="replace")

        if text.strip():
            self.output.emit(text.rstrip())

    def _finished(self, code, source, target):
        if code == 0:
            self.finished.emit(
                True,
                f"Transfer completed:\n{source}\n-> {target}"
            )
        else:
            self.finished.emit(
                False,
                f"Transfer failed:\n{source}\n-> {target}"
            )

        self._cleanup()

    def _error(self, error):
        self.finished.emit(False, f"SCP process error: {error}")
        self._cleanup()

    def cancel(self):
        if self.process and self.process.state() != QProcess.ProcessState.NotRunning:
            self.process.kill()
            self.finished.emit(False, "Transfer cancelled.")
            self._cleanup()

    def _cleanup(self):
        if self.process:
            self.process.deleteLater()
            self.process = None
