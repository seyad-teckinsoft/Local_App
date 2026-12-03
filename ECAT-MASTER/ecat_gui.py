#!/usr/bin/env python3
"""
ecat_gui.py - Teckinsoft 2D Laser Head, IgH EtherCAT master via ctypes + PyQt5.

Step-loop test for vibration / step-interval checks. Only Dword0 is used:
  Dword0 in  = encoder angle in 0.01-degree units
  Dword0 out = setpoint angle in 0.01-degree units
The user picks a step (1, 5, 10, 20 ... deg), a dwell between steps, a direction and
the number of revolutions (0 = continuous). Each step is logged (move/settle time,
overshoot, vibration = encoder jitter while holding, period) to the table and a CSV.
Needs laser_gui.py (Dial, StripChart) in the same folder.

Run on the AM62:   python3 ecat_gui.py
"""
import sys
import time
import struct
import ctypes
import threading
import csv
import os
import math
import datetime
from collections import deque

from PyQt5.QtWidgets import (
    QApplication, QWidget, QVBoxLayout, QHBoxLayout, QGridLayout, QLabel,
    QPushButton, QTableWidget, QTableWidgetItem, QGroupBox, QCheckBox,
    QDoubleSpinBox, QSpinBox, QComboBox, QHeaderView, QStackedWidget,
)
from PyQt5.QtCore import QTimer, Qt
from PyQt5.QtGui import QFont

from laser_gui import Dial, StripChart

LIBRARY = "/usr/lib/libethercat.so.1"
VENDOR_ID = 0x00000FC0
PRODUCT_CODE = 0x00000001
SLAVE_POSITION = 0
CYCLE_TIME = 0.010          # 10 ms (Python timing is soft real-time)
AL_NAMES = {1: "INIT", 2: "PREOP", 4: "SAFEOP", 8: "OP"}


# ---------------- IgH ctypes structures (IgH 1.6 API) ----------------
class PdoEntryInfo(ctypes.Structure):
    _fields_ = [("index", ctypes.c_uint16), ("subindex", ctypes.c_uint8),
                ("bit_length", ctypes.c_uint8)]


class PdoInfo(ctypes.Structure):
    _fields_ = [("index", ctypes.c_uint16), ("n_entries", ctypes.c_uint),
                ("entries", ctypes.POINTER(PdoEntryInfo))]


class SyncInfo(ctypes.Structure):
    _fields_ = [("index", ctypes.c_uint8), ("direction", ctypes.c_int),
                ("n_pdos", ctypes.c_uint), ("pdos", ctypes.POINTER(PdoInfo)),
                ("watchdog_mode", ctypes.c_int)]


class MasterState(ctypes.Structure):
    # IgH ec_master_state_t is two unsigned-int words: responding-slave count,
    # then the al_states/link_up bitfields. Keep both words allocated for C.
    _fields_ = [("slaves_responding", ctypes.c_uint), ("state_bits", ctypes.c_uint)]


class SlaveState(ctypes.Structure):
    _fields_ = [("state_bits", ctypes.c_uint)]


class DomainState(ctypes.Structure):
    _fields_ = [("working_counter", ctypes.c_uint), ("wc_state", ctypes.c_int),
                ("redundancy_active", ctypes.c_uint)]


