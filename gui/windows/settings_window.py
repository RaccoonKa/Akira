import os
import sys
import re
import time
import html
import math
import shutil
import wave
from PyQt6.QtWidgets import (
    QFrame, QVBoxLayout, QHBoxLayout, QLabel,
    QPushButton, QScrollArea, QWidget, QComboBox, QDialog,
    QSlider, QProgressBar, QLineEdit, QTextEdit, QSizePolicy, QLayout
)
from PyQt6.QtCore import (
    Qt, QTimer, QRect, QRectF, QPoint, QPointF, pyqtSignal,
    QVariantAnimation, QEasingCurve, QUrl, QSize, QByteArray, QEvent,
)
from PyQt6.QtGui import (
    QPainter, QPen, QColor, QLinearGradient, QBrush, QPainterPath,
    QFont, QFontMetrics, QFontDatabase, QGuiApplication, QIcon, QPixmap, QCursor,
    QDesktopServices,
)
from PyQt6.QtSvg import QSvgRenderer
from PyQt6.QtMultimedia import QSoundEffect
from core.logger import get_logger
from core.utils.config import (
    MAX_USER_NAME_LENGTH,
    get_api_key,
    get_resource_path,
    get_user_data_path,
    load_config,
    sanitize_user_name,
    save_config,
)

logger = get_logger("settings_window")
from core.utils.updater import CURRENT_VERSION, DownloaderThread, apply_update_and_restart
from gui.dialogs.voice_enrollment_dialog import VoiceEnrollmentDialog
from core.nlp.speaker_verifier import SpeakerVerifier
from gui.dialogs.yandex_auth_dialog import YandexAuthDialog
from gui.dialogs.yandex_iot_auth_dialog import YandexIotAuthDialog
from gui.dialogs.spotify_auth_dialog import SpotifyAuthDialog
from gui.dialogs.gigachat_auth_dialog import GigaChatAuthDialog
from gui.dialogs.routerai_auth_dialog import RouterAiAuthDialog
from services.spotify.spotify_manager import SpotifyManager
from gui.dialogs.mode_config_dialog import ModeConfigDialog
from gui.dialogs.face_manager_dialog import FaceManagerDialog
from gui.ui_helpers import MONO_CSS_FAMILY, open_file_dialog
from gui.controllers.focus_animator import FocusSnapshotMixin, is_offscreen_platform


def is_valid_wav(path: str) -> bool:
    if not path or not os.path.isfile(path) or os.path.getsize(path) < 44:
        return False
    try:
        with wave.open(path, "rb") as w:
            channels = w.getnchannels()
            sample_width = w.getsampwidth()
            framerate = w.getframerate()
            frames = w.getnframes()
            if channels <= 0 or sample_width <= 0 or framerate <= 0 or frames <= 0:
                return False
            data = w.readframes(min(frames, 1024))
            if not data:
                return False
            return True
    except Exception as e:
        logger.debug("WAV validation failed (%s): %s", path, e)
        return False


def convert_audio_to_wav(src_path: str, dst_path: str) -> bool:
    if not src_path or not os.path.isfile(src_path) or os.path.getsize(src_path) < 100:
        return False

    if src_path.lower().endswith(".wav") and is_valid_wav(src_path):
        try:
            shutil.copy(src_path, dst_path)
            if is_valid_wav(dst_path):
                return True
        except Exception as e:
            logger.debug("WAV direct copy failed (%s): %s", src_path, e)

    try:
        import soundfile as sf
        data, sr = sf.read(src_path)
        if len(data) > 0 and sr > 0:
            sf.write(dst_path, data, sr, format="WAV")
            if is_valid_wav(dst_path):
                return True
    except Exception as e:
        logger.debug("soundfile WAV conversion failed (%s): %s", src_path, e)

    try:
        from pydub import AudioSegment
        sound = AudioSegment.from_file(src_path)
        if len(sound) > 0:
            sound.export(dst_path, format="wav")
            if is_valid_wav(dst_path):
                return True
    except Exception as e:
        logger.debug("pydub WAV conversion failed (%s): %s", src_path, e)

    try:
        import torchaudio
        waveform, sr = torchaudio.load(src_path)
        if waveform.numel() > 0 and sr > 0:
            torchaudio.save(dst_path, waveform, sr)
            if is_valid_wav(dst_path):
                return True
    except Exception as e:
        logger.debug("torchaudio WAV conversion failed (%s): %s", src_path, e)

    try:
        import subprocess
        res = subprocess.run(
            ["ffmpeg", "-y", "-i", src_path, dst_path],
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL
        )
        if res.returncode == 0 and is_valid_wav(dst_path):
            return True
    except Exception as e:
        logger.debug("ffmpeg WAV conversion failed (%s): %s", src_path, e)

    if os.path.exists(dst_path):
        try:
            os.remove(dst_path)
        except Exception as e:
            logger.debug("Temp invalid WAV removal skipped (%s): %s", dst_path, e)

    return False


SPEECH_HINTS = {
    "autostart": "Включив автозапуск, я буду просыпаться одновременно с твоим компьютером. Тебе даже не придётся искать мою иконку — я сразу буду тут, готова помогать.",
    "chattiness_mode": "Управляет частотой моих фоновых инициативных сообщений: Тихоня (1–2 в день), Баланс (3–5 в день) или Болтушка (5–7 в день + живые спонтанные комментарии вслух). Срочные уведомления приходят всегда 24/7.",
    "theme": "Выбирай комфортное оформление интерфейса: тёплая тёмная ночь или светлый шёлковый фарфор.",
    "framerate": "Выбирай частоту кадров, сбалансированный режим на шестьдесят кадров подходит для слабого компьютера, а ультра-режим на сто двадцать кадров делает частицы и анимации идеально мягкими.",
    "voice_volume": "Ползунок регулирует громкость моей речи относительно системного звука!",
    "cinema_voice_control": "Пока открыт фильм в кинотеатре, ты можешь управлять плеером голосом без моего имени — просто скажи «пауза», «дальше», «тише», «назад», «пропусти заставку» или «смени озвучку». Я всё сделаю тихо, чтобы не перебивать кино.",
    "alarm_sound": "Здесь ты можешь выбрать одну из трёх моих мелодий для будильника или загрузить свой собственный трек с компьютера. Кнопкой рядом можно сразу послушать, как он звучит!",
    "user_gender": "Выбери свой пол, чтобы я правильно обращалась к тебе и никогда не путала окончания слов!",
    "city": "Укажи свой город, чтобы я могла точно сообщать текущую погоду и прогноз без лишних уточнений.",
    "vpn_service": "Выбери, какую виртуальную сеть ты используешь. Я смогу автоматически запускать и переключать её по голосовой команде.",
    "telegram_pair": "Включив эту функцию, я смогу дистанционно управлять твоим компьютером или просто общаться с тобой прямо в телеграме. Смогу управлять твоей камерой, питанием, статусом компьютера.",
    "telegram_cloud": "Если этот тумблер включён, я смогу отвечать тебе в Telegram даже когда компьютер выключен — через облачный контур хаба с твоим ключом RouterAI!",
    "voice_id": "Здесь ты можешь записать слепок своего голоса, чтобы я откликалась только на тебя и не реагировала на чужие голоса, стримы или телевизор. А после верификации создателя сюда можно добавить и профили друзей!",
    "face_recognition": "Если включишь эту функцию, я буду узнавать тебя в лицо. Смогу радостно здороваться при твоем возвращении и защищать систему от чужих глаз.",
    "eye_tracking": "С этой функцией, я смогу следить за твоими глазками. Если замечу, что часто моргаешь или долго сидишь с закрытыми глазами — я заботливо предложу отдохнуть!",
    "gestures": "С жестами я смогу понимать тебя без слов. Покажешь кулак — заблокирую твой компьютер, чтобы никто не получил к нему доступ кроме тебя. Покажешь ладонь — поставлю музыку на паузу. Почти магия!",
    "live_vision": "Живое зрение позволяет мне по твоему вопросу посмотреть в камеру, узнать предмет у тебя в руках или прочитать текст.",
    "live_vision_ambient": "Позволяет мне непрерывно следить за изменением обстановки!",
    "music_service": "Выбери, где мне включать музыку! Если переключатель включен — я буду ставить треки и запускать твою волну рекомендаций в Спотике, а если выключен — в Яндексе.",
    "routerai": "Подключив RouterAI, ты откроешь для меня продвинутые нейросети в Студии: быстрый DeepSeek, умный Gemini Neon и мощный Gemini Carbon! Вход займёт пару секунд через Яндекс или ВК, а ключ подтянется сам.",
    "ide_bridge": "Это мой локальный мост для VS Code и Antigravity! Благодаря нему я смогу сама писать код, править файлы и подписывать коммиты своим именем.",
    "gigachat": "Подключив GigaChat, ты дашь мне возможность болтать с тобой обо всём на свете, шутить и отвечать на любые вопросы.",
    "yandex": "Доверь мне свой плейлист! Я смогу запускать твою волну, включать треки под настроение и ставить лайки.",
    "yandex_iot": "Подключив Умный дом, я смогу управлять твоим освещением, розетками и сценариями Дома с Алисой.",
    "spotify": "С этой кнопкой я смогу подключиться к твоему Спотифаю, включать любимые треки и запускать рекомендации!"
}

API_GUIDES = {
    "telegram_pair": {
        "title": "Привязка Telegram-бота",
        "text": "1. Нажми кнопку 'QR-КОД' в настройках системы.\n"
                "2. Отсканируй появившийся QR-код камерой телефона или нажми 'Открыть в Telegram'.\n"
                "3. В открывшемся диалоге нажми кнопку 'Старт' (Start).\n"
                "4. Акира автоматически сохранит профиль и привяжет удалённый пульт управления к твоему аккаунту!"
    },
    "routerai": {
        "title": "Подключение RouterAI (Продвинутые модели)",
        "text": "1. Нажми кнопку 'ПОДКЛЮЧИТЬ' в карточке RouterAI.\n"
                "2. В окне нажми 'Войти через Яндекс / VK (в 1 клик)' — откроется страница авторизации RouterAI.\n"
                "3. Войди через Яндекс ID, VK ID или почту и при необходимости пополни баланс (от 100 ₽ через СБП или карту РФ).\n"
                "4. Нажми 'Разрешить / Выдать ключ' — Акира сама получит API-ключ и активирует слоты Kasumi, Ginga и Uchū в Студии!"
    },
    "ide_bridge": {
        "title": "Подключение IDE Bridge (VS Code / Antigravity)",
        "text": "1. Убедись, что подключён RouterAI (ключ берётся автоматически из настроек Акиры).\n"
                "2. Нажми 'КОПИРОВАТЬ' в карточке IDE Bridge (по умолчанию http://127.0.0.1:11435/v1).\n"
                "3. В расширении IDE (Cline, Roo Code, Continue или Antigravity) выбери провайдера 'OpenAI Compatible'.\n"
                "4. Вставь скопированный Base URL, в поле API Key впиши любую строку (например, akira).\n"
                "5. Выбери модель в списке агента: akira-auto (умный роутер), akira-ginga (код), akira-kasumi или akira-uchuu.\n"
                "6. Все создаваемые Акирой Git-коммиты автоматически подписываются от лица Akira (@akira-mira) без изменения твоего глобального git config."
    },
    "gigachat": {
        "title": "Подключение GigaChat API",
        "text": "1. Нажми 'НАСТРОИТЬ' и перейди на портал developers.sber.ru по кнопке.\n"
                "2. Войди через Сбер ID и создай проект с типом GigaChat API (тариф Freemium).\n"
                "3. В карточке проекта сгенерируй Client Secret.\n"
                "4. Скопируй строку 'Авторизационные данные' (Base64) и нажми 'Вставить' в окне Акиры."
    },
    "yandex": {
        "title": "Привязка Яндекс Музыки",
        "text": "1. Нажми кнопку 'АВТОРИЗОВАТЬ'.\n"
                "2. В появившемся окне отобразится одноразовый код, а в браузере откроется страница входа.\n"
                "3. Введи код на сайте и нажми 'Разрешить'.\n"
                "4. Акира сохранит токен и сразу сможет воспроизводить треки и Мою волну."
    },
    "yandex_iot": {
        "title": "Подключение Дома с Алисой",
        "text": "1. Перейди на oauth.yandex.ru/client/new\n"
                "2. Укажи название (например, Akira Smart Home), выбери платформу 'Веб-сервисы' и добавь Redirect URI: http://localhost:8585/callback\n"
                "3. В правах доступа отметь 'Умный дом' (iot:view и iot:control).\n"
                "4. Скопируй полученный Client ID в окно подключения Акиры и нажми 'Войти через браузер'.\n"
                "5. На открывшейся странице нажми 'Разрешить' — Акира сама получит токен и сможет управлять светом и приборами."
    },
    "spotify": {
        "title": "Подключение Spotify",
        "text": "1. Перейди на developer.spotify.com/dashboard и авторизуйся.\n"
                "2. Нажми 'Create App', укажи название (например, Akira Music).\n"
                "3. В настройках приложения (Settings) найди раздел Redirect URIs и добавь адрес: http://127.0.0.1:8888/callback\n"
                "4. Скопируй Client ID, вставь его в окно авторизации и нажми 'Войти через браузер'.\n"
                "5. В браузере нажми 'Agree' — Акира подключится к твоему Спотифаю без секретных ключей."
    }
}

SVG_CHEVRON_DOWN = """<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 24 24" fill="none" stroke="{color}" stroke-width="2.5" stroke-linecap="round" stroke-linejoin="round">
<polyline points="6 9 12 15 18 9"/>
</svg>"""

SVG_CHEVRON_RIGHT = """<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 24 24" fill="none" stroke="{color}" stroke-width="2.5" stroke-linecap="round" stroke-linejoin="round">
<polyline points="9 18 15 12 9 6"/>
</svg>"""


def render_svg_icon(svg_xml: str, color: str, size: int = 14) -> QIcon:
    xml = svg_xml.replace("{color}", color)
    renderer = QSvgRenderer(QByteArray(xml.encode("utf-8")))
    scale = 2
    pixmap = QPixmap(size * scale, size * scale)
    pixmap.fill(Qt.GlobalColor.transparent)
    painter = QPainter(pixmap)
    painter.setRenderHint(QPainter.RenderHint.Antialiasing)
    renderer.render(painter)
    painter.end()
    pixmap.setDevicePixelRatio(scale)
    return QIcon(pixmap)


class PortraitWrappedLabel(QLabel):
    def __init__(self, text: str = "", parent=None, extra_bottom: int = 8):
        super().__init__(text, parent)
        self._extra_bottom = extra_bottom
        self.setWordWrap(True)
        self.setMinimumWidth(0)
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Minimum)

    def hasHeightForWidth(self) -> bool:
        return True

    def setText(self, text: str):
        super().setText(text)
        self.updateGeometry()

    def heightForWidth(self, w: int) -> int:
        m = self.contentsMargins()
        eff_w = max(80, int(w) - m.left() - m.right() - 8)
        fm = QFontMetrics(self.font())
        rect = fm.boundingRect(
            QRect(0, 0, eff_w, 100000),
            int(
                Qt.TextFlag.TextWordWrap
                | Qt.TextFlag.TextWrapAnywhere
                | Qt.AlignmentFlag.AlignLeft
                | Qt.AlignmentFlag.AlignTop
            ),
            self.text() or " ",
        )
        super_h = super().heightForWidth(int(w))
        fm_h = max(fm.lineSpacing(), rect.height()) + m.top() + m.bottom() + self._extra_bottom + 6
        return max(fm_h, int(super_h) + self._extra_bottom)

    def sizeHint(self) -> QSize:
        w = self.width() if self.width() > 60 else 220
        return QSize(w, self.heightForWidth(w))

    def minimumSizeHint(self) -> QSize:
        fm = QFontMetrics(self.font())
        return QSize(0, fm.lineSpacing() + self._extra_bottom + 4)


class BentoCard(QFrame):
    def __init__(self, title_text: str, font_family: str, parent=None, expanded: bool = False):
        super().__init__(parent)
        self.setObjectName("BentoCard")
        self.font_family = font_family
        self.is_expanded = expanded
        self.current_theme = "dark"
        self.target_height = 0
        self.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)

        self.card_layout = QVBoxLayout(self)
        self.card_layout.setContentsMargins(10, 8, 10, 8)
        self.card_layout.setSpacing(0)
        self.card_layout.setAlignment(Qt.AlignmentFlag.AlignTop)

        if title_text:
            self.header_widget = QWidget(self)
            self.header_widget.setFixedHeight(24)
            self.header_widget.setCursor(Qt.CursorShape.PointingHandCursor)
            self.header_widget.setFocusPolicy(Qt.FocusPolicy.NoFocus)
            h_layout = QHBoxLayout(self.header_widget)
            h_layout.setContentsMargins(0, 0, 0, 0)
            h_layout.setSpacing(6)

            self.header_lbl = QLabel(title_text, self.header_widget)
            self.header_lbl.setObjectName("BentoSectionTitle")
            self.header_lbl.setFont(QFont(self.font_family, 9))
            self.header_lbl.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents, True)
            h_layout.addWidget(self.header_lbl)
            h_layout.addStretch()

            self.arrow_btn = QPushButton(self.header_widget)
            self.arrow_btn.setFixedSize(20, 20)
            self.arrow_btn.setCursor(Qt.CursorShape.PointingHandCursor)
            self.arrow_btn.setFocusPolicy(Qt.FocusPolicy.NoFocus)
            self.arrow_btn.setStyleSheet("background: transparent; border: none; padding: 0px;")
            self.arrow_btn.clicked.connect(self.toggle_expanded)
            h_layout.addWidget(self.arrow_btn)

            self.card_layout.addWidget(self.header_widget)
            self.header_widget.mousePressEvent = self._on_header_clicked

        self.content_viewport = QWidget(self)
        self.content_viewport.setObjectName("BentoContentViewport")
        self.content_viewport.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)

        self.content_widget = QWidget(self.content_viewport)
        self.content_widget.setObjectName("BentoContentWidget")
        self.content_widget.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Preferred)
        self.content_widget.installEventFilter(self)
        self._is_measuring = False
        self._sync_timer = QTimer(self)
        self._sync_timer.setSingleShot(True)
        self._sync_timer.setInterval(0)
        self._sync_timer.timeout.connect(self._sync_target_height)
        self.content_layout = QVBoxLayout(self.content_widget)
        self.content_layout.setContentsMargins(0, 4, 0, 0)
        self.content_layout.setSpacing(6)
        self.content_layout.setAlignment(Qt.AlignmentFlag.AlignTop)

        self.card_layout.addWidget(self.content_viewport)

        self.anim = QVariantAnimation(self)
        self.anim.setDuration(380)
        self.anim.setEasingCurve(QEasingCurve.Type.InOutQuad)
        self.anim.valueChanged.connect(self._on_anim_step)
        self.anim.finished.connect(self._on_anim_finished)

        if not self.is_expanded:
            self.content_viewport.setFixedHeight(0)
            self.content_viewport.setVisible(False)
            self.setFixedHeight(self._collapsed_height())
        else:
            self.content_viewport.setVisible(True)
            self._sync_target_height()
            self._schedule_sync()

        self.update_arrow()

    def _collapsed_height(self) -> int:
        margins = self.card_layout.contentsMargins()
        hdr_h = self.header_widget.height() if hasattr(self, "header_widget") else 0
        return margins.top() + margins.bottom() + hdr_h

    def _schedule_sync(self):
        if hasattr(self, "_sync_timer") and not self._sync_timer.isActive():
            self._sync_timer.start()

    def _on_header_clicked(self, event):
        if event.button() == Qt.MouseButton.LeftButton:
            self.toggle_expanded()
            event.accept()

    def toggle_expanded(self):
        self.set_expanded(not self.is_expanded)

    def _viewport_width_hint(self) -> int:
        if self.width() > 140:
            return self.width() - 24
        vp_w = self.content_viewport.width() if hasattr(self, "content_viewport") else 0
        if self.content_viewport.isVisible() and vp_w > 140:
            return vp_w
        parent_w = self.parentWidget().width() if self.parentWidget() is not None else 0
        if parent_w > 160:
            return parent_w - 32
        return 280

    def _measure_content_height(self, width_hint: int) -> int:
        w = max(180, int(width_hint))
        self._is_measuring = True
        try:
            for ch in self.content_widget.findChildren(QWidget):
                ch.ensurePolished()
            self.content_widget.ensurePolished()
            self.content_widget.setMinimumWidth(w)
            self.content_widget.setMaximumWidth(w)
            self.content_widget.setMinimumHeight(0)
            self.content_widget.setMaximumHeight(16777215)
            self.content_widget.resize(w, 16000)
            for lay in reversed(self.content_widget.findChildren(QLayout)):
                lay.activate()
            self.content_layout.activate()
            max_b = 0
            for i in range(self.content_layout.count()):
                it = self.content_layout.itemAt(i)
                if it is None:
                    continue
                wg = it.widget()
                if wg is not None and wg.isHidden():
                    continue
                max_b = max(max_b, it.geometry().bottom() + 1)
            bottom_m = self.content_layout.contentsMargins().bottom()
            if max_b > 0:
                h_final = int(max_b + bottom_m + 6)
            else:
                h_final = max(0, int(self.content_layout.sizeHint().height() or 0))
            self.content_widget.setFixedHeight(max(1, h_final))
            self.content_widget.setGeometry(0, 0, w, max(1, h_final))
            self.content_layout.activate()
            return h_final
        finally:
            self._is_measuring = False

    def _apply_height(self, vp_height: int):
        h = max(0, int(vp_height))
        self.content_viewport.setFixedHeight(h)
        self.setFixedHeight(self._collapsed_height() + h)
        p = self.parentWidget()
        if p is not None and p.layout() is not None:
            p.layout().activate()

    def _sync_target_height(self):
        if not self.is_expanded or self.anim.state() == QVariantAnimation.State.Running:
            return
        vp_w = self._viewport_width_hint()
        h = self._measure_content_height(vp_w)
        if h > 0:
            total_h = self._collapsed_height() + h
            if self.content_viewport.height() != h or self.target_height != h or self.height() != total_h:
                self.target_height = h
                self._apply_height(h)

    def eventFilter(self, obj, event):
        if (
            not self._is_measuring
            and obj is getattr(self, "content_widget", None)
            and event.type() == QEvent.Type.LayoutRequest
        ):
            if self.is_expanded and self.anim.state() != QVariantAnimation.State.Running:
                self._schedule_sync()
        return super().eventFilter(obj, event)

    def resizeEvent(self, event):
        super().resizeEvent(event)
        if self.is_expanded and self.anim.state() != QVariantAnimation.State.Running:
            vp_w = self._viewport_width_hint()
            if self.content_widget.width() != vp_w or self.height() != (self._collapsed_height() + self.content_viewport.height()):
                self._schedule_sync()

    def set_expanded(self, state: bool):
        if self.is_expanded == state and self.content_viewport.isVisible() == state:
            return

        self.is_expanded = state
        self.update_arrow()
        self.anim.stop()

        vp_w = self._viewport_width_hint()
        if state:
            self.content_viewport.setFixedHeight(0)
            self.content_viewport.setVisible(True)
            self.content_widget.setVisible(True)
            target_h = self._measure_content_height(vp_w)
            if target_h <= 0:
                target_h = 240
            self.target_height = target_h
            self.anim.setDuration(380)
            self.anim.setStartValue(0.0)
            self.anim.setEndValue(float(target_h))
            self.anim.start()
        else:
            current_h = self.content_viewport.height()
            if current_h <= 0:
                current_h = self.target_height or self._measure_content_height(vp_w)
            self.target_height = current_h
            self.anim.setDuration(320)
            self.anim.setStartValue(float(current_h))
            self.anim.setEndValue(0.0)
            self.anim.start()

    def _on_anim_step(self, val):
        self._apply_height(int(round(float(val))))

    def _on_anim_finished(self):
        if self.is_expanded:
            vp_w = self._viewport_width_hint()
            final_h = self._measure_content_height(vp_w)
            self.target_height = final_h
            self._apply_height(final_h)
        else:
            self.content_viewport.setFixedHeight(0)
            self.content_viewport.setVisible(False)
            self.setFixedHeight(self._collapsed_height())
            p = self.parentWidget()
            if p is not None and p.layout() is not None:
                p.layout().activate()

    def set_theme(self, theme: str):
        self.current_theme = theme
        self.update_arrow()

    def update_arrow(self):
        if hasattr(self, 'arrow_btn'):
            color = "#111318" if self.current_theme == "light" else "#ded7c4"
            svg = SVG_CHEVRON_DOWN if self.is_expanded else SVG_CHEVRON_RIGHT
            self.arrow_btn.setIcon(render_svg_icon(svg, color, 14))
            self.arrow_btn.setIconSize(QSize(14, 14))

    def add_widget(self, widget):
        widget.setParent(self.content_widget)
        self.content_layout.addWidget(widget)
        if self.is_expanded and self.anim.state() != QVariantAnimation.State.Running:
            self._schedule_sync()

    def add_layout(self, layout):
        self.content_layout.addLayout(layout)
        if self.is_expanded and self.anim.state() != QVariantAnimation.State.Running:
            self._schedule_sync()


