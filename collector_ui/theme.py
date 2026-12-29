"""Matte graphite industrial theme, calibrated thermal colormap, and compact UI primitives.

Designed for long-session desktop operator ergonomics: neutral dark slate tones,
1px hairline borders, tabular numeric readouts, and zero decorative clutter.
"""
from __future__ import annotations

import math
from pathlib import Path
from PySide6.QtCore import QEvent, QObject, QPointF, QRect, QRectF, QSize, Qt, Signal
from PySide6.QtGui import (
    QColor,
    QFont,
    QFontDatabase,
    QLinearGradient,
    QPainter,
    QPainterPath,
    QPalette,
    QPen,
    QPolygonF,
)
from PySide6.QtWidgets import (
    QApplication,
    QFrame,
    QHBoxLayout,
    QLabel,
    QSizePolicy,
    QToolButton,
    QVBoxLayout,
    QWidget,
)

PALETTE = {
    "bg_window": "#1E2023",
    "bg_panel": "#25282C",
    "bg_card": "#23262A",
    "bg_header": "#282C31",
    "bg_footer": "#1B1D20",
    "bg_canvas": "#141618",
    "bg_control": "#2E3238",
    "bg_control_hover": "#373C43",
    "bg_control_pressed": "#22252A",
    "bg_input": "#191B1E",
    "border": "#373B42",
    "border_subtle": "#2D3137",
    "border_focus": "#4E78A3",
    "text_primary": "#E3E5E8",
    "text_secondary": "#9BA0A9",
    "text_muted": "#6E737C",
    "accent_primary": "#316191",
    "accent_primary_hover": "#3A70A6",
    "accent_primary_disabled": "#26313D",
    "accent_danger": "#B03A3A",
    "accent_danger_hover": "#C44444",
    "accent_danger_disabled": "#3A2828",
    "status_idle": "#6E747E",
    "status_ok": "#4BA371",
    "status_warn": "#C98E3A",
    "status_err": "#CC5252",
}

BADGE_PRESETS: dict[str, tuple[str, str, str]] = {
    "source": ("#1F3144", "#8DBAE6", "#2E4A66"),
    "hw": ("#1E3127", "#85C79F", "#2C4B3B"),
    "sw": ("#2B2F36", "#B3B9C4", "#3C414A"),
    "ok": ("#1E3127", "#85C79F", "#2C4B3B"),
    "warn": ("#33291B", "#E0B36C", "#4F3E27"),
    "danger": ("#362123", "#E68A8A", "#543134"),
    "neutral": ("#2A2E34", "#9EA4AE", "#383D45"),
}

_THERMAL_STOPS: tuple[tuple[float, tuple[int, int, int]], ...] = (
    (0.00, (29, 34, 41)),
    (0.22, (36, 84, 112)),
    (0.50, (58, 143, 122)),
    (0.76, (212, 154, 58)),
    (1.00, (214, 77, 59)),
)

UI_FONT_FAMILIES = '"Microsoft YaHei UI", "Noto Sans CJK SC", "PingFang SC", "Segoe UI", sans-serif'
MONO_FONT_FAMILIES = '"JetBrains Mono", "Cascadia Mono", "Consolas", "Noto Sans Mono CJK SC", monospace'

