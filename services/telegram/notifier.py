import os
import threading
import base64
import cv2
from core.logger import get_logger
from services.telegram.telegram_bot import send_alert_to_server, send_text_to_server
from core.utils.platform_utils import open_video_capture

logger = get_logger("notifier")


def _send_photo_worker(frame_or_path, caption: str):
    try:
        base64_img = ""
        if isinstance(frame_or_path, str) and os.path.exists(frame_or_path):
            with open(frame_or_path, "rb") as f:
                base64_img = base64.b64encode(f.read()).decode("utf-8")
        elif frame_or_path is not None:
            ret, buffer = cv2.imencode(".png", frame_or_path)
            if ret and buffer is not None:
                base64_img = base64.b64encode(buffer.tobytes()).decode("utf-8")
        else:
            cap = open_video_capture(0)
            ret, frame = cap.read()
            cap.release()
            if ret and frame is not None:
                ret2, buffer = cv2.imencode(".png", frame)
                if ret2 and buffer is not None:
                    base64_img = base64.b64encode(buffer.tobytes()).decode("utf-8")

        if base64_img:
            send_alert_to_server(base64_img, caption)
    except Exception as e:
        logger.error("[Notifier Error]: %s", e)


def send_security_alert(frame_or_path=None, caption="⚠️ Внимание! Замечен посторонний пользователь. Заблокировать ПК?"):
    threading.Thread(target=_send_photo_worker, args=(frame_or_path, caption), daemon=True).start()


def send_telegram_notification(text: str):
    threading.Thread(target=send_text_to_server, args=(text,), daemon=True).start()