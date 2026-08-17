import json
from PySide6.QtCore import QSettings


class DeviceManager:
    def __init__(self, organization="Teckinsoft", application="Embedded Device Manager"):
        self.settings = QSettings(organization, application)
        self.devices = []
        self.load()

    def load(self):
        raw = self.settings.value("devices", "")
        if not raw:
            self.devices = [{
                "name": "Verdin Local",
                "host": "verdin-am62-15415775.local",
                "user": "root",
                "remote_path": "/root/",
            }]
            self.save()
            return

        try:
            value = json.loads(raw)
            self.devices = value if isinstance(value, list) else []
        except Exception:
            self.devices = []

    def save(self):
        self.settings.setValue("devices", json.dumps(self.devices))

    def add(self, device):
        self.devices.append(device)
        self.save()

    def update(self, index, device):
        self.devices[index] = device
        self.save()

    def remove(self, index):
        if 0 <= index < len(self.devices):
            self.devices.pop(index)
            self.save()
