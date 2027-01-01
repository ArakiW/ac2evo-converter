"""Pit-Wall Telemetry Console QSS Theme & Custom Antialiased QPainter Widgets for Pure Native Qt 6 ac2evo Studio."""
from __future__ import annotations

import math
from typing import Any, Dict, List, Optional, Tuple

from PySide6.QtCore import QPointF, QRectF, Qt
from PySide6.QtGui import (
    QBrush,
    QColor,
    QFont,
    QIcon,
    QPainter,
    QPainterPath,
    QPen,
    QPixmap,
    QRadialGradient,
)
from PySide6.QtWidgets import QWidget

from .i18n import tr

# ---------------------------------------------------------------------------
# Pit-Wall Telemetry Palette (matches DESIGN.md verbatim)
# ---------------------------------------------------------------------------
BG_CHASSIS = "#13161A"
BG_PANEL = "#1A1E24"
BG_WELL = "#15191E"
BG_HOVER = "#222831"
BG_ACTIVE = "#272F3A"
RULE = "#2A323D"
RULE_STRONG = "#3C4756"
INK = "#E8EEF5"
INK_MUTED = "#9BA7B6"
INK_DIM = "#7C899A"
AMBER = "#F5A623"
AMBER_INK = "#111418"
CYAN = "#38BDF8"
GREEN = "#22C55E"
RED = "#EF4444"

