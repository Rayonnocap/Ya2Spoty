"""Оконное приложение для переноса любимых треков."""

import html
import re
import sys
from pathlib import Path
from tempfile import TemporaryDirectory

from PySide6.QtCore import QEvent, QLockFile, QSettings, QSize, Qt, QTimer, QUrl
from PySide6.QtGui import (QColor, QDesktopServices, QFont, QFontDatabase, QIcon,
                           QPalette)
from PySide6.QtWidgets import (QApplication, QFileDialog, QGraphicsDropShadowEffect,
                               QHBoxLayout, QLabel, QLineEdit, QListWidget,
                               QListWidgetItem, QMessageBox, QProgressBar, QPushButton,
                               QScrollArea, QSizePolicy, QVBoxLayout, QWidget)

from artwork import illustration, logo, symbol
from desktop_jobs import Job
from services import REDIRECT_URI
from storage import data_directory, load

DASHBOARD = "https://developer.spotify.com/dashboard"
LIGHT = dict(bg="#ffffff", title="#141318", fg="#2c2b30", muted="#65646b", soft="#f6f6f6",
             border="#e6e6e6", hover="#eeeeef", accent="#cf1f2e", dark="#a3151f")
DARK = dict(bg="#15161b", title="#ffffff", fg="#ededf0", muted="#b2b2bd", soft="#1d1f27",
            border="#373943", hover="#23252f", accent="#ff7883", dark="#ff9ea6")
REASONS = {"not_found": "Нет результатов поиска", "duration_unknown": "Длительность неизвестна",
           "duration_mismatch": "Разница в длительности", "missing_metadata": "Не хватает данных",
           "review": "Нужна проверка"}


def style(c):
    return """
    QWidget {{color:{fg}; font-family:"IBM Plex Sans","Segoe UI";font-size:16px;}}
    QWidget#window, QScrollArea, QWidget#page {{background:{bg};border:none;}}
    QLabel {{background:transparent;}}
    QLabel#brand {{font-family:"Bricolage Grotesque","Segoe UI";font-size:22px;font-weight:750;
                    letter-spacing:-.7px;color:{title};}}
    QLabel#hero {{font-size:44px;font-weight:700;letter-spacing:-1.6px;color:{title};}}
    QLabel#title {{font-size:32px;font-weight:700;letter-spacing:-.9px;color:{title};}}
    QLabel#body {{font-size:18px;color:{muted};}}
    QLabel#muted {{font-size:14px;color:{muted};}}
    QLabel#strong {{font-weight:600;color:{title};}}
    QLabel#alert {{color:{accent};font-size:15px;}}
    QLabel#step {{color:{accent};font-weight:600;font-size:14px;}}
    QLabel#code {{font-family:"IBM Plex Mono",Consolas;font-size:36px;font-weight:500;
                   letter-spacing:4px;color:{title};}}
    QLabel#index {{background:{soft};border-radius:14px;font-weight:600;color:{accent};font-size:15px;}}
    QPushButton {{font-weight:600;border:1px solid transparent;border-radius:13px;
                  padding:0 20px;min-height:44px;background:{soft};color:{fg};}}
    QPushButton:hover {{background:{hover};}}
    QPushButton#main {{background:#cf1f2e;color:white;min-width:160px;min-height:48px;}}
    QPushButton#main:hover {{background:#a3151f;}}
    QPushButton#start {{background:white;color:#141318;border:1px solid #e6e6e6;
                        border-radius:17px;font-size:18px;min-width:164px;min-height:54px;}}
    QPushButton#start:hover {{background:#fff6f6;border-color:#efb1b8;}}
    QPushButton#text,QPushButton#link {{background:transparent;color:{muted};padding:0 9px;
                                        font-size:15px;min-height:34px;}}
    QPushButton#link {{color:{accent};}}
    QPushButton#text:hover,QPushButton#link:hover {{background:{soft};}}
    QPushButton#theme {{border-radius:20px;min-height:38px;padding:0;}}
    QPushButton:pressed {{padding-top:2px;}}
    QPushButton:focus, QPushButton#main:focus, QPushButton#start:focus {{
        border:2px solid {accent};}}
    QPushButton#main:focus {{border:2px solid #a3151f;}}
    QPushButton:disabled {{color:{muted};background:{soft};}}
    QLineEdit, QListWidget {{border:1px solid {border};border-radius:12px;background:{soft};
                            selection-background-color:#cf1f2e;selection-color:white;}}
    QLineEdit {{padding:0 14px;min-height:46px;font-family:"IBM Plex Mono",Consolas;font-size:15px;}}
    QLineEdit:focus {{border:1px solid {accent};}}
    QListWidget::item {{padding:11px 14px;border-bottom:1px solid {border};}}
    QListWidget::item:selected {{background:#a3151f;color:white;}}
    QProgressBar {{background:{border};border-radius:5px;border:none;}}
    QProgressBar::chunk {{background:#cf1f2e;border-radius:5px;}}
    QScrollBar:vertical {{background:transparent;width:8px;}}
    QScrollBar::handle:vertical {{background:{border};border-radius:4px;min-height:22px;}}
    QScrollBar::add-line:vertical,QScrollBar::sub-line:vertical {{height:0;}}
    QToolTip {{background:{soft};color:{fg};padding:5px;border:1px solid {border};}}
    """.format(**c)


