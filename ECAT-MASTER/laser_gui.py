#!/usr/bin/env python3
"""
laser_gui.py - PyQt5 front-end for the Teckinsoft 2D Laser Head (EtherCAT, IgH master)

The real-time EtherCAT loop stays in the C program `laser_ctl`; this GUI starts it
with --machine, reads its "DATA ..." lines and sends setpoints (degrees) to its stdin.

Only PyQt5 is required (plots are drawn with QPainter).

Usage (on the AM62, with a display):
    ./laser_gui.py                                  # runs ./laser_ctl --machine
    ./laser_gui.py --cmd "/home/root/laser_ctl"

Usage (GUI on your PC, EtherCAT master on the AM62):
    ./laser_gui.py --cmd "ssh -tt root@<AM62-IP> /home/root/laser_ctl"
"""
import sys
import shlex
import time
import argparse
from collections import deque

from PyQt5.QtCore import Qt, QProcess, QRectF, QPointF
from PyQt5.QtGui import QPainter, QPen, QColor, QFont, QPolygonF
from PyQt5.QtWidgets import (
    QApplication, QWidget, QMainWindow, QVBoxLayout, QHBoxLayout, QGridLayout,
    QLabel, QPushButton, QDoubleSpinBox, QSlider, QGroupBox, QPlainTextEdit,
)

AL_NAMES = {0x01: "INIT", 0x02: "PREOP", 0x04: "SAFEOP", 0x08: "OP"}


# --------------------------------------------------------------------------- #
# Dial: needle = actual angle, red triangle = setpoint (0 deg at top, clockwise)
# --------------------------------------------------------------------------- #
class Dial(QWidget):
    def __init__(self):
        super().__init__()
        self.actual = 0.0
        self.setpoint = 0.0
        self.setMinimumSize(240, 240)

    def set_values(self, actual, setpoint):
        self.actual, self.setpoint = actual, setpoint
        self.update()

    def paintEvent(self, _):
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing)
        side = min(self.width(), self.height())
        p.translate(self.width() / 2, self.height() / 2)
        p.scale(side / 240.0, side / 240.0)

        p.setPen(QPen(QColor(110, 110, 110), 2))
        p.setBrush(QColor(250, 250, 250))
        p.drawEllipse(QPointF(0, 0), 105, 105)

        for i in range(36):                                  # ticks every 10 deg
            p.save()
            p.rotate(i * 10)
            p.drawLine(0, -105, 0, -105 + (12 if i % 9 == 0 else 6))
            p.restore()

        p.setPen(QColor(60, 60, 60))
        p.setFont(QFont("Sans", 9))
        import math
        for deg in (0, 90, 180, 270):
            x = math.sin(math.radians(deg)) * 80
            y = -math.cos(math.radians(deg)) * 80
            p.drawText(QRectF(x - 18, y - 10, 36, 20), Qt.AlignCenter, str(deg))

        p.save()                                             # setpoint marker
        p.rotate(self.setpoint)
        p.setPen(Qt.NoPen)
        p.setBrush(QColor(220, 50, 50))
        p.drawPolygon(QPolygonF([QPointF(0, -105), QPointF(-8, -88), QPointF(8, -88)]))
        p.restore()

        p.save()                                             # actual needle
        p.rotate(self.actual)
        p.setPen(QPen(QColor(30, 100, 220), 4, Qt.SolidLine, Qt.RoundCap))
        p.drawLine(0, 0, 0, -78)
        p.restore()

        p.setPen(Qt.NoPen)
        p.setBrush(QColor(40, 40, 40))
        p.drawEllipse(QPointF(0, 0), 7, 7)