PITWALL_QSS = f"""
QWidget {{
    background-color: {BG_CHASSIS};
    color: {INK};
    font-family: "Segoe UI", "Microsoft YaHei UI", "PingFang SC", sans-serif;
    font-size: 13px;
}}

QMainWindow, QDialog {{
    background-color: {BG_CHASSIS};
}}

/* Top Bar */
QFrame#TopBar {{
    background-color: {BG_PANEL};
    border-bottom: 1px solid {RULE};
}}

QLabel#BrandName {{
    font-size: 14px;
    font-weight: 700;
    color: {INK};
    background: transparent;
}}

QLabel#VersionTag {{
    font-family: "Cascadia Mono", "Consolas", monospace;
    font-size: 11px;
    color: {INK_MUTED};
    background-color: {BG_WELL};
    border: 1px solid {RULE};
    border-radius: 3px;
    padding: 1px 6px;
}}

QLabel[role="probe"] {{
    font-family: "Cascadia Mono", "Consolas", monospace;
    font-size: 11px;
    color: {INK_MUTED};
    background: transparent;
    padding: 0 4px;
}}
QLabel[role="probe"][ok="true"] {{ color: {INK}; }}
QLabel[role="probe"][ok="false"] {{ color: {RED}; }}

QLabel[role="warnBadge"] {{
    font-size: 11px;
    font-weight: 600;
    color: {AMBER};
    background-color: #2A2315;
    border: 1px solid {AMBER};
    border-radius: 3px;
    padding: 2px 7px;
}}

/* Left Navigation Rail */
QFrame#StationRail {{
    background-color: {BG_PANEL};
    border-right: 1px solid {RULE};
}}

QPushButton[role="railBtn"] {{
    background: transparent;
    border: 1px solid transparent;
    border-left: 2px solid transparent;
    border-radius: 3px;
    text-align: left;
    padding: 8px 10px;
    color: {INK_MUTED};
    font-size: 13px;
    font-weight: 500;
}}
QPushButton[role="railBtn"]:hover {{
    background-color: {BG_HOVER};
    color: {INK};
}}
QPushButton[role="railBtn"]:checked {{
    background-color: {BG_ACTIVE};
    border-color: {RULE};
    border-left: 2px solid {AMBER};
    color: {AMBER};
    font-weight: 600;
}}

QFrame#RailDropCue {{
    background-color: {BG_WELL};
    border: 1px dashed {RULE_STRONG};
    border-radius: 4px;
}}

/* Panels & Columns */
QFrame[role="assetCol"] {{
    background-color: {BG_PANEL};
    border-right: 1px solid {RULE};
}}
QFrame[role="panel"] {{
    background-color: {BG_PANEL};
    border: 1px solid {RULE};
    border-radius: 4px;
}}
QFrame[role="well"] {{
    background-color: {BG_WELL};
    border: 1px solid {RULE};
    border-radius: 4px;
}}
QFrame#ShowroomDock {{
    background-color: {BG_PANEL};
    border-top: 1px solid {RULE};
}}

/* Typography helpers */
QLabel[role="h2"] {{
    font-size: 15px;
    font-weight: 600;
    color: {INK};
    background: transparent;
}}
QLabel[role="h3"] {{
    font-size: 13px;
    font-weight: 600;
    color: {INK};
    background: transparent;
}}
QLabel[role="muted"] {{
    font-size: 12px;
    color: {INK_MUTED};
    background: transparent;
}}
QLabel[role="monoDim"] {{
    font-family: "Cascadia Mono", "Consolas", monospace;
    font-size: 11px;
    color: {INK_DIM};
    background: transparent;
}}
QLabel[role="readoutAmber"] {{
    font-family: "Cascadia Mono", "Consolas", monospace;
    font-size: 17px;
    font-weight: 700;
    color: {AMBER};
    background: transparent;
}}
QLabel[role="readoutCyan"] {{
    font-family: "Cascadia Mono", "Consolas", monospace;
    font-size: 17px;
    font-weight: 700;
    color: {CYAN};
    background: transparent;
}}
QLabel[role="readoutInk"] {{
    font-family: "Cascadia Mono", "Consolas", monospace;
    font-size: 17px;
    font-weight: 700;
    color: {INK};
    background: transparent;
}}

/* Buttons */
QPushButton {{
    background-color: {BG_HOVER};
    border: 1px solid {RULE_STRONG};
    border-radius: 3px;
    color: {INK};
    padding: 5px 11px;
    font-size: 12.5px;
}}
QPushButton:hover {{
    background-color: {BG_ACTIVE};
    border-color: {INK_DIM};
}}
QPushButton:pressed {{
    background-color: {BG_WELL};
}}
QPushButton:disabled {{
    color: {INK_DIM};
    background-color: {BG_WELL};
    border-color: {RULE};
}}

QPushButton[role="primary"] {{
    background-color: {AMBER};
    border: 1px solid {AMBER};
    color: {AMBER_INK};
    font-weight: 700;
    padding: 6px 14px;
}}
QPushButton[role="primary"]:hover {{
    background-color: #FFB63D;
    border-color: #FFB63D;
}}
QPushButton[role="primary"]:disabled {{
    background-color: #3A3224;
    border-color: #4A3E28;
    color: #887D6A;
}}

QPushButton[role="outlineAmber"] {{
    background-color: transparent;
    border: 1px solid {AMBER};
    color: {AMBER};
    font-weight: 600;
    padding: 5px 12px;
}}
QPushButton[role="outlineAmber"]:hover {{
    background-color: #2A2315;
}}

QPushButton[role="danger"] {{
    background-color: #2A1719;
    border: 1px solid #6E2B30;
    color: #FCA5A5;
}}
QPushButton[role="danger"]:hover {{
    background-color: #3D1D21;
    border-color: {RED};
}}

QPushButton[role="toggle"] {{
    background-color: {BG_WELL};
    border: 1px solid {RULE_STRONG};
    color: {INK_MUTED};
    padding: 4px 10px;
    font-size: 12px;
}}
QPushButton[role="toggle"]:hover {{
    color: {INK};
}}
QPushButton[role="toggle"]:checked {{
    background-color: {BG_ACTIVE};
    border-color: {AMBER};
    color: {AMBER};
    font-weight: 600;
}}

QPushButton[role="seg"] {{
    background-color: {BG_WELL};
    border: 1px solid {RULE};
    color: {INK_MUTED};
    padding: 4px 10px;
    font-size: 12px;
}}
QPushButton[role="seg"]:checked {{
    background-color: {BG_ACTIVE};
    border-color: {AMBER};
    color: {AMBER};
    font-weight: 600;
}}

QPushButton[role="matChip"] {{
    background-color: {BG_WELL};
    border: 1px solid {RULE};
    border-radius: 3px;
    color: {INK_MUTED};
    font-family: "Cascadia Mono", "Consolas", monospace;
    font-size: 11px;
    padding: 2px 8px;
}}
QPushButton[role="matChip"]:hover, QPushButton[role="matChip"]:checked {{
    border-color: {AMBER};
    color: {INK};
    background-color: {BG_ACTIVE};
}}

/* Inputs, Combos, Lists */
QLineEdit, QSpinBox, QDoubleSpinBox, QComboBox, QPlainTextEdit {{
    background-color: {BG_WELL};
    border: 1px solid {RULE_STRONG};
    border-radius: 3px;
    color: {INK};
    padding: 4px 8px;
    selection-background-color: {AMBER};
    selection-color: {AMBER_INK};
}}
QLineEdit:focus, QSpinBox:focus, QDoubleSpinBox:focus, QComboBox:focus {{
    border-color: {AMBER};
}}
QComboBox::drop-down {{
    border: none;
    width: 20px;
}}
QComboBox QAbstractItemView {{
    background-color: {BG_PANEL};
    border: 1px solid {RULE_STRONG};
    selection-background-color: {BG_ACTIVE};
    selection-color: {AMBER};
    color: {INK};
}}

QListWidget {{
    background-color: {BG_WELL};
    border: 1px solid {RULE};
    border-radius: 3px;
    outline: none;
}}
QListWidget::item {{
    padding: 6px 8px;
    border-bottom: 1px solid #1E242C;
    color: {INK};
}}
QListWidget::item:hover {{
    background-color: {BG_HOVER};
}}
QListWidget::item:selected {{
    background-color: {BG_ACTIVE};
    border-left: 2px solid {AMBER};
    color: {AMBER};
}}

QCheckBox {{
    spacing: 7px;
    color: {INK_MUTED};
    background: transparent;
}}
QCheckBox::indicator {{
    width: 15px;
    height: 15px;
    border: 1px solid {RULE_STRONG};
    border-radius: 2px;
    background-color: {BG_WELL};
}}
QCheckBox::indicator:checked {{
    background-color: {AMBER};
    border-color: {AMBER};
}}

/* Sliders */
QSlider::groove:horizontal {{
    height: 4px;
    background: {RULE};
    border-radius: 2px;
}}
QSlider::sub-page:horizontal {{
    background: {AMBER};
    border-radius: 2px;
}}
QSlider::handle:horizontal {{
    background: {AMBER};
    border: 1px solid {AMBER_INK};
    width: 12px;
    height: 12px;
    margin: -4px 0;
    border-radius: 2px;
}}

/* Progress Bar */
QProgressBar {{
    background-color: {BG_WELL};
    border: 1px solid {RULE};
    border-radius: 2px;
    height: 8px;
    text-align: center;
    color: transparent;
}}
QProgressBar::chunk {{
    background-color: {AMBER};
    border-radius: 1px;
}}

/* Scroll Areas & Custom 7px Anodized Scrollbars */
QScrollArea {{
    border: none;
    background: transparent;
}}
QScrollBar:vertical {{
    background: {BG_WELL};
    width: 7px;
    margin: 0;
}}
QScrollBar::handle:vertical {{
    background: {RULE_STRONG};
    min-height: 24px;
    border-radius: 3px;
}}
QScrollBar::handle:vertical:hover {{ background: {INK_DIM}; }}
QScrollBar::add-line:vertical, QScrollBar::sub-line:vertical {{ height: 0; }}
QScrollBar:horizontal {{
    background: {BG_WELL};
    height: 7px;
    margin: 0;
}}
QScrollBar::handle:horizontal {{
    background: {RULE_STRONG};
    min-width: 24px;
    border-radius: 3px;
}}
QScrollBar::add-line:horizontal, QScrollBar::sub-line:horizontal {{ width: 0; }}

/* Micro Badges */
QLabel[role="badge"] {{
    font-family: "Cascadia Mono", "Consolas", monospace;
    font-size: 10px;
    font-weight: 600;
    padding: 1px 5px;
    border-radius: 2px;
    border: 1px solid {RULE_STRONG};
    background-color: {BG_WELL};
    color: {INK_MUTED};
}}
QLabel[role="badge"][kind="sfx"] {{ color: {GREEN}; border-color: #1F5C35; background-color: #13251A; }}
QLabel[role="badge"][kind="lights"] {{ color: {AMBER}; border-color: #6B4D17; background-color: #261E11; }}
QLabel[role="badge"][kind="lcd"] {{ color: {CYAN}; border-color: #1B4E6B; background-color: #12212C; }}
QLabel[role="badge"][kind="off"] {{ color: {RED}; border-color: #6E2B30; background-color: #291618; }}
"""