def label(text, role="", *, wrap=True):
    item = QLabel()
    item.setTextFormat(Qt.PlainText)
    item.setText(text)
    item.setObjectName(role)
    item.setAlignment(Qt.AlignCenter)
    item.setWordWrap(wrap)
    item.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Preferred)
    return item


def button(text, action, role="text", icon=None):
    item = QPushButton(text)
    item.setObjectName(role)
    item.setCursor(Qt.PointingHandCursor)
    item.clicked.connect(lambda: action())
    if icon:
        item.setProperty("glyph", icon)
        item.setIconSize(QSize(19, 19))
    return item


def row(*items, gap=10):
    panel = QWidget()
    layout = QHBoxLayout(panel)
    layout.setContentsMargins(0, 0, 0, 0)
    layout.setSpacing(gap)
    for item in items:
        if item is None:
            layout.addStretch()
        else:
            layout.addWidget(item)
    return panel


def track_name(track):
    return " — ".join(v for v in [", ".join(track.get("artists") or []),
                                  track.get("title"), track.get("version")] if v) or "Без названия"


class Window(QWidget):
    def __init__(self, folder=None, settings=None):
        super().__init__()
        self.setObjectName("window")
        self.setWindowTitle("Ya2Spotify")
        self.setWindowIcon(logo())
        self.settings = settings or QSettings("Ya2Spotify", "Desktop")
        self.night = self.settings.value("night", False, type=bool)
        self.default_folder = self.folder = folder or data_directory()
        self.job = self.client = self.progress = None
        self.client_id = ""
        self.closing = False
        self.count = 0
        self.assets = {k: illustration(k) for k in ("both", "yandex", "spotify")}
        screen = self.screen().availableGeometry()
        height = min(690, int(screen.height() * .87), int(screen.width() * .68))
        self.setMinimumSize(min(680, screen.width() - 24), min(480, screen.height() - 64))
        self.resize(height * 4 // 3, height)
        self.move(screen.center() - self.rect().center())
        main = QVBoxLayout(self)
        main.setContentsMargins(0, 0, 0, 0)
        main.setSpacing(0)
        icon = QLabel()
        icon.setPixmap(self.windowIcon().pixmap(32, 32))
        self.theme = button("", self.toggle, "theme")
        self.theme.setFixedSize(40, 40)
        brand = label("Ya2Spotify", "brand", wrap=False)
        brand.setSizePolicy(QSizePolicy.Fixed, QSizePolicy.Fixed)
        header = row(icon, brand, None, self.theme)
        self.setFocusPolicy(Qt.StrongFocus)
        self.setFocus()
        header.layout().setContentsMargins(30, 21, 28, 8)
        main.addWidget(header)
        self.scroll = QScrollArea()
        self.scroll.setWidgetResizable(True)
        self.scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        main.addWidget(self.scroll, 1)
        self.footer = label("", "muted", wrap=False)
        self.footer.setFixedHeight(52)
        main.addWidget(self.footer)
        self.welcome()
        self.restyle()

    def toggle(self):
        self.night = not self.night
        self.settings.setValue("night", self.night)
        self.restyle()

    def restyle(self):
        c = DARK if self.night else LIGHT
        pal = self.palette()
        for role, key in [(QPalette.Window, "bg"), (QPalette.Base, "soft"),
                          (QPalette.Text, "fg"), (QPalette.PlaceholderText, "muted")]:
            pal.setColor(role, QColor(c[key]))
        self.setPalette(pal)
        self.setStyleSheet(style(c))
        self.theme.setIcon(symbol("sun" if self.night else "moon", c["title"]))
        self.theme.setToolTip("Светлая тема" if self.night else "Тёмная тема")
        self.theme.setAccessibleName(self.theme.toolTip())
        self.icons()

    def icons(self):
        c = DARK if self.night else LIGHT
        for b in self.scroll.findChildren(QPushButton):
            if glyph := b.property("glyph"):
                color = {"start": "#cf1f2e", "link": c["accent"], "main": "#ffffff"}.get(
                    b.objectName(), c["fg"])
                b.setIcon(symbol(glyph, color))

    def page(self, step=0):
        self.artwork = None
        self.footer.setText(["История переноса хранится только на этом компьютере",
                             "Шаг 1 из 3    ·    Яндекс Музыка", "Шаг 2 из 3    ·    Spotify",
                             "Шаг 3 из 3    ·    Перенос"][step])
        old = self.scroll.takeWidget()
        if old:
            old.deleteLater()
        host = QWidget()
        host.setObjectName("page")
        box = QVBoxLayout(host)
        box.setContentsMargins(20, 12, 20, 24)
        box.setSpacing(0)
        card = QWidget()
        self.card = card
        card.setFixedWidth(min(586, self.minimumWidth() - 58))
        card.installEventFilter(self)
        self.layout_page = QVBoxLayout(card)
        self.layout_page.setContentsMargins(1, 0, 1, 0)
        self.layout_page.setSpacing(0)
        box.addStretch()
        box.addWidget(card, alignment=Qt.AlignHCenter)
        box.addStretch()
        self.scroll.setWidget(host)
        self.scroll.verticalScrollBar().setValue(0)

    def eventFilter(self, obj, event):
        if event.type() == QEvent.LayoutRequest and obj is getattr(self, "card", None):
            height = obj.layout().totalHeightForWidth(obj.width())
            if height > 0 and height != obj.height():
                obj.setFixedHeight(height)
        return super().eventFilter(obj, event)

    def resizeEvent(self, event):
        super().resizeEvent(event)
        self.fit_art()

    def fit_art(self):
        if self.artwork:
            image, pixmap, size = self.artwork
            height = max(72, size - max(0, 596 - self.height()))
            image.setFixedSize(int(height * pixmap.width() / pixmap.height()), height)

    def put(self, widget, gap=0, center=False):
        if gap:
            self.layout_page.addSpacing(gap)
        self.layout_page.addWidget(widget, alignment=Qt.AlignHCenter if center else Qt.Alignment())
        if isinstance(widget, QPushButton) or widget.findChildren(QPushButton):
            self.icons()
        return widget

    def say(self, text, role="body", gap=12):
        return self.put(label(text, role), gap)

    def art(self, kind, height=126):
        image = QLabel()
        image.setPixmap(self.assets[kind])
        image.setScaledContents(True)
        self.artwork = image, self.assets[kind], height
        self.fit_art()
        self.put(image, center=True)

    def action(self, text, slot, gap=26, role="main", icon=None):
        return self.put(button(text, slot, role, icon), gap, True)

    def welcome(self):
        self.page()
        self.art("both", 190)
        self.say("Добро пожаловать!", "hero", 8)
        self.say("Перенесите любимые треки из Яндекс Музыки\nв Spotify за несколько шагов.", gap=11)
        start = self.action("  Начать\u2002", self.yandex, 32, "start", "next")
        start.setLayoutDirection(Qt.RightToLeft)
        shadow = QGraphicsDropShadowEffect(start)
        shadow.setOffset(0, 5)
        shadow.setBlurRadius(25)
        shadow.setColor(QColor(24, 16, 29, 34))
        start.setGraphicsEffect(shadow)
        self.layout_page.addSpacing(20)

    def yandex(self):
        self.page(1)
        self.art("yandex")
        self.say("Подключите Яндекс Музыку", "title", 4)
        self.say("Код появится прямо здесь. Браузер откроется сам.\nВведите код на странице Яндекса и подтвердите вход.")
        self.say("Мы получим список любимых треков. Аудиофайлы останутся в Яндексе.", "muted", 14)
        self.action("Получить код", self.start_export)
        if (self.folder / "yandex.json").exists():
            self.action("Использовать сохранённый список", self.use_export, 10, "link")
        self.put(row(None, button("Назад", self.welcome, icon="back"),
                     button("Открыть выгрузку…", self.browse), None), 8)

    def browse(self):
        path, _ = QFileDialog.getOpenFileName(self, "Выберите yandex.json", "", "Выгрузка (yandex.json)")
        if path:
            self.use_export(Path(path).parent)

    def use_export(self, folder=None):
        folder = folder or self.folder
        try:
            tracks = load(folder / "yandex.json")
            if not isinstance(tracks, list) or not tracks or not all(
                isinstance(t, dict) and {"yandex_id", "title", "artists"} <= t.keys() for t in tracks
            ):
                raise ValueError()
        except (ValueError, OSError, RuntimeError):
            QMessageBox.warning(self, "Выгрузка", "Не удалось прочитать список. Выберите yandex.json из Ya2Spotify.")
            return
        self.folder, self.count = folder, len(tracks)
        self.exported()

    def start_export(self):
        self.folder = self.default_folder
        self.waiting(1, "Получаем код Яндекса")
        self.launch("export")

    def exported(self):
        self.page(1)
        self.art("yandex")
        self.say("Список готов", "title", 2)
        self.say(f"Треков из Яндекс Музыки — {self.count:,}".replace(",", " "))
        self.say("Кэш и отчёты сохранятся рядом с выгрузкой.", "muted", 14)
        self.say(str(self.folder), "muted", 4)
        self.action("Открыть папку", self.open_folder, 2, "link", "external")
        self.action("Далее", self.spotify)
        self.action("Назад", self.yandex, 8, "text", "back")

    def instruction(self, number, text):
        index = label(str(number), "index", wrap=False)
        index.setFixedSize(28, 28)
        paragraph = label(text)
        paragraph.setAlignment(Qt.AlignLeft | Qt.AlignVCenter)
        self.put(row(index, paragraph, gap=14), 14)

    def copy_field(self, value, code=False):
        field = label(value, "code" if code else "", wrap=False)
        field.setTextInteractionFlags(Qt.TextSelectableByMouse | Qt.TextSelectableByKeyboard)
        if not code:
            field.setStyleSheet('font-family:"IBM Plex Mono", Consolas; font-size:15px')
        def copy():
            QApplication.clipboard().setText(value)
            btn.setText("Скопировано")
            QTimer.singleShot(1700, btn, lambda: btn.setText("Копировать"))
        btn = button("Копировать", copy, "link", "copy")
        self.put(row(None, field, btn, None), 12)

    def spotify(self):
        self.page(2)
        self.say("Настройте Spotify", "title", 0)
        self.action("Открыть Spotify for Developers", lambda: self.open_url(DASHBOARD), 6, "link", "external")
        self.instruction(1, "Войдите с аккаунтом Spotify Premium. Откройте Personal → Dashboard. Если приложение уже есть, перейдите к шагу 3.")
        self.instruction(2, "Нажмите Create app. Укажите название и описание, выберите Web API. Добавьте этот адрес в Redirect URIs, примите условия и нажмите Save.")
        self.copy_field(REDIRECT_URI)
        self.instruction(3, "Проверьте адрес в настройках приложения и скопируйте Client ID. Client Secret не нужен.")
        self.edit = QLineEdit(self.client_id)
        self.edit.setAccessibleName("Spotify Client ID")
        self.edit.setPlaceholderText("Вставьте Client ID")
        self.edit.returnPressed.connect(self.login)
        self.put(self.edit, 14)
        self.validation = self.say("", "alert", 4)
        self.validation.hide()
        self.action("Войти в Spotify", self.login, 15)
        self.action("Назад", self.exported, 6, "text", "back")

    def login(self):
        if self.job:
            return
        self.client_id = self.edit.text().strip()
        if not re.fullmatch(r"[a-zA-Z0-9]{32}", self.client_id):
            self.validation.setText("Проверьте Client ID. В нём должно быть 32 латинские буквы и цифры.")
            self.validation.show()
            self.edit.setFocus()
            return
        self.waiting(2, "Подтвердите вход в Spotify", "В браузере разрешите доступ к любимым трекам.\nПосле входа вернитесь в это окно.")
        self.launch("login", self.client_id)

    def confirm(self):
        self.page(3)
        self.art("spotify")
        self.say("Всё готово к переносу", "title", 2)
        self.say(f"Аккаунт Spotify — {self.client.display_name}", "strong")
        self.say(f"Треков в списке — {self.count}. Добавим недостающие в «Любимые треки». Уже сохранённые пропустим.")
        self.say("Разница в длительности меньше 2 секунд. Возможны ремиксы и другие версии. Приоритет у Explicit.", "muted")
        self.action("Начать перенос", self.transfer)
        self.action("Сменить аккаунт", self.spotify, 8, "text", "back")

    def open_url(self, url):
        if not QDesktopServices.openUrl(QUrl(url)):
            QMessageBox.warning(self, "Браузер", "Не удалось открыть ссылку. Проверьте браузер по умолчанию.")

    def open_folder(self):
        QDesktopServices.openUrl(QUrl.fromLocalFile(str(self.folder)))

    def bar(self):
        self.meter = QProgressBar()
        self.meter.setRange(0, 0)
        self.meter.setTextVisible(False)
        self.meter.setFixedHeight(10)
        self.put(self.meter, 24)
        self.numbers = self.say("", "muted", 10)

    def stop_button(self, text="Отменить"):
        self.stop_btn = self.action(text, self.stop_job, 20, "secondary")

    def waiting(self, step, title, description=""):
        self.page(step)
        self.art("yandex" if step == 1 else "spotify")
        self.say(title, "title", 4)
        if description:
            self.say(description)
        self.bar()
        self.stop_button()

    def transfer(self):
        self.progress = None
        self.page(3)
        self.art("both", 135)
        self.say("Переносим треки", "title", 0)
        self.current = self.say("Проверяем сохранённые данные…")
        self.bar()
        self.stop_button("Приостановить")
        self.launch("sync", self.client)

    def show_progress(self, state):
        self.current.setText(f"№ {state.position}   ·   {track_name(state.track)}")
        self.meter.setRange(0, state.total)
        self.meter.setValue(state.completed)
        self.numbers.setText(f"Готово {state.completed} из {state.total}     ·     Осталось {state.total - state.completed}"
                             f"     ·     Добавлено за запуск {state.added}")

    def launch(self, mode, payload=None):
        self.job = Job(mode, self.folder, payload)
        self.job.event.connect(self.on_event)
        self.job.finished.connect(self.finished)
        self.job.start()

    def on_event(self, kind, data):
        if self.job is None or (kind != "sync" and (self.closing or self.job.stop.is_set())):
            return
        if kind == "sync":
            self.progress = data
            self.show_progress(data)
        elif kind == "export":
            done, total = data
            self.meter.setRange(0, total)
            self.meter.setValue(done)
            self.numbers.setText(f"Получено {done} из {total}     ·     Осталось {total - done}")
        elif kind == "reading":
            self.waiting(1, "Получаем любимые треки")
        elif kind == "code":
            code, url = data
            self.page(1)
            self.art("yandex")
            self.say("Введите код в браузере", "title", 2)
            self.say("На странице Яндекса введите этот код и подтвердите вход. Возвращайтесь сюда после подтверждения.")
            self.copy_field(code, True)
            self.action("Открыть страницу Яндекса", lambda: self.open_url(url), 16, "link", "external")
            self.stop_button()
            self.open_url(url)
        elif kind == "browser":
            self.action("Открыть страницу входа", lambda: self.open_url(data), 10, "link", "external")
            self.open_url(data)

    def stop_job(self):
        if self.job:
            self.job.stop.set()
            self.stop_btn.setText("Останавливаем…")
            self.stop_btn.setEnabled(False)

    def finished(self):
        job, self.job = self.job, None
        job.deleteLater()
        if self.closing:
            self.close()
            return
        if job.mode == "sync":
            if job.error or job.paused:
                self.stopped(job.error)
            else:
                self.summary(job.result)
        elif job.paused:
            (self.yandex if job.mode == "export" else self.spotify)()
        elif job.error:
            first = job.mode == "export"
            self.page(1 if first else 2)
            self.say("Не удалось получить список" if first else "Не удалось войти в Spotify", "title", 0)
            self.say(job.error)
            self.action("Попробовать снова", self.start_export if first else self.login_again)
            self.action("Назад", self.yandex if first else self.spotify, 8, "text", "back")
        elif job.mode == "export":
            self.count = job.result
            self.exported()
        else:
            self.client = job.result
            self.confirm()

    def login_again(self):
        self.spotify()
        self.login()

    def stopped(self, error):
        self.page(3)
        self.say("Перенос приостановлен", "title", 0)
        if self.progress:
            self.current = self.say("")
            self.bar()
            self.show_progress(self.progress)
            if self.progress.pending:
                self.say(f"Из оставшихся треков ждут подтверждения записи в Spotify — {self.progress.pending}.", "muted")
        if error:
            self.say(error, "alert", 20)
        self.say("При продолжении используем кэш и пропустим уже добавленные треки.", "muted", 16)
        self.action("Продолжить", self.transfer)
        self.put(row(None, button("К настройкам Spotify", self.spotify, icon="back"),
                     button("Открыть папку", self.open_folder, "link", "external"), None), 10)

    def summary(self, result):
        self.page(3)
        stats = result["stats"]
        counts = stats["statuses"]
        saved = counts.get("saved", 0)
        duplicates = counts.get("duplicate", 0)
        skipped = sum(counts.get(k, 0) for k in ("review", "not_found", "unavailable"))
        self.art("both", 145)
        self.say("Перенос завершён", "title", 0)
        self.say(f"Добавлено за этот запуск — {stats['added']}")
        self.say(f"Уже в Spotify — {saved - stats['added']}     ·     Повторы — {duplicates}     ·     Пропущено — {skipped}", "muted")
        if skipped:
            self.action("Посмотреть пропуски", lambda: self.skips(result))
        self.action("Открыть папку с отчётами", self.open_folder, 12, "link", "external")
        self.action("Готово", self.welcome, 8, "text" if skipped else "main")

    def skips(self, result):
        try:
            report = load(self.folder / "not_added.json")
        except (OSError, ValueError, RuntimeError):
            QMessageBox.warning(self, "Отчёт", "Не удалось открыть not_added.json.")
            return
        self.page(3)
        self.say(f"Пропущенные треки · {report['count']}", "title", 0)
        listing = QListWidget()
        listing.setAccessibleName("Пропущенные треки")
        listing.setFixedHeight(min(345, self.height() - 255))
        for item in report["items"]:
            reason = REASONS.get(item["reason"], "Нужна проверка")
            if item["delta_ms"] is not None:
                reason += f"  ·  {item['delta_ms']/1000:+.3f} с"
            name = track_name(item["source"])
            entry = QListWidgetItem(f"{name}\n{reason}")
            entry.setToolTip(html.escape(name))
            listing.addItem(entry)
        self.put(listing, 20)
        self.put(row(None, button("Назад", lambda: self.summary(result), icon="back"),
                     button("Открыть папку", self.open_folder, "link", "external"), None), 18)

    def closeEvent(self, event):
        if self.job:
            self.closing = True
            self.stop_job()
            event.ignore()
        else:
            event.accept()


def application(args):
    app = QApplication(args)
    app.setStyle("Fusion")
    for path in (Path(__file__).parent / "fonts").glob("*.ttf"):
        QFontDatabase.addApplicationFont(str(path))
    app.setFont(QFont("IBM Plex Sans", 11))
    return app


def run_window(app, folder, *, check=False):
    folder.mkdir(parents=True, exist_ok=True)
    lock = QLockFile(str(folder / "desktop.lock"))
    lock.setStaleLockTime(0)
    if not lock.tryLock(0):
        if not check:
            QMessageBox.warning(None, "Ya2Spotify", "Приложение уже открыто или папка данных недоступна.")
        return 1
    try:
        window = Window(folder)
        window.show()
        if check:
            app.processEvents()
            if window.grab().isNull() or any(
                name not in QFontDatabase.families()
                for name in ("IBM Plex Sans", "IBM Plex Mono", "Bricolage Grotesque")
            ):
                return 1
            QTimer.singleShot(0, app.quit)
        return app.exec()
    finally:
        lock.unlock()


def main():
    if sys.argv[1:] == ["--check"]:
        app = application([sys.argv[0], "-platform", "offscreen"])
        with TemporaryDirectory() as folder:
            return run_window(app, Path(folder), check=True)
    return run_window(application(sys.argv), data_directory())


if __name__ == "__main__":
    sys.exit(main())