APP_STYLESHEET = f"""
QWidget {{
    background-color: {PALETTE["bg_window"]};
    color: {PALETTE["text_primary"]};
    font-family: {UI_FONT_FAMILIES};
    font-size: 12px;
}}
QMainWindow, QDialog {{
    background-color: {PALETTE["bg_window"]};
}}
QLabel {{
    background: transparent;
    color: {PALETTE["text_primary"]};
}}
QLabel#mutedLabel, QLabel#tileInfo {{
    color: {PALETTE["text_secondary"]};
}}
QLabel#sectionTitle {{
    color: {PALETTE["text_secondary"]};
    font-size: 11px;
    font-weight: 600;
}}
QLabel#monoReadout {{
    font-family: {MONO_FONT_FAMILIES};
    color: {PALETTE["text_primary"]};
}}
QLabel#resultPass {{
    color: #82C99E;
    background-color: #1D2F25;
    border: 1px solid #2C4A3A;
    border-radius: 3px;
    padding: 3px 7px;
    font-weight: 600;
}}
QLabel#resultFail {{
    color: #E88E8E;
    background-color: #352123;
    border: 1px solid #543235;
    border-radius: 3px;
    padding: 3px 7px;
    font-weight: 600;
}}
QLabel#problem {{
    color: #E59B6F;
    background: transparent;
}}
QFrame#topBar {{
    background-color: {PALETTE["bg_panel"]};
    border-bottom: 1px solid {PALETTE["border"]};
}}
QFrame#sidePanel {{
    background-color: {PALETTE["bg_panel"]};
    border: 1px solid {PALETTE["border"]};
    border-radius: 4px;
}}
QFrame#subCard {{
    background-color: {PALETTE["bg_card"]};
    border: 1px solid {PALETTE["border_subtle"]};
    border-radius: 4px;
}}
QFrame#statusCapsule {{
    background-color: {PALETTE["bg_input"]};
    border: 1px solid {PALETTE["border"]};
    border-radius: 4px;
}}
QFrame#stageHeader {{
    background-color: {PALETTE["bg_panel"]};
    border: 1px solid {PALETTE["border"]};
    border-radius: 4px;
}}
QFrame#bottomBar {{
    background-color: {PALETTE["bg_footer"]};
    border-top: 1px solid {PALETTE["border"]};
}}
QFrame#vDivider {{
    background-color: {PALETTE["border"]};
    max-width: 1px;
    min-width: 1px;
}}
QFrame#hDivider {{
    background-color: {PALETTE["border_subtle"]};
    max-height: 1px;
    min-height: 1px;
}}
QFrame#tile, QFrame#viewportCard {{
    background-color: {PALETTE["bg_card"]};
    border: 1px solid {PALETTE["border"]};
    border-radius: 4px;
}}
QFrame#viewportCard[focused="true"] {{
    border: 1px solid {PALETTE["border_focus"]};
}}
QFrame#viewportHeader {{
    background-color: {PALETTE["bg_header"]};
    border-bottom: 1px solid {PALETTE["border_subtle"]};
    border-top-left-radius: 3px;
    border-top-right-radius: 3px;
}}
QFrame#viewportFooter {{
    background-color: {PALETTE["bg_footer"]};
    border-top: 1px solid {PALETTE["border_subtle"]};
    border-bottom-left-radius: 3px;
    border-bottom-right-radius: 3px;
}}
QLabel#tileTitle {{
    color: {PALETTE["text_primary"]};
    font-weight: 600;
    font-size: 12px;
}}
QLabel#tileImage {{
    background-color: {PALETTE["bg_canvas"]};
    color: {PALETTE["text_muted"]};
    border-radius: 2px;
}}
QGroupBox {{
    background-color: {PALETTE["bg_card"]};
    border: 1px solid {PALETTE["border"]};
    border-radius: 4px;
    margin-top: 8px;
    padding-top: 10px;
    font-weight: 600;
}}
QGroupBox::title {{
    subcontrol-origin: margin;
    left: 10px;
    padding: 0 4px;
    color: {PALETTE["text_secondary"]};
}}
QPushButton, QToolButton {{
    background-color: {PALETTE["bg_control"]};
    color: {PALETTE["text_primary"]};
    border: 1px solid {PALETTE["border"]};
    border-radius: 4px;
    padding: 5px 12px;
    min-height: 18px;
}}
QPushButton:hover, QToolButton:hover {{
    background-color: {PALETTE["bg_control_hover"]};
    border-color: #464C55;
}}
QPushButton:pressed, QToolButton:pressed {{
    background-color: {PALETTE["bg_control_pressed"]};
}}
QPushButton:disabled, QToolButton:disabled {{
    background-color: #24272B;
    color: {PALETTE["text_muted"]};
    border-color: {PALETTE["border_subtle"]};
}}
QPushButton#start, QPushButton#primaryAction {{
    background-color: {PALETTE["accent_primary"]};
    color: #F0F4F8;
    border: 1px solid #3E76AD;
    font-weight: 600;
    padding: 5px 16px;
}}
QPushButton#start:hover, QPushButton#primaryAction:hover {{
    background-color: {PALETTE["accent_primary_hover"]};
}}
QPushButton#start:disabled, QPushButton#primaryAction:disabled {{
    background-color: {PALETTE["accent_primary_disabled"]};
    color: #6B7885;
    border-color: #2E3B47;
}}
QPushButton#stop {{
    background-color: {PALETTE["accent_danger"]};
    color: #F7ECEC;
    border: 1px solid #C74A4A;
    font-weight: 600;
    padding: 5px 14px;
}}
QPushButton#stop:hover {{
    background-color: {PALETTE["accent_danger_hover"]};
}}
QPushButton#stop:disabled {{
    background-color: {PALETTE["accent_danger_disabled"]};
    color: #7D6262;
    border-color: #473131;
}}
QPushButton#toggle:checked, QPushButton#segmentButton:checked, QToolButton#cardTool:checked {{
    background-color: {PALETTE["accent_primary"]};
    color: #F0F4F8;
    border-color: #4A82BA;
    font-weight: 600;
}}
QPushButton#segmentButton {{
    padding: 3px 10px;
    min-height: 16px;
    font-size: 12px;
}}
QToolButton#cardTool, QPushButton#cardTool {{
    background-color: #2E3238;
    border: 1px solid #3A3F47;
    border-radius: 3px;
    padding: 1px 7px;
    min-height: 16px;
    font-size: 11px;
    color: {PALETTE["text_secondary"]};
}}
QToolButton#cardTool:hover, QPushButton#cardTool:hover {{
    background-color: #393E46;
    color: {PALETTE["text_primary"]};
}}
QPushButton#drawerToggle {{
    background: transparent;
    border: 1px solid transparent;
    padding: 1px 8px;
    min-height: 16px;
    color: {PALETTE["text_secondary"]};
    font-size: 11px;
}}
QPushButton#drawerToggle:hover {{
    background-color: {PALETTE["bg_control"]};
    border-color: {PALETTE["border"]};
    color: {PALETTE["text_primary"]};
}}
QPushButton#drawerToggle[hasError="true"] {{
    color: #E88E8E;
    background-color: #352123;
    border-color: #543235;
    font-weight: 600;
}}
QLineEdit, QComboBox, QDoubleSpinBox, QSpinBox {{
    background-color: {PALETTE["bg_input"]};
    color: {PALETTE["text_primary"]};
    border: 1px solid {PALETTE["border"]};
    border-radius: 4px;
    padding: 4px 8px;
    min-height: 18px;
    selection-background-color: {PALETTE["accent_primary"]};
}}
QLineEdit:focus, QComboBox:focus, QDoubleSpinBox:focus, QSpinBox:focus {{
    border-color: {PALETTE["border_focus"]};
}}
QLineEdit:disabled, QComboBox:disabled, QDoubleSpinBox:disabled, QSpinBox:disabled {{
    background-color: #202327;
    color: {PALETTE["text_muted"]};
    border-color: {PALETTE["border_subtle"]};
}}
QComboBox::drop-down {{
    border: none;
    width: 20px;
}}
QDoubleSpinBox::up-button, QSpinBox::up-button {{
    subcontrol-origin: border;
    subcontrol-position: top right;
    width: 18px;
    background-color: {PALETTE["bg_control"]};
    border-left: 1px solid {PALETTE["border"]};
    border-bottom: 1px solid {PALETTE["border_subtle"]};
    border-top-right-radius: 3px;
}}
QDoubleSpinBox::down-button, QSpinBox::down-button {{
    subcontrol-origin: border;
    subcontrol-position: bottom right;
    width: 18px;
    background-color: {PALETTE["bg_control"]};
    border-left: 1px solid {PALETTE["border"]};
    border-bottom-right-radius: 3px;
}}
QDoubleSpinBox::up-button:hover, QSpinBox::up-button:hover,
QDoubleSpinBox::down-button:hover, QSpinBox::down-button:hover {{
    background-color: {PALETTE["bg_control_hover"]};
}}
QComboBox QAbstractItemView {{
    background-color: {PALETTE["bg_panel"]};
    color: {PALETTE["text_primary"]};
    border: 1px solid {PALETTE["border"]};
    selection-background-color: {PALETTE["accent_primary"]};
    selection-color: #F0F4F8;
    outline: 0;
}}
QCheckBox {{
    background: transparent;
    spacing: 6px;
    color: {PALETTE["text_primary"]};
}}
QCheckBox:disabled {{
    color: {PALETTE["text_muted"]};
}}
QTableWidget, QListWidget, QPlainTextEdit {{
    background-color: {PALETTE["bg_input"]};
    alternate-background-color: #1D2024;
    color: {PALETTE["text_primary"]};
    border: 1px solid {PALETTE["border"]};
    border-radius: 4px;
    gridline-color: #282C32;
    selection-background-color: #294663;
    selection-color: #EEF2F6;
    outline: 0;
}}
QPlainTextEdit {{
    font-family: {MONO_FONT_FAMILIES};
    font-size: 11px;
}}
QHeaderView::section {{
    background-color: {PALETTE["bg_header"]};
    color: {PALETTE["text_secondary"]};
    border: none;
    border-bottom: 1px solid {PALETTE["border"]};
    border-right: 1px solid #2F333A;
    padding: 5px 8px;
    font-weight: 600;
    font-size: 11px;
}}
QTableWidget::item, QListWidget::item {{
    padding: 4px 6px;
}}
QListWidget::item:selected {{
    background-color: #294663;
    color: #EEF2F6;
}}
QScrollArea {{
    background: transparent;
    border: none;
}}
QSplitter::handle {{
    background-color: {PALETTE["bg_window"]};
}}
QSplitter::handle:horizontal {{
    width: 5px;
}}
QSplitter::handle:vertical {{
    height: 5px;
}}
QSplitter::handle:hover {{
    background-color: #3A4A5C;
}}
QSlider::groove:horizontal {{
    height: 4px;
    background: #17191C;
    border: 1px solid {PALETTE["border"]};
    border-radius: 2px;
}}
QSlider::sub-page:horizontal {{
    background: {PALETTE["accent_primary"]};
    border-radius: 2px;
}}
QSlider::handle:horizontal {{
    background: #CFD5DD;
    border: 1px solid #4A515C;
    width: 12px;
    margin: -5px 0;
    border-radius: 3px;
}}
QSlider::handle:horizontal:hover {{
    background: #FFFFFF;
    border-color: {PALETTE["border_focus"]};
}}
QScrollBar:vertical {{
    background: {PALETTE["bg_window"]};
    width: 8px;
    margin: 0;
}}
QScrollBar::handle:vertical {{
    background: #3A3F47;
    min-height: 24px;
    border-radius: 4px;
}}
QScrollBar::handle:vertical:hover {{
    background: #4B515C;
}}
QScrollBar::add-line:vertical, QScrollBar::sub-line:vertical,
QScrollBar::add-page:vertical, QScrollBar::sub-page:vertical {{
    background: none;
    height: 0;
}}
QScrollBar:horizontal {{
    background: {PALETTE["bg_window"]};
    height: 8px;
    margin: 0;
}}
QScrollBar::handle:horizontal {{
    background: #3A3F47;
    min-width: 24px;
    border-radius: 4px;
}}
QScrollBar::add-line:horizontal, QScrollBar::sub-line:horizontal,
QScrollBar::add-page:horizontal, QScrollBar::sub-page:horizontal {{
    background: none;
    width: 0;
}}
QToolTip {{
    background-color: #2A2E34;
    color: {PALETTE["text_primary"]};
    border: 1px solid #454B54;
    padding: 4px 6px;
}}
"""