# ---------------------------------------------------------------------------
# Crisp Procedural 1.6px Line Icons (Zero Emoji, Zero External SVG Dependency)
# ---------------------------------------------------------------------------

def make_station_icon(kind: str, color_hex: str = INK_MUTED, size: int = 18) -> QIcon:
    pm = QPixmap(size, size)
    pm.fill(Qt.GlobalColor.transparent)
    p = QPainter(pm)
    p.setRenderHint(QPainter.RenderHint.Antialiasing, True)
    pen = QPen(QColor(color_hex), 1.6)
    pen.setCapStyle(Qt.PenCapStyle.RoundCap)
    pen.setJoinStyle(Qt.PenJoinStyle.RoundJoin)
    p.setPen(pen)

    s = float(size)
    u = s / 24.0

    if kind == "brand":
        p.setPen(QPen(QColor(AMBER), 1.6))
        p.drawRoundedRect(QRectF(2 * u, 2 * u, 20 * u, 20 * u), 3 * u, 3 * u)
        p.setPen(QPen(QColor(CYAN), 1.8))
        path = QPainterPath()
        path.moveTo(5.5 * u, 16.5 * u)
        path.lineTo(10.0 * u, 7.5 * u)
        path.lineTo(13.2 * u, 13.5 * u)
        path.lineTo(15.8 * u, 9.6 * u)
        path.lineTo(18.5 * u, 16.5 * u)
        p.drawPath(path)
        p.setBrush(QBrush(QColor(AMBER)))
        p.setPen(Qt.PenStyle.NoPen)
        p.drawEllipse(QPointF(18.5 * u, 16.5 * u), 1.6 * u, 1.6 * u)
    elif kind == "cars":
        p.drawLine(QPointF(4 * u, 16 * u), QPointF(20 * u, 16 * u))
        path = QPainterPath()
        path.moveTo(5.5 * u, 16 * u)
        path.lineTo(7.5 * u, 9.5 * u)
        path.lineTo(16.5 * u, 9.5 * u)
        path.lineTo(18.5 * u, 16 * u)
        p.drawPath(path)
        p.drawEllipse(QPointF(7.5 * u, 16.5 * u), 2.1 * u, 2.1 * u)
        p.drawEllipse(QPointF(16.5 * u, 16.5 * u), 2.1 * u, 2.1 * u)
    elif kind == "tracks":
        path = QPainterPath()
        path.moveTo(4.5 * u, 18.5 * u)
        path.cubicTo(4.5 * u, 13 * u, 9 * u, 14 * u, 12 * u, 11.5 * u)
        path.cubicTo(15 * u, 9 * u, 14.5 * u, 5.5 * u, 19.5 * u, 5.5 * u)
        p.drawPath(path)
        p.drawEllipse(QPointF(5 * u, 18.5 * u), 2.0 * u, 2.0 * u)
        p.drawEllipse(QPointF(19 * u, 5.5 * u), 2.0 * u, 2.0 * u)
    elif kind == "library":
        p.drawRoundedRect(QRectF(3.5 * u, 4 * u, 7 * u, 7 * u), 1.5 * u, 1.5 * u)
        p.drawRoundedRect(QRectF(13.5 * u, 4 * u, 7 * u, 7 * u), 1.5 * u, 1.5 * u)
        p.drawRoundedRect(QRectF(3.5 * u, 13.5 * u, 7 * u, 7 * u), 1.5 * u, 1.5 * u)
        p.drawRoundedRect(QRectF(13.5 * u, 13.5 * u, 7 * u, 7 * u), 1.5 * u, 1.5 * u)
    elif kind == "showroom":
        path = QPainterPath()
        path.moveTo(12 * u, 3 * u)
        path.lineTo(20 * u, 7.5 * u)
        path.lineTo(20 * u, 16.5 * u)
        path.lineTo(12 * u, 21 * u)
        path.lineTo(4 * u, 16.5 * u)
        path.lineTo(4 * u, 7.5 * u)
        path.closeSubpath()
        p.drawPath(path)
        p.drawLine(QPointF(12 * u, 12 * u), QPointF(20 * u, 7.5 * u))
        p.drawLine(QPointF(12 * u, 12 * u), QPointF(4 * u, 7.5 * u))
        p.drawLine(QPointF(12 * u, 12 * u), QPointF(12 * u, 21 * u))
    elif kind == "tuning":
        p.drawLine(QPointF(3.5 * u, 18.5 * u), QPointF(20.5 * u, 18.5 * u))
        path = QPainterPath()
        path.moveTo(5 * u, 15 * u)
        path.lineTo(9.5 * u, 9.5 * u)
        path.lineTo(13.5 * u, 12.5 * u)
        path.lineTo(19.5 * u, 5.5 * u)
        p.drawPath(path)
    elif kind == "livery":
        path = QPainterPath()
        path.moveTo(12 * u, 3.5 * u)
        path.cubicTo(18 * u, 10 * u, 19.5 * u, 13.5 * u, 18 * u, 17 * u)
        path.cubicTo(16.5 * u, 20.5 * u, 7.5 * u, 20.5 * u, 6 * u, 17 * u)
        path.cubicTo(4.5 * u, 13.5 * u, 6 * u, 10 * u, 12 * u, 3.5 * u)
        p.drawPath(path)

    p.end()
    return QIcon(pm)


