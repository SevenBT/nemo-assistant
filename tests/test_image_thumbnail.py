import os
import struct
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from PyQt6 import sip
from PyQt6.QtCore import QCoreApplication, QEvent, QSize, Qt
from PyQt6.QtGui import QColor, QImage, QPixmap
from PyQt6.QtWidgets import QApplication, QLabel, QWidget

from app.models.attachment import Attachment
from app.ui import image_thumbnail
from app.ui.file_card_widget import FileCardWidget
from app.ui.image_preview_widget import ImagePreviewWidget
from app.ui.image_thumbnail import load_thumbnail_pixmap, logical_pixmap_size
from app.ui.pending_attachment_bar import PendingAttachmentBar

_app = QApplication.instance() or QApplication([])


def _flush_deferred_deletes() -> None:
    for _ in range(3):
        QApplication.processEvents()
        QCoreApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)


def _save_png(
    path: Path,
    width: int,
    height: int,
    *,
    transparent_left: bool = False,
) -> None:
    image = QImage(width, height, QImage.Format.Format_ARGB32)
    if transparent_left:
        image.fill(QColor(0, 0, 0, 0))
        for x in range(width // 2, width):
            for y in range(height):
                image.setPixelColor(x, y, QColor(255, 0, 0, 255))
    else:
        image.fill(QColor(30, 120, 210, 255))
    assert image.save(str(path), "PNG")


def _save_oriented_jpeg(path: Path) -> None:
    base = path.with_suffix(".base.jpg")
    image = QImage(200, 100, QImage.Format.Format_RGB32)
    image.fill(QColor(255, 0, 0))
    for x in range(100, 200):
        for y in range(100):
            image.setPixelColor(x, y, QColor(0, 0, 255))
    assert image.save(str(base), "JPG")
    data = base.read_bytes()
    assert data[:2] == b"\xff\xd8"
    tiff = b"II*\x00" + struct.pack("<I", 8) + struct.pack("<H", 1)
    entry = (
        struct.pack("<H", 0x0112)
        + struct.pack("<H", 3)
        + struct.pack("<I", 1)
        + struct.pack("<H", 6)
        + b"\x00\x00"
    )
    payload = b"Exif\x00\x00" + tiff + entry + b"\x00\x00\x00\x00"
    app1 = b"\xff\xe1" + struct.pack(">H", len(payload) + 2) + payload
    path.write_bytes(data[:2] + app1 + data[2:])
    base.unlink()


def _attachment(path: Path) -> Attachment:
    return Attachment(
        file_path=str(path),
        file_name=path.name,
        file_type="image",
        file_size=path.stat().st_size,
    )


class _HiDpiPreview(ImagePreviewWidget):
    def devicePixelRatioF(self) -> float:
        return 2.0


class _HiDpiFileCard(FileCardWidget):
    def devicePixelRatioF(self) -> float:
        return 2.0


class ImageThumbnailHelperTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.dir = Path(self.tmp.name)

    def test_scaled_read_fits_box_preserves_aspect_and_transparency(self):
        path = self.dir / "wide.png"
        _save_png(path, 800, 600, transparent_left=True)
        before = path.read_bytes()

        pixmap = load_thumbnail_pixmap(str(path), 360, 320, device_pixel_ratio=1.0)

        self.assertFalse(pixmap.isNull())
        self.assertEqual(pixmap.size(), QSize(360, 270))
        self.assertEqual(pixmap.devicePixelRatio(), 1.0)
        self.assertTrue(pixmap.hasAlphaChannel())
        image = pixmap.toImage()
        self.assertEqual(image.pixelColor(0, 0).alpha(), 0)
        self.assertEqual(image.pixelColor(image.width() - 1, 0).alpha(), 255)
        self.assertEqual(path.read_bytes(), before)

    def test_high_dpi_uses_physical_pixels_with_same_logical_size(self):
        path = self.dir / "large.png"
        _save_png(path, 1200, 800)

        normal = load_thumbnail_pixmap(str(path), 360, 320, device_pixel_ratio=1.0)
        retina = load_thumbnail_pixmap(str(path), 360, 320, device_pixel_ratio=2.0)

        self.assertEqual(normal.size(), QSize(360, 240))
        self.assertEqual(retina.size(), QSize(720, 480))
        self.assertEqual(retina.devicePixelRatio(), 2.0)
        self.assertEqual(logical_pixmap_size(normal), QSize(360, 240))
        self.assertEqual(logical_pixmap_size(retina), QSize(360, 240))

    def test_orientation_metadata_is_applied_before_fitting(self):
        path = self.dir / "portrait.jpg"
        _save_oriented_jpeg(path)
        before = path.read_bytes()

        pixmap = load_thumbnail_pixmap(str(path), 360, 320, device_pixel_ratio=1.0)

        self.assertFalse(pixmap.isNull())
        self.assertEqual(pixmap.size(), QSize(160, 320))
        image = pixmap.toImage()
        self.assertGreater(image.pixelColor(0, 0).red(), 200)
        self.assertLess(image.pixelColor(0, 0).blue(), 60)
        bottom_right = image.pixelColor(image.width() - 1, image.height() - 1)
        self.assertGreater(bottom_right.blue(), 200)
        self.assertLess(bottom_right.red(), 60)
        self.assertEqual(path.read_bytes(), before)

    def test_corrupt_and_missing_files_return_null_pixmap(self):
        corrupt = self.dir / "corrupt.png"
        corrupt.write_bytes(b"not an image at all")
        missing = self.dir / "missing.png"

        for path in (corrupt, missing):
            pixmap = load_thumbnail_pixmap(
                str(path), 360, 320, device_pixel_ratio=1.0
            )
            self.assertTrue(pixmap.isNull())
        self.assertTrue(corrupt.exists())

    def test_falls_back_to_full_read_when_scaled_reader_fails(self):
        path = self.dir / "fallback.png"
        _save_png(path, 800, 800)

        class _FailingReader:
            def __init__(self, _path):
                pass

            def setAutoTransform(self, _value):
                pass

            def transformation(self):
                return None

            def size(self):
                return QSize()

            def setScaledSize(self, _size):
                pass

            def read(self):
                return QImage()

        with patch.object(image_thumbnail, "QImageReader", _FailingReader):
            pixmap = load_thumbnail_pixmap(
                str(path), 360, 320, device_pixel_ratio=1.0
            )

        self.assertFalse(pixmap.isNull())
        self.assertEqual(pixmap.size(), QSize(320, 320))

    def test_deleted_file_is_not_served_from_a_resident_cache(self):
        path = self.dir / "ephemeral.png"
        _save_png(path, 400, 400)
        first = load_thumbnail_pixmap(str(path), 100, 100, device_pixel_ratio=1.0)
        self.assertFalse(first.isNull())

        os.remove(path)
        second = load_thumbnail_pixmap(str(path), 100, 100, device_pixel_ratio=1.0)

        self.assertTrue(second.isNull())


class ImageThumbnailWidgetTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.dir = Path(self.tmp.name)

    def _delete_widget(self, widget: QWidget) -> None:
        widget.close()
        widget.deleteLater()
        _flush_deferred_deletes()

    def test_preview_widget_uses_bounded_scaled_thumbnail(self):
        path = self.dir / "large.png"
        _save_png(path, 1600, 1200)
        attachment = _attachment(path)

        widget = ImagePreviewWidget(attachment)
        self.addCleanup(self._delete_widget, widget)
        label = widget.findChild(QLabel)

        pixmap = label.pixmap()
        self.assertFalse(pixmap.isNull())
        self.assertEqual(pixmap.size(), QSize(360, 270))
        self.assertEqual(label.size(), QSize(360, 270))
        self.assertTrue(path.exists())

    def test_widgets_request_scaled_reads_with_widget_dpr(self):
        path = self.dir / "large.png"
        _save_png(path, 1600, 1200)
        attachment = _attachment(path)
        calls = []

        def _fake_load(file_path, max_width, max_height, *, device_pixel_ratio=None):
            calls.append((file_path, max_width, max_height, device_pixel_ratio))
            return load_thumbnail_pixmap(
                file_path,
                max_width,
                max_height,
                device_pixel_ratio=device_pixel_ratio,
            )

        from app.ui import file_card_widget
        from app.ui import image_preview_widget
        from app.ui import pending_attachment_bar

        with patch.object(
            image_preview_widget, "load_thumbnail_pixmap", _fake_load
        ), patch.object(
            pending_attachment_bar, "load_thumbnail_pixmap", _fake_load
        ), patch.object(
            file_card_widget, "load_thumbnail_pixmap", _fake_load
        ), patch.object(
            pending_attachment_bar._PendingItem,
            "devicePixelRatioF",
            return_value=2.0,
        ):
            preview = _HiDpiPreview(attachment)
            self.addCleanup(self._delete_widget, preview)
            card = _HiDpiFileCard(attachment)
            self.addCleanup(self._delete_widget, card)
            bar = PendingAttachmentBar()
            self.addCleanup(self._delete_widget, bar)
            bar.add([attachment])

        self.assertEqual(
            calls,
            [
                (str(path), 360, 320, 2.0),
                (str(path), 48, 48, 2.0),
                (str(path), 52, 52, 2.0),
            ],
        )
        label = preview.findChild(QLabel)
        self.assertEqual(label.size(), QSize(360, 270))

    def test_widgets_in_high_dpi_process_keep_sharp_physical_pixels(self):
        import json
        import subprocess
        import sys

        path = self.dir / "large.png"
        _save_png(path, 1600, 1200)
        repo = str(Path(__file__).resolve().parents[1])
        script = self.dir / "high_dpi_probe.py"
        script.write_text(
            "\n".join(
                [
                    "import json, sys",
                    f"sys.path.insert(0, {repo!r})",
                    "from PyQt6.QtWidgets import QApplication, QLabel",
                    "from app.models.attachment import Attachment",
                    "from app.ui.image_preview_widget import ImagePreviewWidget",
                    "from app.ui.file_card_widget import FileCardWidget",
                    "from app.ui.pending_attachment_bar import PendingAttachmentBar",
                    "app = QApplication([])",
                    f"att = Attachment(file_path={str(path)!r}, file_name='large.png', "
                    "file_type='image', file_size=1)",
                    "preview = ImagePreviewWidget(att)",
                    "card = FileCardWidget(att)",
                    "bar = PendingAttachmentBar()",
                    "bar.add([att])",
                    "thumb = bar._row.itemAt(0).widget().findChild(QLabel)",
                    "def info(label):",
                    "    pm = label.pixmap()",
                    "    return [pm.width(), pm.height(), pm.devicePixelRatio(), "
                    "label.width(), label.height()]",
                    "print('RESULT' + json.dumps({",
                    "    'dpr': app.primaryScreen().devicePixelRatio(),",
                    "    'preview': info(preview.findChild(QLabel)),",
                    "    'card': info(card.findChild(QLabel)),",
                    "    'thumb': info(thumb),",
                    "}))",
                ]
            ),
            encoding="utf-8",
        )
        env = dict(os.environ)
        env["QT_QPA_PLATFORM"] = "offscreen"
        env["QT_SCALE_FACTOR"] = "2"
        completed = subprocess.run(
            [sys.executable, str(script)],
            capture_output=True,
            text=True,
            timeout=90,
            env=env,
        )
        self.assertEqual(completed.returncode, 0, completed.stderr)
        payload = next(
            line[len("RESULT"):]
            for line in completed.stdout.splitlines()
            if line.startswith("RESULT")
        )
        result = json.loads(payload)
        self.assertEqual(result["dpr"], 2.0)
        self.assertEqual(result["preview"], [720, 540, 2.0, 360, 270])
        self.assertEqual(result["card"], [96, 72, 2.0, 48, 48])
        self.assertEqual(result["thumb"], [104, 78, 2.0, 52, 52])

    def test_preview_widget_falls_back_for_corrupt_image(self):
        path = self.dir / "broken.png"
        path.write_bytes(b"broken")

        widget = ImagePreviewWidget(_attachment(path))
        self.addCleanup(self._delete_widget, widget)
        label = widget.findChild(QLabel)

        self.assertEqual(label.objectName(), "fileName")
        self.assertTrue(label.pixmap().isNull())
        self.assertIn("broken.png", label.text())

    def test_file_card_uses_scaled_thumbnail(self):
        path = self.dir / "photo.png"
        _save_png(path, 800, 400)
        attachment = _attachment(path)

        card = FileCardWidget(attachment)
        self.addCleanup(self._delete_widget, card)
        label = card.findChild(QLabel)
        self.assertFalse(label.pixmap().isNull())
        self.assertEqual(label.pixmap().size(), QSize(48, 24))
        self.assertEqual(label.size(), QSize(48, 48))

    def test_file_card_falls_back_to_icon_for_corrupt_image(self):
        path = self.dir / "broken.png"
        path.write_bytes(b"broken")
        widget = FileCardWidget(_attachment(path))
        self.addCleanup(self._delete_widget, widget)
        label = widget.findChild(QLabel)
        self.assertEqual(label.objectName(), "fileIcon")
        self.assertTrue(label.pixmap().isNull())

    def test_pending_bar_handles_multiple_images_remove_and_readd(self):
        first_path = self.dir / "first.png"
        second_path = self.dir / "second.png"
        _save_png(first_path, 1000, 500)
        _save_png(second_path, 400, 800)
        first = _attachment(first_path)
        second = _attachment(second_path)
        bar = PendingAttachmentBar()
        self.addCleanup(self._delete_widget, bar)

        bar.add([first, second])
        self.assertEqual(bar._row.count(), 2)
        items = [
            bar._row.itemAt(index).widget() for index in range(bar._row.count())
        ]
        first_thumb = items[0].findChild(QLabel)
        second_thumb = items[1].findChild(QLabel)
        self.assertFalse(first_thumb.pixmap().isNull())
        self.assertFalse(second_thumb.pixmap().isNull())
        self.assertEqual(first_thumb.pixmap().size(), QSize(52, 26))
        self.assertEqual(second_thumb.pixmap().size(), QSize(26, 52))

        removed = items[0]
        bar._on_remove(first)
        self.assertEqual(bar._row.count(), 1)
        self.assertEqual(bar._attachments, [second])
        _flush_deferred_deletes()
        self.assertTrue(sip.isdeleted(removed))
        self.assertTrue(first_path.exists())
        self.assertTrue(second_path.exists())

        bar.add([first])
        self.assertEqual(bar._row.count(), 2)
        self.assertEqual(bar._attachments, [second, first])
        self.assertTrue(first_path.exists())

        bar.clear()
        self.assertEqual(bar._row.count(), 0)
        self.assertTrue(bar._attachments == [])
        _flush_deferred_deletes()
        self.assertTrue(first_path.exists())
        self.assertTrue(second_path.exists())

    def test_pending_bar_corrupt_image_shows_placeholder_text(self):
        bad_path = self.dir / "bad.png"
        bad_path.write_bytes(b"bad")
        good_path = self.dir / "good.png"
        _save_png(good_path, 200, 200)
        bad = _attachment(bad_path)
        good = _attachment(good_path)
        bar = PendingAttachmentBar()
        self.addCleanup(self._delete_widget, bar)

        bar.add([bad, good])
        bad_item = bar._row.itemAt(0).widget()
        good_item = bar._row.itemAt(1).widget()
        bad_thumb = bad_item.findChild(QLabel)
        good_thumb = good_item.findChild(QLabel)
        self.assertTrue(bad_thumb.pixmap().isNull())
        self.assertNotEqual(bad_thumb.text(), "")
        self.assertFalse(good_thumb.pixmap().isNull())

    def test_compact_pending_bar_does_not_create_image_thumbnails(self):
        path = self.dir / "photo.png"
        _save_png(path, 640, 480)
        bar = PendingAttachmentBar(compact=True)
        self.addCleanup(self._delete_widget, bar)

        bar.add([_attachment(path)])

        self.assertEqual(bar._row.count(), 1)
        chip = bar._row.itemAt(0).widget()
        self.assertEqual(chip.findChildren(QLabel)[0].pixmap().size(), QSize(12, 12))


if __name__ == "__main__":
    unittest.main()