def make_dark_palette() -> QPalette:
    palette = QPalette()
    palette.setColor(QPalette.Window, QColor(PALETTE["bg_window"]))
    palette.setColor(QPalette.WindowText, QColor(PALETTE["text_primary"]))
    palette.setColor(QPalette.Base, QColor(PALETTE["bg_input"]))
    palette.setColor(QPalette.AlternateBase, QColor("#1D2024"))
    palette.setColor(QPalette.ToolTipBase, QColor("#2A2E34"))
    palette.setColor(QPalette.ToolTipText, QColor(PALETTE["text_primary"]))
    palette.setColor(QPalette.Text, QColor(PALETTE["text_primary"]))
    palette.setColor(QPalette.Button, QColor(PALETTE["bg_control"]))
    palette.setColor(QPalette.ButtonText, QColor(PALETTE["text_primary"]))
    palette.setColor(QPalette.BrightText, QColor("#FFFFFF"))
    palette.setColor(QPalette.Highlight, QColor(PALETTE["accent_primary"]))
    palette.setColor(QPalette.HighlightedText, QColor("#F2F5F8"))
    palette.setColor(QPalette.Disabled, QPalette.Text, QColor(PALETTE["text_muted"]))
    palette.setColor(QPalette.Disabled, QPalette.ButtonText, QColor(PALETTE["text_muted"]))
    palette.setColor(QPalette.Disabled, QPalette.WindowText, QColor(PALETTE["text_muted"]))
    return palette


