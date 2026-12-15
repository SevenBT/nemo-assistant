"""Custom list item delegate that uses the application font family.

qfluentwidgets' ListItemDelegate hardcodes getFont(13) in initStyleOption,
ignoring any font set on the widget via setFont() or QSS. This subclass keeps
the parent's size and weight while using the app's configured font fallbacks.
"""
from qfluentwidgets import ListItemDelegate
from PyQt6.QtCore import QModelIndex, Qt
from PyQt6.QtGui import QFont
from PyQt6.QtWidgets import QApplication, QStyleOptionViewItem


class FontAwareListDelegate(ListItemDelegate):
    def initStyleOption(self, option: QStyleOptionViewItem, index: QModelIndex):
        super().initStyleOption(option, index)
        # If the item doesn't have its own font, use the widget's font
        if not index.data(Qt.ItemDataRole.FontRole):
            widget_font = self.parent().font()
            font = QFont(QApplication.font())
            if widget_font.pixelSize() > 0:
                font.setPixelSize(widget_font.pixelSize())
            elif widget_font.pointSizeF() > 0:
                font.setPointSizeF(widget_font.pointSizeF())
            font.setWeight(widget_font.weight())
            option.font = font