class IntegrationSubGroup(QFrame):
    toggled = pyqtSignal(bool)
    height_changed = pyqtSignal()

    def __init__(self, title_text: str, font_family: str, parent=None, expanded: bool = False):
        super().__init__(parent)
        self.setObjectName("BentoCell")
        self.setMinimumWidth(0)
        self.font_family = font_family
        self.is_expanded = expanded
        self.current_theme = "dark"
        self.target_height = 0
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)

        self.root_l = QVBoxLayout(self)
        self.root_l.setContentsMargins(8, 6, 8, 6)
        self.root_l.setSpacing(0)
        self.root_l.setAlignment(Qt.AlignmentFlag.AlignTop)

        self.header_widget = QWidget(self)
        self.header_widget.setFixedHeight(22)
        self.header_widget.setCursor(Qt.CursorShape.PointingHandCursor)
        self.header_widget.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        h_l = QHBoxLayout(self.header_widget)
        h_l.setContentsMargins(0, 0, 0, 0)
        h_l.setSpacing(6)

        self.header_lbl = QLabel(title_text, self.header_widget)
        self.header_lbl.setObjectName("BentoCellTitle")
        self.header_lbl.setFont(QFont(self.font_family, 9))
        self.header_lbl.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents, True)
        h_l.addWidget(self.header_lbl)
        h_l.addStretch()

        self.arrow_btn = QPushButton(self.header_widget)
        self.arrow_btn.setFixedSize(18, 18)
        self.arrow_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self.arrow_btn.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.arrow_btn.setStyleSheet("background: transparent; border: none; padding: 0px;")
        self.arrow_btn.clicked.connect(self.toggle_expanded)
        h_l.addWidget(self.arrow_btn)

        self.header_widget.mousePressEvent = self._on_header_clicked
        self.root_l.addWidget(self.header_widget)

        self.content_viewport = QWidget(self)
        self.content_viewport.setMinimumWidth(0)
        self.content_viewport.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)

        self.content_widget = QWidget(self.content_viewport)
        self.content_widget.setMinimumWidth(0)
        self.content_widget.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Preferred)
        self.content_layout = QVBoxLayout(self.content_widget)
        self.content_layout.setContentsMargins(0, 6, 0, 0)
        self.content_layout.setSpacing(6)
        self.content_layout.setAlignment(Qt.AlignmentFlag.AlignTop)
        self.root_l.addWidget(self.content_viewport)

        self.anim = QVariantAnimation(self)
        self.anim.setDuration(280)
        self.anim.setEasingCurve(QEasingCurve.Type.InOutQuad)
        self.anim.valueChanged.connect(self._on_anim_step)
        self.anim.finished.connect(self._on_anim_finished)

        if not self.is_expanded:
            self.content_viewport.setFixedHeight(0)
            self.content_viewport.setVisible(False)
            self.setFixedHeight(self._collapsed_height())
        else:
            self.content_viewport.setVisible(True)
            self._sync_target_height()

        self.update_arrow()

    def _collapsed_height(self) -> int:
        margins = self.root_l.contentsMargins()
        return margins.top() + margins.bottom() + self.header_widget.height()

    def _viewport_width_hint(self) -> int:
        vp_w = self.content_viewport.width() if hasattr(self, "content_viewport") else 0
        if self.content_viewport.isVisible() and vp_w > 80:
            return vp_w
        margins = self.root_l.contentsMargins()
        if self.width() > 80:
            return max(100, self.width() - margins.left() - margins.right() - 2)
        p = self.parentWidget()
        if p is not None and p.width() > 100:
            return max(100, p.width() - margins.left() - margins.right() - 2)
        return 220

    def _measure_content_height(self, width_hint: int) -> int:
        w = max(100, int(width_hint))
        self.content_widget.ensurePolished()
        self.content_widget.setMinimumWidth(0)
        self.content_widget.setMaximumWidth(w)
        self.content_widget.setMinimumHeight(0)
        self.content_widget.setMaximumHeight(16777215)
        self.content_widget.resize(w, 1200)
        for lay in reversed(self.content_widget.findChildren(QLayout)):
            lay.activate()
        self.content_layout.activate()
        max_b = 0
        for i in range(self.content_layout.count()):
            it = self.content_layout.itemAt(i)
            if it is None:
                continue
            wg = it.widget()
            if wg is not None and wg.isHidden():
                continue
            max_b = max(max_b, it.geometry().bottom() + 1)
        h = max(max_b, self.content_layout.sizeHint().height())
        h_final = max(0, int(h or 0))
        self.content_widget.setFixedHeight(max(1, h_final))
        self.content_widget.setGeometry(0, 0, w, max(1, h_final))
        self.content_layout.activate()
        return h_final

    def _apply_height(self, vp_height: int):
        h = max(0, int(vp_height))
        self.content_viewport.setFixedHeight(h)
        self.setFixedHeight(self._collapsed_height() + h)
        self.height_changed.emit()

    def _sync_target_height(self):
        if not self.is_expanded or self.anim.state() == QVariantAnimation.State.Running:
            return
        h = self._measure_content_height(self._viewport_width_hint())
        if h > 0:
            self.target_height = h
            self._apply_height(h)

    def resizeEvent(self, event):
        super().resizeEvent(event)
        if self.is_expanded and self.anim.state() != QVariantAnimation.State.Running:
            vp_w = self._viewport_width_hint()
            if self.content_widget.width() != vp_w:
                self._sync_target_height()

    def _on_header_clicked(self, event):
        if event.button() == Qt.MouseButton.LeftButton:
            self.toggle_expanded()
            event.accept()

    def toggle_expanded(self):
        self.set_expanded(not self.is_expanded)

    def set_expanded(self, state: bool):
        if self.is_expanded == state and self.content_viewport.isVisible() == state:
            return
        self.is_expanded = state
        self.update_arrow()
        self.anim.stop()

        vp_w = self._viewport_width_hint()
        if state:
            self.content_viewport.setFixedHeight(0)
            self.content_viewport.setVisible(True)
            self.content_widget.setVisible(True)
            target_h = self._measure_content_height(vp_w)
            if target_h <= 0:
                target_h = 80
            self.target_height = target_h
            self.anim.setDuration(280)
            self.anim.setStartValue(0.0)
            self.anim.setEndValue(float(target_h))
            self.anim.start()
        else:
            current_h = self.content_viewport.height()
            if current_h <= 0:
                current_h = self.target_height or self._measure_content_height(vp_w)
            self.target_height = current_h
            self.anim.setDuration(240)
            self.anim.setStartValue(float(current_h))
            self.anim.setEndValue(0.0)
            self.anim.start()
        self.toggled.emit(state)

    def _on_anim_step(self, val):
        self._apply_height(int(round(float(val))))

    def _on_anim_finished(self):
        if self.is_expanded:
            final_h = self._measure_content_height(self._viewport_width_hint())
            self.target_height = final_h
            self._apply_height(final_h)
        else:
            self.content_viewport.setFixedHeight(0)
            self.content_viewport.setVisible(False)
            self.setFixedHeight(self._collapsed_height())
            self.height_changed.emit()

    def set_theme(self, theme: str):
        self.current_theme = theme
        self.update_arrow()

    def update_arrow(self):
        color = "#111318" if self.current_theme == "light" else "#ded7c4"
        svg = SVG_CHEVRON_DOWN if self.is_expanded else SVG_CHEVRON_RIGHT
        self.arrow_btn.setIcon(render_svg_icon(svg, color, 12))
        self.arrow_btn.setIconSize(QSize(12, 12))

    def add_widget(self, widget):
        widget.setParent(self.content_widget)
        self.content_layout.addWidget(widget)
        if self.is_expanded and self.anim.state() != QVariantAnimation.State.Running:
            self._sync_target_height()


class MusicServiceCard(QFrame):
    clicked = pyqtSignal(str)

    def __init__(self, service_key: str, parent=None):
        super().__init__(parent)
        self.service_key = service_key
        self._selected = False
        self.current_theme = "dark"
        self.setObjectName("BentoCell")
        self.setMinimumWidth(0)
        self.setCursor(Qt.CursorShape.PointingHandCursor)

    def mousePressEvent(self, event):
        if event.button() == Qt.MouseButton.LeftButton:
            self.clicked.emit(self.service_key)
            event.accept()
            return
        super().mousePressEvent(event)

    def set_selected(self, selected: bool, theme: str = None):
        self._selected = bool(selected)
        if theme is not None:
            self.current_theme = theme
        self._apply_selection_style()

    def _apply_selection_style(self):
        if not self._selected:
            self.setStyleSheet("")
            return
        is_light = self.current_theme == "light"
        if self.service_key == "spotify":
            if is_light:
                css = (
                    "QFrame#BentoCell {"
                    " background-color: rgba(29, 185, 84, 0.14);"
                    " border: 1.5px solid #189e48;"
                    " border-radius: 9px;"
                    "}"
                    "QFrame#BentoCell:hover {"
                    " background-color: rgba(29, 185, 84, 0.20);"
                    " border: 1.5px solid #14853c;"
                    "}"
                )
            else:
                css = (
                    "QFrame#BentoCell {"
                    " background-color: rgba(29, 185, 84, 0.16);"
                    " border: 1.4px solid rgba(43, 214, 104, 0.72);"
                    " border-radius: 9px;"
                    "}"
                    "QFrame#BentoCell:hover {"
                    " background-color: rgba(29, 185, 84, 0.22);"
                    " border: 1.4px solid #2bd668;"
                    "}"
                )
        else:
            if is_light:
                css = (
                    "QFrame#BentoCell {"
                    " background-color: rgba(245, 186, 20, 0.20);"
                    " border: 1.5px solid #c99200;"
                    " border-radius: 9px;"
                    "}"
                    "QFrame#BentoCell:hover {"
                    " background-color: rgba(245, 186, 20, 0.28);"
                    " border: 1.5px solid #b07f00;"
                    "}"
                )
            else:
                css = (
                    "QFrame#BentoCell {"
                    " background-color: rgba(245, 197, 66, 0.15);"
                    " border: 1.4px solid rgba(245, 197, 66, 0.72);"
                    " border-radius: 9px;"
                    "}"
                    "QFrame#BentoCell:hover {"
                    " background-color: rgba(245, 197, 66, 0.22);"
                    " border: 1.4px solid #f5c542;"
                    "}"
                )
        self.setStyleSheet(css)


class ApiGuideDialog(QDialog):
    def __init__(self, title, text, font_family, parent=None, width=520, height=420, theme: str = None):
        super().__init__(parent)
        self.setWindowFlags(Qt.WindowType.FramelessWindowHint | Qt.WindowType.Dialog)
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground)
        self.setFixedSize(width, height)
        self.font_family = font_family
        self.drag_position = QPoint()

        if theme:
            self.current_theme = theme
        elif parent and hasattr(parent, 'current_theme'):
            self.current_theme = parent.current_theme
        elif parent and hasattr(parent, 'window') and hasattr(parent.window(), 'current_theme'):
            self.current_theme = parent.window().current_theme
        else:
            self.current_theme = "dark"

        is_light = self.current_theme == "light"

        screen = QGuiApplication.primaryScreen().availableGeometry()
        x = screen.x() + (screen.width() - width) // 2
        y = screen.y() + (screen.height() - height) // 2
        self.move(x, y)

        layout = QVBoxLayout(self)
        layout.setContentsMargins(20, 18, 20, 18)
        layout.setSpacing(12)

        # --- Шапка окна ---
        header_row = QHBoxLayout()
        header_row.setContentsMargins(2, 0, 0, 0)
        header_row.setSpacing(10)

        title_lbl = QLabel(title)
        title_lbl.setFont(QFont(self.font_family, 11))
        title_lbl.setWordWrap(True)
        title_color = "#111318" if is_light else "#ded7c4"
        title_lbl.setStyleSheet(
            f"color: {title_color}; letter-spacing: 0.8px; text-transform: uppercase; background: transparent;"
        )
        header_row.addWidget(title_lbl, 1)

        close_btn = QPushButton("✕")
        close_btn.setObjectName("CloseBtn")
        close_btn.setFixedSize(26, 26)
        close_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        if is_light:
            close_btn.setStyleSheet("""
                QPushButton#CloseBtn {
                    background-color: transparent;
                    color: #111318;
                    border: none;
                    border-radius: 6px;
                    font-size: 13px;
                }
                QPushButton#CloseBtn:hover {
                    background-color: #e53935;
                    color: #ffffff;
                }
            """)
        else:
            close_btn.setStyleSheet("""
                QPushButton#CloseBtn {
                    background-color: transparent;
                    color: #ded7c4;
                    border: none;
                    border-radius: 6px;
                    font-size: 13px;
                }
                QPushButton#CloseBtn:hover {
                    background-color: #ff5252;
                    color: #ffffff;
                }
            """)
        close_btn.clicked.connect(self.accept)
        header_row.addWidget(close_btn, 0, Qt.AlignmentFlag.AlignTop)

        layout.addLayout(header_row)

        # --- Тонкий разделитель под заголовком ---
        divider = QFrame()
        divider.setFixedHeight(1)
        div_col = "rgba(17, 19, 24, 0.14)" if is_light else "rgba(120, 115, 95, 0.35)"
        divider.setStyleSheet(f"background-color: {div_col}; border: none;")
        layout.addWidget(divider)

        # --- Прокручиваемая область с Bento-карточками ---
        self.scroll = SmoothScrollArea()
        self.scroll.setWidgetResizable(True)
        self.scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.scroll.setStyleSheet("background: transparent; border: none;")

        scroll_widget = QWidget()
        scroll_widget.setStyleSheet("background: transparent;")
        scroll_layout = QVBoxLayout(scroll_widget)
        scroll_layout.setContentsMargins(0, 2, 6, 2)
        scroll_layout.setSpacing(8)
        scroll_layout.setAlignment(Qt.AlignmentFlag.AlignTop)

        self._populate_structured_content(text, scroll_layout)

        self.scroll.setWidget(scroll_widget)
        layout.addWidget(self.scroll, 1)

        # --- Нижняя панель с кнопкой ---
        btn_row = QHBoxLayout()
        btn_row.setContentsMargins(0, 2, 0, 0)
        btn_row.addStretch()

        ok_btn = QPushButton("ПОНЯТНО")
        ok_btn.setObjectName("GuideCloseBtn")
        ok_btn.setFont(QFont(self.font_family, 10))
        ok_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        if is_light:
            ok_btn.setStyleSheet("""
                QPushButton#GuideCloseBtn {
                    background-color: #111318;
                    color: #ffffff;
                    border: none;
                    border-radius: 7px;
                    padding: 6px 18px;
                    letter-spacing: 0.8px;
                }
                QPushButton#GuideCloseBtn:hover {
                    background-color: #2b313d;
                }
            """)
        else:
            ok_btn.setStyleSheet("""
                QPushButton#GuideCloseBtn {
                    background: qlineargradient(x1:0, y1:0, x2:0, y2:1, stop:0 #ede8db, stop:1 #d6cebe);
                    color: #121008;
                    border: none;
                    border-radius: 7px;
                    padding: 6px 18px;
                    letter-spacing: 0.8px;
                }
                QPushButton#GuideCloseBtn:hover {
                    background: #ffffff;
                }
            """)
        ok_btn.clicked.connect(self.accept)
        btn_row.addWidget(ok_btn)

        layout.addLayout(btn_row)

    def _format_inline_html(self, raw_text: str) -> str:
        """Подсвечивает ссылки, адреса callback и названия кнопок в кавычках без жирного шрифта."""
        is_light = self.current_theme == "light"
        escaped = html.escape(raw_text)

        url_bg = "rgba(17, 19, 24, 0.08)" if is_light else "rgba(222, 215, 196, 0.14)"
        url_fg = "#0f172a" if is_light else "#f5efe0"
        btn_bg = "rgba(17, 19, 24, 0.06)" if is_light else "rgba(222, 215, 196, 0.10)"
        btn_fg = "#000000" if is_light else "#ffffff"

        # 1. Подсветка URL и доменов
        url_pattern = re.compile(r'(https?://[^\s)]+|(?:oauth|developers|developer)\.[a-z0-9.-]+(?:/[^\s)]*)?)')
        escaped = url_pattern.sub(
            rf'<span style="font-family: {MONO_CSS_FAMILY}; background-color: {url_bg}; color: {url_fg};">\1</span>',
            escaped
        )

        # 2. Подсветка названий кнопок и пунктов в одинарных кавычках
        quote_pattern = re.compile(r"&#x27;([^&#]+?)&#x27;|'([^']+?)'")
        def _repl_quote(m):
            inner = m.group(1) or m.group(2)
            return f'<span style="background-color: {btn_bg}; color: {btn_fg};">«{inner}»</span>'

        escaped = quote_pattern.sub(_repl_quote, escaped)
        return f'<div style="line-height: 145%;">{escaped}</div>'

    def _create_step_card(self, step_num: str, body_text: str) -> QFrame:
        is_light = self.current_theme == "light"
        card = QFrame()
        if is_light:
            card.setStyleSheet("""
                QFrame {
                    background-color: rgba(255, 255, 255, 0.92);
                    border: 1.2px solid rgba(17, 19, 24, 0.16);
                    border-radius: 9px;
                }
            """)
        else:
            card.setStyleSheet("""
                QFrame {
                    background-color: rgba(16, 14, 9, 0.82);
                    border: 1px solid rgba(120, 115, 95, 0.35);
                    border-radius: 9px;
                }
            """)

        row = QHBoxLayout(card)
        row.setContentsMargins(11, 9, 12, 9)
        row.setSpacing(10)

        badge = QLabel(f"{int(step_num):02d}")
        badge.setFont(QFont(self.font_family, 9))
        badge.setFixedSize(24, 22)
        badge.setAlignment(Qt.AlignmentFlag.AlignCenter)
        if is_light:
            badge.setStyleSheet("""
                QLabel {
                    background-color: #111318;
                    color: #ffffff;
                    border: none;
                    border-radius: 6px;
                }
            """)
        else:
            badge.setStyleSheet("""
                QLabel {
                    background-color: rgba(222, 215, 196, 0.14);
                    color: #ded7c4;
                    border: 1px solid rgba(120, 115, 95, 0.55);
                    border-radius: 6px;
                }
            """)
        row.addWidget(badge, 0, Qt.AlignmentFlag.AlignTop)

        lbl = QLabel()
        lbl.setFont(QFont(self.font_family, 10))
        lbl.setTextFormat(Qt.TextFormat.RichText)
        lbl.setText(self._format_inline_html(body_text))
        lbl.setWordWrap(True)
        lbl.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        text_col = "#111318" if is_light else "#fffde7"
        lbl.setStyleSheet(f"color: {text_col}; background: transparent; border: none;")
        row.addWidget(lbl, 1)

        return card

    def _create_section_card(self, sec_num: str, sec_title: str, bullets: list[str]) -> QFrame:
        is_light = self.current_theme == "light"
        card = QFrame()
        if is_light:
            card.setStyleSheet("""
                QFrame {
                    background-color: rgba(255, 255, 255, 0.92);
                    border: 1.2px solid rgba(17, 19, 24, 0.16);
                    border-radius: 9px;
                }
            """)
        else:
            card.setStyleSheet("""
                QFrame {
                    background-color: rgba(16, 14, 9, 0.82);
                    border: 1px solid rgba(120, 115, 95, 0.35);
                    border-radius: 9px;
                }
            """)

        col = QVBoxLayout(card)
        col.setContentsMargins(12, 10, 12, 10)
        col.setSpacing(6)

        head_row = QHBoxLayout()
        head_row.setSpacing(8)

        badge = QLabel(f"{int(sec_num):02d}")
        badge.setFont(QFont(self.font_family, 9))
        badge.setFixedSize(24, 20)
        badge.setAlignment(Qt.AlignmentFlag.AlignCenter)
        if is_light:
            badge.setStyleSheet("background-color: #111318; color: #ffffff; border: none; border-radius: 5px;")
        else:
            badge.setStyleSheet(
                "background-color: rgba(222, 215, 196, 0.14); color: #ded7c4; "
                "border: 1px solid rgba(120, 115, 95, 0.55); border-radius: 5px;"
            )
        head_row.addWidget(badge)

        title_lbl = QLabel(sec_title)
        title_lbl.setFont(QFont(self.font_family, 10))
        title_col = "#111318" if is_light else "#ded7c4"
        title_lbl.setStyleSheet(f"color: {title_col}; letter-spacing: 0.6px; background: transparent; border: none;")
        head_row.addWidget(title_lbl, 1)
        col.addLayout(head_row)

        text_col = "#111318" if is_light else "#fffde7"
        dot_col = "rgba(17, 19, 24, 0.45)" if is_light else "rgba(222, 215, 196, 0.55)"

        for b_text in bullets:
            b_row = QHBoxLayout()
            b_row.setContentsMargins(4, 0, 0, 0)
            b_row.setSpacing(8)

            dot = QLabel("•")
            dot.setFont(QFont(self.font_family, 10))
            dot.setFixedWidth(10)
            dot.setStyleSheet(f"color: {dot_col}; background: transparent; border: none;")
            b_row.addWidget(dot, 0, Qt.AlignmentFlag.AlignTop)

            b_lbl = QLabel()
            b_lbl.setFont(QFont(self.font_family, 10))
            b_lbl.setTextFormat(Qt.TextFormat.RichText)
            b_lbl.setText(self._format_inline_html(b_text))
            b_lbl.setWordWrap(True)
            b_lbl.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
            b_lbl.setStyleSheet(f"color: {text_col}; background: transparent; border: none;")
            b_row.addWidget(b_lbl, 1)

            col.addLayout(b_row)

        return card

    def _populate_structured_content(self, text: str, parent_layout: QVBoxLayout):
        is_light = self.current_theme == "light"
        lines = [line.strip() for line in text.strip().splitlines() if line.strip()]

        # Проверяем, является ли текст справочником с разделами ("1. ЗАГОЛОВОК:" + "— пункт")
        has_bullets = any(line.startswith("—") or line.startswith("- ") for line in lines)
        if has_bullets:
            current_sec = None
            for line in lines:
                sec_match = re.match(r'^(\d+)\.\s+(.+?):?$', line)
                if sec_match:
                    if current_sec:
                        parent_layout.addWidget(self._create_section_card(*current_sec))
                    current_sec = (sec_match.group(1), sec_match.group(2), [])
                elif (line.startswith("—") or line.startswith("- ")) and current_sec:
                    clean_item = re.sub(r'^[—-]\s*', '', line)
                    current_sec[2].append(clean_item)
                else:
                    intro = QLabel(line)
                    intro.setFont(QFont(self.font_family, 9))
                    intro_col = "rgba(17, 19, 24, 0.65)" if is_light else "rgba(222, 215, 196, 0.72)"
                    intro.setStyleSheet(f"color: {intro_col}; padding-left: 2px; background: transparent;")
                    parent_layout.addWidget(intro)
            if current_sec:
                parent_layout.addWidget(self._create_section_card(*current_sec))
            return

        # Стандартная пошаговая инструкция ("1. ...", "2. ...")
        steps = []
        for line in lines:
            m = re.match(r'^(\d+)\.\s+(.+)$', line)
            if m:
                steps.append((m.group(1), m.group(2)))
            elif steps:
                steps[-1] = (steps[-1][0], steps[-1][1] + " " + line)

        if steps:
            for num, body in steps:
                parent_layout.addWidget(self._create_step_card(num, body))
        else:
            # Резервный вывод для произвольного текста
            fallback_html = "".join(self._format_inline_html(l) for l in lines)
            lbl = QLabel()
            lbl.setFont(QFont(self.font_family, 10))
            lbl.setTextFormat(Qt.TextFormat.RichText)
            lbl.setText(fallback_html)
            lbl.setWordWrap(True)
            lbl.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
            text_col = "#111318" if is_light else "#fffde7"
            lbl.setStyleSheet(f"color: {text_col}; background: transparent;")
            parent_layout.addWidget(lbl)

    def mousePressEvent(self, event):
        if event.button() == Qt.MouseButton.LeftButton:
            self.drag_position = event.globalPosition().toPoint() - self.frameGeometry().topLeft()
            event.accept()

    def mouseMoveEvent(self, event):
        if event.buttons() == Qt.MouseButton.LeftButton and not self.drag_position.isNull():
            self.move(event.globalPosition().toPoint() - self.drag_position)
            event.accept()

    def mouseReleaseEvent(self, event):
        if event.button() == Qt.MouseButton.LeftButton:
            self.drag_position = QPoint()
            event.accept()

    def paintEvent(self, event):
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)

        w, h = self.width(), self.height()
        rect = QRectF(0.75, 0.75, w - 1.5, h - 1.5)
        path = QPainterPath()
        path.addRoundedRect(rect, 12, 12)

        if self.current_theme == "light":
            painter.fillPath(path, QColor(238, 242, 248, 252))
            pen_border = QPen(QColor("#111318"), 1.5)
        else:
            painter.fillPath(path, QColor(8, 8, 5, 248))
            pen_border = QPen(QColor("#78735f"), 1.4)

        painter.setPen(pen_border)
        painter.setBrush(Qt.BrushStyle.NoBrush)
        painter.drawPath(path)


