from PySide6.QtCore import QPointF, Qt
from PySide6.QtGui import (
    QColor,
    QIcon,
    QImage,
    QPainter,
    QPainterPath,
    QPen,
    QPixmap,
    QPolygonF,
)


def symbol(name, accent):
    image = QPixmap(72, 72)
    image.fill(Qt.transparent)
    p = QPainter(image)
    p.setRenderHint(QPainter.Antialiasing)
    p.scale(3, 3)
    p.setPen(QPen(accent, 1.8, Qt.SolidLine, Qt.RoundCap, Qt.RoundJoin))
    if name == "Settings":
        for angle in range(0, 360, 45):
            p.save()
            p.translate(12, 12)
            p.rotate(angle)
            p.fillRect(-2, -11, 4, 4, accent)
            p.restore()
        p.drawEllipse(4, 4, 16, 16)
        p.drawEllipse(9, 9, 6, 6)
    elif name == "Abliterated Models":
        p.drawArc(8, 4, 8, 8, 0, 180 * 16)
        p.drawLine(10, 5, 8, 2)
        p.drawLine(14, 5, 16, 2)
        for y in (10, 15, 19):
            p.drawLine(2, y + 1, 5, y)
            p.drawLine(19, y, 22, y + 1)
        p.drawEllipse(4, 7, 16, 15)
        p.drawLine(12, 8, 12, 22)
        p.setBrush(accent)
        p.setPen(Qt.NoPen)
        for x in (8.7, 15.3):
            for y in (12.5, 17.5):
                p.drawEllipse(QPointF(x, y), 1.4, 1.4)
    elif name == "Open folder":
        p.drawPolygon(
            QPolygonF(
                [
                    QPointF(x, y)
                    for x, y in [(2, 5), (9, 5), (11, 8), (22, 8), (22, 20), (2, 20)]
                ]
            )
        )
        p.drawLine(2, 11, 22, 11)
    elif name == "Dashboard":
        for x in (3, 14):
            for y in (3, 14):
                p.drawRect(x, y, 7, 7)
    elif name == "My Vault":
        p.drawRoundedRect(3, 3, 18, 18, 2, 2)
        p.drawEllipse(8, 8, 8, 8)
        p.drawLine(12, 12, 15, 9)
    elif name == "Discover Models":
        p.drawEllipse(3, 3, 13, 13)
        p.drawLine(14, 14, 21, 21)
    elif name == "Downloads":
        p.drawLine(12, 3, 12, 15)
        p.drawLine(7, 10, 12, 15)
        p.drawLine(17, 10, 12, 15)
        p.drawLine(4, 20, 20, 20)
    elif name == "Storage Manager":
        for y in (4, 14):
            p.drawRoundedRect(3, y, 18, 6, 1, 1)
            p.drawPoint(17, y + 3)
    elif name == "Activity Logs":
        for y in (5, 12, 19):
            p.drawPoint(3, y)
            p.drawLine(8, y, 21, y)
    p.end()
    return QIcon(image)


def emblem(accent, size):
    image = QImage(size * 3, size * 3, QImage.Format_ARGB32_Premultiplied)
    image.fill(Qt.transparent)
    p = QPainter(image)
    p.setRenderHint(QPainter.Antialiasing)
    p.scale(image.width() / 64, image.height() / 64)
    ink = QColor.fromHsl(accent.hslHue(), 115, 19)
    compact = size < 40
    width = 4 if compact else 2.6
    p.setPen(QPen(accent, width, Qt.SolidLine, Qt.FlatCap, Qt.RoundJoin))
    p.setBrush(ink)
    corners = [
        (11, 3),
        (53, 3),
        (61, 11),
        (61, 53),
        (53, 61),
        (11, 61),
        (3, 53),
        (3, 11),
    ]
    p.drawPolygon(QPolygonF([QPointF(*xy) for xy in corners]))
    if not compact:
        p.setPen(QPen(accent.darker(165), 1.55))
        p.drawEllipse(QPointF(32, 32), 24.5, 24.5)
        for x in (11, 53):
            for y in (11, 53):
                p.fillRect(x - 1, y - 1, 3, 3, accent)
        for y in (16, 38):
            p.fillRect(0, y, 7, 10, accent)
            p.fillRect(1, y + 4, 5, 2, ink)

    # Mirror a lobed hemisphere with negative-space circuit traces.
    half = QPainterPath(QPointF(30.5, 17))
    half.cubicTo(30.5, 10, 20, 11, 19, 19)
    half.cubicTo(14, 20, 12, 25, 14, 29)
    half.cubicTo(9, 34, 12, 41, 16, 42)
    half.cubicTo(16, 47, 20, 49, 23, 49)
    half.cubicTo(25, 54, 30.5, 52, 30.5, 48)
    half.closeSubpath()
    for _ in range(2):
        p.save()
        if compact:
            p.translate(-6, -6.4)
            p.scale(1.2, 1.2)
        p.fillPath(half, accent)
        p.setPen(QPen(ink, width, Qt.SolidLine, Qt.RoundCap, Qt.RoundJoin))
        p.setBrush(ink)
        if not compact:
            p.drawPolyline(
                QPolygonF([QPointF(18, 18), QPointF(24, 24), QPointF(24, 27)])
            )
            p.drawEllipse(QPointF(24, 27), 2.2, 2.2)
            p.drawLine(23, 50, 23, 43)
            p.drawLine(23, 43, 26, 40)
        p.drawPolyline(QPolygonF([QPointF(32, 30), QPointF(27, 35), QPointF(18, 35)]))
        p.drawEllipse(QPointF(18, 35), 2.25, 2.25)
        p.restore()
        p.translate(64, 0)
        p.scale(-1, 1)
    p.end()
    return image.scaled(size, size, Qt.KeepAspectRatio, Qt.SmoothTransformation)


def brand_icon(accent):
    icon = QIcon()
    for size in (16, 20, 24, 32, 40, 44, 48, 64, 68, 96, 136, 256):
        icon.addPixmap(QPixmap.fromImage(emblem(accent, size)))
    return icon