# ---------------------------- backend ----------------------------------
class EtherCATBackend:

    def __init__(self):
        self.lib = None
        self.master = self.domain = self.slave = self.pd = None
        self.output_offsets, self.input_offsets = [], []
        self.running = False
        self.thread = None
        self.lock = threading.Lock()
        self.status = "Disconnected"
        self.wkc = 0
        self.wc_state = 0
        self.al_state = 0
        self.out0 = 0                    # Dword0 out as sent
        self.in0 = 0                     # Dword0 in (encoder)
        self.setpoint_raw = 0            # value for Dword0 output
        self.setpoint_enabled = False    # outputs stay 0 until enabled
        self.history = deque(maxlen=2000)  # (seq, t_monotonic, in0) every cycle
        self.seq = 0

    def _declare_api(self):
        L = self.lib
        L.ecrt_version_magic.restype = ctypes.c_uint
        L.ecrt_request_master.argtypes = [ctypes.c_uint]
        L.ecrt_request_master.restype = ctypes.c_void_p
        L.ecrt_master_create_domain.argtypes = [ctypes.c_void_p]
        L.ecrt_master_create_domain.restype = ctypes.c_void_p
        L.ecrt_master_slave_config.argtypes = [ctypes.c_void_p, ctypes.c_uint16,
            ctypes.c_uint16, ctypes.c_uint32, ctypes.c_uint32]
        L.ecrt_master_slave_config.restype = ctypes.c_void_p
        L.ecrt_slave_config_pdos.argtypes = [ctypes.c_void_p, ctypes.c_uint,
            ctypes.POINTER(SyncInfo)]
        L.ecrt_slave_config_pdos.restype = ctypes.c_int
        L.ecrt_slave_config_reg_pdo_entry_pos.argtypes = [ctypes.c_void_p,
            ctypes.c_uint8, ctypes.c_uint, ctypes.c_uint, ctypes.c_void_p, ctypes.c_void_p]
        L.ecrt_slave_config_reg_pdo_entry_pos.restype = ctypes.c_int
        L.ecrt_master_activate.argtypes = [ctypes.c_void_p]
        L.ecrt_master_activate.restype = ctypes.c_int
        L.ecrt_domain_data.argtypes = [ctypes.c_void_p]
        # The process image is a pointer. ctypes defaults to c_int, which
        # truncates it on 64-bit systems and can segfault on the first cycle.
        L.ecrt_domain_data.restype = ctypes.c_void_p
        L.ecrt_master_receive.argtypes = [ctypes.c_void_p]
        L.ecrt_master_receive.restype = None
        L.ecrt_master_send.argtypes = [ctypes.c_void_p]
        L.ecrt_master_send.restype = None
        L.ecrt_domain_process.argtypes = [ctypes.c_void_p]
        L.ecrt_domain_process.restype = None
        L.ecrt_domain_queue.argtypes = [ctypes.c_void_p]
        L.ecrt_domain_queue.restype = None
        L.ecrt_master_state.argtypes = [ctypes.c_void_p, ctypes.POINTER(MasterState)]
        L.ecrt_slave_config_state.argtypes = [ctypes.c_void_p, ctypes.POINTER(SlaveState)]
        L.ecrt_domain_state.argtypes = [ctypes.c_void_p, ctypes.POINTER(DomainState)]
        L.ecrt_release_master.argtypes = [ctypes.c_void_p]
        L.ecrt_release_master.restype = None
        L.ecrt_domain_size.argtypes = [ctypes.c_void_p]
        L.ecrt_domain_size.restype = ctypes.c_size_t

    def _load_library(self):
        if self.lib is not None:
            return
        library = ctypes.CDLL(LIBRARY)
        self.lib = library
        try:
            self._declare_api()
        except Exception:
            self.lib = None
            raise

    def configure_pdos(self):
        out_e = (PdoEntryInfo * 8)(*[PdoEntryInfo(0x0005, i + 1, 32) for i in range(8)])
        in_e = (PdoEntryInfo * 8)(*[PdoEntryInfo(0x0005, i + 1, 32) for i in range(8)])
        out_p = (PdoInfo * 1)(PdoInfo(0x1600, 8, out_e))
        in_p = (PdoInfo * 1)(PdoInfo(0x1A00, 8, in_e))
        self._keep = (out_e, in_e, out_p, in_p)      # keep ctypes memory alive
        syncs = (SyncInfo * 3)(SyncInfo(0, 1, 1, out_p, 0),    # EC_DIR_OUTPUT
                               SyncInfo(1, 2, 1, in_p, 0),     # EC_DIR_INPUT
                               SyncInfo(0xFF, 0, 0, None, 0))
        ret = self.lib.ecrt_slave_config_pdos(self.slave, 0xFFFFFFFF, syncs)
        if ret != 0:
            raise RuntimeError("PDO configuration failed: %d" % ret)

    def connect(self):
        self._load_library()
        version = self.lib.ecrt_version_magic()
        if version != 0x0106:
            raise RuntimeError("IgH API version mismatch (0x%04x)" % version)
        self.output_offsets, self.input_offsets = [], []
        self.master = self.lib.ecrt_request_master(0)
        if not self.master:
            raise RuntimeError("Cannot acquire EtherCAT master (another program using it?)")
        self.domain = self.lib.ecrt_master_create_domain(self.master)
        if not self.domain:
            raise RuntimeError("Cannot create domain")
        self.slave = self.lib.ecrt_master_slave_config(
            self.master, 0, SLAVE_POSITION, VENDOR_ID, PRODUCT_CODE)
        if not self.slave:
            raise RuntimeError("Cannot configure slave")
        self.configure_pdos()
        # all 8 entries are registered so the whole process image is mapped; only Dword0 is used
        for sm, offsets in ((0, self.output_offsets), (1, self.input_offsets)):
            for i in range(8):
                off = self.lib.ecrt_slave_config_reg_pdo_entry_pos(
                    self.slave, sm, 0, i, self.domain, None)
                if off < 0:
                    raise RuntimeError("PDO registration failed (SM%d entry %d)" % (sm, i))
                offsets.append(off)
        if self.lib.ecrt_master_activate(self.master) != 0:
            raise RuntimeError("Master activation failed")
        self.pd = self.lib.ecrt_domain_data(self.domain)
        if not self.pd:
            raise RuntimeError("Domain data unavailable")
        size = self.lib.ecrt_domain_size(self.domain)
        offsets = self.output_offsets + self.input_offsets
        if any(offset + 4 > size for offset in offsets):
            raise RuntimeError("PDO registration exceeds the %d-byte process image" % size)

    def write_u32(self, offset, value):
        ctypes.memmove(self.pd + offset, struct.pack("<I", value & 0xFFFFFFFF), 4)

    def read_u32(self, offset):
        return struct.unpack("<I", ctypes.string_at(self.pd + offset, 4))[0]

    def cycle(self):
        try:
            self._cycle_loop()
        except Exception as e:
            with self.lock:
                self.status = "CYCLE ERROR: %s" % e
            self.running = False

    def _cycle_loop(self):
        ms, ss, ds = MasterState(), SlaveState(), DomainState()
        next_t = time.monotonic()
        while self.running:
            next_t += CYCLE_TIME
            self.lib.ecrt_master_receive(self.master)
            t_rx = time.monotonic()
            self.lib.ecrt_domain_process(self.domain)
            self.lib.ecrt_slave_config_state(self.slave, ctypes.byref(ss))
            self.lib.ecrt_master_state(self.master, ctypes.byref(ms))
            self.lib.ecrt_domain_state(self.domain, ctypes.byref(ds))
            operational = bool((ss.state_bits >> 1) & 1)
            al_state = (ss.state_bits >> 2) & 0x0F

            in0 = self.read_u32(self.input_offsets[0])          # encoder
            with self.lock:
                enabled, raw = self.setpoint_enabled, self.setpoint_raw
            out0 = raw if (operational and enabled) else 0
            self.write_u32(self.output_offsets[0], out0)         # setpoint
            for i in range(1, 8):
                self.write_u32(self.output_offsets[i], 0)

            self.lib.ecrt_domain_queue(self.domain)
            self.lib.ecrt_master_send(self.master)

            with self.lock:
                self.out0, self.in0 = out0, in0
                self.seq += 1
                self.history.append((self.seq, t_rx, in0))
                self.wkc, self.wc_state, self.al_state = ds.working_counter, ds.wc_state, al_state
                if not ms.state_bits & 0x10:
                    self.status = "LINK DOWN"
                elif not operational:
                    self.status = "NOT OPERATIONAL"
                else:
                    self.status = "OPERATIONAL"

            delay = next_t - time.monotonic()
            if delay > 0:
                time.sleep(delay)
            else:
                next_t = time.monotonic()          # fell behind: resync, don't burst

    def start(self):
        if self.running or self.master:
            raise RuntimeError("EtherCAT master is already connected")
        try:
            self.connect()
        except Exception as e:
            self._release_master()
            self.status = "CONNECT ERROR: %s" % e
            raise
        with self.lock:
            self.history.clear()
            self.seq = 0
        self.running = True
        self.thread = threading.Thread(target=self.cycle, daemon=True)
        self.thread.start()

    def _release_master(self):
        master = self.master
        self.master = self.domain = self.slave = self.pd = None
        self.output_offsets, self.input_offsets = [], []
        if master and self.lib:
            self.lib.ecrt_release_master(master)

    def stop(self):
        self.running = False
        if self.thread is not None:
            self.thread.join(timeout=2)
            if self.thread.is_alive():
                raise RuntimeError("EtherCAT cycle thread did not stop; master was not released")
            self.thread = None
        self._release_master()
        with self.lock:
            if not self.status.startswith("CYCLE ERROR:"):
                self.status = "Disconnected"