def load_application_fonts() -> None:
    app = QApplication.instance()
    if app is None or app.property("collectorFontsLoaded"):
        return
    fonts = Path(__file__).resolve().parents[1] / ".runtime" / "fonts"
    for font in sorted(fonts.glob("*")):
        if font.suffix.lower() in {".ttc", ".ttf", ".otf"}:
            if QFontDatabase.addApplicationFont(str(font)) < 0:
                raise RuntimeError(f"无法加载随包字体 {font.name}")
    app.setProperty("collectorFontsLoaded", True)


def apply_app_theme(target: QApplication | QWidget) -> None:
    """Apply the matte graphite industrial theme to QApplication or a top-level window."""
    load_application_fonts()
    if isinstance(target, QApplication):
        target.setPalette(make_dark_palette())
        target.setStyleSheet(APP_STYLESHEET)
    else:
        app = QApplication.instance()
        if app is not None and not app.styleSheet():
            app.setPalette(make_dark_palette())
        target.setPalette(make_dark_palette())
        target.setStyleSheet(APP_STYLESHEET)


def mono_font(point_size: int = 9, bold: bool = False) -> QFont:
    font = QFontDatabase.systemFont(QFontDatabase.FixedFont)
    font.setPointSize(point_size)
    font.setBold(bold)
    return font