# ---------------------------------------------------------------------------
# 1. Dual-Trace Oscilloscope Dyno Plot Widget
# ---------------------------------------------------------------------------

class DynoPlotWidget(QWidget):
    """Calibrated Pit-Wall live dual-trace dyno chart (Amber HP + Cyan Torque + Dashed Stock Baseline)."""

    def __init__(self, parent=None) -> None:
        super().__init__(parent)
        self.setMinimumHeight(210)
        self._base_pts: List[Dict[str, float]] = []
        self._live_pts: List[Dict[str, float]] = []
        self._redline_rpm: int = 8000

    def set_curves(
        self,
        base_pts: List[Dict[str, float]],
        live_pts: List[Dict[str, float]],
        redline_rpm: int,
    ) -> None:
        self._base_pts = base_pts or []
        self._live_pts = live_pts or []
        self._redline_rpm = max(3500, int(redline_rpm or 8000))
        self.update()

    def paintEvent(self, event) -> None:
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        w, h = self.width(), self.height()
        p.fillRect(0, 0, w, h, QColor(BG_WELL))
        p.setPen(QPen(QColor(RULE), 1))
        p.drawRect(0, 0, w - 1, h - 1)

        pad_l, pad_r, pad_t, pad_b = 52, 20, 14, 28
        pw = max(20, w - pad_l - pad_r)
        ph = max(20, h - pad_t - pad_b)

        # Graticule grid
        grid_pen = QPen(QColor("#202731"), 1)
        p.setPen(grid_pen)
        for i in range(5):
            y = pad_t + (ph * i) / 4.0
            p.drawLine(QPointF(pad_l, y), QPointF(pad_l + pw, y))
            x = pad_l + (pw * i) / 4.0
            p.drawLine(QPointF(x, pad_t), QPointF(x, pad_t + ph))

        if not self._live_pts:
            p.setPen(QColor(INK_DIM))
            p.drawText(
                QRectF(pad_l, pad_t, pw, ph),
                Qt.AlignmentFlag.AlignCenter,
                tr("选择已安装车辆后显示实时马力机曲线", "Select an installed car to show its live dyno curve"),
            )
            p.end()
            return

        all_pts = self._base_pts + self._live_pts
        max_rpm = max(self._redline_rpm * 1.05, max(pt["rpm"] for pt in all_pts), 6000.0)
        max_val = max(
            max((pt["power_hp"] for pt in all_pts), default=200.0),
            max((pt["torque_nm"] for pt in all_pts), default=200.0),
            120.0,
        ) * 1.12

        def _xy(rpm: float, val: float) -> QPointF:
            x = pad_l + (rpm / max_rpm) * pw
            y = pad_t + ph - (val / max_val) * ph
            return QPointF(x, y)

        # Axis ticks
        mono = QFont("Cascadia Mono", 9)
        p.setFont(mono)
        p.setPen(QColor(INK_DIM))
        for i in range(5):
            yv = max_val * (1.0 - i / 4.0)
            y = pad_t + (ph * i) / 4.0
            p.drawText(QRectF(4, y - 8, pad_l - 10, 16), Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter, f"{int(round(yv))}")
            rv = max_rpm * (i / 4.0)
            x = pad_l + (pw * i) / 4.0
            p.drawText(QRectF(x - 28, pad_t + ph + 5, 56, 18), Qt.AlignmentFlag.AlignCenter, f"{int(round(rv))}")

        # Redline vertical cursor
        rx = pad_l + (self._redline_rpm / max_rpm) * pw
        rl_pen = QPen(QColor(RED), 1.2, Qt.PenStyle.DashLine)
        p.setPen(rl_pen)
        p.drawLine(QPointF(rx, pad_t), QPointF(rx, pad_t + ph))

        def _draw_curve(pts: List[Dict[str, float]], key: str, color: str, width: float, dashed: bool = False) -> None:
            if len(pts) < 2:
                return
            pen = QPen(QColor(color), width, Qt.PenStyle.DashLine if dashed else Qt.PenStyle.SolidLine)
            pen.setCapStyle(Qt.PenCapStyle.RoundCap)
            pen.setJoinStyle(Qt.PenJoinStyle.RoundJoin)
            p.setPen(pen)
            path = QPainterPath()
            p0 = _xy(pts[0]["rpm"], pts[0][key])
            path.moveTo(p0)
            for pt in pts[1:]:
                path.lineTo(_xy(pt["rpm"], pt[key]))
            p.drawPath(path)

        # Stock dashed baseline
        if self._base_pts:
            _draw_curve(self._base_pts, "power_hp", "#5A6675", 1.3, dashed=True)
            _draw_curve(self._base_pts, "torque_nm", "#455260", 1.2, dashed=True)
        # Live tuned traces
        _draw_curve(self._live_pts, "torque_nm", CYAN, 2.2, dashed=False)
        _draw_curve(self._live_pts, "power_hp", AMBER, 2.4, dashed=False)
        p.end()