class _ComboPopup(QWidget):
    item_chosen = pyqtSignal(int)
    popup_closed = pyqtSignal()

    def __init__(self, owner: QComboBox):
        super().__init__(
            owner,
            Qt.WindowType.Popup
            | Qt.WindowType.FramelessWindowHint
            | Qt.WindowType.NoDropShadowWindowHint,
        )
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground, True)
        self.setAutoFillBackground(False)
        self._owner = owner
        self.current_theme = "dark"
        self.border_radius = 10.0

        self._root_layout = QVBoxLayout(self)
        self._root_layout.setContentsMargins(6, 6, 6, 6)
        self._root_layout.setSpacing(2)

        self._scroll = QScrollArea(self)
        self._scroll.setWidgetResizable(True)
        self._scroll.setFrameShape(QFrame.Shape.NoFrame)
        self._scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self._scroll.setVerticalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAsNeeded)
        self._scroll.setStyleSheet("background: transparent; border: none;")
        if self._scroll.viewport() is not None:
            self._scroll.viewport().setStyleSheet("background: transparent;")

        self._items_host = QWidget()
        self._items_host.setStyleSheet("background: transparent;")
        self._items_layout = QVBoxLayout(self._items_host)
        self._items_layout.setContentsMargins(0, 0, 0, 0)
        self._items_layout.setSpacing(2)
        self._scroll.setWidget(self._items_host)
        self._root_layout.addWidget(self._scroll)

    def _item_stylesheet(self, is_selected: bool) -> str:
        if self.current_theme == "light":
            if is_selected:
                return (
                    "QPushButton { background-color: rgba(17, 19, 24, 0.14); color: #000000;"
                    " border: none; border-radius: 6px; padding: 4px 10px; text-align: left; font-size: 11px; }"
                    "QPushButton:hover { background-color: rgba(17, 19, 24, 0.18); color: #000000; }"
                )
            return (
                "QPushButton { background: transparent; color: #111318;"
                " border: none; border-radius: 6px; padding: 4px 10px; text-align: left; font-size: 11px; }"
                "QPushButton:hover { background-color: rgba(17, 19, 24, 0.08); color: #000000; }"
            )
        if is_selected:
            return (
                "QPushButton { background-color: rgba(222, 215, 196, 0.20); color: #ffffff;"
                " border: none; border-radius: 6px; padding: 4px 10px; text-align: left; font-size: 11px; }"
                "QPushButton:hover { background-color: rgba(222, 215, 196, 0.25); color: #ffffff; }"
            )
        return (
            "QPushButton { background: transparent; color: #ded7c4;"
            " border: none; border-radius: 6px; padding: 4px 10px; text-align: left; font-size: 11px; }"
            "QPushButton:hover { background-color: rgba(222, 215, 196, 0.12); color: #ffffff; }"
        )

    def _apply_scrollbar_style(self):
        handle_col = "rgba(17, 19, 24, 0.25)" if self.current_theme == "light" else "rgba(222, 215, 196, 0.28)"
        self._scroll.setStyleSheet(
            "QScrollArea { background: transparent; border: none; }"
            "QScrollBar:vertical { width: 4px; background: transparent; margin: 2px 0px; }"
            f"QScrollBar::handle:vertical {{ background: {handle_col}; border-radius: 2px; min-height: 18px; }}"
            "QScrollBar::add-line:vertical, QScrollBar::sub-line:vertical { height: 0px; }"
        )

    def rebuild_items(self) -> tuple[int, int]:
        while self._items_layout.count():
            item = self._items_layout.takeAt(0)
            w = item.widget()
            if w is not None:
                w.deleteLater()

        self._apply_scrollbar_style()
        count = self._owner.count()
        cur_idx = self._owner.currentIndex()
        combo_font = self._owner.font()
        fm = self._owner.fontMetrics()
        max_text_w = 0

        for idx in range(count):
            text = self._owner.itemText(idx)
            max_text_w = max(max_text_w, fm.horizontalAdvance(text))
            btn = QPushButton(text, self._items_host)
            btn.setFont(combo_font)
            btn.setFixedHeight(28)
            btn.setCursor(Qt.CursorShape.PointingHandCursor)
            btn.setFocusPolicy(Qt.FocusPolicy.NoFocus)
            btn.setStyleSheet(self._item_stylesheet(idx == cur_idx))
            btn.clicked.connect(lambda _checked=False, i=idx: self.item_chosen.emit(i))
            self._items_layout.addWidget(btn)

        visible_rows = min(max(1, count), 8)
        row_block = visible_rows * 28 + max(0, visible_rows - 1) * 2
        need_scroll = count > 8
        target_w = max(self._owner.width(), max_text_w + (40 if need_scroll else 34))
        target_h = row_block + 14
        return target_w, target_h

    def mousePressEvent(self, event):
        if not self.rect().contains(event.position().toPoint()):
            owner_pos = self._owner.mapFromGlobal(event.globalPosition().toPoint())
            on_owner = self._owner.isVisible() and self._owner.rect().contains(owner_pos)
            self.setAttribute(Qt.WidgetAttribute.WA_NoMouseReplay, on_owner)
            if on_owner and hasattr(self._owner, "_mark_suppress_reopen"):
                self._owner._mark_suppress_reopen()
        super().mousePressEvent(event)

    def hideEvent(self, event):
        if (
            not getattr(self._owner, "_closing_programmatically", False)
            and self._owner.isVisible()
            and self._owner.rect().contains(self._owner.mapFromGlobal(QCursor.pos()))
        ):
            if hasattr(self._owner, "_mark_suppress_reopen"):
                self._owner._mark_suppress_reopen()
            self.setAttribute(Qt.WidgetAttribute.WA_NoMouseReplay, True)
        super().hideEvent(event)
        self.popup_closed.emit()

    def paintEvent(self, event):
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        w, h = self.width(), self.height()
        if w > 2 and h > 2:
            rect = QRectF(0.75, 0.75, w - 1.5, h - 1.5)
            path = QPainterPath()
            path.addRoundedRect(rect, self.border_radius, self.border_radius)
            is_light = self.current_theme == "light"
            bg_col = QColor(246, 249, 253, 250) if is_light else QColor(15, 16, 19, 248)
            border_col = QColor(17, 19, 24, 95) if is_light else QColor(120, 115, 95, 150)
            painter.fillPath(path, bg_col)
            painter.setPen(QPen(border_col, 1.2))
            painter.setBrush(Qt.BrushStyle.NoBrush)
            painter.drawPath(path)


class NoScrollComboBox(QComboBox):
    def __init__(self, parent=None):
        super().__init__(parent)
        self.setMouseTracking(True)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.current_theme = "dark"
        self._popup_open = False
        self._popup = _ComboPopup(self)
        self._popup.item_chosen.connect(self._on_popup_item_chosen)
        self._popup.popup_closed.connect(self._on_popup_closed)
        self._popup_anim = QVariantAnimation(self)
        self._popup_anim.setDuration(180)
        self._popup_anim.setEasingCurve(QEasingCurve.Type.OutCubic)
        self._popup_anim.valueChanged.connect(self._on_popup_anim_step)
        self._popup_anim.finished.connect(self._on_popup_anim_finished)
        self._popup_closing = False
        self._closing_programmatically = False
        self._suppress_reopen_until = 0.0
        self._popup_progress = 0.0
        self._popup_target_w = 120
        self._popup_target_h = 40
        self._popup_anchor_x = 0
        self._popup_anchor_y = 0
        self._popup_opens_up = False

    def _on_popup_anim_step(self, val):
        progress = max(0.0, min(1.0, float(val)))
        self._popup_progress = progress
        start_h = min(self._popup_target_h, max(16, int(self._popup_target_h * 0.35)))
        cur_h = max(12, int(round(start_h + (self._popup_target_h - start_h) * progress)))
        self._popup.setFixedSize(self._popup_target_w, cur_h)
        if self._popup_opens_up:
            bottom_y = self._popup_anchor_y + self._popup_target_h
            self._popup.move(self._popup_anchor_x, bottom_y - cur_h)
        else:
            self._popup.move(self._popup_anchor_x, self._popup_anchor_y)
        self._popup.setWindowOpacity(0.15 + 0.85 * progress)

    def _mark_suppress_reopen(self, duration: float = 0.35):
        self._suppress_reopen_until = time.monotonic() + duration

    def _on_popup_anim_finished(self):
        if self._popup_closing:
            self._popup_closing = False
            self._popup_open = False
            if hasattr(self, "_popup") and self._popup is not None and self._popup.isVisible():
                self._closing_programmatically = True
                try:
                    self._popup.hide()
                finally:
                    self._closing_programmatically = False
            self.update()

    def _on_popup_item_chosen(self, index: int):
        self.setCurrentIndex(index)
        self.hidePopup()

    def _on_popup_closed(self):
        self._popup_anim.stop()
        self._popup_closing = False
        self._popup_open = False
        self.update()

    def set_theme(self, theme: str):
        self.current_theme = theme
        if hasattr(self, "_popup") and self._popup is not None:
            self._popup.current_theme = theme
            self._popup.update()
        self.update()

    def showPopup(self):
        if self.count() <= 0:
            return
        self._suppress_reopen_until = 0.0
        self._closing_programmatically = False
        self._popup.setAttribute(Qt.WidgetAttribute.WA_NoMouseReplay, False)
        self._popup_anim.stop()
        self._popup_closing = False
        self._popup.current_theme = self.current_theme
        target_w, target_h = self._popup.rebuild_items()
        self._popup_target_w = target_w
        self._popup_target_h = target_h

        anchor_below = self.mapToGlobal(QPoint(0, self.height() + 4))
        anchor_above = self.mapToGlobal(QPoint(0, -target_h - 4))
        screen = QGuiApplication.screenAt(anchor_below) or QGuiApplication.primaryScreen()
        opens_up = False
        if screen is not None:
            avail = screen.availableGeometry()
            px = max(avail.left() + 6, min(anchor_below.x(), avail.right() - target_w - 6))
            if anchor_below.y() + target_h <= avail.bottom() - 6:
                py = anchor_below.y()
            else:
                py = max(avail.top() + 6, anchor_above.y())
                opens_up = True
        else:
            px, py = anchor_below.x(), anchor_below.y()

        self._popup_anchor_x = px
        self._popup_anchor_y = py
        self._popup_opens_up = opens_up

        start_h = min(target_h, max(16, int(target_h * 0.35)))
        self._popup.setFixedSize(target_w, start_h)
        if opens_up:
            self._popup.move(px, py + target_h - start_h)
        else:
            self._popup.move(px, py)
        self._popup.setWindowOpacity(0.15)
        self._popup_progress = 0.0

        self._popup_open = True
        self._popup.show()
        self._popup.raise_()
        self._popup_anim.setDuration(180)
        self._popup_anim.setEasingCurve(QEasingCurve.Type.OutCubic)
        self._popup_anim.setStartValue(0.0)
        self._popup_anim.setEndValue(1.0)
        self._popup_anim.start()
        self.update()

    def hidePopup(self):
        if not hasattr(self, "_popup") or self._popup is None or not self._popup.isVisible():
            self._popup_anim.stop()
            self._popup_closing = False
            self._popup_open = False
            self.update()
            return
        if QGuiApplication.platformName() == "offscreen":
            self._popup_anim.stop()
            self._popup_closing = False
            self._popup_open = False
            self._closing_programmatically = True
            try:
                self._popup.hide()
            finally:
                self._closing_programmatically = False
            self.update()
            return
        if self._popup_closing:
            return
        self._popup_anim.stop()
        self._popup_closing = True
        self._popup_open = False
        self._popup_anim.setDuration(140)
        self._popup_anim.setEasingCurve(QEasingCurve.Type.InCubic)
        self._popup_anim.setStartValue(max(0.05, self._popup_progress))
        self._popup_anim.setEndValue(0.0)
        self._popup_anim.start()
        self.update()

    def mousePressEvent(self, event):
        if event.button() == Qt.MouseButton.LeftButton:
            if self._popup_open or (
                hasattr(self, "_popup")
                and self._popup is not None
                and self._popup.isVisible()
                and not self._popup_closing
            ):
                self.hidePopup()
                event.accept()
                return
            if self._popup_closing:
                event.accept()
                return
            if time.monotonic() < self._suppress_reopen_until:
                self._suppress_reopen_until = 0.0
                event.accept()
                return
        super().mousePressEvent(event)

    def mouseReleaseEvent(self, event):
        if event.button() == Qt.MouseButton.LeftButton and self._suppress_reopen_until > 0.0:
            self._suppress_reopen_until = 0.0
            event.accept()
            return
        super().mouseReleaseEvent(event)

    def wheelEvent(self, event):
        event.ignore()

    def paintEvent(self, event):
        super().paintEvent(event)
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)

        w = self.width()
        h = self.height()
        arrow_x = w - 13
        arrow_y = h / 2.0

        is_hovered = self.underMouse() or self._popup_open
        if self.current_theme == "light":
            pen_color = QColor("#000000") if is_hovered else QColor("#111318")
        else:
            pen_color = QColor("#ded7c4") if is_hovered else QColor("#8e8874")

        pen = QPen(pen_color, 1.6)
        pen.setCapStyle(Qt.PenCapStyle.RoundCap)
        pen.setJoinStyle(Qt.PenJoinStyle.RoundJoin)

        painter.setPen(pen)
        painter.setBrush(Qt.BrushStyle.NoBrush)

        path = QPainterPath()
        if self._popup_open:
            path.moveTo(arrow_x - 3.5, arrow_y + 1.5)
            path.lineTo(arrow_x, arrow_y - 2.0)
            path.lineTo(arrow_x + 3.5, arrow_y + 1.5)
        else:
            path.moveTo(arrow_x - 3.5, arrow_y - 1.5)
            path.lineTo(arrow_x, arrow_y + 2.0)
            path.lineTo(arrow_x + 3.5, arrow_y - 1.5)
        painter.drawPath(path)


class SmoothScrollArea(QScrollArea):
    def __init__(self, parent=None):
        super().__init__(parent)
        self.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self._target_pos = None
        self._current_pos = 0.0
        self._velocity = 0.0
        self._friction = 0.875
        self._lock_content_width = False
        self._timer = QTimer(self)
        self._timer.setTimerType(Qt.TimerType.PreciseTimer)
        self._timer.setInterval(7)
        self._timer.timeout.connect(self._on_smooth_step)

        v_bar = self.verticalScrollBar()
        v_bar.sliderPressed.connect(self._on_slider_pressed)

    def _on_slider_pressed(self):
        self._timer.stop()
        self._velocity = 0.0
        self._target_pos = None
        self._current_pos = float(self.verticalScrollBar().value())

    def wheelEvent(self, event):
        v_bar = self.verticalScrollBar()
        min_val = float(v_bar.minimum())
        max_val = float(v_bar.maximum())

        if min_val >= max_val:
            super().wheelEvent(event)
            return

        if not self._timer.isActive():
            self._current_pos = float(v_bar.value())
            self._velocity = 0.0

        p_delta = event.pixelDelta().y()
        a_delta = event.angleDelta().y()

        if a_delta != 0:
            impulse = -(a_delta / 120.0) * 3.8
        elif p_delta != 0:
            impulse = -p_delta * 0.06
        else:
            super().wheelEvent(event)
            return

        self._velocity += impulse
        self._velocity = max(-12.0, min(12.0, self._velocity))

        if not self._timer.isActive():
            self._timer.start()

        event.accept()

    def _on_smooth_step(self):
        v_bar = self.verticalScrollBar()
        min_val = float(v_bar.minimum())
        max_val = float(v_bar.maximum())

        self._current_pos += self._velocity
        self._velocity *= self._friction

        if self._current_pos <= min_val:
            self._current_pos = min_val
            self._velocity = 0.0
        elif self._current_pos >= max_val:
            self._current_pos = max_val
            self._velocity = 0.0

        v_bar.setValue(int(round(self._current_pos)))

        if abs(self._velocity) < 0.09:
            self._velocity = 0.0
            self._timer.stop()

    def resizeEvent(self, event):
        super().resizeEvent(event)
        if getattr(self, "_lock_content_width", False):
            return
        w = self.widget()
        if w is not None and self.viewport() is not None:
            vp_w = self.viewport().width()
            if vp_w > 0:
                w.setMaximumWidth(vp_w)


class ModernToggle(QWidget):
    toggled = pyqtSignal(bool)

    def __init__(self, checked=False, parent=None):
        super().__init__(parent)
        self.setFixedSize(34, 18)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self._checked = checked
        self._thumb_pos = 1.0 if checked else 0.0
        self.theme = "dark"

        self._anim = QVariantAnimation(self)
        self._anim.setDuration(160)
        self._anim.setEasingCurve(QEasingCurve.Type.InOutQuad)
        self._anim.valueChanged.connect(self._on_anim_step)

    def set_theme(self, theme: str):
        self.theme = theme
        self.update()

    def _on_anim_step(self, val):
        self._thumb_pos = float(val)
        self.update()

    def isChecked(self):
        return self._checked

    def setChecked(self, state: bool):
        if self._checked != state:
            self._checked = state
            self._anim.stop()
            self._anim.setStartValue(self._thumb_pos)
            self._anim.setEndValue(1.0 if state else 0.0)
            self._anim.start()
            self.toggled.emit(self._checked)

    def mousePressEvent(self, event):
        if event.button() == Qt.MouseButton.LeftButton:
            self.setChecked(not self._checked)
            event.accept()
        else:
            super().mousePressEvent(event)

    def paintEvent(self, event):
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)

        w, h = self.width(), self.height()
        r = h / 2.0

        if self.theme == "light":
            bg_alpha = int(40 + self._thumb_pos * 215)
            bg_color = QColor(17, 19, 24, bg_alpha) if self._thumb_pos > 0.01 else QColor(218, 224, 233, 230)
            pen_color = QColor(17, 19, 24, int(130 + self._thumb_pos * 125))
            thumb_color = QColor(255, 255, 255) if self._thumb_pos > 0.5 else QColor(17, 19, 24)
        else:
            bg_alpha = int(35 + self._thumb_pos * 180)
            bg_color = QColor(120, 115, 95, bg_alpha) if self._thumb_pos > 0.01 else QColor(22, 20, 16, 180)
            pen_color = QColor(158, 151, 128, int(50 + self._thumb_pos * 190))
            thumb_color = QColor(255, 255, 255) if self._thumb_pos > 0.5 else QColor(120, 115, 95)

        painter.setPen(QPen(pen_color, 1.3))
        painter.setBrush(QBrush(bg_color))
        painter.drawRoundedRect(QRectF(0.6, 0.6, w - 1.2, h - 1.2), r, r)

        thumb_radius = r - 2.5
        thumb_min_x = 2.5 + thumb_radius
        thumb_max_x = w - 2.5 - thumb_radius
        thumb_cx = thumb_min_x + self._thumb_pos * (thumb_max_x - thumb_min_x)
        thumb_cy = h / 2.0

        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(QBrush(thumb_color))
        painter.drawEllipse(QPointF(thumb_cx, thumb_cy), thumb_radius, thumb_radius)