def ui_font(point_size: int = 9, bold: bool = False) -> QFont:
    font = QFont()
    font.setPointSize(point_size)
    font.setBold(bold)
    return font


def thermal_color(level: float) -> QColor:
    """Map normalized [0, 1] value to a calm, high-contrast scientific thermal ramp."""
    if not math.isfinite(level):
        return QColor(29, 34, 41)
    clamped = min(1.0, max(0.0, float(level)))
    for idx in range(len(_THERMAL_STOPS) - 1):
        p0, c0 = _THERMAL_STOPS[idx]
        p1, c1 = _THERMAL_STOPS[idx + 1]
        if clamped <= p1:
            t = (clamped - p0) / max(1e-6, p1 - p0)
            r = round(c0[0] + (c1[0] - c0[0]) * t)
            g = round(c0[1] + (c1[1] - c0[1]) * t)
            b = round(c0[2] + (c1[2] - c0[2]) * t)
            return QColor(r, g, b)
    return QColor(*_THERMAL_STOPS[-1][1])


def draw_thermal_legend(
    painter: QPainter,
    bar_rect: QRect,
    low_text: str,
    high_text: str,
) -> None:
    """Draw a vertical calibrated thermal scale bar with top/bottom labels."""
    painter.save()
    painter.setRenderHint(QPainter.Antialiasing, True)
    grad = QLinearGradient(bar_rect.left(), bar_rect.bottom(), bar_rect.left(), bar_rect.top())
    for pos, rgb in _THERMAL_STOPS:
        grad.setColorAt(pos, QColor(*rgb))
    painter.setPen(QPen(QColor("#383D45"), 1))
    painter.setBrush(grad)
    painter.drawRoundedRect(QRectF(bar_rect), 2.0, 2.0)

    painter.setFont(mono_font(8))
    painter.setPen(QColor("#9BA0A9"))
    tx = bar_rect.right() + 6
    painter.drawText(tx, bar_rect.top() + 9, high_text)
    painter.drawText(tx, bar_rect.bottom() - 1, low_text)
    painter.restore()


