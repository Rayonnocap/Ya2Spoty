"""Векторная графика интерфейса и значка Windows."""

from math import cos, sin, pi
from PySide6.QtCore import QPointF, QRectF, Qt
from PySide6.QtGui import (QColor, QConicalGradient, QIcon, QLinearGradient, QPainter,
                           QPainterPath, QPen, QPixmap, QRadialGradient)


def canvas(width, height, scale=3):
    pm = QPixmap(width * scale, height * scale)
    pm.fill(Qt.transparent)
    painter = QPainter(pm)
    painter.setRenderHint(QPainter.Antialiasing)
    painter.scale(scale, scale)
    painter.setPen(Qt.NoPen)
    return pm, painter


def stroke(p, color, width):
    p.setBrush(Qt.NoBrush)
    p.setPen(QPen(QColor(color), width, Qt.SolidLine, Qt.RoundCap, Qt.RoundJoin))


def line(p, x1, y1, x2, y2):
    p.drawLine(QPointF(x1, y1), QPointF(x2, y2))


def circle(p, radius, fill):
    p.setPen(Qt.NoPen)
    p.setBrush(fill)
    p.drawEllipse(QPointF(), radius, radius)


def logo():
    pm, p = canvas(64, 64, 4)
    grad = QLinearGradient(0, 0, 50, 64)
    grad.setColorAt(0, "#f4404b")
    grad.setColorAt(1, "#bf1024")
    p.setBrush(grad)
    p.drawRoundedRect(QRectF(0, 0, 64, 64), 17, 17)
    stroke(p, "white", 5)
    for i, h in enumerate((5, 12, 19, 9, 14)):
        line(p, 14 + i * 9, 32 - h, 14 + i * 9, 32 + h)
    p.end()
    return QIcon(pm)


def symbol(kind, color):
    pm, p = canvas(24, 24)
    stroke(p, color, 1.8)
    if kind == "moon":
        path = QPainterPath()
        path.moveTo(20.8, 14)
        path.cubicTo(18.5, 23.5, 3, 23.6, 3, 11.6)
        path.cubicTo(3, 7.6, 5.7, 4, 10, 3)
        path.cubicTo(7.5, 10.1, 13.9, 16.7, 20.8, 14)
        p.drawPath(path)
    elif kind == "sun":
        p.translate(12, 12)
        p.drawEllipse(QPointF(), 4.5, 4.5)
        for _ in range(8):
            line(p, 0, 8, 0, 10)
            p.rotate(45)
    elif kind == "copy":
        p.drawRoundedRect(QRectF(8, 8, 12, 13), 2.5, 2.5)
        path = QPainterPath()
        path.moveTo(4, 15)
        path.lineTo(4, 5)
        path.quadTo(4, 3, 6, 3)
        path.lineTo(15, 3)
        p.drawPath(path)
    elif kind == "check":
        line(p, 4, 12, 9.5, 17.5)
        line(p, 9.5, 17.5, 20.5, 6.5)
    elif kind == "lock":
        p.drawRoundedRect(QRectF(5, 10, 14, 11), 2.5, 2.5)
        p.drawArc(QRectF(8, 2, 8, 14), 0, 180 * 16)
    elif kind == "external":
        line(p, 6, 18, 18, 6)
        line(p, 7, 6, 18, 6)
        line(p, 18, 6, 18, 17)
    else:
        if kind == "back":
            p.translate(24, 0)
            p.scale(-1, 1)
        line(p, 3, 12, 21, 12)
        line(p, 14, 5, 21, 12)
        line(p, 14, 19, 21, 12)
    p.end()
    return QIcon(pm)


def record(p, spotify):
    p.save()
    p.translate(0, 9)
    shadow = QRadialGradient(0, 0, 98)
    for stop, alpha in [(0, 72), (.68, 64), (.82, 30), (1, 0)]:
        shadow.setColorAt(stop, QColor(15, 10, 18, alpha))
    circle(p, 98, shadow)
    p.translate(0, -9)
    circle(p, 76, QColor("#09090b"))
    sheen = QConicalGradient(0, 0, 24 if spotify else 62)
    for stop, color in [(0, "#151519"), (.08, "#333338"), (.121, "#55565d"),
                        (.18, "#202024"), (.26, "#0b0b0d"), (.38, "#232326"),
                        (.5, "#101013"), (.60, "#404146"), (.625, "#505155"),
                        (.68, "#242428"), (.8, "#0c0c0f"), (.94, "#212125"), (1, "#151519")]:
        sheen.setColorAt(stop, color)
    circle(p, 75, sheen)
    for i in range(44):
        r = 37 + i * .83
        stroke(p, QColor(0, 0, 0, 120 if i % 9 else 190), .45 if i % 9 else .9)
        p.drawEllipse(QPointF(), r, r)
    for r in (36, 45, 59, 72, 75):
        stroke(p, QColor(255, 255, 255, 48), .45)
        p.drawEllipse(QPointF(), r, r)
    circle(p, 36, QColor("#101012"))
    label = QLinearGradient(-24, -34, 16, 36)
    label.setColorAt(0, "#35ed85" if spotify else "#ffe35c")
    label.setColorAt(1, "#1ed760" if spotify else "#ffbd00")
    circle(p, 34.8, label)
    ink = QColor("#101012")
    if spotify:
        for i in range(3):
            stroke(p, ink, 5.6 - i * .8)
            path = QPainterPath()
            path.moveTo(-21 + i * 2.3, -10 + i * 10)
            path.cubicTo(-9, -14 + i * 10, 8 - i, -14 + i * 10, 21 - i * 2.5, -6 + i * 10)
            p.drawPath(path)
    else:
        p.setBrush(ink)
        path = QPainterPath()
        for i in range(32):
            a = (i - 9) * pi / 16
            r = 9 if i % 2 else 26 - ((i * 3) % 7)
            x, y = cos(a) * r, sin(a) * r
            if i:
                path.lineTo(x, y)
            else:
                path.moveTo(x, y)
        path.closeSubpath()
        p.drawPath(path)
    p.restore()


def illustration(kind):
    wide = kind == "both"
    w = 470 if wide else 200
    pm, p = canvas(w, 200, 4)
    if wide:
        p.translate(95, 92)
        record(p, False)
        p.translate(280, 0)
        record(p, True)
        p.translate(-280, 0)
        for i, h in enumerate([1, 3, 8, 15, 7, 12, 24, 13, 5, 11, 6, 2, 1]):
            x = 89 + i * 6.4
            stroke(p, QColor(207, 31, 46, min(255, 95 + 40 * min(i, 12 - i))), 3.4)
            line(p, x, -h, x, h)
        stroke(p, "#cf1f2e", 3.4)
        line(p, 180, 0, 193, 0)
        line(p, 186, -7, 193, 0)
        line(p, 186, 7, 193, 0)
    else:
        p.translate(100, 92)
        record(p, kind == "spotify")
    p.end()
    return pm
