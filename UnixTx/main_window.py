import os
import sys
from pathlib import Path

from PySide6.QtCore import Qt, QProcess, QSettings
from PySide6.QtGui import QAction, QKeySequence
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

        self._build_ui()
        self._build_menus()
        self._connect_signals()
        self._apply_style()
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
        self.tx_menu = bar.addMenu("Tx")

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

        self.tx_menu.addSeparator()

        self.tx_cancel = QAction("Cancel Transfer", self)
        self.tx_cancel.setEnabled(False)
        self.tx_cancel.triggered.connect(self.transfer.cancel)
        self.tx_menu.addAction(self.tx_cancel)

        self.connect_menu.aboutToShow.connect(
            self._refresh_connect_menu
        )

    def _connect_signals(self):
        self.ssh.connecting.connect(self._ssh_connecting)
        self.ssh.connected.connect(self._ssh_connected)
        self.ssh.failed.connect(self._ssh_failed)
        self.ssh.disconnected.connect(self._update_status)

        self.transfer.started.connect(
            lambda source, target: self._transfer_started(source, target)
        )
        self.transfer.output.connect(self._log)
        self.transfer.finished.connect(self._transfer_finished)

    def _apply_style(self):
        self.setStyleSheet("""
            QMainWindow {
                background: #f5f5f5;
            }

            QMenuBar {
                background: #eeeeee;
                border-bottom: 1px solid #cccccc;
            }

            QMenuBar::item {
                padding: 7px 16px;
            }

            QMenuBar::item:selected {
                background: #d9e8ff;
            }

            QTreeView {
                background: white;
                border: 1px solid #cccccc;
            }

            QPlainTextEdit {
                background: #1e1e1e;
                color: #d4d4d4;
                border: 1px solid #cccccc;
                selection-background-color: #264f78;
            }

            QTabBar::tab {
                padding: 7px 14px;
            }

            QLabel#panelTitle {
                font-weight: bold;
                padding: 5px;
            }

            QStatusBar {
                background: #eeeeee;
            }
        """)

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

        QMessageBox.warning(
            self,
            "SSH Connection Failed",
            error,
        )

    def disconnect(self):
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
        self.transfer.cancel()

        event.accept()