def format_duration(seconds: float) -> str:
    """Format elapsed seconds as crisp tabular MM:SS.d (with seconds suffix under 1 min)."""
    val = max(0.0, float(seconds))
    mins = int(val // 60)
    rem = val - mins * 60
    if mins > 0:
        return f"{mins:02d}:{rem:04.1f}"
    return f"{val:.1f} 秒"


class StatusDot(QWidget):
    """Crisp geometric status indicator drawn with QPainter (no emoji)."""

    COLORS = {
        "idle": "#6C727C",
        "ok": "#4BA371",
        "warn": "#CF933A",
        "rec": "#D64545",
        "err": "#CC5252",
    }

    def __init__(self, status: str = "idle", size: int = 10, parent: QWidget | None = None):
        super().__init__(parent)
        self._status = status
        self._diameter = size
        self.setFixedSize(size + 4, size + 4)

    def set_status(self, status: str) -> None:
        if status != self._status:
            self._status = status
            self.update()

    def paintEvent(self, _event) -> None:
        painter = QPainter(self)
        painter.setRenderHint(QPainter.Antialiasing, True)
        color = QColor(self.COLORS.get(self._status, self.COLORS["idle"]))
        cx = self.width() / 2.0
        cy = self.height() / 2.0
        r = self._diameter / 2.0
        if self._status in ("rec", "warn"):
            ring = QColor(color)
            ring.setAlpha(65)
            painter.setPen(Qt.NoPen)
            painter.setBrush(ring)
            painter.drawEllipse(QPointF(cx, cy), r + 2.0, r + 2.0)
        painter.setPen(Qt.NoPen)
        painter.setBrush(color)
        painter.drawEllipse(QPointF(cx, cy), r - 0.5, r - 0.5)
        painter.end()


class BadgeLabel(QLabel):
    """Flat, restrained engineering status tag."""

    def __init__(self, text: str = "", kind: str = "neutral", parent: QWidget | None = None):
        super().__init__(text, parent)
        self._kind = ""
        self.setAlignment(Qt.AlignCenter)
        self.set_kind(kind)

    def set_kind(self, kind: str) -> None:
        if kind == self._kind:
            return
        self._kind = kind
        bg, fg, border = BADGE_PRESETS.get(kind, BADGE_PRESETS["neutral"])
        self.setStyleSheet(
            f"background-color: {bg}; color: {fg}; border: 1px solid {border};"
            " border-radius: 3px; padding: 1px 6px; font-size: 11px; font-weight: 600;"
        )


class GripperBar(QWidget):
    """Precision linear opening gauge for UMI gripper state (0..100%)."""

    def __init__(self, parent: QWidget | None = None):
        super().__init__(parent)
        self._percent: float | None = None
        self._raw_state: int | None = None
        self.setMinimumHeight(22)
        self.setFixedHeight(24)
        self.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Fixed)

    @property
    def percent(self) -> float | None:
        return self._percent

    def set_state(self, percent: float | int | None, raw_state: int | None = None) -> None:
        val = float(percent) if isinstance(percent, (int, float)) and math.isfinite(percent) else None
        if val != self._percent or raw_state != self._raw_state:
            self._percent = val
            self._raw_state = raw_state
            self.update()

    def clear_state(self) -> None:
        self.set_state(None, None)

    def paintEvent(self, _event) -> None:
        painter = QPainter(self)
        painter.setRenderHint(QPainter.Antialiasing, True)
        rect = self.rect().adjusted(6, 3, -6, -3)
        painter.setFont(ui_font(8, bold=False))
        painter.setPen(QColor(PALETTE["text_secondary"]))
        label_w = 54
        painter.drawText(QRect(rect.left(), rect.top(), label_w, rect.height()),
                         Qt.AlignLeft | Qt.AlignVCenter, "夹爪开合")

        if self._percent is None:
            text = "等待状态"
        else:
            pct_str = f"{round(self._percent):3d}%" if abs(self._percent - round(self._percent)) < 0.05 else f"{self._percent:5.1f}%"
            st = f" · ST={self._raw_state}" if self._raw_state is not None else ""
            text = f"{pct_str}{st}"
        painter.setFont(mono_font(8, bold=True))
        readout_w = max(108, painter.fontMetrics().horizontalAdvance(text) + 6)
        painter.setPen(QColor(PALETTE["text_primary"] if self._percent is not None else PALETTE["text_muted"]))
        painter.drawText(QRect(rect.right() - readout_w, rect.top(), readout_w, rect.height()),
                         Qt.AlignRight | Qt.AlignVCenter, text)

        bar_left = rect.left() + label_w + 6
        bar_right = rect.right() - readout_w - 8
        if bar_right > bar_left + 20:
            track = QRectF(bar_left, rect.center().y() - 4, bar_right - bar_left, 8)
            painter.setPen(QPen(QColor("#363B42"), 1))
            painter.setBrush(QColor("#16181B"))
            painter.drawRoundedRect(track, 2.0, 2.0)
            if self._percent is not None and self._percent > 0.0:
                ratio = min(1.0, max(0.0, self._percent / 100.0))
                fill_w = max(2.0, (track.width() - 2.0) * ratio)
                fill = QRectF(track.left() + 1.0, track.top() + 1.0, fill_w, track.height() - 2.0)
                painter.setPen(Qt.NoPen)
                painter.setBrush(QColor("#3E7CA8"))
                painter.drawRoundedRect(fill, 1.5, 1.5)
            # Subtle 25 / 50 / 75% calibration ticks
            painter.setPen(QPen(QColor(255, 255, 255, 28), 1))
            for frac in (0.25, 0.5, 0.75):
                tx = track.left() + track.width() * frac
                painter.drawLine(QPointF(tx, track.top() + 1), QPointF(tx, track.bottom() - 1))
        painter.end()


