from PySide6.QtWidgets import (
    QDialog,
    QDialogButtonBox,
    QFormLayout,
    QGroupBox,
    QLabel,
    QLineEdit,
    QMessageBox,
    QVBoxLayout,
)


class DeviceDialog(QDialog):
    def __init__(self, device=None, parent=None):
        super().__init__(parent)
        self.setWindowTitle("Device Configuration")
        self.resize(450, 260)

        device = device or {
            "name": "",
            "host": "",
            "user": "root",
            "remote_path": "/root/",
        }

        layout = QVBoxLayout(self)
        form = QFormLayout()

        self.name = QLineEdit(device.get("name", ""))
        self.host = QLineEdit(device.get("host", ""))
        self.user = QLineEdit(device.get("user", "root"))
        self.remote_path = QLineEdit(device.get("remote_path", "/root/"))

        form.addRow("Device name:", self.name)
        form.addRow("Host / IP:", self.host)
        form.addRow("SSH user:", self.user)
        form.addRow("Default remote path:", self.remote_path)

        group = QGroupBox("SSH Device")
        group.setLayout(form)
        layout.addWidget(group)

        label = QLabel(
            "Example: host = verdin-local, user = root\n"
            "The application uses the system ssh/scp commands."
        )
        label.setWordWrap(True)
        layout.addWidget(label)

        buttons = QDialogButtonBox(
            QDialogButtonBox.StandardButton.Ok |
            QDialogButtonBox.StandardButton.Cancel
        )
        buttons.accepted.connect(self.accept)
        buttons.rejected.connect(self.reject)
        layout.addWidget(buttons)

    def accept(self):
        if not self.name.text().strip() or not self.host.text().strip():
            QMessageBox.warning(
                self,
                "Missing information",
                "Device name and Host / IP are required.",
            )
            return
        super().accept()

    def device(self):
        return {
            "name": self.name.text().strip(),
            "host": self.host.text().strip(),
            "user": self.user.text().strip() or "root",
            "remote_path": self.remote_path.text().strip() or "/root/",
        }


class TransferDialog(QDialog):
    def __init__(self, device, source, parent=None):
        super().__init__(parent)
        self.setWindowTitle("Transfer File / Folder")
        self.resize(600, 250)

        layout = QVBoxLayout(self)
        form = QFormLayout()

        self.device_label = QLabel(
            f'{device["name"]} - {device["user"]}@{device["host"]}'
        )

        self.source_label = QLabel(source)
        self.source_label.setWordWrap(True)

        self.destination = QLineEdit(
            device.get("remote_path", "/root/")
        )

        form.addRow("Device:", self.device_label)
        form.addRow("Source:", self.source_label)
        form.addRow("Remote destination:", self.destination)

        layout.addLayout(form)

        info = QLabel(
            "Files use scp. Folders use scp -r."
        )
        layout.addWidget(info)

        buttons = QDialogButtonBox(
            QDialogButtonBox.StandardButton.Ok |
            QDialogButtonBox.StandardButton.Cancel
        )
        buttons.button(QDialogButtonBox.StandardButton.Ok).setText("Tx")
        buttons.accepted.connect(self.accept)
        buttons.rejected.connect(self.reject)
        layout.addWidget(buttons)

    def remote_path(self):
        return self.destination.text().strip() or "/root/"