# --------------------------------------------------------------------------- #
# Strip chart of actual vs setpoint (degrees) over the last WINDOW seconds
# --------------------------------------------------------------------------- #
class StripChart(QWidget):
    WINDOW = 20.0

    def __init__(self):
        super().__init__()
        self.data = deque()                                  # (t, actual, setpoint)
        self.setMinimumHeight(220)

    def add(self, t, actual, setpoint):
        self.data.append((t, actual, setpoint))
        while self.data and t - self.data[0][0] > self.WINDOW:
            self.data.popleft()
        self.update()

    def clear(self):
        self.data.clear()
        self.update()

    def paintEvent(self, _):
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing)
        p.fillRect(self.rect(), QColor(255, 255, 255))
        ml, mr, mt, mb = 72, 12, 30, 38
        plot = QRectF(ml, mt, self.width() - ml - mr, self.height() - mt - mb)
        p.setPen(QColor(150, 150, 150))
        p.drawRect(plot)
        if len(self.data) < 2:
            return

        vals = [v for d in self.data for v in (d[1], d[2])]
        lo, hi = min(vals), max(vals)
        if hi - lo < 10:
            mid = (hi + lo) / 2
            lo, hi = mid - 5, mid + 5
        pad = (hi - lo) * 0.1
        lo, hi = lo - pad, hi + pad
        t_now = self.data[-1][0]

        def X(t):
            return plot.left() + (t - (t_now - self.WINDOW)) / self.WINDOW * plot.width()

        def Y(v):
            return plot.bottom() - (v - lo) / (hi - lo) * plot.height()

        p.setFont(QFont("Sans", 8))
        for i in range(5):                                   # horizontal grid + labels
            v = lo + (hi - lo) * i / 4
            y = Y(v)
            p.setPen(QPen(QColor(225, 225, 225), 1))
            p.drawLine(QPointF(plot.left(), y), QPointF(plot.right(), y))
            p.setPen(QColor(80, 80, 80))
            p.drawText(QRectF(0, y - 8, ml - 6, 16), Qt.AlignRight | Qt.AlignVCenter, "%.1f" % v)
        p.drawText(QRectF(plot.left(), plot.bottom() + 4, 80, 16), Qt.AlignLeft, "-%d s" % self.WINDOW)
        p.drawText(QRectF(plot.right() - 40, plot.bottom() + 4, 40, 16), Qt.AlignRight, "now")

        p.setPen(QPen(QColor(255, 155, 55), 3))              # target position: solid orange
        p.drawPolyline(QPolygonF([QPointF(X(t), Y(s)) for t, a, s in self.data]))
        p.setPen(QPen(QColor(20, 115, 210), 2, Qt.DotLine))  # actual position: dotted blue
        p.drawPolyline(QPolygonF([QPointF(X(t), Y(a)) for t, a, s in self.data]))

        p.setPen(QColor(35, 45, 55))
        p.drawText(QRectF(plot.left(), 2, plot.width(), 20), Qt.AlignCenter, "POSITION vs TIME")
        p.save()
        p.translate(15, plot.center().y())
        p.rotate(-90)
        p.drawText(QRectF(-plot.height() / 2, -9, plot.height(), 18), Qt.AlignCenter, "Position [deg]")
        p.restore()
        p.setPen(QPen(QColor(20, 115, 210), 2, Qt.DotLine))
        p.drawLine(QPointF(plot.right() - 250, plot.top() - 10), QPointF(plot.right() - 218, plot.top() - 10))
        p.setPen(QColor(35, 45, 55))
        p.drawText(QPointF(plot.right() - 212, plot.top() - 6), "Actual position")
        p.setPen(QPen(QColor(255, 155, 55), 3))
        p.drawLine(QPointF(plot.right() - 112, plot.top() - 10), QPointF(plot.right() - 80, plot.top() - 10))
        p.setPen(QColor(35, 45, 55))
        p.drawText(QPointF(plot.right() - 74, plot.top() - 6), "Target")
        p.drawText(QRectF(plot.left(), plot.bottom() + 18, plot.width(), 18), Qt.AlignCenter, "Time (last 20 seconds) [s]")