# ---------------------------------------------------------------------------
# 2. AC1 Track AI Spline Vector Map Widget
# ---------------------------------------------------------------------------

class TrackMapWidget(QWidget):
    """Calibrated Pit-Wall vector trackmap drawing AC1 fast_lane.ai & pit_lane.ai."""

    def __init__(self, parent=None) -> None:
        super().__init__(parent)
        self.setMinimumHeight(230)
        self._fast_pts: List[Tuple[float, float]] = []
        self._pit_pts: List[Tuple[float, float]] = []
        self._is_closed: bool = True
        self._empty_text: str = ""

    def set_spline(
        self,
        fast_pts: List[Tuple[float, float]],
        pit_pts: List[Tuple[float, float]],
        is_closed: bool = True,
        empty_text: str = "",
    ) -> None:
        self._fast_pts = fast_pts or []
        self._pit_pts = pit_pts or []
        self._is_closed = is_closed
        self._empty_text = empty_text
        self.update()

    def paintEvent(self, event) -> None:
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        w, h = self.width(), self.height()
        p.fillRect(0, 0, w, h, QColor(BG_WELL))
        p.setPen(QPen(QColor(RULE), 1))
        p.drawRect(0, 0, w - 1, h - 1)

        # Subtle engineering graticule
        p.setPen(QPen(QColor("#1D232B"), 1))
        step = 32
        for x in range(step, w, step):
            p.drawLine(x, 1, x, h - 2)
        for y in range(step, h, step):
            p.drawLine(1, y, w - 2, y)

        if len(self._fast_pts) < 3:
            p.setPen(QColor(INK_DIM))
            empty_msg = self._empty_text or tr(
                "选择左侧任意 AC1 赛道实时渲染 fast_lane.ai 矢量赛道图",
                "Select an AC1 track on the left to draw its fast_lane.ai map",
            )
            p.drawText(QRectF(16, 16, w - 32, h - 32), Qt.AlignmentFlag.AlignCenter, empty_msg)
            p.end()
            return

        all_p = self._fast_pts + self._pit_pts
        xs = [pt[0] for pt in all_p]
        zs = [pt[1] for pt in all_p]
        mnx, mxx = min(xs), max(xs)
        mnz, mxz = min(zs), max(zs)
        span = max(mxx - mnx, mxz - mnz, 1.0)
        pad = 28.0
        scale = min((w - 2 * pad) / max(mxx - mnx, 1.0), (h - 2 * pad) / max(mxz - mnz, 1.0))
        ox = (w - (mxx - mnx) * scale) * 0.5
        oy = (h - (mxz - mnz) * scale) * 0.5

        def _pt(x: float, z: float) -> QPointF:
            return QPointF(ox + (x - mnx) * scale, oy + (z - mnz) * scale)

        # Pitlane in cyan
        if len(self._pit_pts) >= 2:
            pen_pit = QPen(QColor(CYAN), 2.0)
            pen_pit.setCapStyle(Qt.PenCapStyle.RoundCap)
            pen_pit.setJoinStyle(Qt.PenJoinStyle.RoundJoin)
            p.setPen(pen_pit)
            pp = QPainterPath()
            pp.moveTo(_pt(*self._pit_pts[0]))
            for pt in self._pit_pts[1:]:
                pp.lineTo(_pt(*pt))
            p.drawPath(pp)

        # Fast lane road base + amber ideal line
        fp = QPainterPath()
        fp.moveTo(_pt(*self._fast_pts[0]))
        for pt in self._fast_pts[1:]:
            fp.lineTo(_pt(*pt))
        if self._is_closed:
            fp.closeSubpath()

        pen_road = QPen(QColor("#2A323D"), 6.5)
        pen_road.setCapStyle(Qt.PenCapStyle.RoundCap)
        pen_road.setJoinStyle(Qt.PenJoinStyle.RoundJoin)
        p.setPen(pen_road)
        p.drawPath(fp)

        pen_fast = QPen(QColor(AMBER), 2.3)
        pen_fast.setCapStyle(Qt.PenCapStyle.RoundCap)
        pen_fast.setJoinStyle(Qt.PenJoinStyle.RoundJoin)
        p.setPen(pen_fast)
        p.drawPath(fp)

        # Start / Finish green gate marker
        s0 = _pt(*self._fast_pts[0])
        p.setPen(QPen(QColor("#111418"), 1.5))
        p.setBrush(QBrush(QColor(GREEN)))
        p.drawEllipse(s0, 5.0, 5.0)
        p.end()


