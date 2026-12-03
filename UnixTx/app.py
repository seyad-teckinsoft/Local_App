import os
import sys
import shlex
from pathlib import Path

from PySide6.QtCore import Qt, QProcess, QSettings, QTimer
from PySide6.QtGui import QAction, QActionGroup, QColor, QKeySequence, QPalette
from PySide6.QtWidgets import (
    QApplication,
    QFileDialog,
    QInputDialog,
    QLabel,
    QMainWindow,
    QMenu,
    QMessageBox,
    QPlainTextEdit,
    QSplitter,
    QStatusBar,
    QTabWidget,
    QTreeView,
    QVBoxLayout,
    QWidget,
    QFileSystemModel,
)

from device_manager import DeviceManager
from dialogs import DeviceDialog, TransferDialog
from editor import Editor, is_text_file
from ssh_manager import SSHManager
from transfer_manager import TransferManager


class MainWindow(QMainWindow):
    def __init__(self):
        super().__init__()

        self.setWindowTitle("Embedded Device Manager")
        self.resize(1400, 850)

        self.device_manager = DeviceManager()
        self.ssh = SSHManager(self)
        self.transfer = TransferManager(self)

        self.connected_device = None
        self._pending_service_install = None
        self._opened_folder = None
        self._service_name = None
        self._auto_reconnect_device = None
        self._reconnect_timer = QTimer(self)
        self._reconnect_timer.setSingleShot(True)
        self._reconnect_timer.timeout.connect(self._attempt_auto_reconnect)

        self._build_ui()
        self._build_menus()
        self._connect_signals()
        self.settings = QSettings()
        saved_theme = self.settings.value("appearance/theme", "system")
        self._theme_mode = saved_theme if saved_theme in {"system", "light", "dark"} else "system"
        self._sync_theme_actions()
        self._apply_theme(self._theme_mode)
        app = QApplication.instance()
        if app is not None:
            style_hints = app.styleHints()
            if hasattr(style_hints, "colorSchemeChanged"):
                style_hints.colorSchemeChanged.connect(
                    lambda: self._apply_theme(self._theme_mode)
                    if self._theme_mode == "system" else None
                )
        self._refresh_connect_menu()
        self._update_status()

    # ---------------- UI ----------------

    def _build_ui(self):
        splitter = QSplitter(Qt.Orientation.Horizontal)

        left = QWidget()
        left_layout = QVBoxLayout(left)
        left_layout.setContentsMargins(4, 4, 4, 4)

        title = QLabel("LOCAL FILES")
        title.setObjectName("panelTitle")
        left_layout.addWidget(title)

        self.file_model = QFileSystemModel()
        self.file_model.setReadOnly(False)

        self.file_tree = QTreeView()
        self.file_tree.setModel(self.file_model)
        self.file_tree.setAlternatingRowColors(True)
        self.file_tree.doubleClicked.connect(self._tree_double_clicked)
        self.file_tree.setContextMenuPolicy(
            Qt.ContextMenuPolicy.CustomContextMenu
        )
        self.file_tree.customContextMenuRequested.connect(
            self._file_context_menu
        )

        left_layout.addWidget(self.file_tree)

        right = QWidget()
        right_layout = QVBoxLayout(right)
        right_layout.setContentsMargins(0, 0, 0, 0)

        self.tabs = QTabWidget()
        self.tabs.setTabsClosable(True)
        self.tabs.setMovable(True)
        self.tabs.tabCloseRequested.connect(self.close_tab)
        self.tabs.currentChanged.connect(
            lambda _: self._update_status()
        )

        right_layout.addWidget(self.tabs)

        self.log = QPlainTextEdit()
        self.log.setObjectName("logOutput")
        self.log.setReadOnly(True)
        self.log.setMaximumBlockCount(1000)
        self.log.setFixedHeight(120)
        right_layout.addWidget(self.log)

        splitter.addWidget(left)
        splitter.addWidget(right)
        splitter.setSizes([350, 1050])

        self.setCentralWidget(splitter)

        self.status = QStatusBar()
        self.setStatusBar(self.status)

        self.file_status = QLabel()
        self.connection_status = QLabel()

        self.status.addPermanentWidget(self.file_status)
        self.status.addPermanentWidget(self.connection_status)

    def _build_menus(self):
        bar = self.menuBar()

        self.file_menu = bar.addMenu("File")
        self.connect_menu = bar.addMenu("Connect")
        self.device_menu = bar.addMenu("Device")
        self.tx_menu = bar.addMenu("Tx")
        self.service_menu = bar.addMenu("Service")
        self.view_menu = bar.addMenu("View")

        theme_group = QActionGroup(self)
        theme_group.setExclusive(True)
        self.theme_actions = {}
        for mode, label in (
            ("system", "Use System Theme"),
            ("light", "Light Theme"),
            ("dark", "Dark Theme"),
        ):
            action = QAction(label, self)
            action.setCheckable(True)
            action.triggered.connect(
                lambda checked=False, selected=mode: self._set_theme(selected)
            )
            theme_group.addAction(action)
            self.view_menu.addAction(action)
            self.theme_actions[mode] = action

        action = QAction("Open File...", self)
        action.setShortcut(QKeySequence("Ctrl+O"))
        action.triggered.connect(self.open_file_dialog)
        self.file_menu.addAction(action)

        action = QAction("Open Folder...", self)
        action.setShortcut(QKeySequence("Ctrl+Shift+O"))
        action.triggered.connect(self.open_folder_dialog)
        self.file_menu.addAction(action)

        self.file_menu.addSeparator()

        action = QAction("Save", self)
        action.setShortcut(QKeySequence("Ctrl+S"))
        action.triggered.connect(self.save_current)
        self.file_menu.addAction(action)

        action = QAction("Save As...", self)
        action.setShortcut(QKeySequence("Ctrl+Shift+S"))
        action.triggered.connect(self.save_current_as)
        self.file_menu.addAction(action)

        self.file_menu.addSeparator()

        action = QAction("Close", self)
        action.setShortcut(QKeySequence("Ctrl+W"))
        action.triggered.connect(self.close_current)
        self.file_menu.addAction(action)

        action = QAction("Close All", self)
        action.triggered.connect(self.close_all)
        self.file_menu.addAction(action)

        self.file_menu.addSeparator()

        action = QAction("Exit", self)
        action.triggered.connect(self.close)
        self.file_menu.addAction(action)

        self.tx_transfer = QAction("Transfer Selected...", self)
        self.tx_transfer.setShortcut(QKeySequence("Ctrl+T"))
        self.tx_transfer.triggered.connect(self.transfer_selected)
        self.tx_menu.addAction(self.tx_transfer)

        action = QAction("Transfer Current File...", self)
        action.triggered.connect(self.transfer_current)
        self.tx_menu.addAction(action)

        self.tx_open_folder = QAction("Transfer Open Folder...", self)
        self.tx_open_folder.triggered.connect(self.transfer_open_folder)
        self.tx_menu.addAction(self.tx_open_folder)

        self.tx_menu.addSeparator()

        self.tx_cancel = QAction("Cancel Transfer", self)
        self.tx_cancel.setEnabled(False)
        self.tx_cancel.triggered.connect(self.transfer.cancel)
        self.tx_menu.addAction(self.tx_cancel)

        self.device_reboot = QAction("Reboot...", self)
        self.device_reboot.triggered.connect(
            lambda: self._run_power_action("reboot")
        )
        self.device_menu.addAction(self.device_reboot)

        self.device_shutdown = QAction("Shut Down...", self)
        self.device_shutdown.triggered.connect(
            lambda: self._run_power_action("shutdown")
        )
        self.device_menu.addAction(self.device_shutdown)

        # ---------------- Service menu ----------------
        self.service_install = QAction("Create / Install Service...", self)
        self.service_install.triggered.connect(self.create_service)
        self.service_menu.addAction(self.service_install)

        self.service_menu.addSeparator()

        self.service_name_action = QAction("Set Service Name...", self)
        self.service_name_action.triggered.connect(self._change_service_name)
        self.service_menu.addAction(self.service_name_action)

        self.service_menu.addSeparator()

        self.service_start = QAction("Start Service...", self)
        self.service_start.triggered.connect(lambda: self.service_action("start"))
        self.service_menu.addAction(self.service_start)

        self.service_stop = QAction("Stop Service...", self)
        self.service_stop.triggered.connect(lambda: self.service_action("stop"))
        self.service_menu.addAction(self.service_stop)

        self.service_restart = QAction("Restart Service...", self)
        self.service_restart.triggered.connect(lambda: self.service_action("restart"))
        self.service_menu.addAction(self.service_restart)

        self.service_menu.addSeparator()

        self.service_enable = QAction("Enable Service...", self)
        self.service_enable.triggered.connect(lambda: self.service_action("enable"))
        self.service_menu.addAction(self.service_enable)

        self.service_disable = QAction("Disable Service...", self)
        self.service_disable.triggered.connect(lambda: self.service_action("disable"))
        self.service_menu.addAction(self.service_disable)

        self.service_status = QAction("Service Status...", self)
        self.service_status.triggered.connect(lambda: self.service_action("status"))
        self.service_menu.addAction(self.service_status)

        self.service_menu.addSeparator()

        self.service_reload = QAction("Daemon Reload", self)
        self.service_reload.triggered.connect(self.daemon_reload)
        self.service_menu.addAction(self.service_reload)

        self.connect_menu.aboutToShow.connect(
            self._refresh_connect_menu
        )

    def _connect_signals(self):
        self.ssh.connecting.connect(self._ssh_connecting)
        self.ssh.connected.connect(self._ssh_connected)
        self.ssh.failed.connect(self._ssh_failed)
        self.ssh.disconnected.connect(self._update_status)
        self.ssh.command_started.connect(
            lambda command: self._log(f"SSH command: {command}")
        )
        self.ssh.command_output.connect(self._log)
        self.ssh.command_finished.connect(self._service_command_finished)

        self.transfer.started.connect(
            lambda source, target: self._transfer_started(source, target)
        )
        self.transfer.output.connect(self._log)
        self.transfer.finished.connect(self._transfer_finished)

    def _sync_theme_actions(self):
        action = self.theme_actions.get(self._theme_mode)
        if action:
            action.setChecked(True)

    def _set_theme(self, mode):
        self._theme_mode = mode
        self.settings.setValue("appearance/theme", mode)
        self._sync_theme_actions()
        self._apply_theme(mode)

    def _system_theme_is_dark(self):
        app = QApplication.instance()
        if app is not None:
            style_hints = app.styleHints()
            color_scheme = getattr(style_hints, "colorScheme", None)
            if callable(color_scheme):
                scheme = color_scheme()
                color_schemes = getattr(Qt, "ColorScheme", None)
                if color_schemes is not None:
                    if scheme == getattr(color_schemes, "Dark", object()):
                        return True
                    if scheme == getattr(color_schemes, "Light", object()):
                        return False
        palette = app.palette() if app is not None else self.palette()
        return palette.color(QPalette.ColorRole.Window).lightness() < 128

    def _apply_theme(self, mode):
        dark = mode == "dark" or (
            mode == "system" and self._system_theme_is_dark()
        )
        app = QApplication.instance()

        if dark:
            window = "#252526"
            base = "#1e1e1e"
            panel = "#2d2d30"
            text = "#d4d4d4"
            muted = "#a0a0a0"
            border = "#454545"
            selected = "#094771"
            hover = "#37373d"
        else:
            window = "#f5f5f5"
            base = "#ffffff"
            panel = "#eeeeee"
            text = "#1e1e1e"
            muted = "#555555"
            border = "#cccccc"
            selected = "#d9e8ff"
            hover = "#e6e6e6"

        palette = QPalette()
        palette.setColor(QPalette.ColorRole.Window, QColor(window))
        palette.setColor(QPalette.ColorRole.WindowText, QColor(text))
        palette.setColor(QPalette.ColorRole.Base, QColor(base))
        palette.setColor(QPalette.ColorRole.AlternateBase, QColor(panel))
        palette.setColor(QPalette.ColorRole.ToolTipBase, QColor(panel))
        palette.setColor(QPalette.ColorRole.ToolTipText, QColor(text))
        palette.setColor(QPalette.ColorRole.Text, QColor(text))
        palette.setColor(QPalette.ColorRole.Button, QColor(panel))
        palette.setColor(QPalette.ColorRole.ButtonText, QColor(text))
        palette.setColor(QPalette.ColorRole.BrightText, QColor("#ff0000"))
        palette.setColor(QPalette.ColorRole.Highlight, QColor(selected))
        palette.setColor(QPalette.ColorRole.HighlightedText, QColor("#ffffff" if dark else "#000000"))
        palette.setColor(QPalette.ColorRole.PlaceholderText, QColor(muted))
        if app is not None:
            app.setPalette(palette)

        self.setStyleSheet(f"""
            QMainWindow, QWidget {{
                background: {window};
                color: {text};
            }}
            QMenuBar {{
                background: {panel};
                border-bottom: 1px solid {border};
            }}
            QMenuBar::item {{
                padding: 7px 16px;
            }}
            QMenuBar::item:selected {{
                background: {selected};
            }}
            QMenu {{
                background: {panel};
                border: 1px solid {border};
            }}
            QMenu::item:selected {{
                background: {selected};
            }}
            QTreeView {{
                background: {base};
                alternate-background-color: {panel};
                color: {text};
                border: 1px solid {border};
            }}
            QPlainTextEdit {{
                border: 1px solid {border};
                selection-background-color: {selected};
            }}
            QPlainTextEdit#logOutput {{
                background: {base};
                color: {text};
            }}
            QPlainTextEdit#codeEditor {{
                background: {base};
                color: {text};
            }}
            QTabWidget::pane {{
                border: 1px solid {border};
            }}
            QTabBar::tab {{
                background: {panel};
                color: {text};
                padding: 7px 14px;
                border: 1px solid {border};
                border-bottom: none;
            }}
            QTabBar::tab:selected {{
                background: {base};
            }}
            QLabel#panelTitle {{
                color: {text};
                font-weight: bold;
                padding: 5px;
            }}
            QStatusBar {{
                background: {panel};
                color: {text};
            }}
            QDialog, QGroupBox {{
                background: {window};
                color: {text};
            }}
            QLineEdit {{
                background: {base};
                color: {text};
                border: 1px solid {border};
                padding: 4px;
                selection-background-color: {selected};
            }}
            QPushButton {{
                background: {panel};
                color: {text};
                border: 1px solid {border};
                padding: 5px 10px;
            }}
            QPushButton:hover {{
                background: {hover};
            }}
        """)

        for index in range(self.tabs.count()):
            widget = self.tabs.widget(index)
            if isinstance(widget, Editor):
                widget.apply_theme(dark)

    # ---------------- File ----------------

    def open_folder_dialog(self):
        folder = QFileDialog.getExistingDirectory(
            self,
            "Open Folder",
        )

        if not folder:
            return

        index = self.file_model.setRootPath(folder)
        self.file_tree.setRootIndex(index)
        self._opened_folder = folder
        self._update_status()

        self.status.showMessage(
            f"Opened folder: {folder}",
            4000,
        )

    def open_file_dialog(self):
        path, _ = QFileDialog.getOpenFileName(
            self,
            "Open File",
            "",
            "All Files (*)",
        )

        if path:
            self.open_file(path)

    def _tree_double_clicked(self, index):
        path = self.file_model.filePath(index)

        if os.path.isfile(path):
            self.open_file(path)

    def open_file(self, path):
        if not is_text_file(path):
            QMessageBox.information(
                self,
                "Binary File",
                "This file appears to be binary and cannot be "
                "opened by the text editor.",
            )
            return

        for i in range(self.tabs.count()):
            editor = self.tabs.widget(i)

            if getattr(editor, "file_path", "") == path:
                self.tabs.setCurrentIndex(i)
                return

        editor = Editor(path)
        editor.setObjectName("codeEditor")
        dark = self._theme_mode == "dark" or (
            self._theme_mode == "system" and self._system_theme_is_dark()
        )
        editor.apply_theme(dark)

        try:
            editor.load(path)
        except OSError as exc:
            QMessageBox.critical(
                self,
                "Open Failed",
                str(exc),
            )
            return

        editor.document().modificationChanged.connect(
            lambda _modified, e=editor: self._update_tab(e)
        )

        index = self.tabs.addTab(
            editor,
            Path(path).name,
        )

        self.tabs.setCurrentIndex(index)
        self._update_tab(editor)

    def _update_tab(self, editor):
        index = self.tabs.indexOf(editor)

        if index < 0:
            return

        name = Path(editor.file_path).name

        if editor.document().isModified():
            name += " *"

        self.tabs.setTabText(index, name)
        self._update_status()

    def _current_editor(self):
        widget = self.tabs.currentWidget()

        if isinstance(widget, Editor):
            return widget

        return None

    def save_current(self):
        editor = self._current_editor()

        if not editor:
            return

        try:
            editor.save()
        except OSError as exc:
            QMessageBox.critical(
                self,
                "Save Failed",
                str(exc),
            )
            return

        self._update_tab(editor)
        self.status.showMessage(
            f"Saved: {editor.file_path}",
            3000,
        )

    def save_current_as(self):
        editor = self._current_editor()

        if not editor:
            return

        path, _ = QFileDialog.getSaveFileName(
            self,
            "Save File As",
            editor.file_path,
            "All Files (*)",
        )

        if not path:
            return

        try:
            editor.save(path)
        except OSError as exc:
            QMessageBox.critical(
                self,
                "Save Failed",
                str(exc),
            )
            return

        self._update_tab(editor)

    def close_tab(self, index):
        editor = self.tabs.widget(index)

        if not editor:
            return

        if editor.document().isModified():
            answer = QMessageBox.question(
                self,
                "Unsaved Changes",
                f"{Path(editor.file_path).name} has unsaved changes.\n\n"
                "Save before closing?",
                QMessageBox.StandardButton.Save |
                QMessageBox.StandardButton.Discard |
                QMessageBox.StandardButton.Cancel,
            )

            if answer == QMessageBox.StandardButton.Cancel:
                return

            if answer == QMessageBox.StandardButton.Save:
                try:
                    editor.save()
                except OSError as exc:
                    QMessageBox.critical(
                        self,
                        "Save Failed",
                        str(exc),
                    )
                    return

        self.tabs.removeTab(index)
        editor.deleteLater()
        self._update_status()

    def close_current(self):
        index = self.tabs.currentIndex()

        if index >= 0:
            self.close_tab(index)

    def close_all(self):
        while self.tabs.count():
            before = self.tabs.count()

            self.close_tab(0)

            if self.tabs.count() == before:
                break

    # ---------------- Connect ----------------

    def _refresh_connect_menu(self):
        self.connect_menu.clear()

        devices = self.device_manager.devices

        for index, device in enumerate(devices):
            connected = (
                self.connected_device
                and self.connected_device["host"] == device["host"]
                and self.connected_device["user"] == device["user"]
            )

            icon = "🟢 " if connected else "⚪ "

            action = QAction(
                icon + device["name"],
                self,
            )

            action.triggered.connect(
                lambda checked=False, i=index:
                self.connect_device(i)
            )

            self.connect_menu.addAction(action)

        if not devices:
            action = QAction("No devices configured", self)
            action.setEnabled(False)
            self.connect_menu.addAction(action)

        self.connect_menu.addSeparator()

        action = QAction("Add Device...", self)
        action.triggered.connect(self.add_device)
        self.connect_menu.addAction(action)

        action = QAction("Edit Device...", self)
        action.setEnabled(bool(devices))
        action.triggered.connect(self.edit_device)
        self.connect_menu.addAction(action)

        action = QAction("Remove Device...", self)
        action.setEnabled(bool(devices))
        action.triggered.connect(self.remove_device)
        self.connect_menu.addAction(action)

        if self.connected_device:
            self.connect_menu.addSeparator()

            action = QAction("Disconnect", self)
            action.triggered.connect(self.disconnect)
            self.connect_menu.addAction(action)

        self.connect_menu.setTitle(
            "Connect 🟢" if self.connected_device else "Connect"
        )

    def add_device(self):
        dialog = DeviceDialog(parent=self)

        if dialog.exec():
            self.device_manager.add(
                dialog.device()
            )

            self._refresh_connect_menu()

    def edit_device(self):
        devices = self.device_manager.devices

        if not devices:
            return

        names = [d["name"] for d in devices]

        name, ok = QInputDialog.getItem(
            self,
            "Edit Device",
            "Device:",
            names,
            0,
            False,
        )

        if not ok:
            return

        index = names.index(name)

        dialog = DeviceDialog(
            devices[index],
            self,
        )

        if dialog.exec():
            self.device_manager.update(
                index,
                dialog.device(),
            )

            self._refresh_connect_menu()

    def remove_device(self):
        devices = self.device_manager.devices

        if not devices:
            return

        names = [d["name"] for d in devices]

        name, ok = QInputDialog.getItem(
            self,
            "Remove Device",
            "Device:",
            names,
            0,
            False,
        )

        if not ok:
            return

        index = names.index(name)

        answer = QMessageBox.question(
            self,
            "Remove Device",
            f'Remove "{name}"?',
        )

        if answer == QMessageBox.StandardButton.Yes:
            self.device_manager.remove(index)
            self._refresh_connect_menu()

    def connect_device(self, index):
        if index < 0 or index >= len(
            self.device_manager.devices
        ):
            return

        self._cancel_auto_reconnect()
        device = self.device_manager.devices[index]

        self._log(
            f'SSH: {device["user"]}@{device["host"]}'
        )

        self.ssh.connect_device(device)

    def _ssh_connecting(self, device):
        self.connection_status.setText(
            f'🟡 Connecting: {device["host"]}'
        )

    def _ssh_connected(self, device):
        self.connected_device = device

        if self._auto_reconnect_device:
            self._cancel_auto_reconnect()

        self._log(
            f'Connected: {device["user"]}@{device["host"]}'
        )

        self._refresh_connect_menu()
        self._update_status()

        self.status.showMessage(
            f'Connected to {device["name"]}',
            5000,
        )

    def _ssh_failed(self, device, error):
        self.connected_device = None

        self._log(
            f'SSH FAILED [{device["host"]}]: {error}'
        )

        self._refresh_connect_menu()
        self._update_status()

        if (
            self._auto_reconnect_device
            and device["host"] == self._auto_reconnect_device["host"]
            and device["user"] == self._auto_reconnect_device["user"]
        ):
            self.connection_status.setText(
                f'🟡 Reconnecting: {device["host"]}'
            )
            self._reconnect_timer.start(3000)
            return

        QMessageBox.warning(
            self,
            "SSH Connection Failed",
            error,
        )

    def disconnect(self):
        self._cancel_auto_reconnect()
        self.ssh.disconnect_device()
        self.connected_device = None

        self._log("Disconnected.")

        self._refresh_connect_menu()
        self._update_status()

    # ---------------- Tx ----------------

    def _selected_path(self):
        indexes = self.file_tree.selectedIndexes()

        if indexes:
            return self.file_model.filePath(
                indexes[0]
            )

        editor = self._current_editor()

        if editor:
            return editor.file_path

        return None

    def transfer_selected(self):
        path = self._selected_path()

        if not path:
            QMessageBox.information(
                self,
                "Nothing Selected",
                "Select a file/folder in the left panel "
                "or open a file.",
            )
            return

        self._start_transfer(path)

    def transfer_current(self):
        editor = self._current_editor()

        if not editor:
            QMessageBox.information(
                self,
                "No File",
                "Open a file first.",
            )
            return

        if editor.document().isModified():
            answer = QMessageBox.question(
                self,
                "Unsaved Changes",
                "Save changes before transfer?",
                QMessageBox.StandardButton.Save |
                QMessageBox.StandardButton.Cancel,
            )

            if answer == QMessageBox.StandardButton.Cancel:
                return

            if answer == QMessageBox.StandardButton.Save:
                try:
                    editor.save()
                except OSError as exc:
                    QMessageBox.critical(
                        self,
                        "Save Failed",
                        str(exc),
                    )
                    return

        self._start_transfer(editor.file_path)

    def transfer_open_folder(self):
        if not self._opened_folder:
            QMessageBox.information(
                self,
                "No Folder Open",
                "Open a folder in the left panel first.",
            )
            return

        if not os.path.isdir(self._opened_folder):
            QMessageBox.warning(
                self,
                "Folder Not Found",
                f"The opened folder no longer exists:\n{self._opened_folder}",
            )
            return

        self._start_transfer(self._opened_folder)

    def _start_transfer(self, source):
        if not self.connected_device:
            QMessageBox.warning(
                self,
                "Not Connected",
                "Connect to a device first.",
            )
            return

        dialog = TransferDialog(
            self.connected_device,
            source,
            self,
        )

        if not dialog.exec():
            return

        remote_path = dialog.remote_path()

        self.transfer.transfer(
            source,
            self.connected_device,
            remote_path,
        )

    def _transfer_started(self, source, target):
        self._log(
            f"Tx started:\n{source}\n-> {target}"
        )

        self.tx_cancel.setEnabled(True)

    def _transfer_finished(self, success, message):
        self.tx_cancel.setEnabled(False)

        self._log(message)

        if self._pending_service_install and self._pending_service_install.get("stage") == "transfer":
            if success:
                self._pending_service_install["stage"] = "daemon-reload"
                self._service_command_context = {
                    "action": "daemon-reload",
                    "service": self._pending_service_install["service"],
                }
                self._log("Running: systemctl daemon-reload")
                self.ssh.run_command("systemctl daemon-reload")
            else:
                pending = self._pending_service_install
                self._pending_service_install = None
                QMessageBox.warning(
                    self,
                    "Service Installation Failed",
                    message,
                )
            return

        if success:
            self.status.showMessage(
                "Transfer completed successfully",
                5000,
            )

            QMessageBox.information(
                self,
                "Tx Complete",
                message,
            )
        else:
            self.status.showMessage(
                "Transfer failed",
                5000,
            )

            QMessageBox.warning(
                self,
                "Tx Failed",
                message,
            )

    # ---------------- Systemd Service ----------------

    def _service_name_from_context(self):
        """Return a local .service filename when one is selected/open."""
        path = self._selected_path()

        if path and os.path.isfile(path) and path.lower().endswith(".service"):
            return Path(path).name

        editor = self._current_editor()
        if editor and editor.file_path.lower().endswith(".service"):
            return Path(editor.file_path).name

        return None

    def _prompt_service_name(self, initial=""):
        name, ok = QInputDialog.getText(
            self,
            "Service Name",
            "Systemd service name (example: myapp.service):",
            text=initial,
        )

        if not ok:
            return None

        name = name.strip()
        if not name:
            return None

        if not name.endswith(".service"):
            name += ".service"

        # Service names are filenames. Do not allow a remote path here.
        if "/" in name or "\\" in name or name in {".", ".."}:
            QMessageBox.warning(
                self,
                "Invalid Service Name",
                "Enter only the service filename, for example myapp.service.",
            )
            return None

        self._service_name = name
        return name

    def _ask_service_name(self):
        if self._service_name:
            return self._service_name

        name = self._service_name_from_context()
        if name:
            self._service_name = name
            return name

        return self._prompt_service_name()

    def _change_service_name(self):
        initial = self._service_name or self._service_name_from_context() or ""
        self._prompt_service_name(initial)

    def create_service(self):
        """Copy a local .service file to /etc/systemd/system and daemon-reload."""
        if not self.connected_device:
            QMessageBox.warning(self, "Not Connected", "Connect to a device first.")
            return

        source = self._selected_path()
        if not source or not os.path.isfile(source) or not source.lower().endswith(".service"):
            source, _ = QFileDialog.getOpenFileName(
                self,
                "Select systemd service file",
                "",
                "Systemd Service (*.service);;All Files (*)",
            )

        if not source:
            return

        if not source.lower().endswith(".service"):
            QMessageBox.warning(
                self,
                "Invalid File",
                "Please select a .service file.",
            )
            return

        # Save an edited service file before installing it.
        for i in range(self.tabs.count()):
            editor = self.tabs.widget(i)
            if getattr(editor, "file_path", "") == source and editor.document().isModified():
                answer = QMessageBox.question(
                    self,
                    "Unsaved Changes",
                    "The service file has unsaved changes. Save before installing?",
                    QMessageBox.StandardButton.Save | QMessageBox.StandardButton.Cancel,
                )
                if answer == QMessageBox.StandardButton.Cancel:
                    return
                try:
                    editor.save()
                except OSError as exc:
                    QMessageBox.critical(self, "Save Failed", str(exc))
                    return
                break

        service_name = Path(source).name
        self._service_name = service_name
        remote_dir = "/etc/systemd/system/"

        self._pending_service_install = {
            "source": source,
            "service": service_name,
            "stage": "transfer",
        }

        self._log(f"Installing service: {service_name}")
        self._log(f"Destination: {self.connected_device['user']}@{self.connected_device['host']}:{remote_dir}")

        if not self.transfer.transfer(source, self.connected_device, remote_dir):
            self._pending_service_install = None

    def _run_service_command(self, action, service_name=None):
        if not self.connected_device:
            QMessageBox.warning(self, "Not Connected", "Connect to a device first.")
            return

        if action == "daemon-reload":
            command = "systemctl daemon-reload"
        else:
            service_name = service_name or self._ask_service_name()
            if not service_name:
                return

            safe_name = shlex.quote(service_name)
            commands = {
                "start": f"systemctl start {safe_name}",
                "stop": f"systemctl stop {safe_name}",
                "restart": f"systemctl restart {safe_name}",
                "enable": f"systemctl enable {safe_name}",
                "disable": f"systemctl disable {safe_name}",
                "status": f"systemctl status --no-pager --full {safe_name}",
            }
            command = commands[action]

        self._service_command_context = {
            "action": action,
            "service": service_name,
        }
        self.ssh.run_command(command)

    def service_action(self, action):
        service_name = self._ask_service_name()
        if service_name:
            self._run_service_command(action, service_name)

    def _run_power_action(self, action):
        if not self.connected_device:
            QMessageBox.warning(
                self,
                "Not Connected",
                "Connect to a device first.",
            )
            return

        if (
            self.ssh.command_process
            and self.ssh.command_process.state()
            != QProcess.ProcessState.NotRunning
        ):
            QMessageBox.warning(
                self,
                "Command In Progress",
                "Wait for the current SSH command to finish before "
                "rebooting or shutting down the device.",
            )
            return

        is_reboot = action == "reboot"
        operation = "reboot" if is_reboot else "shut down"
        answer = QMessageBox.question(
            self,
            f"Confirm {operation.title()}",
            f"Are you sure you want to {operation} "
            f"{self.connected_device['name']}?",
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
            QMessageBox.StandardButton.No,
        )
        if answer != QMessageBox.StandardButton.Yes:
            return

        device = self.connected_device
        command = "systemctl reboot" if is_reboot else "systemctl poweroff"
        self._service_command_context = {
            "action": action,
            "service": None,
            "device": device,
        }
        self._log(f"Sending {operation} command to {device['name']}.")
        self.ssh.run_command(command)

    def _attempt_auto_reconnect(self):
        if self._auto_reconnect_device:
            self.ssh.connect_device(self._auto_reconnect_device)

    def _cancel_auto_reconnect(self):
        self._reconnect_timer.stop()
        self._auto_reconnect_device = None

    def daemon_reload(self):
        self._run_service_command("daemon-reload")

    def _service_command_finished(self, exit_code, stdout, stderr):
        context = getattr(self, "_service_command_context", None)

        if stdout:
            self._log(stdout)
        if stderr:
            self._log(stderr)

        if context and context.get("action") in {"reboot", "shutdown"}:
            action = context["action"]
            device = context["device"]
            self._service_command_context = None

            if exit_code not in (0, 255):
                QMessageBox.warning(
                    self,
                    "Power Command Failed",
                    stderr or stdout or
                    f"systemctl {action} failed with exit code {exit_code}.",
                )
                return

            QTimer.singleShot(0, self.ssh.disconnect_device)
            self.connected_device = None
            self._refresh_connect_menu()
            self._update_status()

            if action == "reboot":
                self._auto_reconnect_device = device
                self.connection_status.setText(
                    f'🟡 Reconnecting: {device["host"]}'
                )
                self._reconnect_timer.start(5000)
                self._log(
                    f"Reboot requested. Reconnecting to {device['host']} "
                    "when it is available."
                )
            else:
                self._log(f"Shutdown requested for {device['host']}.")
                self.status.showMessage("Shutdown command sent", 5000)
            return

        # Service installation is a two-step operation:
        # scp -> daemon-reload. Only report success after both succeed.
        if self._pending_service_install and self._pending_service_install.get("stage") == "daemon-reload":
            pending = self._pending_service_install
            self._pending_service_install = None

            if exit_code == 0:
                self._log(f"Service installed and daemon reloaded: {pending['service']}")
                self.status.showMessage(
                    f"Service installed: {pending['service']}",
                    5000,
                )
                QMessageBox.information(
                    self,
                    "Service Installed",
                    f"{pending['service']} was copied to /etc/systemd/system/\n\n"
                    "systemd daemon-reload completed successfully.",
                )
            else:
                self._log(f"daemon-reload failed with exit code {exit_code}")
                QMessageBox.warning(
                    self,
                    "Service Installation Failed",
                    stderr or stdout or f"daemon-reload failed with exit code {exit_code}.",
                )
            self._service_command_context = None
            return

        if not context:
            return

        action = context.get("action")
        service = context.get("service") or ""

        # status can return non-zero when the service is inactive/failed;
        # its output is still useful, so do not label it as a command error.
        if action == "status":
            self.status.showMessage(f"Status checked: {service}", 4000)
            self._service_command_context = None
            return

        if exit_code == 0:
            self.status.showMessage(
                f"systemctl {action} successful: {service}",
                5000,
            )
        else:
            QMessageBox.warning(
                self,
                "systemd Command Failed",
                stderr or stdout or f"systemctl {action} failed with exit code {exit_code}.",
            )

        self._service_command_context = None

    # ---------------- Context menu ----------------

    def _file_context_menu(self, position):
        index = self.file_tree.indexAt(position)

        if not index.isValid():
            return

        path = self.file_model.filePath(index)

        menu = QMenu(self)

        open_action = menu.addAction("Open")
        open_action.setEnabled(os.path.isfile(path))
        open_action.triggered.connect(
            lambda: self.open_file(path)
        )

        menu.addSeparator()

        tx_action = menu.addAction(
            "Tx to Connected Device..."
        )
        tx_action.setEnabled(
            bool(self.connected_device)
        )
        tx_action.triggered.connect(
            lambda: self._start_transfer(path)
        )

        menu.addSeparator()

        reveal = menu.addAction(
            "Open Containing Folder"
        )
        reveal.triggered.connect(
            lambda: self._open_containing_folder(path)
        )

        menu.exec(
            self.file_tree.viewport().mapToGlobal(position)
        )

    def _open_containing_folder(self, path):
        folder = (
            path
            if os.path.isdir(path)
            else str(Path(path).parent)
        )

        if sys.platform.startswith("win"):
            os.startfile(folder)
        elif sys.platform == "darwin":
            QProcess.startDetached("open", [folder])
        else:
            QProcess.startDetached("xdg-open", [folder])

    # ---------------- Status / close ----------------

    def _log(self, text):
        self.log.appendPlainText(text)

    def _update_status(self):
        if self.connected_device:
            d = self.connected_device
            self.connection_status.setText(
                f'🟢 Connected: {d["user"]}@{d["host"]}'
            )
        else:
            self.connection_status.setText(
                "⚪ Not connected"
            )

        service_enabled = bool(self.connected_device)
        self.device_reboot.setEnabled(service_enabled)
        self.device_shutdown.setEnabled(service_enabled)
        self.tx_open_folder.setEnabled(
            service_enabled and bool(self._opened_folder)
        )
        for action in (
            self.service_install, self.service_start, self.service_stop,
            self.service_restart, self.service_enable, self.service_disable,
            self.service_status, self.service_reload
        ):
            action.setEnabled(service_enabled)

        editor = self._current_editor()

        if editor and editor.file_path:
            dirty = (
                " *"
                if editor.document().isModified()
                else ""
            )

            self.file_status.setText(
                f"{editor.file_path}{dirty}"
            )
        else:
            self.file_status.setText(
                "No file"
            )

    def closeEvent(self, event):
        for index in range(
            self.tabs.count() - 1,
            -1,
            -1,
        ):
            editor = self.tabs.widget(index)

            if editor and editor.document().isModified():
                self.tabs.setCurrentIndex(index)

                answer = QMessageBox.question(
                    self,
                    "Unsaved Changes",
                    f"{Path(editor.file_path).name} has unsaved changes.\n\n"
                    "Save before exiting?",
                    QMessageBox.StandardButton.Save |
                    QMessageBox.StandardButton.Discard |
                    QMessageBox.StandardButton.Cancel,
                )

                if answer == QMessageBox.StandardButton.Cancel:
                    event.ignore()
                    return

                if answer == QMessageBox.StandardButton.Save:
                    try:
                        editor.save()
                    except OSError as exc:
                        QMessageBox.critical(
                            self,
                            "Save Failed",
                            str(exc),
                        )
                        event.ignore()
                        return

        self.ssh.disconnect_device()
        self._cancel_auto_reconnect()
        self.transfer.cancel()

        event.accept()