class _DisclosureHeader(QToolButton):
    def __init__(self, title: str, expanded: bool = False, parent: QWidget | None = None):
        super().__init__(parent)
        self._title = title
        self.setCheckable(True)
        self.setChecked(expanded)
        self.setFixedHeight(26)
        self.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Fixed)
        self.setCursor(Qt.PointingHandCursor)

    def paintEvent(self, _event) -> None:
        painter = QPainter(self)
        painter.setRenderHint(QPainter.Antialiasing, True)
        if self.underMouse():
            painter.fillRect(self.rect(), QColor("#2C3036"))
        cx, cy = 10.0, self.height() / 2.0
        painter.setPen(Qt.NoPen)
        painter.setBrush(QColor(PALETTE["text_secondary"]))
        if self.isChecked():
            tri = QPolygonF([QPointF(cx - 4, cy - 2), QPointF(cx + 4, cy - 2), QPointF(cx, cy + 3)])
        else:
            tri = QPolygonF([QPointF(cx - 2, cy - 4), QPointF(cx + 3, cy), QPointF(cx - 2, cy + 4)])
        painter.drawPolygon(tri)

        painter.setFont(ui_font(9, bold=True))
        painter.setPen(QColor(PALETTE["text_secondary"]))
        text_rect = self.rect().adjusted(20, 0, -6, 0)
        painter.drawText(text_rect, Qt.AlignLeft | Qt.AlignVCenter, self._title)

        fm = painter.fontMetrics()
        line_x = 24 + fm.horizontalAdvance(self._title) + 8
        if line_x < self.width() - 8:
            painter.setPen(QPen(QColor(PALETTE["border_subtle"]), 1))
            painter.drawLine(line_x, int(cy), self.width() - 8, int(cy))
        painter.end()


class CollapsibleSection(QWidget):
    """Clean disclosure container for low-frequency engineering settings."""

    toggled = Signal(bool)

    def __init__(self, title: str, *, expanded: bool = False, parent: QWidget | None = None):
        super().__init__(parent)
        self.header = _DisclosureHeader(title, expanded=expanded, parent=self)
        self.body = QFrame(self)
        self.body.setObjectName("subCard")
        self.body.setVisible(expanded)
        self.body_layout = QVBoxLayout(self.body)
        self.body_layout.setContentsMargins(8, 8, 8, 8)
        self.body_layout.setSpacing(6)

        root = QVBoxLayout(self)
        root.setContentsMargins(0, 0, 0, 0)
        root.setSpacing(4)
        root.addWidget(self.header)
        root.addWidget(self.body)
        self.header.toggled.connect(self._on_toggled)

    def _on_toggled(self, checked: bool) -> None:
        self.body.setVisible(checked)
        self.toggled.emit(checked)


def make_divider(vertical: bool = True) -> QFrame:
    line = QFrame()
    line.setObjectName("vDivider" if vertical else "hDivider")
    line.setFrameShape(QFrame.NoFrame)
    if vertical:
        line.setFixedHeight(20)
    return line


class _NoWheelFilter(QObject):
    """Ignore accidental mouse-wheel scrolling on QComboBox/QSpinBox controls."""

    def eventFilter(self, watched, event) -> bool:
        if event.type() == QEvent.Type.Wheel:
            event.ignore()
            return True
        return super().eventFilter(watched, event)


def disable_wheel_scroll(*widgets: QWidget) -> None:
    """Prevent accidental wheel changes on combo boxes and spin boxes."""
    for widget in widgets:
        filt = _NoWheelFilter(widget)
        widget.installEventFilter(filt)
        widget.setFocusPolicy(Qt.StrongFocus)