# ---------------------------------------------------------------------------
# 3. Optical PBR Paint & Clearcoat Sphere Preview Widget
# ---------------------------------------------------------------------------

class PbrSphereWidget(QWidget):
    """Real-time PBR optical sphere swatch reflecting tint, roughness, metalness, and clearcoat."""

    def __init__(self, parent=None) -> None:
        super().__init__(parent)
        self.setFixedSize(124, 124)
        self._rgb = (0.85, 0.22, 0.16)
        self._rough = 0.20
        self._metal = 0.45
        self._cc = 0.80
        self._ccr = 0.06

    def set_params(self, rgb: Tuple[float, float, float], rough: float, metal: float, cc: float, ccr: float) -> None:
        self._rgb = rgb
        self._rough = rough
        self._metal = metal
        self._cc = cc
        self._ccr = ccr
        self.update()

    def paintEvent(self, event) -> None:
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        w, h = self.width(), self.height()
        p.fillRect(0, 0, w, h, QColor("#111418"))
        p.setPen(QPen(QColor(RULE), 1))
        p.drawRect(0, 0, w - 1, h - 1)

        r, g, b = self._rgb
        cx, cy, rad = w * 0.5, h * 0.5, 45.0
        hi_boost = 1.0 + (1.0 - self._rough) * (0.45 + self._metal * 0.4)
        c_hi = QColor(
            min(255, int(r * 255 * hi_boost)),
            min(255, int(g * 255 * hi_boost)),
            min(255, int(b * 255 * hi_boost)),
        )
        c_mid = QColor(int(r * 255), int(g * 255), int(b * 255))
        c_dark = QColor(
            int(r * 75 * (1.0 - self._metal * 0.4)),
            int(g * 75 * (1.0 - self._metal * 0.4)),
            int(b * 75 * (1.0 - self._metal * 0.4)),
        )

        grad = QRadialGradient(QPointF(cx - 16, cy - 16), rad, QPointF(cx - 16, cy - 16))
        grad.setColorAt(0.0, c_hi)
        grad.setColorAt(0.58, c_mid)
        grad.setColorAt(1.0, c_dark)
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(QBrush(grad))
        p.drawEllipse(QPointF(cx, cy), rad, rad)

        if self._cc > 0.04:
            s_rad = 8.0 + self._ccr * 36.0
            s_grad = QRadialGradient(QPointF(cx - 18, cy - 18), s_rad)
            alpha = int(max(0, min(255, self._cc * (1.0 - self._ccr * 0.85) * 215)))
            s_grad.setColorAt(0.0, QColor(255, 255, 255, alpha))
            s_grad.setColorAt(1.0, QColor(255, 255, 255, 0))
            p.setBrush(QBrush(s_grad))
            p.drawEllipse(QPointF(cx, cy), rad, rad)
        p.end()
