"""Fullscreen translucent region snipping overlay."""

from __future__ import annotations

from PyQt6.QtCore import QBuffer, QIODevice, QPoint, QRect, QTimer, Qt, pyqtSignal
from PyQt6.QtGui import QColor, QPainter, QPen
from PyQt6.QtWidgets import QApplication, QWidget

from stealthapp.core.logger import get_logger

logger = get_logger(__name__)


class SnipOverlay(QWidget):
    """Fullscreen translucent overlay allowing drag-to-select screen capture."""

    region_captured = pyqtSignal(bytes)
    cancelled = pyqtSignal()

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setWindowFlags(
            Qt.WindowType.FramelessWindowHint
            | Qt.WindowType.WindowStaysOnTopHint
            | Qt.WindowType.Tool
        )
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground)
        self.setCursor(Qt.CursorShape.CrossCursor)
        self.setFocusPolicy(Qt.FocusPolicy.StrongFocus)

        self._origin: QPoint | None = None
        self._current: QPoint | None = None
        self._dragging = False

    def start_snip(self) -> None:
        """Reset selection state and display the fullscreen snip overlay."""
        self._origin = None
        self._current = None
        self._dragging = False

        screen = QApplication.primaryScreen()
        if screen is not None:
            self.setGeometry(screen.geometry())
        self.show()
        self.raise_()
        self.activateWindow()
        self.setFocus()
        self.update()

    def _selection_rect(self) -> QRect:
        if self._origin is None or self._current is None:
            return QRect()
        return QRect(self._origin, self._current).normalized()

    def paintEvent(self, event) -> None:
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing, False)

        # Translucent dark mask across the full screen
        painter.fillRect(self.rect(), QColor(0, 0, 0, 95))

        rect = self._selection_rect()
        if not rect.isNull() and rect.width() > 0 and rect.height() > 0:
            # Clear the mask inside the selected region so content stays sharp
            painter.setCompositionMode(QPainter.CompositionMode.CompositionMode_Clear)
            painter.fillRect(rect, Qt.GlobalColor.transparent)
            painter.setCompositionMode(QPainter.CompositionMode.CompositionMode_SourceOver)

            painter.setPen(QPen(QColor(120, 200, 255, 230), 2))
            painter.drawRect(rect)

            dim_text = f"{rect.width()} × {rect.height()}"
            painter.setPen(QColor(255, 255, 255, 220))
            label_y = rect.top() - 8 if rect.top() > 22 else rect.bottom() + 16
            painter.drawText(rect.left() + 4, label_y, dim_text)

    def mousePressEvent(self, event) -> None:
        if event.button() == Qt.MouseButton.LeftButton:
            pos = event.position().toPoint()
            self._origin = pos
            self._current = pos
            self._dragging = True
            self.update()
            event.accept()
            return
        if event.button() == Qt.MouseButton.RightButton:
            self._cancel()
            event.accept()
            return
        super().mousePressEvent(event)

    def mouseMoveEvent(self, event) -> None:
        if self._dragging:
            self._current = event.position().toPoint()
            self.update()
            event.accept()
            return
        super().mouseMoveEvent(event)

    def mouseReleaseEvent(self, event) -> None:
        if event.button() == Qt.MouseButton.LeftButton and self._dragging:
            self._current = event.position().toPoint()
            rect = self._selection_rect()
            self._dragging = False
            self._origin = None
            self._current = None
            self.hide()
            if rect.width() < 5 or rect.height() < 5:
                self.cancelled.emit()
            else:
                # Wait briefly so the compositor removes the overlay before grabbing
                captured_rect = QRect(rect)
                QTimer.singleShot(50, lambda r=captured_rect: self._grab_region(r))
            event.accept()
            return
        super().mouseReleaseEvent(event)

    def keyPressEvent(self, event) -> None:
        if event.key() == Qt.Key.Key_Escape:
            self._cancel()
            event.accept()
            return
        super().keyPressEvent(event)

    def _cancel(self) -> None:
        self._dragging = False
        self._origin = None
        self._current = None
        self.hide()
        self.cancelled.emit()

    def _grab_region(self, rect: QRect) -> None:
        screen = QApplication.primaryScreen()
        if screen is None:
            logger.error("SnipOverlay: no primaryScreen available")
            self.cancelled.emit()
            return

        pixmap = screen.grabWindow(0, rect.x(), rect.y(), rect.width(), rect.height())
        if pixmap.isNull() or pixmap.width() <= 0 or pixmap.height() <= 0:
            logger.warning("SnipOverlay: grabbed empty pixmap")
            self.cancelled.emit()
            return

        buf = QBuffer()
        buf.open(QIODevice.OpenModeFlag.WriteOnly)
        if not pixmap.save(buf, "PNG"):
            logger.error("SnipOverlay: failed to encode PNG bytes")
            self.cancelled.emit()
            return

        png_bytes = buf.data().data()
        logger.info(
            f"SnipOverlay: captured {rect.width()}x{rect.height()} ({len(png_bytes)} bytes)"
        )
        self.region_captured.emit(png_bytes)
