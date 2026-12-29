import re
from pathlib import Path

from PySide6.QtCore import QObject, Qt, Signal
from PySide6.QtGui import QColor, QGuiApplication, QPalette
from PySide6.QtWidgets import QApplication

DARK_COLORS = {
    "window": "#0f1116",
    "editor": "#181b23",
    "card": "#181b23",
    "raised": "#222633",
    "raised_hover": "#2b3040",
    "raised_pressed": "#1d212c",
    "border": "#2c3140",
    "border_hover": "#414860",
    "card_border_hover": "#5c6388",
    "bevel_light": "#414860",
    "bevel_dark": "#0b0d11",
    "bevel_shadow": "#000000",
    "text": "#e8eaf0",
    "strong_text": "#ffffff",
    "muted_text": "#9aa2b5",
    "disabled": "#5d657a",
    "accent": "#8b93ff",
    "accent_strong": "#a3aaff",
    "on_accent": "#0f1116",
    "selection": "#343a63",
    "selection_text": "#ffffff",
    "handle": "#ffffff",
    "handle_hover": "#c9cdff",
    "alert": "#d13438",
    "alert_hover": "#e0474b",
    "alert_text": "#ff6b6b",
    "active": "#3d6fd9",
    "active_hover": "#4d7ee6",
    "on_fill": "#ffffff",
    "live": "#3ecf8e",
    "live_hover": "#5ddba4",
    "on_live": "#0f1116",
    "microphone": "#e68699",
    "microphone_hover": "#ec9dac",
    "microphone_soft": "#453745",
    "microphone_soft_border": "#4d4050",
    "microphone_soft_hover": "#4d3f50",
    "microphone_soft_border_hover": "#5f536a",
    "microphone_glow": "#a86270",
    "speaker_soft": "#274443",
    "speaker_soft_border": "#2f4d4e",
    "speaker_soft_hover": "#2e4d4e",
    "speaker_soft_border_hover": "#416068",
    "speaker_glow": "#2b9163",
    "meter_background": "#181b23",
    "meter_marker": "#e8eaf0",
    "meter_safe": "#2ecc71",
    "meter_loud": "#f1c40f",
    "meter_high": "#e74c3c",
    "meter_clipped": "#ff0000",
    "error_line": "#4a2329",
    "syntax_block": "#c792ea",
    "syntax_action": "#8b93ff",
    "syntax_number": "#f0a868",
    "syntax_name": "#7fd1a0",
    "syntax_comment": "#6d7690",
    "syntax_string": "#e0c97a",
}
LIGHT_COLORS = {
    **DARK_COLORS,
    "window": "#d9dce6",
    "editor": "#f2f3f8",
    "card": "#e6e8ef",
    "raised": "#d8dbe6",
    "raised_hover": "#cdd1de",
    "raised_pressed": "#c1c6d5",
    "border": "#c0c5d4",
    "border_hover": "#a5acc1",
    "card_border_hover": "#8d95ba",
    "bevel_light": "#f2f3f7",
    "bevel_dark": "#9ca3b8",
    "bevel_shadow": "#6b7389",
    "text": "#1b1e28",
    "strong_text": "#000000",
    "muted_text": "#525a70",
    "disabled": "#8f97aa",
    "accent": "#5661e8",
    "accent_strong": "#434ed6",
    "on_accent": "#ffffff",
    "selection": "#c9cdfa",
    "selection_text": "#1b1e28",
    "handle_hover": "#dfe2ff",
    "alert_text": "#b71c1c",
    "microphone_soft": "#f0d3da",
    "microphone_soft_border": "#e3b9c3",
    "microphone_soft_hover": "#ebc5ce",
    "microphone_soft_border_hover": "#daa3b1",
    "microphone_glow": "#d9607a",
    "speaker_soft": "#cdeadb",
    "speaker_soft_border": "#a9d8c1",
    "speaker_soft_hover": "#bbe2ce",
    "speaker_soft_border_hover": "#8fcbb0",
    "speaker_glow": "#1fa868",
    "error_line": "#f7cccc",
    "syntax_block": "#8a3fc0",
    "syntax_action": "#3f49c9",
    "syntax_number": "#9a4d00",
    "syntax_name": "#17683d",
    "syntax_comment": "#5f677d",
    "syntax_string": "#735800",
}
PALETTE_COLORS = {
    QPalette.ColorRole.Window: "window",
    QPalette.ColorRole.WindowText: "text",
    QPalette.ColorRole.Base: "card",
    QPalette.ColorRole.AlternateBase: "raised",
    QPalette.ColorRole.Text: "text",
    QPalette.ColorRole.PlaceholderText: "muted_text",
    QPalette.ColorRole.Button: "raised",
    QPalette.ColorRole.ButtonText: "text",
    QPalette.ColorRole.BrightText: "strong_text",
    QPalette.ColorRole.Light: "bevel_light",
    QPalette.ColorRole.Midlight: "raised_hover",
    QPalette.ColorRole.Mid: "border",
    QPalette.ColorRole.Dark: "bevel_dark",
    QPalette.ColorRole.Shadow: "bevel_shadow",
    QPalette.ColorRole.Highlight: "accent",
    QPalette.ColorRole.HighlightedText: "on_accent",
    QPalette.ColorRole.ToolTipBase: "raised",
    QPalette.ColorRole.ToolTipText: "text",
    QPalette.ColorRole.Link: "accent",
}


class Theme(QObject):
    changed = Signal()

    def __init__(self):
        super().__init__()
        self.choice = "system"
        self.is_light = False
        self.colors = None

    def color(self, name):
        return QColor(self.colors[name])

    def choose(self, choice):
        self.choice = choice
        self.apply()

    def apply(self):
        system_is_light = QGuiApplication.styleHints().colorScheme() == Qt.ColorScheme.Light
        self.is_light = self.choice == "light" or (self.choice == "system" and system_is_light)
        colors = LIGHT_COLORS if self.is_light else DARK_COLORS
        if colors is self.colors:
            return

        self.colors = colors
        palette = QPalette()
        for color_role, color_name in PALETTE_COLORS.items():
            palette.setColor(color_role, self.color(color_name))
        for color_role in (QPalette.ColorRole.WindowText, QPalette.ColorRole.Text, QPalette.ColorRole.ButtonText):
            palette.setColor(QPalette.ColorGroup.Disabled, color_role, self.color("disabled"))
        QApplication.setPalette(palette)
        style_template = Path(__file__).with_name("style.qss").read_text()
        QApplication.instance().setStyleSheet(re.sub(r"@(\w+)", lambda match: colors[match[1]], style_template))
        self.changed.emit()


theme = Theme()