# --------------------------------------------------------------------------- #
# Main window
# --------------------------------------------------------------------------- #
class MainWindow(QMainWindow):
    def __init__(self, cmd):
        super().__init__()
        self.setWindowTitle("Teckinsoft 2D Laser Head - EtherCAT control")
        self.cmd = shlex.split(cmd)
        self.buf = ""
        self.t0 = time.monotonic()

        self.proc = QProcess(self)
        self.proc.readyReadStandardOutput.connect(self.on_stdout)
        self.proc.readyReadStandardError.connect(self.on_stderr)
        self.proc.started.connect(lambda: self.set_running(True))
        self.proc.finished.connect(self.on_finished)
        self.proc.errorOccurred.connect(lambda e: self.log("Process error: %s" % e))

        # ---- widgets -------------------------------------------------------
        self.dial = Dial()
        self.chart = StripChart()

        self.lbl_state = QLabel("STOPPED")
        self.lbl_counts = QLabel("-")
        self.lbl_deg = QLabel("-")
        self.lbl_set = QLabel("-")
        self.lbl_err = QLabel("-")
        self.lbl_wc = QLabel("-")
        big = QFont("Sans", 14, QFont.Bold)
        for w in (self.lbl_counts, self.lbl_deg, self.lbl_set, self.lbl_err):
            w.setFont(big)
        self.lbl_state.setFont(big)

        grid = QGridLayout()
        for r, (name, w) in enumerate([
                ("Slave state", self.lbl_state),
                ("Encoder [counts]", self.lbl_counts),
                ("Encoder [deg]", self.lbl_deg),
                ("Setpoint [deg]", self.lbl_set),
                ("Error [deg]", self.lbl_err),
                ("Working counter", self.lbl_wc)]):
            grid.addWidget(QLabel(name), r, 0)
            grid.addWidget(w, r, 1)
        status_box = QGroupBox("Status")
        status_box.setLayout(grid)

        # controls
        self.spin = QDoubleSpinBox()
        self.spin.setRange(-100000.0, 100000.0)
        self.spin.setDecimals(2)
        self.spin.setSingleStep(1.0)
        self.spin.setSuffix(" \u00b0")
        self.spin.setFont(big)
        self.spin.editingFinished.connect(self.send_setpoint)   # Enter key

        self.slider = QSlider(Qt.Horizontal)
        self.slider.setRange(0, 360)
        self.slider.valueChanged.connect(lambda v: self.spin.setValue(float(v)))
        self.slider.sliderReleased.connect(self.send_setpoint)

        btn_send = QPushButton("Send setpoint")
        btn_send.clicked.connect(self.send_setpoint)

        presets = QHBoxLayout()
        for deg in (0, 90, 180, 270):
            b = QPushButton("%d\u00b0" % deg)
            b.clicked.connect(lambda _, d=deg: self.go_to(d))
            presets.addWidget(b)
        steps = QHBoxLayout()
        for delta in (-10, -1, 1, 10):
            b = QPushButton("%+d\u00b0" % delta)
            b.clicked.connect(lambda _, d=delta: self.go_to(self.spin.value() + d))
            steps.addWidget(b)

        self.btn_start = QPushButton("Start EtherCAT")
        self.btn_start.clicked.connect(self.start_proc)
        self.btn_stop = QPushButton("Stop")
        self.btn_stop.clicked.connect(self.stop_proc)
        run_row = QHBoxLayout()
        run_row.addWidget(self.btn_start)
        run_row.addWidget(self.btn_stop)

        ctl = QVBoxLayout()
        ctl.addWidget(QLabel("Setpoint [deg]"))
        ctl.addWidget(self.spin)
        ctl.addWidget(self.slider)
        ctl.addWidget(btn_send)
        ctl.addLayout(presets)
        ctl.addLayout(steps)
        ctl.addStretch(1)
        ctl.addLayout(run_row)
        ctl_box = QGroupBox("Control")
        ctl_box.setLayout(ctl)

        self.log_view = QPlainTextEdit()
        self.log_view.setReadOnly(True)
        self.log_view.setMaximumHeight(70)

        top = QHBoxLayout()
        top.addWidget(self.dial, 2)
        top.addWidget(status_box, 2)
        top.addWidget(ctl_box, 2)
        root = QVBoxLayout()
        root.addLayout(top)
        root.addWidget(self.chart, 1)
        root.addWidget(self.log_view)
        central = QWidget()
        central.setLayout(root)
        self.setCentralWidget(central)
        self.resize(1000, 700)
        self.set_running(False)

    # ---- helpers -----------------------------------------------------------
    def log(self, text):
        self.log_view.appendPlainText(text)

    def set_running(self, running):
        self.btn_start.setEnabled(not running)
        self.btn_stop.setEnabled(running)
        if not running:
            self.lbl_state.setText("STOPPED")
            self.lbl_state.setStyleSheet("color: gray;")

    def start_proc(self):
        self.chart.clear()
        self.t0 = time.monotonic()
        self.buf = ""
        prog, args = self.cmd[0], self.cmd[1:]
        # start with the setpoint currently shown, so the head is not sent to 0 unexpectedly
        args += ["--machine", "%.4f" % self.spin.value()]
        self.log("Starting: %s %s" % (prog, " ".join(args)))
        self.proc.start(prog, args)

    def stop_proc(self):
        if self.proc.state() != QProcess.NotRunning:
            self.proc.closeWriteChannel()        # laser_ctl exits cleanly on stdin EOF
            if not self.proc.waitForFinished(1500):
                self.proc.terminate()
                if not self.proc.waitForFinished(1500):
                    self.proc.kill()

    def on_finished(self, code, _status):
        self.log("laser_ctl exited (code %d)" % code)
        self.set_running(False)

    def go_to(self, deg):
        self.spin.setValue(deg)
        if 0 <= deg <= 360:
            self.slider.blockSignals(True)
            self.slider.setValue(int(deg))
            self.slider.blockSignals(False)
        self.send_setpoint()

    def send_setpoint(self):
        if self.proc.state() == QProcess.Running:
            self.proc.write(("%.4f\n" % self.spin.value()).encode())

    # ---- process output ----------------------------------------------------
    def on_stderr(self):
        self.log(bytes(self.proc.readAllStandardError()).decode(errors="replace").strip())

    def on_stdout(self):
        self.buf += bytes(self.proc.readAllStandardOutput()).decode(errors="replace")
        *lines, self.buf = self.buf.split("\n")
        for line in lines:
            parts = line.split()
            if len(parts) == 7 and parts[0] == "DATA":
                try:
                    counts = int(parts[1])
                    deg, setp = float(parts[2]), float(parts[3])
                    wc, wc_ok, al = int(parts[4]), int(parts[5]), int(parts[6])
                except ValueError:
                    continue
                self.update_view(counts, deg, setp, wc, wc_ok, al)
            elif line.strip():
                self.log(line.strip())

    def update_view(self, counts, deg, setp, wc, wc_ok, al):
        self.lbl_counts.setText("%d" % counts)
        self.lbl_deg.setText("%.3f" % deg)
        self.lbl_set.setText("%.3f" % setp)
        self.lbl_err.setText("%.3f" % (setp - deg))
        self.lbl_wc.setText("%d (%s)" % (wc, "OK" if wc_ok else "BAD"))
        state = AL_NAMES.get(al & 0x0F, "0x%02x" % al)
        self.lbl_state.setText(state)
        self.lbl_state.setStyleSheet("color: %s;" % ("green" if state == "OP" else "darkorange"))
        self.dial.set_values(deg, setp)
        self.chart.add(time.monotonic() - self.t0, deg, setp)

    def closeEvent(self, e):
        self.stop_proc()
        e.accept()


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--cmd", default="./laser_ctl",
                    help='command that runs laser_ctl, e.g. "ssh -tt root@192.168.1.50 /home/root/laser_ctl"')
    args, qt_args = ap.parse_known_args()
    app = QApplication([sys.argv[0]] + qt_args)
    w = MainWindow(args.cmd)
    w.show()
    sys.exit(app.exec_())


if __name__ == "__main__":
    main()