class SettingsFrame(QFrame, FocusSnapshotMixin):
    speak_requested = pyqtSignal(str)
    vision_state_changed = pyqtSignal(bool)
    live_vision_state_changed = pyqtSignal(bool, bool)
    fps_changed = pyqtSignal(int)
    theme_changed = pyqtSignal(str)

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground, True)
        self.current_theme = "dark"
        self.border_phase = 0.0
        self.border_opacity = 0.0
        self._init_focus_snapshot()
        self.border_anim = QVariantAnimation(self)
        self.border_anim.setDuration(350)
        self.border_anim.setEasingCurve(QEasingCurve.Type.InOutSine)
        self.border_anim.valueChanged.connect(self._on_border_anim_step)
        self.speaker_verifier = SpeakerVerifier(threshold=0.70)
        self.spotify_manager = SpotifyManager()
        self.saved_vision_state = False
        self.saved_live_vision_state = (False, False)
        self.update_download_url = None
        self.downloader_thread = None
        self.preview_sound = QSoundEffect(self)
        self.preview_sound.playingChanged.connect(self._on_preview_playing_changed)
        self.custom_alarm_path = ""
        self.work_apps = []
        self.rest_apps = []
        self.gigachat_key = ""
        self.routerai_key = ""
        self.yandex_music_token = ""
        self.yandex_iot_token = ""
        self._selected_music_service = "yandex"
        self._is_loading = True

        from gui.ui_helpers import get_ui_fallback_font
        font_path = get_resource_path("assets", "fonts", "Arian_normal.otf")
        font_id = QFontDatabase.addApplicationFont(font_path)
        if font_id != -1:
            families = QFontDatabase.applicationFontFamilies(font_id)
            self.font_family = families[0] if families else get_ui_fallback_font()
        else:
            self.font_family = get_ui_fallback_font()

        self.custom_font = QFont(self.font_family, 11)
        self.setFont(self.custom_font)

        self.target_fps = 144
        self.speed_mult = 60.0 / 144.0
        self.timer = QTimer(self)
        self.timer.setTimerType(Qt.TimerType.PreciseTimer)
        self.timer.setInterval(7)
        self.timer.timeout.connect(self.animate_border)

        self.init_ui()
        self.load_settings()
        self._is_loading = False
        self._connect_auto_save()

    def mousePressEvent(self, event):
        event.accept()

    def _create_hint_button(self, hint_key):
        btn = QPushButton("?")
        btn.setObjectName("HintCircleBtn")
        btn.setFont(QFont(self.font_family, 8, ))
        btn.setFixedSize(16, 16)
        btn.setCursor(Qt.CursorShape.PointingHandCursor)
        btn.clicked.connect(lambda: self.speak_requested.emit(SPEECH_HINTS[hint_key]))
        return btn

    def _create_guide_button(self, guide_key):
        btn = QPushButton("INFO")
        btn.setObjectName("GuideCircleBtn")
        btn.setFixedSize(32, 16)
        btn.setCursor(Qt.CursorShape.PointingHandCursor)
        btn.clicked.connect(lambda: self._show_guide(guide_key))
        return btn

    def _show_guide(self, guide_key):
        guide = API_GUIDES.get(guide_key)
        if guide:
            dialog = ApiGuideDialog(guide["title"], guide["text"], self.font_family, self)
            dialog.exec()

    def _open_telegram_pairing(self):
        try:
            from gui.dialogs.telegram_pair_dialog import TelegramPairDialog
            dialog = TelegramPairDialog(self.font_family, self)
            screen = QGuiApplication.primaryScreen().availableGeometry()
            x = screen.x() + (screen.width() - dialog.width()) // 2
            y = screen.y() + (screen.height() - dialog.height()) // 2
            dialog.move(x, y)
            if dialog.exec():
                self.load_settings()
        except Exception as e:
            logger.error("[Telegram Pair Error]: %s", e)

    def _get_status_colors(self):
        if self.current_theme == "light":
            return "#111318", "#555e6d"
        return "#ded7c4", "rgba(255, 253, 231, 0.45)"

    def init_ui(self):
        main_layout = QVBoxLayout(self)
        main_layout.setContentsMargins(10, 8, 10, 8)
        main_layout.setSpacing(6)

        header_layout = QHBoxLayout()
        header_layout.setContentsMargins(4, 2, 10, 2)
        header_layout.setSpacing(6)

        title = QLabel("ПАРАМЕТРЫ СИСТЕМЫ")
        title.setObjectName("SettingsMainTitle")
        title.setFont(QFont(self.font_family, 9, ))
        header_layout.addWidget(title)

        self.status_label = QLabel("")
        self.status_label.setObjectName("StatusLabel")
        self.status_label.setFont(QFont(self.font_family, 8, ))
        header_layout.addWidget(self.status_label)

        header_layout.addStretch()

        author_label = QLabel("Created by RaccoonKa")
        author_label.setObjectName("AuthorLabel")
        author_label.setFont(QFont(self.font_family, 8))
        header_layout.addWidget(author_label, 0, Qt.AlignmentFlag.AlignVCenter)
        main_layout.addLayout(header_layout)

        self.scroll = SmoothScrollArea()
        self.scroll.setWidgetResizable(True)
        self.scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.scroll.setVerticalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOn)
        self.scroll.setObjectName("SettingsScroll")

        scroll_content = QWidget()
        scroll_layout = QVBoxLayout(scroll_content)
        scroll_layout.setContentsMargins(0, 0, 4, 0)
        scroll_layout.setSpacing(8)
        scroll_layout.setAlignment(Qt.AlignmentFlag.AlignTop)

        self.card_user = BentoCard("ПРОФИЛЬ ПОЛЬЗОВАТЕЛЯ", self.font_family, self, expanded=False)
        self.card_portrait = self.card_user

        row_user_top = QHBoxLayout()
        row_user_top.setSpacing(8)

        cell_name = QFrame(self.card_user.content_widget)
        cell_name.setObjectName("BentoCell")
        cell_name_l = QHBoxLayout(cell_name)
        cell_name_l.setContentsMargins(8, 6, 8, 6)
        lbl_name = QLabel("Имя")
        lbl_name.setObjectName("ToggleLabel")
        lbl_name.setFont(QFont(self.font_family, 10))
        cell_name_l.addWidget(lbl_name)
        cell_name_l.addStretch()
        self.name_input = QLineEdit(cell_name)
        self.name_input.setObjectName("SettingInput")
        self.name_input.setFont(QFont(self.font_family, 10))
        self.name_input.setPlaceholderText("Имя...")
        self.name_input.setMaxLength(MAX_USER_NAME_LENGTH)
        self.name_input.setFixedWidth(84)
        cell_name_l.addWidget(self.name_input)
        row_user_top.addWidget(cell_name, 1)

        cell_gender = QFrame(self.card_user.content_widget)
        cell_gender.setObjectName("BentoCell")
        cell_gender_l = QHBoxLayout(cell_gender)
        cell_gender_l.setContentsMargins(8, 6, 8, 6)
        lbl_gender = QLabel("Пол")
        lbl_gender.setObjectName("ToggleLabel")
        lbl_gender.setFont(QFont(self.font_family, 10))
        cell_gender_l.addWidget(lbl_gender)
        cell_gender_l.addStretch()
        cell_gender_l.addWidget(self._create_hint_button("user_gender"))
        self.gender_combo = NoScrollComboBox(cell_gender)
        self.gender_combo.setObjectName("SettingCombo")
        self.gender_combo.setFont(QFont(self.font_family, 9))
        self.gender_combo.setFixedWidth(80)
        self.gender_combo.addItem("Муж.", "male")
        self.gender_combo.addItem("Жен.", "female")
        cell_gender_l.addWidget(self.gender_combo)
        row_user_top.addWidget(cell_gender, 1)

        self.card_user.add_layout(row_user_top)

        portrait_summary_cell = QFrame(self.card_user.content_widget)
        portrait_summary_cell.setObjectName("BentoCell")
        ps_l = QVBoxLayout(portrait_summary_cell)
        ps_l.setContentsMargins(10, 8, 10, 8)
        ps_l.setSpacing(6)

        ps_hdr_row = QHBoxLayout()
        ps_hdr_row.setContentsMargins(0, 0, 0, 0)
        ps_hdr_row.setSpacing(6)
        lbl_ps_hdr = QLabel("СВЯЗНЫЙ ПОРТРЕТ")
        lbl_ps_hdr.setObjectName("BentoCellTitle")
        lbl_ps_hdr.setFont(QFont(self.font_family, 9))
        ps_hdr_row.addWidget(lbl_ps_hdr)
        ps_hdr_row.addStretch()
        self.lbl_portrait_count = QLabel("Пусто")
        self.lbl_portrait_count.setObjectName("BentoStatusIdle")
        self.lbl_portrait_count.setFont(QFont(self.font_family, 8))
        ps_hdr_row.addWidget(self.lbl_portrait_count)
        ps_l.addLayout(ps_hdr_row)

        self.lbl_portrait_summary = PortraitWrappedLabel("Пока нет сохранённых фактов о пользователе.", portrait_summary_cell, extra_bottom=10)
        self.lbl_portrait_summary.setObjectName("ToggleLabel")
        self.lbl_portrait_summary.setFont(QFont(self.font_family, 9))
        ps_l.addWidget(self.lbl_portrait_summary)

        self.portrait_summary_editor_box = QWidget(portrait_summary_cell)
        ps_edit_l = QVBoxLayout(self.portrait_summary_editor_box)
        ps_edit_l.setContentsMargins(0, 2, 0, 0)
        ps_edit_l.setSpacing(6)
        self.edit_portrait_summary = QTextEdit(self.portrait_summary_editor_box)
        self.edit_portrait_summary.setObjectName("SettingInput")
        self.edit_portrait_summary.setFont(QFont(self.font_family, 9))
        self.edit_portrait_summary.setMinimumHeight(96)
        self.edit_portrait_summary.setMaximumHeight(260)
        self.edit_portrait_summary.setPlaceholderText("Напиши связный портрет о себе (кем работаешь, интересы, предпочтения)...")
        self.edit_portrait_summary.textChanged.connect(self._auto_resize_portrait_summary_editor)
        ps_edit_l.addWidget(self.edit_portrait_summary)

        ps_edit_btns = QHBoxLayout()
        ps_edit_btns.setContentsMargins(0, 0, 0, 0)
        ps_edit_btns.setSpacing(6)
        self.btn_portrait_save_summary = QPushButton("СОХРАНИТЬ", self.portrait_summary_editor_box)
        self.btn_portrait_save_summary.setObjectName("BentoActionBtn")
        self.btn_portrait_save_summary.setProperty("compact", True)
        self.btn_portrait_save_summary.setFixedHeight(24)
        self.btn_portrait_save_summary.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_portrait_save_summary.clicked.connect(self._on_save_portrait_summary_clicked)
        ps_edit_btns.addWidget(self.btn_portrait_save_summary, 1)

        self.btn_portrait_cancel_summary = QPushButton("ОТМЕНА", self.portrait_summary_editor_box)
        self.btn_portrait_cancel_summary.setObjectName("BentoSecondaryBtn")
        self.btn_portrait_cancel_summary.setFixedHeight(24)
        self.btn_portrait_cancel_summary.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_portrait_cancel_summary.clicked.connect(self._on_cancel_portrait_summary_clicked)
        ps_edit_btns.addWidget(self.btn_portrait_cancel_summary, 1)
        ps_edit_l.addLayout(ps_edit_btns)
        self.portrait_summary_editor_box.hide()
        ps_l.addWidget(self.portrait_summary_editor_box)

        portrait_btn_row = QHBoxLayout()
        portrait_btn_row.setContentsMargins(0, 2, 0, 0)
        portrait_btn_row.setSpacing(6)
        self.btn_portrait_edit_summary = QPushButton("ИЗМЕНИТЬ", portrait_summary_cell)
        self.btn_portrait_edit_summary.setObjectName("BentoSecondaryBtn")
        self.btn_portrait_edit_summary.setFixedHeight(24)
        self.btn_portrait_edit_summary.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_portrait_edit_summary.clicked.connect(self._on_edit_portrait_summary_clicked)
        portrait_btn_row.addWidget(self.btn_portrait_edit_summary, 1)

        self.btn_portrait_refresh = QPushButton("ОБНОВИТЬ", portrait_summary_cell)
        self.btn_portrait_refresh.setObjectName("BentoSecondaryBtn")
        self.btn_portrait_refresh.setFixedHeight(24)
        self.btn_portrait_refresh.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_portrait_refresh.clicked.connect(lambda: self.refresh_portrait_ui(reload_disk=True))
        portrait_btn_row.addWidget(self.btn_portrait_refresh, 1)

        self.btn_portrait_clear = QPushButton("ОЧИСТИТЬ", portrait_summary_cell)
        self.btn_portrait_clear.setObjectName("BentoActionBtn")
        self.btn_portrait_clear.setProperty("compact", True)
        self.btn_portrait_clear.setFixedHeight(24)
        self.btn_portrait_clear.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_portrait_clear.clicked.connect(self._on_clear_portrait_clicked)
        portrait_btn_row.addWidget(self.btn_portrait_clear, 1)
        ps_l.addLayout(portrait_btn_row)

        self.card_user.add_widget(portrait_summary_cell)

        add_fact_cell = QFrame(self.card_user.content_widget)
        add_fact_cell.setObjectName("BentoCell")
        af_l = QVBoxLayout(add_fact_cell)
        af_l.setContentsMargins(10, 8, 10, 8)
        af_l.setSpacing(6)

        lbl_af_hdr = QLabel("ДОБАВИТЬ ФАКТ О СЕБЕ")
        lbl_af_hdr.setObjectName("BentoCellTitle")
        lbl_af_hdr.setFont(QFont(self.font_family, 8))
        af_l.addWidget(lbl_af_hdr)

        self.input_portrait_fact = QLineEdit(add_fact_cell)
        self.input_portrait_fact.setObjectName("SettingInput")
        self.input_portrait_fact.setFont(QFont(self.font_family, 9))
        self.input_portrait_fact.setFixedHeight(28)
        self.input_portrait_fact.setPlaceholderText("Например: Люблю крепкий кофе и пишу на Python")
        self.input_portrait_fact.returnPressed.connect(self._on_add_portrait_fact)
        af_l.addWidget(self.input_portrait_fact)

        af_ctrl_row = QHBoxLayout()
        af_ctrl_row.setContentsMargins(0, 0, 0, 0)
        af_ctrl_row.setSpacing(6)
        self.combo_portrait_category = NoScrollComboBox(add_fact_cell)
        self.combo_portrait_category.setObjectName("SettingCombo")
        self.combo_portrait_category.setFixedHeight(26)
        self.combo_portrait_category.setMinimumWidth(0)
        self.combo_portrait_category.addItem("Авто-категория", "")
        from core.nlp.generative.memory import CATEGORY_TITLES, MEMORY_CATEGORIES
        for cat_key in MEMORY_CATEGORIES:
            self.combo_portrait_category.addItem(CATEGORY_TITLES.get(cat_key, cat_key), cat_key)
        af_ctrl_row.addWidget(self.combo_portrait_category, 1)

        self.btn_portrait_add_fact = QPushButton("+ ДОБАВИТЬ", add_fact_cell)
        self.btn_portrait_add_fact.setObjectName("BentoActionBtn")
        self.btn_portrait_add_fact.setProperty("compact", True)
        self.btn_portrait_add_fact.setFixedHeight(26)
        self.btn_portrait_add_fact.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_portrait_add_fact.clicked.connect(self._on_add_portrait_fact)
        af_ctrl_row.addWidget(self.btn_portrait_add_fact, 0)
        af_l.addLayout(af_ctrl_row)

        self.card_user.add_widget(add_fact_cell)

        self.portrait_items_container = QWidget(self.card_user.content_widget)
        self.portrait_items_layout = QVBoxLayout(self.portrait_items_container)
        self.portrait_items_layout.setContentsMargins(0, 0, 0, 0)
        self.portrait_items_layout.setSpacing(6)
        self.card_user.add_widget(self.portrait_items_container)

        scroll_layout.addWidget(self.card_user)

        self.card_sys = BentoCard("СИСТЕМНОЕ ЯДРО", self.font_family, self, expanded=False)

        row_sys_top = QHBoxLayout()
        row_sys_top.setSpacing(8)

        cell_auto = QFrame(self.card_sys.content_widget)
        cell_auto.setObjectName("BentoCell")
        cell_auto_l = QHBoxLayout(cell_auto)
        cell_auto_l.setContentsMargins(8, 6, 8, 6)
        lbl_auto = QLabel("Автостарт")
        lbl_auto.setObjectName("ToggleLabel")
        lbl_auto.setFont(QFont(self.font_family, 10))
        cell_auto_l.addWidget(lbl_auto)
        cell_auto_l.addStretch()
        cell_auto_l.addWidget(self._create_hint_button("autostart"))
        self.autostart_toggle = ModernToggle(parent=cell_auto)
        cell_auto_l.addWidget(self.autostart_toggle)
        row_sys_top.addWidget(cell_auto, 1)

        cell_theme = QFrame(self.card_sys.content_widget)
        cell_theme.setObjectName("BentoCell")
        cell_theme_l = QHBoxLayout(cell_theme)
        cell_theme_l.setContentsMargins(8, 6, 8, 6)
        lbl_theme = QLabel("Тема")
        lbl_theme.setObjectName("ToggleLabel")
        lbl_theme.setFont(QFont(self.font_family, 10))
        cell_theme_l.addWidget(lbl_theme)
        cell_theme_l.addStretch()
        cell_theme_l.addWidget(self._create_hint_button("theme"))
        self.theme_combo = NoScrollComboBox(cell_theme)
        self.theme_combo.setObjectName("SettingCombo")
        self.theme_combo.setFont(QFont(self.font_family, 9))
        self.theme_combo.setFixedWidth(84)
        self.theme_combo.addItem("Тёмная", "dark")
        self.theme_combo.addItem("Светлая", "light")
        cell_theme_l.addWidget(self.theme_combo)
        row_sys_top.addWidget(cell_theme, 1)

        self.card_sys.add_layout(row_sys_top)

        row_chatty = QFrame(self.card_sys.content_widget)
        row_chatty.setObjectName("BentoCell")
        row_chatty_l = QHBoxLayout(row_chatty)
        row_chatty_l.setContentsMargins(8, 6, 8, 6)
        row_chatty_l.setSpacing(6)
        lbl_chatty = QLabel("Инициативность Акиры")
        lbl_chatty.setObjectName("ToggleLabel")
        lbl_chatty.setFont(QFont(self.font_family, 10))
        row_chatty_l.addWidget(lbl_chatty)
        row_chatty_l.addStretch()
        row_chatty_l.addWidget(self._create_hint_button("chattiness_mode"))
        self.chattiness_combo = NoScrollComboBox(row_chatty)
        self.chattiness_combo.setObjectName("SettingCombo")
        self.chattiness_combo.setFont(QFont(self.font_family, 9))
        self.chattiness_combo.setFixedWidth(105)
        self.chattiness_combo.addItem("Тихоня", "quiet")
        self.chattiness_combo.addItem("Баланс", "balanced")
        self.chattiness_combo.addItem("Болтушка", "chatty")
        row_chatty_l.addWidget(self.chattiness_combo)
        self.card_sys.add_widget(row_chatty)

        row_vol = QFrame(self.card_sys.content_widget)
        row_vol.setObjectName("BentoCell")
        row_vol_l = QHBoxLayout(row_vol)
        row_vol_l.setContentsMargins(8, 6, 8, 6)
        self.lbl_vol_title = QLabel("Голос: 100%")
        self.lbl_vol_title.setObjectName("ToggleLabel")
        self.lbl_vol_title.setFont(QFont(self.font_family, 10))
        row_vol_l.addWidget(self.lbl_vol_title)
        row_vol_l.addStretch()
        self.voice_slider = QSlider(Qt.Orientation.Horizontal, row_vol)
        self.voice_slider.setObjectName("VoiceSlider")
        self.voice_slider.setRange(0, 100)
        self.voice_slider.setValue(100)
        self.voice_slider.setFixedWidth(130)
        self.voice_slider.setCursor(Qt.CursorShape.PointingHandCursor)
        self.voice_slider.valueChanged.connect(self._on_volume_slider_changed)
        row_vol_l.addWidget(self.voice_slider)
        self.card_sys.add_widget(row_vol)

        row_cinema = QFrame(self.card_sys.content_widget)
        row_cinema.setObjectName("BentoCell")
        row_cinema_l = QHBoxLayout(row_cinema)
        row_cinema_l.setContentsMargins(8, 6, 8, 6)
        row_cinema_l.setSpacing(6)
        lbl_cinema = QLabel("Управление кинотеатром")
        lbl_cinema.setObjectName("ToggleLabel")
        lbl_cinema.setFont(QFont(self.font_family, 10))
        row_cinema_l.addWidget(lbl_cinema)
        row_cinema_l.addStretch()
        row_cinema_l.addWidget(self._create_hint_button("cinema_voice_control"))
        self.cinema_voice_toggle = ModernToggle(parent=row_cinema)
        row_cinema_l.addWidget(self.cinema_voice_toggle)
        self.card_sys.add_widget(row_cinema)

        row_alarm = QFrame(self.card_sys.content_widget)
        row_alarm.setObjectName("BentoCell")
        row_alarm_l = QHBoxLayout(row_alarm)
        row_alarm_l.setContentsMargins(8, 6, 8, 6)
        lbl_al = QLabel("Будильник")
        lbl_al.setObjectName("ToggleLabel")
        lbl_al.setFont(QFont(self.font_family, 10))
        row_alarm_l.addWidget(lbl_al)
        row_alarm_l.addStretch()

        self.btn_preview_alarm = QPushButton("ТЕСТ", row_alarm)
        self.btn_preview_alarm.setObjectName("BentoSecondaryBtn")
        self.btn_preview_alarm.setFixedSize(46, 22)
        self.btn_preview_alarm.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_preview_alarm.setFont(QFont(self.font_family, 8, ))
        self.btn_preview_alarm.clicked.connect(self._toggle_preview_alarm)
        row_alarm_l.addWidget(self.btn_preview_alarm)

        self.btn_choose_custom_alarm = QPushButton("ОБЗОР", row_alarm)
        self.btn_choose_custom_alarm.setObjectName("BentoSecondaryBtn")
        self.btn_choose_custom_alarm.setFixedSize(48, 22)
        self.btn_choose_custom_alarm.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_choose_custom_alarm.setFont(QFont(self.font_family, 8, ))
        self.btn_choose_custom_alarm.clicked.connect(self._choose_custom_alarm_file)
        self.btn_choose_custom_alarm.hide()
        row_alarm_l.addWidget(self.btn_choose_custom_alarm)

        self.lbl_alarm_status = QLabel("", row_alarm)
        self.lbl_alarm_status.setFont(QFont(self.font_family, 8, ))
        self.lbl_alarm_status.setFixedWidth(96)
        self.lbl_alarm_status.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.lbl_alarm_status.hide()
        row_alarm_l.addWidget(self.lbl_alarm_status)

        self.alarm_sound_combo = NoScrollComboBox(row_alarm)
        self.alarm_sound_combo.setObjectName("SettingCombo")
        self.alarm_sound_combo.setFont(QFont(self.font_family, 9))
        self.alarm_sound_combo.setFixedWidth(105)
        for name, key in [("Сигнал 1", "alarm_1"), ("Сигнал 2", "alarm_2"), ("Сигнал 3", "alarm_3"), ("Свой трек", "custom")]:
            self.alarm_sound_combo.addItem(name, key)
        self.alarm_sound_combo.currentIndexChanged.connect(self._on_alarm_combo_changed)
        row_alarm_l.addWidget(self.alarm_sound_combo)
        self.card_sys.add_widget(row_alarm)

        row_tg = QFrame(self.card_sys.content_widget)
        row_tg.setObjectName("BentoCell")
        row_tg_l = QHBoxLayout(row_tg)
        row_tg_l.setContentsMargins(8, 6, 8, 6)
        lbl_t = QLabel("Telegram")
        lbl_t.setObjectName("ToggleLabel")
        lbl_t.setFont(QFont(self.font_family, 10))
        row_tg_l.addWidget(lbl_t)
        row_tg_l.addStretch()
        row_tg_l.addWidget(self._create_guide_button("telegram_pair"))
        self.pair_btn = QPushButton("QR", row_tg)
        self.pair_btn.setObjectName("BentoActionBtn")
        self.pair_btn.setFixedSize(34, 22)
        self.pair_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self.pair_btn.clicked.connect(self._open_telegram_pairing)
        row_tg_l.addWidget(self.pair_btn)
        self.card_sys.add_widget(row_tg)

        scroll_layout.addWidget(self.card_sys)

        self.card_modes = BentoCard("ПРОФИЛИ ДЕЙСТВИЙ", self.font_family, self, expanded=False)
        grid_modes = QHBoxLayout()
        grid_modes.setSpacing(8)

        cell_work = QFrame(self.card_modes.content_widget)
        cell_work.setObjectName("BentoCell")
        cell_work_l = QVBoxLayout(cell_work)
        cell_work_l.setContentsMargins(8, 8, 8, 8)
        cell_work_l.setSpacing(4)
        t_work = QLabel("РАБОТА")
        t_work.setObjectName("BentoCellTitle")
        t_work.setFont(QFont(self.font_family, 10, ))
        cell_work_l.addWidget(t_work)
        self.lbl_work_status = QLabel("не настроен")
        self.lbl_work_status.setObjectName("BentoStatusIdle")
        cell_work_l.addWidget(self.lbl_work_status)
        btn_w = QPushButton("НАСТРОИТЬ", cell_work)
        btn_w.setObjectName("BentoActionBtn")
        btn_w.setCursor(Qt.CursorShape.PointingHandCursor)
        btn_w.clicked.connect(self._open_work_mode_setup)
        cell_work_l.addWidget(btn_w)
        grid_modes.addWidget(cell_work, 1)

        cell_rest = QFrame(self.card_modes.content_widget)
        cell_rest.setObjectName("BentoCell")
        cell_rest_l = QVBoxLayout(cell_rest)
        cell_rest_l.setContentsMargins(8, 8, 8, 8)
        cell_rest_l.setSpacing(4)
        t_rest = QLabel("ОТДЫХ")
        t_rest.setObjectName("BentoCellTitle")
        t_rest.setFont(QFont(self.font_family, 10, ))
        cell_rest_l.addWidget(t_rest)
        self.lbl_rest_status = QLabel("не настроен")
        self.lbl_rest_status.setObjectName("BentoStatusIdle")
        cell_rest_l.addWidget(self.lbl_rest_status)
        btn_r = QPushButton("НАСТРОИТЬ", cell_rest)
        btn_r.setObjectName("BentoActionBtn")
        btn_r.setCursor(Qt.CursorShape.PointingHandCursor)
        btn_r.clicked.connect(self._open_rest_mode_setup)
        cell_rest_l.addWidget(btn_r)
        grid_modes.addWidget(cell_rest, 1)

        self.card_modes.add_layout(grid_modes)
        scroll_layout.addWidget(self.card_modes)

        self.card_bio = BentoCard("БИОМЕТРИЯ И НЕЙРО-СЕНСОРЫ", self.font_family, self, expanded=False)

        cell_voice = QFrame(self.card_bio.content_widget)
        cell_voice.setObjectName("BentoCell")
        cell_voice_l = QVBoxLayout(cell_voice)
        cell_voice_l.setContentsMargins(8, 8, 8, 8)
        cell_voice_l.setSpacing(6)

        row_v_head = QHBoxLayout()
        lbl_v_id = QLabel("VOICE ID")
        lbl_v_id.setObjectName("BentoCellTitle")
        lbl_v_id.setFont(QFont(self.font_family, 10, ))
        row_v_head.addWidget(lbl_v_id)
        row_v_head.addStretch()
        row_v_head.addWidget(self._create_hint_button("voice_id"))
        cell_voice_l.addLayout(row_v_head)

        self.lbl_vp_status = QLabel("Слепок: не записан")
        self.lbl_vp_status.setObjectName("BentoStatusIdle")
        self.lbl_vp_status.setWordWrap(True)
        cell_voice_l.addWidget(self.lbl_vp_status)

        row_v_btns = QHBoxLayout()
        row_v_btns.setSpacing(6)
        self.btn_enroll_owner = QPushButton("ЗАПИСАТЬ", cell_voice)
        self.btn_enroll_owner.setObjectName("BentoActionBtn")
        self.btn_enroll_owner.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_enroll_owner.clicked.connect(self._open_enroll_owner)
        row_v_btns.addWidget(self.btn_enroll_owner, 1)

        self.btn_add_friend = QPushButton("+ ДОСТУП", cell_voice)
        self.btn_add_friend.setObjectName("BentoSecondaryBtn")
        self.btn_add_friend.setFixedHeight(22)
        self.btn_add_friend.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_add_friend.setFont(QFont(self.font_family, 8, ))
        self.btn_add_friend.clicked.connect(self._open_enroll_friend)
        row_v_btns.addWidget(self.btn_add_friend, 1)
        cell_voice_l.addLayout(row_v_btns)

        self.card_bio.add_widget(cell_voice)

        cell_face = QFrame(self.card_bio.content_widget)
        cell_face.setObjectName("BentoCell")
        cell_face_l = QVBoxLayout(cell_face)
        cell_face_l.setContentsMargins(8, 8, 8, 8)
        cell_face_l.setSpacing(6)

        row_face = QHBoxLayout()
        row_face.setContentsMargins(0, 0, 0, 0)
        row_face.setSpacing(6)
        lbl_face = QLabel("FACE ID")
        lbl_face.setObjectName("BentoCellTitle")
        lbl_face.setFont(QFont(self.font_family, 9))
        row_face.addWidget(lbl_face)
        row_face.addStretch()
        row_face.addWidget(self._create_hint_button("face_recognition"))
        self.face_rec_toggle = ModernToggle(parent=cell_face)
        row_face.addWidget(self.face_rec_toggle)
        cell_face_l.addLayout(row_face)

        row_face_btns = QHBoxLayout()
        row_face_btns.setSpacing(6)

        self.btn_manage_faces = QPushButton("ПОДКЛЮЧИТЬ", cell_face)
        self.btn_manage_faces.setObjectName("BentoActionBtn")
        self.btn_manage_faces.setFixedHeight(22)
        self.btn_manage_faces.setFont(QFont(self.font_family, 8, ))
        self.btn_manage_faces.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_manage_faces.clicked.connect(self._open_face_manager)
        row_face_btns.addWidget(self.btn_manage_faces, 1)

        cell_face_l.addLayout(row_face_btns)
        self.card_bio.add_widget(cell_face)

        cell_sensors = QFrame(self.card_bio.content_widget)
        cell_sensors.setObjectName("BentoCell")
        cell_sensors_l = QVBoxLayout(cell_sensors)
        cell_sensors_l.setContentsMargins(8, 8, 8, 8)
        cell_sensors_l.setSpacing(6)

        lbl_sens_hdr = QLabel("НЕЙРО-СЕНСОРЫ И ЗРЕНИЕ")
        lbl_sens_hdr.setObjectName("BentoCellTitle")
        lbl_sens_hdr.setFont(QFont(self.font_family, 8))
        cell_sensors_l.addWidget(lbl_sens_hdr)

        row_eye = QHBoxLayout()
        row_eye.setContentsMargins(0, 0, 0, 0)
        row_eye.setSpacing(6)
        lbl_eye = QLabel("Усталость глаз")
        lbl_eye.setObjectName("ToggleLabel")
        lbl_eye.setFont(QFont(self.font_family, 9))
        row_eye.addWidget(lbl_eye, 1)
        row_eye.addWidget(self._create_hint_button("eye_tracking"))
        self.eye_tracking_toggle = ModernToggle(parent=cell_sensors)
        row_eye.addWidget(self.eye_tracking_toggle)
        cell_sensors_l.addLayout(row_eye)

        row_gest = QHBoxLayout()
        row_gest.setContentsMargins(0, 0, 0, 0)
        row_gest.setSpacing(6)
        lbl_g = QLabel("Жесты руками")
        lbl_g.setObjectName("ToggleLabel")
        lbl_g.setFont(QFont(self.font_family, 9))
        row_gest.addWidget(lbl_g, 1)
        row_gest.addWidget(self._create_hint_button("gestures"))
        self.gestures_toggle = ModernToggle(parent=cell_sensors)
        row_gest.addWidget(self.gestures_toggle)
        cell_sensors_l.addLayout(row_gest)

        self.bio_divider = QFrame(cell_sensors)
        self.bio_divider.setObjectName("BioDivider")
        self.bio_divider.setFixedHeight(1)
        cell_sensors_l.addWidget(self.bio_divider)

        row_live_vis = QHBoxLayout()
        row_live_vis.setContentsMargins(0, 0, 0, 0)
        row_live_vis.setSpacing(6)
        lbl_live_vis = QLabel("Живое зрение")
        lbl_live_vis.setObjectName("ToggleLabel")
        lbl_live_vis.setWordWrap(True)
        lbl_live_vis.setMinimumWidth(0)
        lbl_live_vis.setFont(QFont(self.font_family, 9))
        row_live_vis.addWidget(lbl_live_vis, 1)
        row_live_vis.addWidget(self._create_hint_button("live_vision"))
        self.live_vision_toggle = ModernToggle(parent=cell_sensors)
        row_live_vis.addWidget(self.live_vision_toggle)
        cell_sensors_l.addLayout(row_live_vis)

        row_live_amb = QHBoxLayout()
        row_live_amb.setContentsMargins(0, 0, 0, 0)
        row_live_amb.setSpacing(6)
        lbl_live_amb = QLabel("Фоновое наблюдение")
        lbl_live_amb.setObjectName("ToggleLabel")
        lbl_live_amb.setWordWrap(True)
        lbl_live_amb.setMinimumWidth(0)
        lbl_live_amb.setFont(QFont(self.font_family, 9))
        row_live_amb.addWidget(lbl_live_amb, 1)
        row_live_amb.addWidget(self._create_hint_button("live_vision_ambient"))
        self.live_vision_ambient_toggle = ModernToggle(parent=cell_sensors)
        row_live_amb.addWidget(self.live_vision_ambient_toggle)
        cell_sensors_l.addLayout(row_live_amb)

        self.card_bio.add_widget(cell_sensors)
        scroll_layout.addWidget(self.card_bio)

        self.card_cloud = BentoCard("ИНТЕГРАЦИИ И СЕРВИСЫ", self.font_family, self, expanded=False)

        def _make_service_cell(title, guide_key, hint_key, status_lbl, btn, cell_widget=None, parent_widget=None):
            cell = cell_widget if cell_widget is not None else QFrame(parent_widget or self.card_cloud.content_widget)
            cell.setObjectName("BentoCell")
            cell.setMinimumWidth(0)
            l = QHBoxLayout(cell)
            l.setContentsMargins(6, 5, 6, 5)
            l.setSpacing(3)

            info_col = QVBoxLayout()
            info_col.setContentsMargins(0, 0, 0, 0)
            info_col.setSpacing(2)
            t = QLabel(title)
            t.setObjectName("BentoCellTitle")
            t.setFont(QFont(self.font_family, 8))
            t.setWordWrap(True)
            t.setMinimumWidth(0)
            t.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Preferred)
            info_col.addWidget(t)
            status_lbl.setWordWrap(True)
            status_lbl.setMinimumWidth(0)
            status_lbl.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Preferred)
            info_col.addWidget(status_lbl)
            l.addLayout(info_col, 1)

            guide_btn = self._create_guide_button(guide_key)
            hint_btn = self._create_hint_button(hint_key)
            l.addWidget(guide_btn, 0, Qt.AlignmentFlag.AlignVCenter)
            l.addWidget(hint_btn, 0, Qt.AlignmentFlag.AlignVCenter)
            btn.setParent(cell)
            btn.setProperty("compact", True)
            btn.setFixedHeight(20)
            l.addWidget(btn, 0, Qt.AlignmentFlag.AlignVCenter)
            return cell

        self.group_ai_ide = IntegrationSubGroup("НЕЙРОСЕТИ И IDE", self.font_family, self.card_cloud.content_widget, expanded=False)
        self.group_ai_ide.toggled.connect(self._on_integration_subgroup_toggled)
        self.group_ai_ide.height_changed.connect(self._on_integration_subgroup_height_changed)

        self.lbl_routerai_status = QLabel("НЕ ПОДКЛЮЧЕН")
        self.lbl_routerai_status.setObjectName("BentoStatusIdle")
        self.btn_routerai_auth = QPushButton("ПОДКЛЮЧИТЬ")
        self.btn_routerai_auth.setObjectName("BentoActionBtn")
        self.btn_routerai_auth.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_routerai_auth.clicked.connect(self._open_routerai_auth)
        self.group_ai_ide.add_widget(
            _make_service_cell("ROUTERAI", "routerai", "routerai", self.lbl_routerai_status, self.btn_routerai_auth, parent_widget=self.group_ai_ide.content_widget)
        )

        self.lbl_gigachat_status = QLabel("НЕ ПРИВЯЗАН")
        self.lbl_gigachat_status.setObjectName("BentoStatusIdle")
        self.btn_gigachat_auth = QPushButton("НАСТРОИТЬ")
        self.btn_gigachat_auth.setObjectName("BentoActionBtn")
        self.btn_gigachat_auth.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_gigachat_auth.clicked.connect(self._open_gigachat_auth)
        self.group_ai_ide.add_widget(
            _make_service_cell("GIGACHAT AI", "gigachat", "gigachat", self.lbl_gigachat_status, self.btn_gigachat_auth, parent_widget=self.group_ai_ide.content_widget)
        )

        self.lbl_ide_bridge_status = QLabel("ОСТАНОВЛЕН")
        self.lbl_ide_bridge_status.setObjectName("BentoStatusIdle")
        self.btn_ide_bridge_copy = QPushButton("КОПИРОВАТЬ")
        self.btn_ide_bridge_copy.setObjectName("BentoActionBtn")
        self.btn_ide_bridge_copy.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_ide_bridge_copy.clicked.connect(self._copy_ide_bridge_url)
        self.group_ai_ide.add_widget(
            _make_service_cell("IDE BRIDGE (VS CODE / IDE)", "ide_bridge", "ide_bridge", self.lbl_ide_bridge_status, self.btn_ide_bridge_copy, parent_widget=self.group_ai_ide.content_widget)
        )
        self.card_cloud.add_widget(self.group_ai_ide)

        self.group_music = IntegrationSubGroup("МУЗЫКА", self.font_family, self.card_cloud.content_widget, expanded=False)
        self.group_music.toggled.connect(self._on_integration_subgroup_toggled)
        self.group_music.height_changed.connect(self._on_integration_subgroup_height_changed)

        self.lbl_ya_status = QLabel("НЕ ПРИВЯЗАН")
        self.lbl_ya_status.setObjectName("BentoStatusIdle")
        self.btn_ya_auth = QPushButton("ВОЙТИ")
        self.btn_ya_auth.setObjectName("BentoActionBtn")
        self.btn_ya_auth.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_ya_auth.clicked.connect(self._open_yandex_auth)
        self.cell_yandex_music = MusicServiceCard("yandex", self.group_music.content_widget)
        self.cell_yandex_music.clicked.connect(lambda svc: self._set_music_service(svc, save=True))
        _make_service_cell("ЯНДЕКС МУЗЫКА", "yandex", "yandex", self.lbl_ya_status, self.btn_ya_auth, cell_widget=self.cell_yandex_music)
        self.group_music.add_widget(self.cell_yandex_music)

        self.lbl_spotify_status = QLabel("НЕ ПРИВЯЗАН")
        self.lbl_spotify_status.setObjectName("BentoStatusIdle")
        self.btn_spotify_auth = QPushButton("ВОЙТИ")
        self.btn_spotify_auth.setObjectName("BentoActionBtn")
        self.btn_spotify_auth.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_spotify_auth.clicked.connect(self._open_spotify_auth)
        self.btn_spotify_disconnect = QPushButton("✕")
        self.btn_spotify_disconnect.setObjectName("BentoActionBtn")
        self.btn_spotify_disconnect.setProperty("compact", True)
        self.btn_spotify_disconnect.setFixedSize(22, 20)
        self.btn_spotify_disconnect.setToolTip("Отвязать Spotify")
        self.btn_spotify_disconnect.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_spotify_disconnect.clicked.connect(self._disconnect_spotify)
        self.btn_spotify_disconnect.hide()
        self.cell_spotify = MusicServiceCard("spotify", self.group_music.content_widget)
        self.cell_spotify.clicked.connect(lambda svc: self._set_music_service(svc, save=True))
        _make_service_cell("SPOTIFY", "spotify", "spotify", self.lbl_spotify_status, self.btn_spotify_auth, cell_widget=self.cell_spotify)
        self.cell_spotify.layout().addWidget(self.btn_spotify_disconnect, 0, Qt.AlignmentFlag.AlignVCenter)
        self.group_music.add_widget(self.cell_spotify)
        self.card_cloud.add_widget(self.group_music)

        self.group_smart_home = IntegrationSubGroup("УМНЫЙ ДОМ", self.font_family, self.card_cloud.content_widget, expanded=False)
        self.group_smart_home.toggled.connect(self._on_integration_subgroup_toggled)
        self.group_smart_home.height_changed.connect(self._on_integration_subgroup_height_changed)

        self.lbl_ya_iot_status = QLabel("НЕ ПРИВЯЗАН")
        self.lbl_ya_iot_status.setObjectName("BentoStatusIdle")
        self.btn_ya_iot_auth = QPushButton("ВОЙТИ")
        self.btn_ya_iot_auth.setObjectName("BentoActionBtn")
        self.btn_ya_iot_auth.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_ya_iot_auth.clicked.connect(self._open_yandex_iot_auth)
        self.group_smart_home.add_widget(
            _make_service_cell("ДОМ С АЛИСОЙ", "yandex_iot", "yandex_iot", self.lbl_ya_iot_status, self.btn_ya_iot_auth, parent_widget=self.group_smart_home.content_widget)
        )
        self.card_cloud.add_widget(self.group_smart_home)

        self.integration_subgroups = [
            self.group_ai_ide,
            self.group_music,
            self.group_smart_home,
        ]

        scroll_layout.addWidget(self.card_cloud)

        self.card_finops = BentoCard("КОНТРОЛЬ РАСХОДОВ И БЮДЖЕТА", self.font_family, self, expanded=False)

        stats_cell = QFrame(self.card_finops.content_widget)
        stats_cell.setObjectName("BentoCell")
        stats_cell.setMinimumWidth(0)
        stats_l = QVBoxLayout(stats_cell)
        stats_l.setContentsMargins(10, 8, 10, 8)
        stats_l.setSpacing(5)

        lbl_stats_hdr = QLabel("СТАТИСТИКА РАСХОДОВ И КЭША")
        lbl_stats_hdr.setObjectName("BentoCellTitle")
        lbl_stats_hdr.setFont(QFont(self.font_family, 8))
        stats_l.addWidget(lbl_stats_hdr)

        self.lbl_finops_alert = QLabel("")
        self.lbl_finops_alert.setWordWrap(True)
        self.lbl_finops_alert.setMinimumWidth(0)
        self.lbl_finops_alert.setFont(QFont(self.font_family, 8))
        self.lbl_finops_alert.setStyleSheet(
            "color: #ff6b6b; background-color: rgba(255, 107, 107, 0.12);"
            " border: 1px solid rgba(255, 107, 107, 0.35); border-radius: 6px; padding: 5px 8px;"
        )
        self.lbl_finops_alert.hide()
        stats_l.addWidget(self.lbl_finops_alert)

        self.lbl_finops_today = QLabel("Сегодня: 0.00 ₽ · 0.0 тыс. ток. (кэш 0.0%)")
        self.lbl_finops_today.setObjectName("BentoStatusActive")
        self.lbl_finops_today.setWordWrap(True)
        self.lbl_finops_today.setMinimumWidth(0)
        self.lbl_finops_today.setFont(QFont(self.font_family, 9))
        stats_l.addWidget(self.lbl_finops_today)

        self.lbl_finops_month = QLabel("За 30 дней: 0.00 ₽ · IDE Bridge: 0.00 ₽ | Акира: 0.00 ₽")
        self.lbl_finops_month.setObjectName("BentoStatusIdle")
        self.lbl_finops_month.setWordWrap(True)
        self.lbl_finops_month.setMinimumWidth(0)
        self.lbl_finops_month.setFont(QFont(self.font_family, 8))
        stats_l.addWidget(self.lbl_finops_month)

        self.lbl_finops_session = QLabel("Текущая сессия: 0.00 ₽ | IDE: 0.00 ₽")
        self.lbl_finops_session.setObjectName("BentoStatusIdle")
        self.lbl_finops_session.setWordWrap(True)
        self.lbl_finops_session.setMinimumWidth(0)
        self.lbl_finops_session.setFont(QFont(self.font_family, 8))
        stats_l.addWidget(self.lbl_finops_session)

        self.card_finops.add_widget(stats_cell)

        limits_cell = QFrame(self.card_finops.content_widget)
        limits_cell.setObjectName("BentoCell")
        limits_cell.setMinimumWidth(0)
        limits_l = QVBoxLayout(limits_cell)
        limits_l.setContentsMargins(10, 8, 10, 8)
        limits_l.setSpacing(6)

        lbl_lim_hdr = QLabel("ЛИМИТЫ БЮДЖЕТА")
        lbl_lim_hdr.setObjectName("BentoCellTitle")
        lbl_lim_hdr.setFont(QFont(self.font_family, 8))
        limits_l.addWidget(lbl_lim_hdr)

        daily_row = QHBoxLayout()
        daily_row.setContentsMargins(0, 0, 0, 0)
        daily_row.setSpacing(8)
        lbl_daily_lim = QLabel("Дневной лимит (₽):")
        lbl_daily_lim.setObjectName("ToggleLabel")
        lbl_daily_lim.setFont(QFont(self.font_family, 9))
        daily_row.addWidget(lbl_daily_lim, 1)
        self.input_daily_budget = QLineEdit(limits_cell)
        self.input_daily_budget.setObjectName("SettingInput")
        self.input_daily_budget.setFont(QFont(self.font_family, 9))
        self.input_daily_budget.setFixedSize(78, 26)
        self.input_daily_budget.setAlignment(Qt.AlignmentFlag.AlignRight)
        self.input_daily_budget.setPlaceholderText("50")
        daily_row.addWidget(self.input_daily_budget, 0)
        limits_l.addLayout(daily_row)

        ide_row = QHBoxLayout()
        ide_row.setContentsMargins(0, 0, 0, 0)
        ide_row.setSpacing(8)
        lbl_ide_lim = QLabel("Лимит сессии IDE (₽):")
        lbl_ide_lim.setObjectName("ToggleLabel")
        lbl_ide_lim.setFont(QFont(self.font_family, 9))
        ide_row.addWidget(lbl_ide_lim, 1)
        self.input_ide_budget = QLineEdit(limits_cell)
        self.input_ide_budget.setObjectName("SettingInput")
        self.input_ide_budget.setFont(QFont(self.font_family, 9))
        self.input_ide_budget.setFixedSize(78, 26)
        self.input_ide_budget.setAlignment(Qt.AlignmentFlag.AlignRight)
        self.input_ide_budget.setPlaceholderText("25")
        ide_row.addWidget(self.input_ide_budget, 0)
        limits_l.addLayout(ide_row)

        finops_btn_row = QHBoxLayout()
        finops_btn_row.setContentsMargins(0, 2, 0, 0)
        finops_btn_row.setSpacing(6)
        self.btn_finops_reset_session = QPushButton("СБРОСИТЬ СЕССИЮ", limits_cell)
        self.btn_finops_reset_session.setObjectName("BentoSecondaryBtn")
        self.btn_finops_reset_session.setFixedHeight(24)
        self.btn_finops_reset_session.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_finops_reset_session.clicked.connect(self._on_finops_reset_session_clicked)
        finops_btn_row.addWidget(self.btn_finops_reset_session, 1)

        self.btn_finops_refresh = QPushButton("ОБНОВИТЬ", limits_cell)
        self.btn_finops_refresh.setObjectName("BentoSecondaryBtn")
        self.btn_finops_refresh.setFixedHeight(24)
        self.btn_finops_refresh.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_finops_refresh.clicked.connect(self.refresh_finops_ui)
        finops_btn_row.addWidget(self.btn_finops_refresh, 1)
        limits_l.addLayout(finops_btn_row)

        self.btn_finops_continue = QPushButton("ПРОДОЛЖИТЬ СЕГОДНЯ", limits_cell)
        self.btn_finops_continue.setObjectName("BentoActionBtn")
        self.btn_finops_continue.setProperty("compact", "true")
        self.btn_finops_continue.setFixedHeight(26)
        self.btn_finops_continue.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_finops_continue.clicked.connect(self._on_finops_continue_today_clicked)
        self.btn_finops_continue.hide()
        limits_l.addWidget(self.btn_finops_continue)

        self.card_finops.add_widget(limits_cell)
        scroll_layout.addWidget(self.card_finops)

        self.card_support = BentoCard("ПОДДЕРЖКА", self.font_family, self, expanded=False)
        lbl_support_desc = QLabel("Если есть вопросы, идеи или найден баг — напиши автору:")
        lbl_support_desc.setObjectName("ToggleLabel")
        lbl_support_desc.setFont(QFont(self.font_family, 9))
        lbl_support_desc.setWordWrap(True)
        self.card_support.add_widget(lbl_support_desc)

        support_row = QHBoxLayout()
        support_row.setContentsMargins(0, 2, 0, 0)
        support_row.setSpacing(6)

        cell_vk = QFrame(self.card_support.content_widget)
        cell_vk.setObjectName("BentoCell")
        vk_l = QVBoxLayout(cell_vk)
        vk_l.setContentsMargins(8, 7, 8, 7)
        vk_l.setSpacing(4)
        lbl_vk_title = QLabel("VK")
        lbl_vk_title.setObjectName("BentoCellTitle")
        lbl_vk_title.setFont(QFont(self.font_family, 8))
        vk_l.addWidget(lbl_vk_title)
        self.lbl_support_vk = QLabel("@raccoonkich")
        self.lbl_support_vk.setObjectName("BentoStatusActive")
        self.lbl_support_vk.setFont(QFont(self.font_family, 9))
        vk_l.addWidget(self.lbl_support_vk)
        self.btn_support_vk = QPushButton("НАПИСАТЬ", cell_vk)
        self.btn_support_vk.setObjectName("BentoActionBtn")
        self.btn_support_vk.setProperty("compact", "true")
        self.btn_support_vk.setFixedHeight(24)
        self.btn_support_vk.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_support_vk.clicked.connect(
            lambda: QDesktopServices.openUrl(QUrl("https://vk.com/raccoonkich"))
        )
        vk_l.addWidget(self.btn_support_vk)
        support_row.addWidget(cell_vk, 1)

        cell_tg = QFrame(self.card_support.content_widget)
        cell_tg.setObjectName("BentoCell")
        tg_l = QVBoxLayout(cell_tg)
        tg_l.setContentsMargins(8, 7, 8, 7)
        tg_l.setSpacing(4)
        lbl_tg_title = QLabel("TELEGRAM")
        lbl_tg_title.setObjectName("BentoCellTitle")
        lbl_tg_title.setFont(QFont(self.font_family, 8))
        tg_l.addWidget(lbl_tg_title)
        self.lbl_support_tg = QLabel("@raccoonka")
        self.lbl_support_tg.setObjectName("BentoStatusActive")
        self.lbl_support_tg.setFont(QFont(self.font_family, 9))
        tg_l.addWidget(self.lbl_support_tg)
        self.btn_support_tg = QPushButton("НАПИСАТЬ", cell_tg)
        self.btn_support_tg.setObjectName("BentoActionBtn")
        self.btn_support_tg.setProperty("compact", "true")
        self.btn_support_tg.setFixedHeight(24)
        self.btn_support_tg.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_support_tg.clicked.connect(
            lambda: QDesktopServices.openUrl(QUrl("https://t.me/raccoonka"))
        )
        tg_l.addWidget(self.btn_support_tg)
        support_row.addWidget(cell_tg, 1)

        self.card_support.add_layout(support_row)
        scroll_layout.addWidget(self.card_support)

        self.card_upd = BentoCard("СИСТЕМНОЕ ОБНОВЛЕНИЕ", self.font_family, self, expanded=False)
        row_upd = QHBoxLayout()
        self.lbl_current_ver = QLabel(f"v{CURRENT_VERSION}")
        self.lbl_current_ver.setObjectName("BentoStatusActive")
        row_upd.addWidget(self.lbl_current_ver)

        self.lbl_update_status = QLabel("Версия актуальна")
        self.lbl_update_status.setObjectName("BentoStatusIdle")
        row_upd.addWidget(self.lbl_update_status, 1)

        self.btn_update = QPushButton("ОБНОВИТЬ", self.card_upd.content_widget)
        self.btn_update.setObjectName("UpdateButton")
        self.btn_update.setFixedHeight(22)
        self.btn_update.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_update.setFont(QFont(self.font_family, 8, ))
        self.btn_update.clicked.connect(self._start_download_update)
        self.btn_update.hide()
        row_upd.addWidget(self.btn_update)
        self.card_upd.add_layout(row_upd)

        self.update_progress = QProgressBar(self.card_upd.content_widget)
        self.update_progress.setObjectName("UpdateProgressBar")
        self.update_progress.setFixedHeight(16)
        self.update_progress.setRange(0, 100)
        self.update_progress.setValue(0)
        self.update_progress.hide()
        self.card_upd.add_widget(self.update_progress)

        scroll_layout.addWidget(self.card_upd)
        scroll_layout.addStretch()

        self.cards = [
            self.card_user,
            self.card_sys,
            self.card_modes,
            self.card_bio,
            self.card_cloud,
            self.card_finops,
            self.card_support,
            self.card_upd,
        ]

        self.scroll.setWidget(scroll_content)
        main_layout.addWidget(self.scroll, 1)

    def showEvent(self, event):
        super().showEvent(event)
        self._show_refresh_seq = int(getattr(self, "_show_refresh_seq", 0)) + 1
        seq = self._show_refresh_seq
        if event is None or is_offscreen_platform():
            self._deferred_refresh_on_show(seq, force=True)
        else:
            QTimer.singleShot(380, lambda s=seq: self._deferred_refresh_on_show(s))

    def _deferred_refresh_on_show(self, seq: int, force: bool = False):
        if seq != int(getattr(self, "_show_refresh_seq", 0)):
            return
        if not force and not self.isVisible():
            return
        if hasattr(self, "refresh_portrait_ui"):
            self.refresh_portrait_ui(reload_disk=True)
        if hasattr(self, "refresh_finops_ui"):
            self.refresh_finops_ui()

    def warmup_layout(self):
        if getattr(self, "_layout_warmed_up", False):
            return
        self._layout_warmed_up = True
        self.ensurePolished()
        if hasattr(self, "cards"):
            for card in self.cards:
                card.ensurePolished()
        self._prepare_focus_layout()

    def set_framerate(self, fps: int):
        safe_fps = max(1, int(fps))
        self.target_fps = safe_fps
        self.speed_mult = 60.0 / safe_fps
        self.timer.setInterval(max(1, round(1000.0 / safe_fps)))

    def hideEvent(self, event):
        super().hideEvent(event)
        if hasattr(self, "timer") and self.timer.isActive():
            self.timer.stop()

    def _connect_auto_save(self):
        self.name_input.editingFinished.connect(self.auto_save)
        self.gender_combo.currentIndexChanged.connect(self.auto_save)
        self.autostart_toggle.toggled.connect(self.auto_save)
        self.cinema_voice_toggle.toggled.connect(self.auto_save)
        self.theme_combo.currentIndexChanged.connect(self.auto_save)
        self.voice_slider.sliderReleased.connect(self.auto_save)
        self.alarm_sound_combo.currentIndexChanged.connect(self.auto_save)
        self.chattiness_combo.currentIndexChanged.connect(self.auto_save)
        self.face_rec_toggle.toggled.connect(lambda checked: self._on_bio_toggle_changed(checked, "Встаю на защиту"))
        self.eye_tracking_toggle.toggled.connect(lambda checked: self._on_bio_toggle_changed(checked, "Начинаю следить за твоими глазками"))
        self.gestures_toggle.toggled.connect(lambda checked: self._on_bio_toggle_changed(checked, "Показывай лапки"))
        self.live_vision_toggle.toggled.connect(
            lambda checked: self._on_bio_toggle_changed(
                checked,
                "Показывай, что у тебя случилось",
                require_routerai=True,
                toggle_widget=self.live_vision_toggle,
            )
        )
        self.live_vision_ambient_toggle.toggled.connect(
            lambda checked: self._on_bio_toggle_changed(
                checked,
                "Слежу за обстановкой",
                require_routerai=True,
                toggle_widget=self.live_vision_ambient_toggle,
            )
        )
        if hasattr(self, "input_daily_budget"):
            self.input_daily_budget.editingFinished.connect(self.auto_save)
        if hasattr(self, "input_ide_budget"):
            self.input_ide_budget.editingFinished.connect(self.auto_save)

    def auto_save(self):
        if getattr(self, "_is_loading", False):
            return
        self.save_settings()

    def _on_bio_toggle_changed(self, checked: bool, enable_phrase: str, require_routerai: bool = False, toggle_widget=None):
        if getattr(self, "_is_loading", False):
            return
        if checked and require_routerai and not bool(getattr(self, "routerai_key", "").strip()):
            if toggle_widget is not None:
                toggle_widget.blockSignals(True)
                toggle_widget.setChecked(False)
                toggle_widget.blockSignals(False)
            self.speak_requested.emit("Подключи Router AI, чтобы я смогла наблюдать за обстановкой через твою камеру")
            return
        if checked and enable_phrase:
            self.speak_requested.emit(enable_phrase)
        self.save_settings()

    def scroll_to_bottom(self):
        def _do_scroll():
            v_bar = self.scroll.verticalScrollBar()
            v_bar.setValue(v_bar.maximum())
            self.scroll._target_pos = None

        QTimer.singleShot(250, _do_scroll)
        QTimer.singleShot(650, _do_scroll)

    def set_update_available(self, new_ver: str, changelog: str, download_url: str):
        active_col, _ = self._get_status_colors()
        self.update_download_url = download_url
        self.card_upd.set_expanded(True)
        self.lbl_update_status.setText(f"Доступно обновление: v{new_ver}")
        self.lbl_update_status.setStyleSheet(f"color: {active_col}")
        self.btn_update.setText(f"ОБНОВИТЬ v{new_ver}")
        self.btn_update.show()

    def _start_download_update(self):
        if not self.update_download_url:
            return

        self.btn_update.setEnabled(False)
        self.btn_update.setText("ЗАГРУЗКА...")
        self.update_progress.setValue(0)
        self.update_progress.show()
        self.lbl_update_status.setText("Загрузка обновления...")

        self.downloader_thread = DownloaderThread(self.update_download_url)
        self.downloader_thread.progress_changed.connect(self._on_download_progress)
        self.downloader_thread.download_finished.connect(self._on_download_finished)
        self.downloader_thread.error_occurred.connect(self._on_download_error)
        self.downloader_thread.start()

    def _on_download_progress(self, percent: int):
        self.update_progress.setValue(percent)

    def _on_download_finished(self, installer_path: str):
        self.lbl_update_status.setText("Запуск пакета...")
        QTimer.singleShot(1000, lambda: apply_update_and_restart(installer_path))

    def _on_download_error(self, err: str):
        self.update_progress.hide()
        self.btn_update.setEnabled(True)
        self.btn_update.setText("ПОВТОРИТЬ")
        self.lbl_update_status.setText("Ошибка загрузки")
        self.lbl_update_status.setStyleSheet("color: #ff5252;")

    def _on_volume_slider_changed(self, value):
        self.lbl_vol_title.setText(f"Голос: {value}%")

    def _update_face_count_ui(self):
        from core.vision.face_id_engine import get_face_id_engine
        stats = get_face_id_engine(reload_profile=False).get_profile_stats()
        if stats["enrolled"]:
            self.btn_manage_faces.setText("ПОДКЛЮЧИТЬ")
        else:
            self.btn_manage_faces.setText("ПОДКЛЮЧИТЬ")

    def _open_face_manager(self):
        dialog = FaceManagerDialog(font_family=self.font_family, parent=self.window())
        dialog.photos_changed.connect(self._update_face_count_ui)
        dialog.exec()
        self._update_face_count_ui()
        if self.window():
            self.window().activateWindow()
            self.window().raise_()
            self.window().setFocus()

    def _apply_autostart(self, enabled: bool):
        if sys.platform == "win32":
            import winreg
            app_name = "AkiraAssistant"
            if getattr(sys, "frozen", False):
                exec_cmd = f'"{sys.executable}"'
            else:
                script_path = os.path.abspath(sys.argv[0])
                python_exe = sys.executable
                pythonw = os.path.join(os.path.dirname(python_exe), "pythonw.exe")
                exec_cmd = f'"{pythonw}" "{script_path}"' if os.path.exists(pythonw) else f'"{python_exe}" "{script_path}"'

            key_path = r"Software\Microsoft\Windows\CurrentVersion\Run"
            try:
                key = winreg.OpenKey(winreg.HKEY_CURRENT_USER, key_path, 0, winreg.KEY_ALL_ACCESS)
                if enabled:
                    winreg.SetValueEx(key, app_name, 0, winreg.REG_SZ, exec_cmd)
                else:
                    try:
                        winreg.DeleteValue(key, app_name)
                    except FileNotFoundError:
                        pass
                winreg.CloseKey(key)
            except Exception as e:
                logger.error("[Autostart Reg Error]: %s", e)
            return

        # Linux (Linux Mint Cinnamon / FreeDesktop ~/.config/autostart/akira.desktop)
        config_home = os.environ.get("XDG_CONFIG_HOME") or os.path.join(os.path.expanduser("~"), ".config")
        autostart_dir = os.path.join(config_home, "autostart")
        desktop_file = os.path.join(autostart_dir, "akira.desktop")

        if not enabled:
            try:
                if os.path.exists(desktop_file):
                    os.remove(desktop_file)
            except Exception as e:
                logger.error("[Autostart Desktop Remove Error]: %s", e)
            return

        def _desktop_quote(arg: str) -> str:
            if any(c in arg for c in (' ', '\t', '"', '\\', "'", '$', '`')):
                return '"' + arg.replace('\\', '\\\\').replace('"', '\\"') + '"'
            return arg

        if getattr(sys, "frozen", False):
            appimage_path = os.environ.get("APPIMAGE")
            launch_bin = (
                os.path.abspath(appimage_path)
                if appimage_path and os.path.exists(appimage_path)
                else os.path.realpath(sys.executable)
            )
            exec_line = _desktop_quote(launch_bin)
            work_dir = os.path.dirname(launch_bin)
        else:
            script_path = os.path.abspath(sys.argv[0])
            exec_line = f"{_desktop_quote(sys.executable)} {_desktop_quote(script_path)}"
            work_dir = os.path.dirname(script_path)

        icon_val = "akira"
        for cand in (
            get_resource_path("assets", "icon", "png", "akira_icon.png"),
            get_resource_path("assets", "icons", "tray_icon.png"),
        ):
            if cand and os.path.exists(cand):
                icon_val = cand
                break

        lines = [
            "[Desktop Entry]",
            "Type=Application",
            "Version=1.0",
            "Name=Akira",
            "Comment=Голосовой ассистент Акира",
            f"Exec={exec_line}",
            f"Icon={icon_val}",
            "Terminal=false",
            "Categories=Utility;",
            "X-GNOME-Autostart-enabled=true",
        ]
        if work_dir and os.path.isdir(work_dir):
            lines.insert(6, f"Path={work_dir}")

        try:
            os.makedirs(autostart_dir, exist_ok=True)
            with open(desktop_file, "w", encoding="utf-8") as f:
                f.write("\n".join(lines) + "\n")
        except Exception as e:
            logger.error("[Autostart Desktop Write Error]: %s", e)

    def _on_preview_playing_changed(self):
        if self.preview_sound.isPlaying():
            self.btn_preview_alarm.setText("СТОП")
        else:
            self.btn_preview_alarm.setText("ТЕСТ")

    def _on_alarm_combo_changed(self, index):
        mode = self.alarm_sound_combo.currentData()
        if mode == "custom":
            self.btn_choose_custom_alarm.show()
        else:
            self.btn_choose_custom_alarm.hide()

        if self.preview_sound.isPlaying():
            self.preview_sound.stop()

    def _choose_custom_alarm_file(self):
        file_path = open_file_dialog(
            self,
            "Выбор звукового файла",
            "",
            "Аудио файлы (*.wav *.mp3 *.ogg *.flac *.m4a);;WAV (*.wav);;MP3 (*.mp3);;Все файлы (*)"
        )
        if file_path:
            self.btn_preview_alarm.hide()
            self.btn_choose_custom_alarm.hide()
            active_col, _ = self._get_status_colors()
            self.lbl_alarm_status.setText("ПРОВЕРКА...")
            self.lbl_alarm_status.setStyleSheet(f"color: {active_col}; letter-spacing: 0.5px;")
            self.lbl_alarm_status.show()
            QGuiApplication.processEvents()

            sounds_dir = get_user_data_path("sounds")
            os.makedirs(sounds_dir, exist_ok=True)
            target_wav = os.path.join(sounds_dir, "custom_alarm.wav")
            ok = convert_audio_to_wav(file_path, target_wav)

            if ok and os.path.exists(target_wav) and is_valid_wav(target_wav):
                self.custom_alarm_path = target_wav
                idx_custom = self.alarm_sound_combo.findData("custom")
                if idx_custom != -1:
                    self.alarm_sound_combo.blockSignals(True)
                    self.alarm_sound_combo.setCurrentIndex(idx_custom)
                    self.alarm_sound_combo.blockSignals(False)
                self.lbl_alarm_status.setText("✓ ЗВУК ЗАДАН")
                self.lbl_alarm_status.setStyleSheet(f"color: {active_col};")
                self.auto_save()
            else:
                self.lbl_alarm_status.setText("✕ ОШИБКА")
                self.lbl_alarm_status.setStyleSheet("color: #ff5252;")

            def _restore_alarm_btns():
                self.lbl_alarm_status.hide()
                self.btn_preview_alarm.show()
                if self.alarm_sound_combo.currentData() == "custom":
                    self.btn_choose_custom_alarm.show()

            QTimer.singleShot(2200, _restore_alarm_btns)

    def _toggle_preview_alarm(self):
        if self.preview_sound.isPlaying():
            self.preview_sound.stop()
            return

        mode = self.alarm_sound_combo.currentData()
        path = None

        if mode == "custom":
            if self.custom_alarm_path and os.path.exists(self.custom_alarm_path):
                path = self.custom_alarm_path
        else:
            cand1 = get_resource_path("assets", "sounds", "reminders", f"{mode}.wav")
            cand2 = get_resource_path("assets", "sounds", f"{mode}.wav")
            path = cand1 if os.path.exists(cand1) else cand2

        if path and os.path.exists(path) and is_valid_wav(path):
            self.preview_sound.stop()
            self.preview_sound.setSource(QUrl.fromLocalFile(path))
            self.preview_sound.setLoopCount(1)
            vol = self.voice_slider.value() / 100.0
            self.preview_sound.setVolume(max(0.1, vol))
            self.preview_sound.play()
        else:
            self.status_label.setText("✕ НЕТ ЗВУКА")
            self.status_label.setStyleSheet("color: #ff5252; font-size: 8px")
            QTimer.singleShot(2000, lambda: self.status_label.setText(""))

    def _format_items_count(self, items: list) -> str:
        n = len(items)
        if n == 0:
            return "не настроен"
        if n % 10 == 1 and n % 100 != 11:
            return f"{n} элемент"
        elif n % 10 in (2, 3, 4) and n % 100 not in (12, 13, 14):
            return f"{n} элемента"
        else:
            return f"{n} элементов"

    def _update_modes_status_ui(self):
        active_col, idle_col = self._get_status_colors()
        self.lbl_work_status.setText(self._format_items_count(self.work_apps))
        self.lbl_work_status.setStyleSheet(f"color: {active_col if self.work_apps else idle_col}")

        self.lbl_rest_status.setText(self._format_items_count(self.rest_apps))
        self.lbl_rest_status.setStyleSheet(f"color: {active_col if self.rest_apps else idle_col}")

    def _open_work_mode_setup(self):
        dialog = ModeConfigDialog(
            mode_title="Профиль «Работа»",
            items=self.work_apps,
            font_family=self.font_family,
            parent=self.window()
        )
        dialog.items_saved.connect(self._on_work_items_saved)
        dialog.exec()
        if self.window():
            self.window().activateWindow()
            self.window().raise_()
            self.window().setFocus()

    def _on_work_items_saved(self, items: list):
        self.work_apps = items
        self._update_modes_status_ui()
        self.auto_save()

    def _open_rest_mode_setup(self):
        dialog = ModeConfigDialog(
            mode_title="Профиль «Отдых»",
            items=self.rest_apps,
            font_family=self.font_family,
            parent=self.window()
        )
        dialog.items_saved.connect(self._on_rest_items_saved)
        dialog.exec()
        if self.window():
            self.window().activateWindow()
            self.window().raise_()
            self.window().setFocus()

    def _on_rest_items_saved(self, items: list):
        self.rest_apps = items
        self._update_modes_status_ui()
        self.auto_save()

    def _refresh_studio_models_if_open(self):
        win = self.window()
        if win and hasattr(win, "studio_panel") and hasattr(win.studio_panel, "dock"):
            win.studio_panel.dock.model_combo.refresh_models()
        if win and hasattr(win, "right_panel") and hasattr(win.right_panel, "refresh_model_selector"):
            win.right_panel.refresh_model_selector()
        if win and hasattr(win, "_sync_chat_model_from_panel"):
            win._sync_chat_model_from_panel()

    def _open_routerai_auth(self):
        dialog = RouterAiAuthDialog(font_family=self.font_family, parent=self.window())
        dialog.key_saved.connect(self._on_routerai_key_saved)
        dialog.exec()
        if self.window():
            self.window().activateWindow()
            self.window().raise_()
            self.window().setFocus()

    def _on_routerai_key_saved(self, key: str):
        self.routerai_key = key.strip()
        self._update_routerai_status_ui()
        self.auto_save()
        self._refresh_studio_models_if_open()

    def _get_ide_bridge_info(self) -> tuple[bool, str]:
        main_win = self.window()
        srv = getattr(main_win, "ide_bridge_server", None) if main_win is not None else None
        if srv is not None and getattr(srv, "is_running", False):
            return True, srv.base_url
        cfg = load_config()
        bridge_cfg = cfg.get("ide_bridge", {}) if isinstance(cfg, dict) else {}
        port = int(bridge_cfg.get("port", 11435) or 11435)
        return False, f"http://127.0.0.1:{port}/v1"

    def update_ide_bridge_status_ui(self):
        if not hasattr(self, "lbl_ide_bridge_status"):
            return
        active_col, idle_col = self._get_status_colors()
        running, base_url = self._get_ide_bridge_info()
        if running:
            self.lbl_ide_bridge_status.setText(f"АКТИВЕН ✓\n{base_url}")
            self.lbl_ide_bridge_status.setStyleSheet(f"color: {active_col};")
        else:
            self.lbl_ide_bridge_status.setText(f"ОСТАНОВЛЕН\n{base_url}")
            self.lbl_ide_bridge_status.setStyleSheet(f"color: {idle_col};")

    def _on_integration_subgroup_toggled(self, _expanded: bool):
        if hasattr(self, "card_cloud"):
            self.card_cloud._sync_target_height()
            self.card_cloud._schedule_sync()

    def _on_integration_subgroup_height_changed(self):
        if hasattr(self, "card_cloud"):
            self.card_cloud._sync_target_height()

    def _set_music_service(self, service: str, save: bool = True):
        normalized = "spotify" if service == "spotify" else "yandex"
        changed = self._selected_music_service != normalized
        self._selected_music_service = normalized
        self._update_music_selection_ui()
        if save and changed:
            self.auto_save()

    def _update_music_selection_ui(self):
        if hasattr(self, "cell_yandex_music"):
            self.cell_yandex_music.set_selected(self._selected_music_service == "yandex", self.current_theme)
        if hasattr(self, "cell_spotify"):
            self.cell_spotify.set_selected(self._selected_music_service == "spotify", self.current_theme)

    def _get_memory_manager(self):
        main_win = self.window()
        parser = getattr(main_win, "command_parser", None) if main_win is not None else None
        llm = getattr(parser, "llm", None) if parser is not None else None
        mem = getattr(llm, "memory", None) if llm is not None else None
        if mem is not None:
            return mem
        from core.nlp.generative.memory import MemoryManager
        return MemoryManager()

    def _format_facts_count(self, n: int) -> str:
        if n <= 0:
            return "Пусто"
        if n % 10 == 1 and n % 100 != 11:
            return f"{n} факт"
        if n % 10 in (2, 3, 4) and n % 100 not in (12, 13, 14):
            return f"{n} факта"
        return f"{n} фактов"

    def _style_portrait_controls(self):
        is_light = self.current_theme == "light"
        active_col, idle_col = self._get_status_colors()
        if hasattr(self, "lbl_portrait_count"):
            count_col = active_col if self.lbl_portrait_count.text() != "Пусто" else idle_col
            self.lbl_portrait_count.setStyleSheet(f"color: {count_col};")

        if is_light:
            del_css = (
                "QPushButton#PortraitDeleteBtn, QPushButton#PortraitCancelBtn {"
                " background-color: rgba(17, 19, 24, 0.06);"
                " color: #111318;"
                " border: 1px solid rgba(17, 19, 24, 0.22);"
                " border-radius: 6px;"
                " padding: 0px;"
                " font-size: 10px;"
                "}"
                "QPushButton#PortraitDeleteBtn:hover, QPushButton#PortraitCancelBtn:hover {"
                " background-color: rgba(229, 57, 53, 0.14);"
                " color: #c62828;"
                " border: 1px solid #e53935;"
                "}"
            )
            edit_css = (
                "QPushButton#PortraitEditBtn, QPushButton#PortraitSaveBtn {"
                " background-color: rgba(17, 19, 24, 0.06);"
                " color: #111318;"
                " border: 1px solid rgba(17, 19, 24, 0.22);"
                " border-radius: 6px;"
                " padding: 0px;"
                " font-size: 10px;"
                "}"
                "QPushButton#PortraitEditBtn:hover, QPushButton#PortraitSaveBtn:hover {"
                " background-color: rgba(2, 132, 199, 0.14);"
                " color: #0369a1;"
                " border: 1px solid #0284c7;"
                "}"
            )
            div_css = "background-color: rgba(17, 19, 24, 0.10); border: none;"
        else:
            del_css = (
                "QPushButton#PortraitDeleteBtn, QPushButton#PortraitCancelBtn {"
                " background-color: rgba(120, 115, 95, 0.14);"
                " color: #ded7c4;"
                " border: 1px solid rgba(158, 151, 128, 0.40);"
                " border-radius: 6px;"
                " padding: 0px;"
                " font-size: 10px;"
                "}"
                "QPushButton#PortraitDeleteBtn:hover, QPushButton#PortraitCancelBtn:hover {"
                " background-color: rgba(255, 82, 82, 0.18);"
                " color: #ff8a80;"
                " border: 1px solid #ff5252;"
                "}"
            )
            edit_css = (
                "QPushButton#PortraitEditBtn, QPushButton#PortraitSaveBtn {"
                " background-color: rgba(120, 115, 95, 0.14);"
                " color: #ded7c4;"
                " border: 1px solid rgba(158, 151, 128, 0.40);"
                " border-radius: 6px;"
                " padding: 0px;"
                " font-size: 10px;"
                "}"
                "QPushButton#PortraitEditBtn:hover, QPushButton#PortraitSaveBtn:hover {"
                " background-color: rgba(222, 215, 196, 0.22);"
                " color: #ffffff;"
                " border: 1px solid #ded7c4;"
                "}"
            )
            div_css = "background-color: rgba(158, 151, 128, 0.18); border: none;"

        if hasattr(self, "portrait_items_container"):
            for btn_name in ("PortraitDeleteBtn", "PortraitCancelBtn"):
                for btn in self.portrait_items_container.findChildren(QPushButton, btn_name):
                    btn.setStyleSheet(del_css)
            for btn_name in ("PortraitEditBtn", "PortraitSaveBtn"):
                for btn in self.portrait_items_container.findChildren(QPushButton, btn_name):
                    btn.setStyleSheet(edit_css)
            for div in self.portrait_items_container.findChildren(QFrame, "PortraitDivider"):
                div.setStyleSheet(div_css)
            for cnt_lbl in self.portrait_items_container.findChildren(QLabel, "PortraitCatCount"):
                cnt_lbl.setStyleSheet(f"color: {idle_col};")

    def refresh_portrait_ui(self, reload_disk: bool = True):
        if not hasattr(self, "lbl_portrait_summary") or not hasattr(self, "portrait_items_layout"):
            return
        from core.nlp.generative.memory import CATEGORY_TITLES, MEMORY_CATEGORIES

        mem = self._get_memory_manager()
        if reload_disk and hasattr(mem, "reload"):
            mem.reload()
        snapshot = mem.get_portrait_snapshot()
        summary = str(snapshot.get("portrait_summary") or "").strip()
        categories = snapshot.get("categories") or {}
        active_loops = mem.get_active_open_loops() if hasattr(mem, "get_active_open_loops") else []
        chronicle_days = [d for d in (snapshot.get("chronicle") or []) if d.get("entries")][-5:]

        portrait_sig = (
            self.current_theme,
            summary,
            tuple((cat, tuple(categories.get(cat) or ())) for cat in MEMORY_CATEGORIES),
            tuple((loop.get("id"), loop.get("topic")) for loop in active_loops),
            tuple((day.get("date"), tuple(day.get("entries") or ())) for day in chronicle_days),
        )
        if portrait_sig == getattr(self, "_last_portrait_sig", None):
            return
        self._last_portrait_sig = portrait_sig

        self.lbl_portrait_summary.setText(summary if summary else "Пока нет сохранённых фактов о пользователе.")
        if hasattr(self, "portrait_summary_editor_box") and not self.portrait_summary_editor_box.isHidden():
            self.portrait_summary_editor_box.hide()
            self.lbl_portrait_summary.show()

        self.portrait_items_container.setUpdatesEnabled(False)
        try:
            while self.portrait_items_layout.count():
                child = self.portrait_items_layout.takeAt(0)
                w = child.widget()
                if w is not None:
                    w.setParent(None)
                    w.deleteLater()

            total_facts = 0
            for cat in MEMORY_CATEGORIES:
                items = categories.get(cat) or []
                if not items:
                    continue
                total_facts += len(items)
                self._add_portrait_list_card(
                    CATEGORY_TITLES.get(cat, cat).upper(),
                    [
                        (
                            item_text,
                            lambda _chk=False, c=cat, t=item_text: self._on_delete_portrait_item(c, t),
                            lambda new_val, c=cat, t=item_text: self._on_update_portrait_item(c, t, new_val),
                        )
                        for item_text in items
                    ],
                )

            if active_loops:
                self._add_portrait_list_card(
                    "НЕЗАКРЫТЫЕ ДЕЛА",
                    [
                        (loop["topic"], lambda _chk=False, lid=loop["id"]: self._on_close_open_loop(lid))
                        for loop in active_loops
                    ],
                )

            if chronicle_days:
                self._add_portrait_list_card(
                    "ХРОНИКА ПОСЛЕДНИХ ДНЕЙ",
                    [
                        (f"{day['date']}: {'; '.join(day['entries'])}", None)
                        for day in reversed(chronicle_days)
                    ],
                    count_override=str(len(chronicle_days)),
                )

            if hasattr(self, "lbl_portrait_count"):
                self.lbl_portrait_count.setText(self._format_facts_count(total_facts))
            has_any_section = self.portrait_items_layout.count() > 0
            self.portrait_items_container.setVisible(has_any_section)
            self._style_portrait_controls()
        finally:
            self.portrait_items_container.setUpdatesEnabled(True)
        for card_attr in ("card_user", "card_portrait"):
            card = getattr(self, card_attr, None)
            if card is not None:
                card._sync_target_height()
                card._schedule_sync()

    def _add_portrait_list_card(self, title: str, rows: list[tuple], count_override: str | None = None):
        group_cell = QFrame(self.portrait_items_container)
        group_cell.setObjectName("BentoCell")
        group_l = QVBoxLayout(group_cell)
        group_l.setContentsMargins(10, 8, 10, 8)
        group_l.setSpacing(6)

        cat_hdr_row = QHBoxLayout()
        cat_hdr_row.setContentsMargins(0, 0, 0, 0)
        cat_hdr_row.setSpacing(6)
        cat_lbl = QLabel(title)
        cat_lbl.setObjectName("BentoCellTitle")
        cat_lbl.setFont(QFont(self.font_family, 8))
        cat_lbl.setMinimumWidth(0)
        cat_hdr_row.addWidget(cat_lbl, 1)

        cat_cnt = QLabel(count_override if count_override is not None else str(len(rows)))
        cat_cnt.setObjectName("PortraitCatCount")
        cat_cnt.setFont(QFont(self.font_family, 8))
        cat_hdr_row.addWidget(cat_cnt)
        group_l.addLayout(cat_hdr_row)

        for idx, row_spec in enumerate(rows):
            if len(row_spec) >= 3:
                row_text, on_remove, on_edit = row_spec[0], row_spec[1], row_spec[2]
            else:
                row_text, on_remove = row_spec[0], row_spec[1]
                on_edit = None

            if idx > 0:
                divider = QFrame(group_cell)
                divider.setObjectName("PortraitDivider")
                divider.setFixedHeight(1)
                group_l.addWidget(divider)

            item_w = QWidget(group_cell)
            item_row = QHBoxLayout(item_w)
            item_row.setContentsMargins(0, 3, 0, 3)
            item_row.setSpacing(6)

            bullet_lbl = QLabel("•", item_w)
            bullet_lbl.setObjectName("ToggleLabel")
            bullet_lbl.setFont(QFont(self.font_family, 9))
            bullet_lbl.setFixedWidth(8)
            bullet_lbl.setAlignment(Qt.AlignmentFlag.AlignTop | Qt.AlignmentFlag.AlignHCenter)
            item_row.addWidget(bullet_lbl, 0, Qt.AlignmentFlag.AlignTop)

            txt_lbl = PortraitWrappedLabel(row_text, item_w, extra_bottom=8)
            txt_lbl.setObjectName("ToggleLabel")
            txt_lbl.setAlignment(Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignTop)
            txt_lbl.setFont(QFont(self.font_family, 9))
            txt_lbl.setStyleSheet("padding-top: 2px; padding-bottom: 4px; background: transparent;")
            item_row.addWidget(txt_lbl, 1)

            if on_edit is not None:
                edit_input = QLineEdit(row_text, item_w)
                edit_input.setObjectName("SettingInput")
                edit_input.setFont(QFont(self.font_family, 9))
                edit_input.setFixedHeight(24)
                edit_input.hide()
                item_row.addWidget(edit_input, 1)

                edit_btn = QPushButton("✎", item_w)
                edit_btn.setObjectName("PortraitEditBtn")
                edit_btn.setFixedSize(20, 20)
                edit_btn.setCursor(Qt.CursorShape.PointingHandCursor)
                item_row.addWidget(edit_btn, 0, Qt.AlignmentFlag.AlignTop)

                save_btn = QPushButton("✓", item_w)
                save_btn.setObjectName("PortraitSaveBtn")
                save_btn.setFixedSize(20, 20)
                save_btn.setCursor(Qt.CursorShape.PointingHandCursor)
                save_btn.hide()
                item_row.addWidget(save_btn, 0, Qt.AlignmentFlag.AlignTop)

                cancel_btn = QPushButton("✕", item_w)
                cancel_btn.setObjectName("PortraitCancelBtn")
                cancel_btn.setFixedSize(20, 20)
                cancel_btn.setCursor(Qt.CursorShape.PointingHandCursor)
                cancel_btn.hide()
                item_row.addWidget(cancel_btn, 0, Qt.AlignmentFlag.AlignTop)

                del_btn = None
                if on_remove is not None:
                    del_btn = QPushButton("✕", item_w)
                    del_btn.setObjectName("PortraitDeleteBtn")
                    del_btn.setFixedSize(20, 20)
                    del_btn.setCursor(Qt.CursorShape.PointingHandCursor)
                    del_btn.clicked.connect(on_remove)
                    item_row.addWidget(del_btn, 0, Qt.AlignmentFlag.AlignTop)

                def _enter_edit(_chk=False, lbl=txt_lbl, inp=edit_input, eb=edit_btn, sb=save_btn, cb=cancel_btn, db=del_btn, orig=row_text):
                    lbl.hide()
                    eb.hide()
                    if db is not None:
                        db.hide()
                    inp.setText(orig)
                    inp.show()
                    sb.show()
                    cb.show()
                    inp.setFocus()
                    inp.selectAll()
                    for card_attr in ("card_user", "card_portrait"):
                        card = getattr(self, card_attr, None)
                        if card is not None:
                            card._sync_target_height()
                            card._schedule_sync()

                def _exit_edit(_chk=False, lbl=txt_lbl, inp=edit_input, eb=edit_btn, sb=save_btn, cb=cancel_btn, db=del_btn):
                    inp.hide()
                    sb.hide()
                    cb.hide()
                    lbl.show()
                    eb.show()
                    if db is not None:
                        db.show()
                    for card_attr in ("card_user", "card_portrait"):
                        card = getattr(self, card_attr, None)
                        if card is not None:
                            card._sync_target_height()
                            card._schedule_sync()

                def _commit_edit(_chk=False, inp=edit_input, cb_edit=on_edit, close_fn=_exit_edit):
                    val = inp.text().strip()
                    if val:
                        cb_edit(val)
                    else:
                        close_fn()

                edit_btn.clicked.connect(_enter_edit)
                cancel_btn.clicked.connect(_exit_edit)
                save_btn.clicked.connect(_commit_edit)
                edit_input.returnPressed.connect(_commit_edit)
            elif on_remove is not None:
                del_btn = QPushButton("✕", item_w)
                del_btn.setObjectName("PortraitDeleteBtn")
                del_btn.setFixedSize(20, 20)
                del_btn.setCursor(Qt.CursorShape.PointingHandCursor)
                del_btn.clicked.connect(on_remove)
                item_row.addWidget(del_btn, 0, Qt.AlignmentFlag.AlignTop)
            group_l.addWidget(item_w)

        self.portrait_items_layout.addWidget(group_cell)

    def _auto_resize_portrait_summary_editor(self):
        if not hasattr(self, "edit_portrait_summary"):
            return
        doc = self.edit_portrait_summary.document()
        vp_w = self.edit_portrait_summary.viewport().width()
        if vp_w > 40:
            doc.setTextWidth(float(vp_w))
        doc_h = int(doc.size().height()) + 20
        target_h = max(96, min(260, doc_h))
        if self.edit_portrait_summary.height() != target_h:
            self.edit_portrait_summary.setFixedHeight(target_h)
            for card_attr in ("card_user", "card_portrait"):
                card = getattr(self, card_attr, None)
                if card is not None:
                    card._sync_target_height()
                    card._schedule_sync()

    def _on_edit_portrait_summary_clicked(self):
        if not hasattr(self, "portrait_summary_editor_box"):
            return
        mem = self._get_memory_manager()
        snapshot = mem.get_portrait_snapshot()
        current_summary = str(snapshot.get("portrait_summary") or "").strip()
        self.edit_portrait_summary.setPlainText(current_summary)
        self.lbl_portrait_summary.hide()
        self.portrait_summary_editor_box.show()
        self._auto_resize_portrait_summary_editor()
        self.edit_portrait_summary.setFocus()
        for card_attr in ("card_user", "card_portrait"):
            card = getattr(self, card_attr, None)
            if card is not None:
                card._sync_target_height()
                card._schedule_sync()

    def _on_cancel_portrait_summary_clicked(self):
        if not hasattr(self, "portrait_summary_editor_box"):
            return
        self.portrait_summary_editor_box.hide()
        self.lbl_portrait_summary.show()
        for card_attr in ("card_user", "card_portrait"):
            card = getattr(self, card_attr, None)
            if card is not None:
                card._sync_target_height()
                card._schedule_sync()

    def _on_save_portrait_summary_clicked(self):
        if not hasattr(self, "edit_portrait_summary"):
            return
        new_text = self.edit_portrait_summary.toPlainText().strip()
        mem = self._get_memory_manager()
        if hasattr(mem, "set_portrait_summary"):
            mem.set_portrait_summary(new_text)
        self.refresh_portrait_ui(reload_disk=False)

    def _on_add_portrait_fact(self):
        if not hasattr(self, "input_portrait_fact"):
            return
        text = self.input_portrait_fact.text().strip()
        if not text:
            return
        cat = None
        if hasattr(self, "combo_portrait_category"):
            data_val = self.combo_portrait_category.currentData()
            cat = data_val if data_val else None
        mem = self._get_memory_manager()
        mem.add_fact(text, category=cat)
        self.input_portrait_fact.clear()
        self.refresh_portrait_ui(reload_disk=False)

    def _on_update_portrait_item(self, category: str, old_text: str, new_text: str):
        clean_new = str(new_text or "").strip()
        if not clean_new or clean_new == old_text:
            self.refresh_portrait_ui(reload_disk=False)
            return
        mem = self._get_memory_manager()
        if hasattr(mem, "update_item"):
            mem.update_item(old_text, clean_new, category=category)
        self.refresh_portrait_ui(reload_disk=False)

    def _on_close_open_loop(self, loop_id: str):
        mem = self._get_memory_manager()
        if hasattr(mem, "close_open_loop"):
            mem.close_open_loop(loop_id)
        self.refresh_portrait_ui(reload_disk=False)

    def _on_delete_portrait_item(self, category: str, item_text: str):
        mem = self._get_memory_manager()
        mem.remove_item(item_text, category=category)
        self.refresh_portrait_ui(reload_disk=False)

    def _on_clear_portrait_clicked(self):
        dialog = ApiGuideDialog(
            "ОЧИСТКА ПОРТРЕТА ПОЛЬЗОВАТЕЛЯ",
            "Точно удалить все накопленные факты и связный портрет пользователя?\n"
            "Это действие очистит память на ПК и синхронизирует пустой портрет с Telegram-хабом.",
            self.font_family,
            self,
            width=440,
            height=220,
        )
        ok_btn = QPushButton("ПОДТВЕРДИТЬ", dialog)
        ok_btn.setObjectName("BentoActionBtn")
        ok_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        ok_btn.clicked.connect(dialog.accept)
        if dialog.layout() is not None:
            dialog.layout().addWidget(ok_btn)
        if dialog.exec() == QDialog.DialogCode.Accepted:
            mem = self._get_memory_manager()
            mem.clear_memory()
            self.refresh_portrait_ui(reload_disk=False)

    def _copy_ide_bridge_url(self):
        _, base_url = self._get_ide_bridge_info()
        clipboard = QGuiApplication.clipboard()
        if clipboard is not None:
            clipboard.setText(base_url)
        self.btn_ide_bridge_copy.setText("СКОПИРОВАНО ✓")
        QTimer.singleShot(1800, lambda: self.btn_ide_bridge_copy.setText("КОПИРОВАТЬ"))

    def refresh_finops_ui(self):
        if not hasattr(self, "lbl_finops_today"):
            return
        try:
            from services.usage_tracker import get_usage_tracker
            stats = get_usage_tracker().get_stats()
        except Exception as e:
            logger.debug("FinOps stats fetch failed: %s", e)
            return

        today = stats.get("today", {})
        month = stats.get("month_30d", {})
        sess = stats.get("session", {})
        ide_sess = stats.get("ide_session", {})
        by_src_30d = stats.get("by_source_30d", {})

        today_cost = float(today.get("cost_rub", 0.0) or 0.0)
        today_k = float(today.get("total_tokens", 0) or 0) / 1000.0
        today_cache = float(today.get("cache_hit_pct", 0.0) or 0.0)
        self.lbl_finops_today.setText(
            f"Сегодня: {today_cost:.2f} ₽ · {today_k:.1f} тыс. ток. (кэш {today_cache:.1f}%)"
        )

        month_cost = float(month.get("cost_rub", 0.0) or 0.0)
        ide_src = by_src_30d.get("ide_bridge")
        akira_src = by_src_30d.get("akira")
        ide_month = float(ide_src.get("cost_rub", 0.0) if isinstance(ide_src, dict) else (ide_src or 0.0))
        akira_month = float(akira_src.get("cost_rub", 0.0) if isinstance(akira_src, dict) else (akira_src or 0.0))
        self.lbl_finops_month.setText(
            f"За 30 дней: {month_cost:.2f} ₽ · IDE Bridge: {ide_month:.2f} ₽ | Акира: {akira_month:.2f} ₽"
        )

        sess_cost = float(sess.get("cost_rub", 0.0) or 0.0)
        ide_sess_cost = float(ide_sess.get("cost_rub", 0.0) or 0.0)
        bypass_tag = " · [разблокировано]" if stats.get("daily_bypass_active") else ""
        self.lbl_finops_session.setText(
            f"Сессия: {sess_cost:.2f} ₽ | IDE: {ide_sess_cost:.2f} ₽{bypass_tag}"
        )

        alert_text = str(stats.get("last_budget_alert") or "").strip()
        if alert_text:
            self.lbl_finops_alert.setText(alert_text)
            self.lbl_finops_alert.show()
            if hasattr(self, "btn_finops_continue"):
                self.btn_finops_continue.show()
        else:
            self.lbl_finops_alert.hide()
            if hasattr(self, "btn_finops_continue"):
                self.btn_finops_continue.hide()

        active_col, idle_col = self._get_status_colors()
        self.lbl_finops_today.setStyleSheet(f"color: {active_col};")
        self.lbl_finops_month.setStyleSheet(f"color: {idle_col};")
        self.lbl_finops_session.setStyleSheet(f"color: {idle_col};")
        if hasattr(self, "card_finops"):
            self.card_finops._sync_target_height()
            self.card_finops._schedule_sync()

    def _on_finops_reset_session_clicked(self):
        try:
            from services.usage_tracker import get_usage_tracker
            get_usage_tracker().reset_session_counters()
        except Exception as e:
            logger.warning("FinOps session reset failed: %s", e)
        self.refresh_finops_ui()

    def _on_finops_continue_today_clicked(self):
        try:
            from services.usage_tracker import get_usage_tracker
            tracker = get_usage_tracker()
            tracker.allow_budget_bypass_today()
            tracker.reset_session_counters()
        except Exception as e:
            logger.warning("FinOps budget bypass failed: %s", e)
        self.refresh_finops_ui()

    def _update_routerai_status_ui(self):
        active_col, idle_col = self._get_status_colors()
        if self.routerai_key:
            masked = f"{self.routerai_key[:6]}...{self.routerai_key[-4:]}" if len(self.routerai_key) > 12 else "АКТИВЕН"
            self.lbl_routerai_status.setText(f"ПОДКЛЮЧЕН ✓\n({masked})")
            self.lbl_routerai_status.setStyleSheet(f"color: {active_col}")
            self.btn_routerai_auth.setText("ИЗМЕНИТЬ")
        else:
            self.lbl_routerai_status.setText("НЕ ПОДКЛЮЧЕН")
            self.lbl_routerai_status.setStyleSheet(f"color: {idle_col};")
            self.btn_routerai_auth.setText("ПОДКЛЮЧИТЬ")

    def _open_gigachat_auth(self):
        dialog = GigaChatAuthDialog(font_family=self.font_family, parent=self.window())
        dialog.key_saved.connect(self._on_gigachat_key_saved)
        dialog.exec()
        if self.window():
            self.window().activateWindow()
            self.window().raise_()
            self.window().setFocus()

    def _on_gigachat_key_saved(self, key):
        self.gigachat_key = key
        self._update_gigachat_status_ui()
        self.auto_save()
        self._refresh_studio_models_if_open()

    def _update_gigachat_status_ui(self):
        active_col, idle_col = self._get_status_colors()
        if self.gigachat_key:
            self.lbl_gigachat_status.setText("АКТИВЕН ✓")
            self.lbl_gigachat_status.setStyleSheet(f"color: {active_col}")
            self.btn_gigachat_auth.setText("ИЗМЕНИТЬ")
        else:
            self.lbl_gigachat_status.setText("НЕ ПРИВЯЗАН")
            self.lbl_gigachat_status.setStyleSheet(f"color: {idle_col};")
            self.btn_gigachat_auth.setText("НАСТРОИТЬ")

    def _open_yandex_auth(self):
        dialog = YandexAuthDialog(font_family=self.font_family, parent=self.window())
        dialog.token_obtained.connect(self._on_yandex_token_received)
        dialog.exec()
        if self.window():
            self.window().activateWindow()
            self.window().raise_()
            self.window().setFocus()

    def _on_yandex_token_received(self, token):
        self.yandex_music_token = token
        self._update_yandex_status_ui()
        self.auto_save()

    def _update_yandex_status_ui(self):
        active_col, idle_col = self._get_status_colors()
        if self.yandex_music_token:
            self.lbl_ya_status.setText("ПРИВЯЗАНА ✓")
            self.lbl_ya_status.setStyleSheet(f"color: {active_col}")
            self.btn_ya_auth.setText("ИЗМЕНИТЬ")
        else:
            self.lbl_ya_status.setText("НЕ ПРИВЯЗАНА")
            self.lbl_ya_status.setStyleSheet(f"color: {idle_col};")
            self.btn_ya_auth.setText("ВОЙТИ")

    def _open_yandex_iot_auth(self):
        dialog = YandexIotAuthDialog(font_family=self.font_family, parent=self.window())
        dialog.token_obtained.connect(self._on_yandex_iot_token_received)
        dialog.exec()
        if self.window():
            self.window().activateWindow()
            self.window().raise_()
            self.window().setFocus()

    def _on_yandex_iot_token_received(self, token):
        self.yandex_iot_token = token
        self._update_yandex_iot_status_ui()
        self.auto_save()

    def _update_yandex_iot_status_ui(self):
        active_col, idle_col = self._get_status_colors()
        if self.yandex_iot_token:
            self.lbl_ya_iot_status.setText("ПРИВЯЗАН ✓")
            self.lbl_ya_iot_status.setStyleSheet(f"color: {active_col}")
            self.btn_ya_iot_auth.setText("ИЗМЕНИТЬ")
        else:
            self.lbl_ya_iot_status.setText("НЕ ПРИВЯЗАН")
            self.lbl_ya_iot_status.setStyleSheet(f"color: {idle_col};")
            self.btn_ya_iot_auth.setText("ВОЙТИ")

    def _open_spotify_auth(self):
        dialog = SpotifyAuthDialog(font_family=self.font_family, parent=self.window())
        dialog.auth_completed.connect(self._on_spotify_auth_completed)
        dialog.exec()
        if self.window():
            self.window().activateWindow()
            self.window().raise_()
            self.window().setFocus()

    def _on_spotify_auth_completed(self):
        self.spotify_manager.sp = None
        self.spotify_manager._cached_profile_name = ""
        self._update_spotify_status_ui()
        self.auto_save()

    def _disconnect_spotify(self):
        self.spotify_manager.disconnect()
        self._update_spotify_status_ui()
        self.auto_save()

    def _update_spotify_status_ui(self):
        active_col, idle_col = self._get_status_colors()
        if self.spotify_manager.is_authenticated():
            profile_name = self.spotify_manager.get_profile_display_name(allow_network=False)
            status_txt = f"ПРИВЯЗАН · {profile_name} ✓" if profile_name else "ПРИВЯЗАН ✓"
            self.lbl_spotify_status.setText(status_txt)
            self.lbl_spotify_status.setStyleSheet(f"color: {active_col}")
            self.btn_spotify_auth.setText("ИЗМЕНИТЬ")
            if hasattr(self, "btn_spotify_disconnect"):
                self.btn_spotify_disconnect.show()
        else:
            self.lbl_spotify_status.setText("НЕ ПРИВЯЗАН")
            self.lbl_spotify_status.setStyleSheet(f"color: {idle_col};")
            self.btn_spotify_auth.setText("ВОЙТИ")
            if hasattr(self, "btn_spotify_disconnect"):
                self.btn_spotify_disconnect.hide()

    def _update_update_status_ui(self):
        active_col, idle_col = self._get_status_colors()
        if not self.update_download_url:
            self.lbl_update_status.setText("Версия актуальна")
            self.lbl_update_status.setStyleSheet(f"color: {idle_col};")
        else:
            self.lbl_update_status.setStyleSheet(f"color: {active_col}")

    def _update_all_statuses_ui(self):
        self._update_modes_status_ui()
        self._update_routerai_status_ui()
        self._update_gigachat_status_ui()
        self.update_ide_bridge_status_ui()
        self._update_yandex_status_ui()
        self._update_yandex_iot_status_ui()
        self._update_spotify_status_ui()
        self._update_music_selection_ui()
        self._refresh_voiceprint_ui()
        self._update_update_status_ui()
        self.refresh_finops_ui()

    def _apply_button_styles(self):
        if self.current_theme == "light":
            action_css = """
                QPushButton#BentoActionBtn {
                    background-color: #111318;
                    color: #ffffff;
                    border: none;
                    border-radius: 6px;
                    padding: 4px 10px;
                    font-size: 9px;
                    letter-spacing: 0.5px;
                }
                QPushButton#BentoActionBtn:hover {
                    background-color: #2b313d;
                    color: #ffffff;
                }
                QPushButton#BentoActionBtn[compact="true"] {
                    padding: 3px 7px;
                    font-size: 8px;
                    letter-spacing: 0.3px;
                }
            """
            secondary_css = """
                QPushButton#BentoSecondaryBtn {
                    background-color: #ffffff;
                    color: #111318;
                    border: 1.5px solid #111318;
                    border-radius: 6px;
                    padding: 2px 4px;
                    font-size: 8px;
                    letter-spacing: 0.5px;
                }
                QPushButton#BentoSecondaryBtn:hover {
                    background-color: #111318;
                    color: #ffffff;
                    border: 1.5px solid #111318;
                }
            """
            action_buttons = [
                self.btn_enroll_owner, self.btn_manage_faces, self.pair_btn,
                self.btn_routerai_auth, self.btn_gigachat_auth, self.btn_ide_bridge_copy,
                self.btn_ya_auth, self.btn_ya_iot_auth, self.btn_spotify_auth, self.btn_spotify_disconnect,
                self.btn_portrait_clear, self.btn_portrait_save_summary, self.btn_portrait_add_fact,
                self.btn_finops_continue,
            ]
            for btn in action_buttons:
                btn.setStyleSheet(action_css)

            secondary_buttons = [
                self.btn_add_friend, self.btn_preview_alarm,
                self.btn_choose_custom_alarm, self.btn_portrait_refresh,
                self.btn_portrait_edit_summary, self.btn_portrait_cancel_summary,
                self.btn_finops_reset_session, self.btn_finops_refresh,
            ]
            for btn in secondary_buttons:
                btn.setStyleSheet(secondary_css)

            if hasattr(self, 'card_modes') and hasattr(self.card_modes, 'content_widget'):
                for b in self.card_modes.content_widget.findChildren(QPushButton, "BentoActionBtn"):
                    b.setStyleSheet(action_css)
        else:
            action_css = """
                QPushButton#BentoActionBtn {
                    background: qlineargradient(x1:0, y1:0, x2:0, y2:1, stop:0 #ede8db, stop:1 #d6cebe);
                    color: #121008;
                    border: none;
                    border-radius: 6px;
                    padding: 4px 10px;
                    font-size: 9px;
                    letter-spacing: 0.5px;
                }
                QPushButton#BentoActionBtn[compact="true"] {
                    padding: 3px 7px;
                    font-size: 8px;
                    letter-spacing: 0.3px;
                }
                QPushButton#BentoActionBtn:hover {
                    background: #ffffff;
                    color: #121008;
                }
            """
            secondary_css = """
                QPushButton#BentoSecondaryBtn {
                    background-color: #070705;
                    color: #ded7c4;
                    border: 1px solid #78735f;
                    border-radius: 6px;
                    padding: 2px 4px;
                    font-size: 8px;
                    letter-spacing: 0.5px;
                }
                QPushButton#BentoSecondaryBtn:hover {
                    background-color: #1e1b14;
                    color: #ffffff;
                    border: 1px solid #9e9780;
                }
            """
            action_buttons = [
                self.btn_enroll_owner, self.btn_manage_faces, self.pair_btn,
                self.btn_routerai_auth, self.btn_gigachat_auth, self.btn_ide_bridge_copy,
                self.btn_ya_auth, self.btn_ya_iot_auth, self.btn_spotify_auth, self.btn_spotify_disconnect,
                self.btn_portrait_clear, self.btn_portrait_save_summary, self.btn_portrait_add_fact,
                self.btn_finops_continue,
            ]
            for btn in action_buttons:
                btn.setStyleSheet(action_css)

            secondary_buttons = [
                self.btn_add_friend, self.btn_preview_alarm,
                self.btn_choose_custom_alarm, self.btn_portrait_refresh,
                self.btn_portrait_edit_summary, self.btn_portrait_cancel_summary,
                self.btn_finops_reset_session, self.btn_finops_refresh,
            ]
            for btn in secondary_buttons:
                btn.setStyleSheet(secondary_css)

            if hasattr(self, 'card_modes') and hasattr(self.card_modes, 'content_widget'):
                for b in self.card_modes.content_widget.findChildren(QPushButton, "BentoActionBtn"):
                    b.setStyleSheet(action_css)
        self._style_portrait_controls()
        if hasattr(self, "bio_divider"):
            div_col = "rgba(17, 19, 24, 0.12)" if self.current_theme == "light" else "rgba(158, 151, 128, 0.22)"
            self.bio_divider.setStyleSheet(f"background-color: {div_col}; border: none;")

    def _update_theme_ui(self):
        for tog in (
            self.autostart_toggle,
            self.cinema_voice_toggle,
            self.face_rec_toggle,
            self.eye_tracking_toggle,
            self.gestures_toggle,
            self.live_vision_toggle,
            self.live_vision_ambient_toggle,
        ):
            tog.set_theme(self.current_theme)
        for combo_attr in ("gender_combo", "combo_portrait_category", "theme_combo", "alarm_sound_combo", "chattiness_combo"):
            combo = getattr(self, combo_attr, None)
            if combo is not None and hasattr(combo, "set_theme"):
                combo.set_theme(self.current_theme)
        if hasattr(self, 'cards'):
            for card in self.cards:
                card.set_theme(self.current_theme)
        if hasattr(self, 'integration_subgroups'):
            for sub in self.integration_subgroups:
                sub.set_theme(self.current_theme)
        self._apply_button_styles()
        self._update_all_statuses_ui()
        self.update()

    def set_theme(self, theme: str):
        self.current_theme = theme
        idx = self.theme_combo.findData(theme)
        if idx != -1 and self.theme_combo.currentIndex() != idx:
            self.theme_combo.blockSignals(True)
            self.theme_combo.setCurrentIndex(idx)
            self.theme_combo.blockSignals(False)
        self._update_theme_ui()

    def load_settings(self):
        cfg = load_config()
        api_keys = cfg.get("api_keys", {})
        modules = cfg.get("modules", {})

        self.autostart_toggle.setChecked(cfg.get("autostart", False))
        self.cinema_voice_toggle.blockSignals(True)
        self.cinema_voice_toggle.setChecked(bool(cfg.get("cinema_voice_control", True)))
        self.cinema_voice_toggle.blockSignals(False)
        self._refresh_voiceprint_ui()

        theme_val = cfg.get("theme", "dark").lower()
        idx_th = self.theme_combo.findData(theme_val)
        if idx_th != -1:
            self.theme_combo.setCurrentIndex(idx_th)
        self.current_theme = theme_val

        self.name_input.setText(sanitize_user_name(cfg.get("user_name", "друг")))

        vol_val = int(cfg.get("voice_volume", 100))
        self.voice_slider.setValue(vol_val)
        self.lbl_vol_title.setText(f"Голос: {vol_val}%")

        alarm_sound_val = cfg.get("alarm_sound", "alarm_1")
        idx_alarm = self.alarm_sound_combo.findData(alarm_sound_val)
        if idx_alarm != -1:
            self.alarm_sound_combo.setCurrentIndex(idx_alarm)

        chattiness_val = str(cfg.get("chattiness_mode") or "balanced").strip().lower()
        idx_chatty = self.chattiness_combo.findData(chattiness_val)
        if idx_chatty != -1:
            self.chattiness_combo.setCurrentIndex(idx_chatty)

        sounds_dir = get_user_data_path("sounds")
        os.makedirs(sounds_dir, exist_ok=True)
        new_alarm_path = os.path.join(sounds_dir, "custom_alarm.wav")
        old_alarm_path = get_user_data_path("custom_alarm.wav")

        if os.path.exists(old_alarm_path) and not os.path.exists(new_alarm_path):
            try:
                shutil.move(old_alarm_path, new_alarm_path)
            except Exception as e:
                logger.warning("Custom alarm migration failed: %s", e)

        saved_alarm_path = cfg.get("custom_alarm_path", "")
        if saved_alarm_path == old_alarm_path and os.path.exists(new_alarm_path):
            saved_alarm_path = new_alarm_path
            cfg["custom_alarm_path"] = new_alarm_path
            save_config(cfg)

        self.custom_alarm_path = saved_alarm_path
        self.btn_choose_custom_alarm.setVisible(alarm_sound_val == "custom")

        gender_val = cfg.get("user_gender", "male").lower()
        idx_g = self.gender_combo.findData(gender_val)
        if idx_g != -1:
            self.gender_combo.setCurrentIndex(idx_g)

        use_sp = cfg.get("music_service", "yandex") == "spotify" or cfg.get("use_spotify", False)
        self._set_music_service("spotify" if use_sp else "yandex", save=False)

        w_apps = cfg.get("work_apps", [])
        self.work_apps = [x.strip() for x in w_apps.split(",") if x.strip()] if isinstance(w_apps, str) else list(w_apps)

        r_apps = cfg.get("rest_apps", [])
        self.rest_apps = [x.strip() for x in r_apps.split(",") if x.strip()] if isinstance(r_apps, str) else list(r_apps)

        self._update_modes_status_ui()

        self.routerai_key = (
            get_api_key("routerai", cfg=cfg)
            or get_api_key("openrouter", cfg=cfg)
        )
        self._update_routerai_status_ui()

        self.gigachat_key = get_api_key("gigachat", cfg=cfg)
        self._update_gigachat_status_ui()
        self.update_ide_bridge_status_ui()
        self.refresh_portrait_ui(reload_disk=True)

        if hasattr(self, "input_daily_budget"):
            daily_val = cfg.get("daily_budget_limit_rub", 50.0)
            self.input_daily_budget.blockSignals(True)
            self.input_daily_budget.setText(f"{float(daily_val):g}" if daily_val is not None else "50")
            self.input_daily_budget.blockSignals(False)
        if hasattr(self, "input_ide_budget"):
            ide_val = cfg.get("ide_session_limit_rub", 25.0)
            self.input_ide_budget.blockSignals(True)
            self.input_ide_budget.setText(f"{float(ide_val):g}" if ide_val is not None else "25")
            self.input_ide_budget.blockSignals(False)
        self.refresh_finops_ui()

        self.yandex_music_token = get_api_key("yandex_music_token", cfg=cfg)
        self._update_yandex_status_ui()

        self.yandex_iot_token = get_api_key("yandex_iot_token", cfg=cfg)
        self._update_yandex_iot_status_ui()

        self._update_spotify_status_ui()

        vision_legacy = modules.get("vision", False)
        face_on = modules.get("face_recognition", vision_legacy)
        eye_on = modules.get("eye_tracking", vision_legacy)
        gest_on = modules.get("gestures", False)

        self.saved_vision_state = face_on or eye_on or gest_on

        self.face_rec_toggle.blockSignals(True)
        self.eye_tracking_toggle.blockSignals(True)
        self.gestures_toggle.blockSignals(True)

        self.face_rec_toggle.setChecked(face_on)
        self.eye_tracking_toggle.setChecked(eye_on)
        self.gestures_toggle.setChecked(gest_on)

        self.face_rec_toggle.blockSignals(False)
        self.eye_tracking_toggle.blockSignals(False)
        self.gestures_toggle.blockSignals(False)

        has_routerai = bool(getattr(self, "routerai_key", "").strip())
        live_vis_on = bool(cfg.get("live_vision_enabled", False)) and has_routerai
        live_amb_on = bool(cfg.get("live_vision_ambient_enabled", False)) and live_vis_on
        self.saved_live_vision_state = (live_vis_on, live_amb_on)
        self.live_vision_toggle.blockSignals(True)
        self.live_vision_ambient_toggle.blockSignals(True)
        self.live_vision_toggle.setChecked(live_vis_on)
        self.live_vision_ambient_toggle.setChecked(live_amb_on)
        self.live_vision_ambient_toggle.setEnabled(live_vis_on)
        self.live_vision_toggle.blockSignals(False)
        self.live_vision_ambient_toggle.blockSignals(False)

        self._update_face_count_ui()
        self._update_theme_ui()

    def save_settings(self):
        config_data = load_config()

        if "api_keys" not in config_data or not isinstance(config_data["api_keys"], dict):
            config_data["api_keys"] = {}
        if "modules" not in config_data or not isinstance(config_data["modules"], dict):
            config_data["modules"] = {}

        config_data["user_name"] = sanitize_user_name(self.name_input.text())

        config_data["user_gender"] = self.gender_combo.currentData()

        autostart_val = self.autostart_toggle.isChecked()
        config_data["autostart"] = autostart_val
        self._apply_autostart(autostart_val)
        config_data["cinema_voice_control"] = bool(self.cinema_voice_toggle.isChecked())

        theme_val = self.theme_combo.currentData()
        config_data["theme"] = theme_val
        if theme_val != self.current_theme:
            self.theme_changed.emit(theme_val)
            self.current_theme = theme_val

        config_data["voice_volume"] = self.voice_slider.value()
        config_data["alarm_sound"] = self.alarm_sound_combo.currentData()
        config_data["custom_alarm_path"] = self.custom_alarm_path

        prev_chattiness = str(config_data.get("chattiness_mode") or "balanced").strip().lower()
        new_chattiness = str(self.chattiness_combo.currentData() or "balanced").strip().lower()
        config_data["chattiness_mode"] = new_chattiness
        chatter_val = new_chattiness == "chatty"
        config_data["is_ambient_chatter_enabled"] = chatter_val
        parent_win = self.parent()
        if parent_win is not None and hasattr(parent_win, "set_ambient_chatter_enabled"):
            parent_win.set_ambient_chatter_enabled(chatter_val)
        if new_chattiness != prev_chattiness:
            try:
                from services.telegram.telegram_bot import send_chattiness_mode
                send_chattiness_mode(new_chattiness)
            except Exception as exc:
                logger.debug("Chattiness mode WS push skipped: %s", exc)

        use_spotify_val = self._selected_music_service == "spotify"
        config_data["music_service"] = "spotify" if use_spotify_val else "yandex"
        config_data["use_spotify"] = use_spotify_val

        config_data["work_apps"] = self.work_apps
        config_data["rest_apps"] = self.rest_apps

        if hasattr(self, "input_daily_budget"):
            raw_daily = self.input_daily_budget.text().replace(",", ".").strip()
            try:
                config_data["daily_budget_limit_rub"] = max(0.0, float(raw_daily)) if raw_daily else 0.0
            except ValueError:
                config_data["daily_budget_limit_rub"] = 50.0
        if hasattr(self, "input_ide_budget"):
            raw_ide = self.input_ide_budget.text().replace(",", ".").strip()
            try:
                config_data["ide_session_limit_rub"] = max(0.0, float(raw_ide)) if raw_ide else 0.0
            except ValueError:
                config_data["ide_session_limit_rub"] = 25.0

        config_data["api_keys"]["routerai"] = self.routerai_key
        if not self.routerai_key:
            config_data["api_keys"]["openrouter"] = ""
        config_data["api_keys"]["gigachat"] = self.gigachat_key
        config_data["api_keys"]["yandex_music_token"] = self.yandex_music_token
        config_data["api_keys"]["yandex_iot_token"] = self.yandex_iot_token

        config_data["modules"]["routerai"] = bool(self.routerai_key)

        config_data["modules"]["gigachat"] = bool(self.gigachat_key)
        config_data["modules"]["telegram"] = bool(config_data["api_keys"].get("telegram_admin_id", 0))
        config_data["telegram_cloud_chat_enabled"] = True

        face_on = self.face_rec_toggle.isChecked()
        eye_on = self.eye_tracking_toggle.isChecked()
        gest_on = self.gestures_toggle.isChecked()

        config_data["modules"]["face_recognition"] = face_on
        config_data["modules"]["eye_tracking"] = eye_on
        config_data["modules"]["gestures"] = gest_on

        any_vision_on = face_on or eye_on or gest_on
        config_data["modules"]["vision"] = any_vision_on

        has_routerai = bool(getattr(self, "routerai_key", "").strip())
        live_vis_on = bool(self.live_vision_toggle.isChecked()) and has_routerai
        live_amb_on = bool(self.live_vision_ambient_toggle.isChecked()) and live_vis_on
        if not has_routerai:
            self.live_vision_toggle.blockSignals(True)
            self.live_vision_ambient_toggle.blockSignals(True)
            self.live_vision_toggle.setChecked(False)
            self.live_vision_ambient_toggle.setChecked(False)
            self.live_vision_toggle.blockSignals(False)
            self.live_vision_ambient_toggle.blockSignals(False)
        self.live_vision_ambient_toggle.setEnabled(live_vis_on)
        config_data["live_vision_enabled"] = live_vis_on
        config_data["live_vision_ambient_enabled"] = live_amb_on

        try:
            save_config(config_data)
            self.refresh_finops_ui()
            if config_data.get("api_keys", {}).get("telegram_admin_id"):
                from services.telegram.telegram_bot import sync_cloud_profile_to_server
                sync_cloud_profile_to_server(config_data)

            if not any_vision_on and self.saved_vision_state:
                self.speak_requested.emit("Закрываю глазки!")

            if any_vision_on != self.saved_vision_state:
                self.saved_vision_state = any_vision_on
                self.vision_state_changed.emit(any_vision_on)

            new_live_state = (live_vis_on, live_amb_on)
            if new_live_state != self.saved_live_vision_state:
                self.saved_live_vision_state = new_live_state
                self.live_vision_state_changed.emit(live_vis_on, live_amb_on)

        except Exception as e:
            self.status_label.setText("✕ ОШИБКА")
            self.status_label.setStyleSheet("color: #ff5252; font-size: 8px")
            logger.error("[Settings Save Error]: %s", e)

    def _on_border_anim_step(self, val):
        self.border_opacity = float(val)
        self.update()

    def fade_in_border(self, duration=350):
        if hasattr(self, "timer") and not self.timer.isActive():
            safe_fps = max(1, int(getattr(self, "target_fps", 144)))
            self.timer.start(max(1, round(1000.0 / safe_fps)))
        self.border_anim.stop()
        self.border_anim.setDuration(duration)
        self.border_anim.setStartValue(self.border_opacity)
        self.border_anim.setEndValue(1.0)
        self.border_anim.start()

    def fade_out_border(self, duration=150):
        self.border_anim.stop()
        self.border_anim.setDuration(duration)
        self.border_anim.setStartValue(self.border_opacity)
        self.border_anim.setEndValue(0.0)
        self.border_anim.start()

    def reset_border(self):
        self.border_anim.stop()
        self.border_opacity = 0.0
        self.update()

    def animate_border(self):
        if self.border_opacity > 0.001:
            if hasattr(self, "cards") and any(c.anim.state() == QVariantAnimation.State.Running for c in self.cards):
                return
            self.border_phase += 0.015 * getattr(self, "speed_mult", 1.0)
            self.update()

    def _refresh_voiceprint_ui(self):
        active_col, idle_col = self._get_status_colors()
        if self.speaker_verifier.is_enrolled():
            owner_name = self.speaker_verifier.get_owner_name()
            users = self.speaker_verifier.get_users_list()
            friends = [u["name"] for u in users if not u["is_owner"]]
            friends_str = f" | Доверенные: {', '.join(friends)}" if friends else ""
            self.lbl_vp_status.setText(f"Владелец: {owner_name}{friends_str}")
            self.lbl_vp_status.setStyleSheet(f"color: {active_col};")
            self.btn_enroll_owner.setText("ПЕРЕЗАПИСАТЬ")
            self.btn_add_friend.setEnabled(True)
        else:
            self.lbl_vp_status.setText("Слепок: не записан")
            self.lbl_vp_status.setStyleSheet(f"color: {idle_col};")
            self.btn_enroll_owner.setText("ЗАПИСАТЬ")
            self.btn_add_friend.setEnabled(False)

    def _open_enroll_owner(self):
        dialog = VoiceEnrollmentDialog(self.speaker_verifier, is_owner=True, font_family=self.font_family, parent=self.window())
        dialog.enrollment_completed.connect(self._refresh_voiceprint_ui)
        dialog.exec()
        if self.window():
            self.window().activateWindow()

    def _open_enroll_friend(self):
        dialog = VoiceEnrollmentDialog(self.speaker_verifier, is_owner=False, font_family=self.font_family, parent=self.window())
        dialog.enrollment_completed.connect(self._refresh_voiceprint_ui)
        dialog.exec()
        if self.window():
            self.window().activateWindow()

    def _prepare_focus_layout(self):
        if hasattr(self, "cards"):
            for card in self.cards:
                if getattr(card, "is_expanded", False) and hasattr(card, "_sync_target_height"):
                    card._sync_target_height()
        if hasattr(self, "scroll") and self.scroll is not None:
            content_w = self.scroll.widget()
            if content_w is not None and content_w.layout() is not None:
                content_w.layout().activate()
            self.scroll.updateGeometry()
        if self.layout() is not None:
            self.layout().activate()

    def _capture_focus_snapshot_state(self):
        prev_border = float(getattr(self, "border_opacity", 0.0))
        self.border_opacity = 0.0
        return prev_border

    def _restore_focus_snapshot_state(self, state):
        self.border_opacity = float(state or 0.0)

    def paintEvent(self, event):
        if self._paint_focus_snapshot():
            return

        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)

        w, h = self.width(), self.height()
        if w < 15 or h < 15:
            return

        rect = QRectF(0.75, 0.75, w - 1.5, h - 1.5)
        path = QPainterPath()
        path.addRoundedRect(rect, 12, 12)

        bg_col = QColor(234, 238, 246, 252) if self.current_theme == "light" else QColor(8, 8, 5, 240)
        painter.fillPath(path, bg_col)

        if self.border_opacity > 0.001:
            cx, cy = w / 2, h / 2
            dx = math.cos(self.border_phase) * w
            dy = math.sin(self.border_phase) * h

            border_width = 2.5 if self.current_theme == "light" else 1.5
            border_grad = QLinearGradient(cx - dx, cy - dy, cx + dx, cy + dy)
            if self.current_theme == "light":
                border_grad.setColorAt(0.0, QColor(17, 19, 24, 75))
                border_grad.setColorAt(0.35, QColor(17, 19, 24, 185))
                border_grad.setColorAt(0.5, QColor(17, 19, 24, 255))
                border_grad.setColorAt(0.65, QColor(17, 19, 24, 185))
                border_grad.setColorAt(1.0, QColor(17, 19, 24, 75))
            else:
                border_grad.setColorAt(0.0, QColor("#141310"))
                border_grad.setColorAt(0.35, QColor("#38352b"))
                border_grad.setColorAt(0.5, QColor("#78735f"))
                border_grad.setColorAt(0.65, QColor("#38352b"))
                border_grad.setColorAt(1.0, QColor("#141310"))

            painter.setOpacity(self.border_opacity)
            pen_border = QPen(QBrush(border_grad), border_width)
            painter.setPen(pen_border)
            painter.setBrush(Qt.BrushStyle.NoBrush)
            painter.drawPath(path)