# ------------------------------ GUI ------------------------------------
def circ_diff(target, ang):
    """shortest signed difference target - ang, in [-180, 180)"""
    return (target - ang + 180.0) % 360.0 - 180.0


class EtherCATWindow(QWidget):
    COLS = ["#", "Rev", "Target \u00b0", "Move ms", "Settle ms", "Overshoot \u00b0",
            "Vib p-p \u00b0", "Vib RMS \u00b0", "Period ms"]

    def __init__(self):
        super().__init__()
        self.setWindowTitle("Teckinsoft Motion Control")
        self.setMinimumSize(1280, 600)
        self.resize(1920, 768)
        self.backend = EtherCATBackend()
        self.t0 = time.monotonic()
        self.last_seq = 0
        self.ang = 0.0
        self.set_deg = 0.0
        self.test_running = False
        self._closing = False
        self.rows = []
        self.csv_file = None
        self.csv_writer = None
        big = QFont("Sans", 18, QFont.Bold)
        self.setStyleSheet("""
            QWidget { background: #101820; color: #e6edf3; font-family: Sans; font-size: 15px; }
            QGroupBox { border: 1px solid #344454; border-radius: 8px; margin-top: 12px; padding: 12px; font-weight: bold; }
            QGroupBox::title { subcontrol-origin: margin; left: 12px; padding: 0 6px; color: #8fb8d8; }
            QPushButton { background: #263746; border: 1px solid #496176; border-radius: 6px; padding: 10px 14px; }
            QPushButton:hover { background: #324b60; }
            QPushButton:disabled { color: #71808d; background: #1b2731; }
            QDoubleSpinBox, QSpinBox, QComboBox { background: #182630; border: 1px solid #496176; border-radius: 5px; padding: 8px; min-height: 32px; }
            QTableWidget { background: #15212b; gridline-color: #344454; }
            QHeaderView::section { background: #263746; padding: 6px; border: 0; }
        """)

        # ---- header ----
        self.status = QLabel("DISCONNECTED")
        self.status.setStyleSheet("font-size:20px;background:#555;color:white;padding:12px")
        self.btn_connect = QPushButton("Connect master")
        self.btn_stop = QPushButton("Stop master")
        self.btn_stop.setEnabled(False)
        self.btn_connect.clicked.connect(self.connect_master)
        self.btn_stop.clicked.connect(self.stop_master)
        top = QHBoxLayout()
        top.addWidget(self.status, 1)
        top.addWidget(self.btn_connect)
        top.addWidget(self.btn_stop)

        # ---- live readout ----
        self.dial = Dial()
        self.chart = StripChart()
        self.chart.setMinimumHeight(160)
        self.l_al, self.l_ang, self.l_set = QLabel("-"), QLabel("-"), QLabel("-")
        self.l_err, self.l_wkc = QLabel("-"), QLabel("-")
        for w in (self.l_al, self.l_ang, self.l_set, self.l_err):
            w.setFont(big)
        g = QGridLayout()
        for r, (n, w) in enumerate([("Slave state", self.l_al), ("Angle (Dword0 in)", self.l_ang),
                                    ("Setpoint (Dword0 out)", self.l_set), ("Error", self.l_err),
                                    ("Working counter", self.l_wkc)]):
            g.addWidget(QLabel(n), r, 0)
            g.addWidget(w, r, 1)
        gb_live = QGroupBox("Live")
        gb_live.setLayout(g)

        # ---- manual control ----
        self.chk = QCheckBox("Enable output (Dword0 out)")
        self.chk.toggled.connect(self.on_enable)
        self.spin = QDoubleSpinBox()
        self.spin.setRange(-100000, 100000)
        self.spin.setDecimals(2)
        self.spin.setSingleStep(0.01)
        self.spin.setSuffix(" \u00b0")
        self.spin.setFont(big)
        self.spin.editingFinished.connect(self.send_setpoint)
        btn_send = QPushButton("SEND SETPOINT")
        btn_send.clicked.connect(self.send_setpoint)
        btn_hold = QPushButton("HOLD CURRENT POSITION")
        btn_hold.clicked.connect(self.hold_here)
        ml = QVBoxLayout()
        ml.addWidget(self.chk)
        row = QHBoxLayout()
        row.addWidget(self.spin, 1)
        row.addWidget(btn_send)
        ml.addLayout(row)
        ml.addWidget(btn_hold)
        self.gb_manual = QGroupBox("MANUAL SETPOINT")
        self.gb_manual.setLayout(ml)

        left = QVBoxLayout()
        left.addWidget(self.gb_manual)
        left.addStretch(1)

        # ---- test setup ----
        self.sp_step = QDoubleSpinBox()
        self.sp_step.setRange(0.01, 360.0)
        self.sp_step.setDecimals(2)
        self.sp_step.setSingleStep(0.01)
        self.sp_step.setValue(10)
        self.sp_step.setSuffix(" \u00b0")
        presets = QHBoxLayout()
        for d in (1, 5, 10, 20):
            b = QPushButton("%d\u00b0" % d)
            b.clicked.connect(lambda _, v=d: self.sp_step.setValue(v))
            presets.addWidget(b)
        self.sp_dwell = QSpinBox()
        self.sp_dwell.setRange(0, 600000)
        self.sp_dwell.setSingleStep(50)
        self.sp_dwell.setValue(500)
        self.sp_dwell.setSuffix(" ms")
        self.cb_dir = QComboBox()
        self.cb_dir.addItems(["Clockwise (+)", "Counter-clockwise (-)"])
        self.sp_revs = QSpinBox()
        self.sp_revs.setRange(0, 100000)
        self.sp_revs.setSpecialValueText("continuous")
        self.sp_tol = QDoubleSpinBox()
        self.sp_tol.setRange(0.1, 20.0)
        self.sp_tol.setDecimals(1)
        self.sp_tol.setValue(1.0)
        self.sp_tol.setSuffix(" \u00b0")
        self.sp_stable = QSpinBox()
        self.sp_stable.setRange(0, 5000)
        self.sp_stable.setValue(100)
        self.sp_stable.setSuffix(" ms")
        self.sp_timeout = QSpinBox()
        self.sp_timeout.setRange(1, 600)
        self.sp_timeout.setValue(10)
        self.sp_timeout.setSuffix(" s")
        self.cb_wrap = QCheckBox("Send angle wrapped to 0-359\u00b0")
        self.cb_wrap.setChecked(True)
        tg = QGridLayout()
        r = 0
        for name, w in [("Step size", self.sp_step)]:
            tg.addWidget(QLabel(name), r, 0)
            tg.addWidget(w, r, 1)
            r += 1
        tg.addLayout(presets, r, 0, 1, 2)
        r += 1
        for name, w in [("Dwell between steps", self.sp_dwell), ("Direction", self.cb_dir),
                        ("Revolutions", self.sp_revs), ("In-position tolerance", self.sp_tol),
                        ("Stable time", self.sp_stable), ("Move timeout", self.sp_timeout)]:
            tg.addWidget(QLabel(name), r, 0)
            tg.addWidget(w, r, 1)
            r += 1
        tg.addWidget(self.cb_wrap, r, 0, 1, 2)
        r += 1
        self.btn_start = QPushButton("START LOOP TEST")
        self.btn_start.setStyleSheet("background:#2e8b57;color:white;font-weight:bold;padding:10px")
        self.btn_end = QPushButton("STOP TEST")
        self.btn_end.setStyleSheet("background:#c0392b;color:white;font-weight:bold;padding:10px")
        self.btn_end.setEnabled(False)
        self.btn_start.clicked.connect(self.start_test)
        self.btn_end.clicked.connect(lambda: self.stop_test("Stopped by user"))
        tg.addWidget(self.btn_start, r, 0)
        tg.addWidget(self.btn_end, r, 1)
        r += 1
        self.l_prog = QLabel("Test idle")
        self.l_prog.setWordWrap(True)
        gb_test = QGroupBox("LOOP TEST SETUP")
        gb_test.setLayout(tg)

        self.mode = QComboBox()
        self.mode.addItems(["Setpoint mode", "Loop test mode"])
        self.mode.currentIndexChanged.connect(self.mode_changed)
        mode_row = QHBoxLayout()
        mode_label = QLabel("OPERATING MODE")
        mode_label.setStyleSheet("font-weight:bold;color:#8fb8d8")
        mode_row.addWidget(mode_label)
        mode_row.addWidget(self.mode)
        mode_row.addStretch(1)
        self.mode_stack = QStackedWidget()
        manual_page = QWidget(); manual_page.setLayout(left)
        test_page = QWidget(); test_layout = QVBoxLayout(test_page)
        test_layout.addWidget(gb_test); test_layout.addStretch(1)
        self.mode_stack.addWidget(manual_page); self.mode_stack.addWidget(test_page)
        # ---- results ----
        self.table = QTableWidget(0, len(self.COLS))
        self.table.setHorizontalHeaderLabels(self.COLS)
        self.table.horizontalHeader().setSectionResizeMode(QHeaderView.Stretch)
        self.table.setEditTriggers(QTableWidget.NoEditTriggers)
        self.l_sum = QLabel("No steps yet")
        self.l_log = QLabel("")
        self.l_log.setStyleSheet("color:gray")

        left_panel = QVBoxLayout()
        left_panel.addLayout(mode_row)
        left_panel.addWidget(self.mode_stack, 1)
        results_row = QHBoxLayout()
        results_row.addWidget(self.l_sum, 3)
        results_row.addWidget(self.l_prog, 2)
        right_panel = QVBoxLayout()
        right_panel.addWidget(gb_live)
        right_panel.addWidget(self.chart, 4)
        right_panel.addLayout(results_row)
        right_panel.addWidget(self.table, 1)
        panels = QHBoxLayout()
        panels.addLayout(left_panel, 1)
        panels.addLayout(right_panel, 4)

        root = QVBoxLayout(self)
        title = QLabel("MOTION CONTROL  /  LIVE FEEDBACK")
        title.setStyleSheet("font-size:22px;font-weight:bold;color:#d7e8f5;padding:5px")
        root.addWidget(title)
        root.addLayout(top)
        root.addLayout(panels, 1)
        root.addWidget(self.l_log)

        self.eng_timer = QTimer(self)
        self.eng_timer.timeout.connect(self.engine_tick)
        self.eng_timer.start(10)
        self.ui_timer = QTimer(self)
        self.ui_timer.timeout.connect(self.update_display)
        self.ui_timer.start(50)

    # ------------------------------------------------------------------ units
    def raw_to_deg(self, raw):
        v = raw - (1 << 32) if raw & 0x80000000 else raw
        return v / 100.0

    def deg_to_raw(self, deg):
        raw = int(round(deg * 100.0))
        return raw & 0xFFFFFFFF

    # --------------------------------------------------------- master control
    def connect_master(self):
        try:
            self.chk.setChecked(False)
            self.backend.start()
            self.last_seq = 0
            self.chart.clear()
            self.t0 = time.monotonic()
            self.btn_connect.setEnabled(False)
            self.btn_stop.setEnabled(True)
        except Exception as e:
            self.status.setText("ERROR: %s" % e)
            self.status.setStyleSheet("font-size:20px;color:white;padding:12px;background:#a93226")

    def stop_master(self):
        if self.test_running:
            self.stop_test("Master stopped", hold=False)
        self.chk.setChecked(False)
        try:
            self.backend.stop()
        except RuntimeError as e:
            self.status.setText("STOP ERROR: %s" % e)
            self.status.setStyleSheet("font-size:20px;color:white;padding:12px;background:#a93226")
            return
        self.status.setText("DISCONNECTED")
        self.status.setStyleSheet("font-size:16px;background:#555;color:white;padding:10px")
        self.btn_connect.setEnabled(True)
        self.btn_stop.setEnabled(False)

    # ----------------------------------------------------------- output control
    def set_output_deg(self, deg):
        self.set_deg = deg
        self.spin.blockSignals(True)
        self.spin.setValue(deg)
        self.spin.blockSignals(False)
        with self.backend.lock:
            self.backend.setpoint_raw = self.deg_to_raw(deg)
            self.backend.setpoint_enabled = self.chk.isChecked() and self.backend.running

    def send_setpoint(self, *_):
        if not self.backend.running:
            self.l_prog.setText("Connect EtherCAT and wait for OPERATIONAL before commanding a position.")
            return
        if not self.chk.isChecked():
            self.l_prog.setText("Enable output first. Enabling holds the current encoder position.")
            return
        self.set_output_deg(self.spin.value())

    def hold_here(self):
        self.set_output_deg(self.ang)

    def on_enable(self, on):
        if on and not self.test_running:
            if not self.backend.running or self.backend.status != "OPERATIONAL":
                self.chk.blockSignals(True); self.chk.setChecked(False); self.chk.blockSignals(False)
                self.l_prog.setText("Connect the master and wait for OPERATIONAL before enabling output.")
                return
            self.set_output_deg(self.ang)
            self.l_prog.setText("Output enabled; holding current position. Enter a target and press SEND SETPOINT.")
        else:
            with self.backend.lock:
                self.backend.setpoint_enabled = False
                self.backend.setpoint_raw = self.deg_to_raw(self.ang)

    def mode_changed(self, index):
        self.mode_stack.setCurrentIndex(index)
        if index == 1:
            if self.chk.isChecked():
                self.chk.setChecked(False)
            self.l_prog.setText("Connect the master, then configure step size and dwell time to start the loop test.")
        elif not self.test_running:
            self.l_prog.setText("Setpoint mode: enable output, then send a target position.")

    # -------------------------------------------------------------- loop test
    def start_test(self):
        if not self.backend.running or self.backend.status != "OPERATIONAL":
            self.l_prog.setText("Connect the master and wait for OPERATIONAL first.")
            return
        if self.test_running:
            return
        self.base = self.ang
        self.abs_target = self.base
        self.progress = 0
        self.rev_done = 0
        self.step_no = 0
        self.prev_cmd = None
        self.dir = 1 if self.cb_dir.currentIndex() == 0 else -1
        self.rows = []
        self.table.setRowCount(0)
        self.test_running = True
        self.mode.setEnabled(False)
        self.gb_manual.setEnabled(False)
        self.btn_start.setEnabled(False)
        self.btn_end.setEnabled(True)
        self.set_output_deg(self.base)               # hold current angle ...
        self.chk.blockSignals(True)
        self.chk.setChecked(True)                    # ... then enable output
        self.chk.blockSignals(False)
        self.set_output_deg(self.base)
        name = "steptest_%s.csv" % datetime.datetime.now().strftime("%Y%m%d_%H%M%S")
        path = os.path.abspath(name)
        self.csv_file = open(path, "w", newline="")
        self.csv_writer = csv.writer(self.csv_file)
        self.csv_writer.writerow(["# step_deg", self.sp_step.value(), "dwell_ms", self.sp_dwell.value(),
                                  "dir", self.dir, "tol_deg", self.sp_tol.value()])
        self.csv_writer.writerow(["step", "rev", "target_deg", "move_ms", "settle_ms",
                                  "overshoot_deg", "vib_pp_deg", "vib_rms_deg", "period_ms"])
        self.l_log.setText("Logging to " + path)
        self.next_step()

    def stop_test(self, msg, hold=True):
        was = self.test_running
        self.test_running = False
        self.gb_manual.setEnabled(True)
        self.btn_start.setEnabled(True)
        self.btn_end.setEnabled(False)
        self.mode.setEnabled(True)
        if was and hold and self.backend.running and self.chk.isChecked():
            self.set_output_deg(self.ang)            # hold where it is
        if self.csv_file:
            self.csv_file.close()
            self.csv_file = None
        self.l_prog.setText(msg)

    def err(self, target, ang):
        return circ_diff(target, ang) if self.cb_wrap.isChecked() else target - ang

    def next_step(self):
        step = self.sp_step.value()                  # read live, adjustable while running
        amt = min(step, 360 - self.progress)
        self.progress += amt
        self.abs_target += self.dir * amt
        self.cur_rev = self.rev_done + 1
        if self.progress >= 360:
            self.progress = 0
            self.rev_done += 1
            self.rev_closed = True
        else:
            self.rev_closed = False
        self.step_no += 1
        self.cmd_target = (self.abs_target % 360) if self.cb_wrap.isChecked() else self.abs_target
        self.tol = min(self.sp_tol.value(), amt * 0.5)
        self.cur_over = 0.0
        self.first_in = None
        self.run_start = None
        self.settle_t = None
        self.vib = []
        self.state = "MOVING"
        now = time.monotonic()
        self.period_ms = (now - self.prev_cmd) * 1000.0 if self.prev_cmd else None
        self.prev_cmd = now
        self.t_cmd = now
        self.set_output_deg(self.cmd_target)

    def step_sample(self, t, ang):
        if t <= self.t_cmd:
            return                                   # sample from before the command
        e = self.err(self.cmd_target, ang)
        self.cur_over = max(self.cur_over, -self.dir * e)
        if self.state == "MOVING":
            if abs(e) <= self.tol:
                if self.first_in is None:
                    self.first_in = t
                if self.run_start is None:
                    self.run_start = t
                if (t - self.run_start) * 1000.0 >= self.sp_stable.value():
                    self.settle_t = self.run_start
                    self.dwell_start = t
                    self.vib = [e]
                    self.state = "DWELL"
            else:
                self.run_start = None
            if t - self.t_cmd > self.sp_timeout.value():
                self.stop_test("TIMEOUT on step %d (target %.2f\u00b0, angle %.2f\u00b0) - test stopped"
                               % (self.step_no, self.cmd_target, ang))
        elif self.state == "DWELL":
            self.vib.append(e)
            if (t - self.dwell_start) * 1000.0 >= self.sp_dwell.value():
                self.finish_step()

    def finish_step(self):
        v = self.vib
        pp = max(v) - min(v) if v else 0.0
        mean = sum(v) / len(v) if v else 0.0
        rms = math.sqrt(sum((x - mean) ** 2 for x in v) / len(v)) if v else 0.0
        row = [self.step_no, self.cur_rev, self.cmd_target,
               (self.first_in - self.t_cmd) * 1000.0, (self.settle_t - self.t_cmd) * 1000.0,
               max(0.0, self.cur_over), pp, rms, self.period_ms]
        self.add_row(row)
        revs = self.sp_revs.value()
        if self.rev_closed and revs > 0 and self.rev_done >= revs:
            self.stop_test("Completed %d revolution(s), %d steps" % (self.rev_done, self.step_no))
        else:
            self.next_step()

    def add_row(self, row):
        self.rows.append(row)
        if self.csv_writer:
            self.csv_writer.writerow(["" if x is None else (x if isinstance(x, int) else "%.3f" % x)
                                      for x in row])
            self.csv_file.flush()
        r = self.table.rowCount()
        self.table.insertRow(r)
        fmt = ["%d", "%d", "%.2f", "%.0f", "%.0f", "%.2f", "%.2f", "%.3f", "%.0f"]
        for c, (f, x) in enumerate(zip(fmt, row)):
            it = QTableWidgetItem("-" if x is None else f % x)
            it.setTextAlignment(Qt.AlignCenter)
            self.table.setItem(r, c, it)
        if self.table.rowCount() > 1000:
            self.table.removeRow(0)
        self.table.scrollToBottom()
        n = len(self.rows)
        mv = [x[3] for x in self.rows]
        per = [x[8] for x in self.rows if x[8] is not None]
        self.l_sum.setText(
            "Steps: %d   |   Move avg %.0f ms (max %.0f)   |   Overshoot max %.2f\u00b0   |   "
            "Vibration p-p max %.2f\u00b0   RMS max %.3f\u00b0   |   Period avg %.0f ms" %
            (n, sum(mv) / n, max(mv), max(x[5] for x in self.rows),
             max(x[6] for x in self.rows), max(x[7] for x in self.rows),
             (sum(per) / len(per)) if per else 0.0))

    # ------------------------------------------------------------------ engine
    def engine_tick(self):
        if self._closing:
            return
        if not self.backend.running:
            if self.test_running:
                self.stop_test("Master stopped", hold=False)
            return
        with self.backend.lock:
            samples = [s for s in self.backend.history if s[0] > self.last_seq]
        if not samples:
            return
        self.last_seq = samples[-1][0]
        for _seq, t, raw in samples:
            self.ang = self.raw_to_deg(raw)
            setp = self.set_deg if self.chk.isChecked() else self.ang
            self.chart.add(t - self.t0, self.ang, setp)
            if self.test_running:
                self.step_sample(t, self.ang)
                if not self.test_running:
                    break

    # ----------------------------------------------------------------- display
    def update_display(self):
        if self._closing:
            return
        if not self.backend.running:
            if self.backend.status.startswith("CYCLE ERROR:"):
                try:
                    self.backend.stop()
                except RuntimeError as e:
                    self.status.setText("STOP ERROR: %s" % e)
                    self.status.setStyleSheet("font-size:20px;color:white;padding:12px;background:#a93226")
                    return
                self.status.setText(self.backend.status)
                self.status.setStyleSheet("font-size:20px;color:white;padding:12px;background:#a93226")
                self.btn_connect.setEnabled(True)
                self.btn_stop.setEnabled(False)
            return
        with self.backend.lock:
            status, wkc = self.backend.status, self.backend.wkc
            wcs, al, out0 = self.backend.wc_state, self.backend.al_state, self.backend.out0
        enabled = self.chk.isChecked()
        self.status.setText("EtherCAT: %s%s" % (status, "" if enabled else "   (output disabled)"))
        self.status.setStyleSheet("font-size:20px;color:white;padding:12px;background:%s" %
                                  ("#2e8b57" if status == "OPERATIONAL" else "#b8860b"))
        self.l_al.setText(AL_NAMES.get(al, "0x%02x" % al))
        self.l_ang.setText("%.2f\u00b0" % self.ang)
        self.l_set.setText("%.2f\u00b0" % self.raw_to_deg(out0))
        self.l_err.setText("%+.2f\u00b0" % self.err(self.set_deg, self.ang) if enabled else "-")
        self.l_wkc.setText("%d (%s)" % (wkc, {0: "none", 1: "incomplete", 2: "complete"}.get(wcs, "?")))
        self.dial.set_values(self.ang, self.set_deg if enabled else self.ang)
        if self.test_running:
            revs = self.sp_revs.value()
            self.l_prog.setText("Running: step %d, rev %d%s, target %.2f\u00b0, %s" %
                                (self.step_no, self.cur_rev, "/%d" % revs if revs else " (continuous)",
                                 self.cmd_target, self.state))

    def closeEvent(self, e):
        self._closing = True
        self.eng_timer.stop()
        self.ui_timer.stop()
        if self.test_running:
            self.stop_test("Closed", hold=False)
        self.chk.setChecked(False)
        try:
            self.backend.stop()
        except RuntimeError as error:
            self.status.setText("STOP ERROR: %s" % error)
            self._closing = False
            self.eng_timer.start()
            self.ui_timer.start()
            e.ignore()
            return
        e.accept()

    def keyPressEvent(self, event):
        if event.key() == Qt.Key_Escape and self.isFullScreen():
            self.showNormal()
            return
        super().keyPressEvent(event)


if __name__ == "__main__":
    app = QApplication(sys.argv)
    w = EtherCATWindow()
    w.showFullScreen()
    sys.exit(app.exec_())
