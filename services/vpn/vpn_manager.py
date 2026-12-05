import os
import sys
import re
import shutil
import psutil
from core.logger import get_logger
from core.utils.config import load_config, save_config

logger = get_logger("vpn_manager")
from services.vpn.adapters.core_adapter import CoreAdapter
from services.vpn.adapters.gui_adapter import GuiAdapter


class VpnManager:
    SUPPORTED_VPNS = (
        ("browsec", "sota", "happ", "v2ray", "wireguard")
        if sys.platform == "win32"
        else ("browsec", "sota", "happ")
    )
    VPN_ALIASES = {
        "browsec": [
            "browsec", "броусек", "браусек", "бросек", "браусик", "броусик",
            "browsec vpn", "броусек впн", "браусек впн", "бросек впн",
            "бровсек", "бровзек", "browzec"
        ],
        "sota": [
            "сота", "sota", "соту", "соте", "сотой", "соты", "сотовый",
            "sota vpn", "sota connect", "сота впн", "соту впн", "соте впн",
            "сото", "сома", "сона", "сопа", "с0та", "сота вп", "соточка",
            "сотка", "соты впн", "сота коннект", "сота соединение",
            "сота интернет", "салат", "салата", "салату", "салате",
            "салатом", "салаты", "салатик", "салату впн", "салат впн",
            "сорту", "сотру"
        ],
        "happ": [
            "happ", "хапп", "хэпп", "хепп", "хап", "хэп", "хеп", "хат",
            "хаппа", "хаппе", "хаппом", "хаппу", "happ vpn", "хапп впн", "хэпп впн",
            "хаб", "хабб", "хаппи", "хэппи", "хепи", "хапи", "хап впн",
            "хэп впн", "хеп впн", "хапп соединение", "хапп интернет",
            "хапп сервис"
        ],
        "v2ray": [
            "v2ray", "xray", "в2рей", "в2рай", "иксрей", "ви ту рэй", "ви ту рей",
            "виту рэй", "витурей", "витурэй", "v2ray vpn", "в2рей впн",
            "втурай", "втурэй", "витурай", "витурэй", "виту рай",
            "виту рей", "витурай впн", "витурэй впн", "втурея",
            "втурей", "втурый"
        ],
        "wireguard": [
            "wireguard", "вайргард", "вирегуард", "варгвард", "варгард", "варгарт",
            "вайргарда", "вайргарду", "вайргардом", "wireguard vpn",
            "вайргард впн", "вайргард сервис", "вайргард подключение",
            "вайргард интернет", "вайргуард", "вайргвард", "вайргарт",
            "вайргорд", "виргард", "виргуард", "вайргард соединение"
        ]
    }

    VPN_DISPLAY_NAMES = {
        "browsec": "Browsec",
        "sota": "Sota",
        "happ": "Happ",
        "v2ray": "V2Ray",
        "wireguard": "WireGuard"
    }

    GENERIC_VPN_TRIGGERS = [
        "впн", "vpn", "вэ пэ эн", "вэпээн", "випиэн", "ви пи эн", "впээн", "вэпэн",
        "вэпээн", "випиэн", "вэпэн", "випэн", "впнн", "вппн", "ввпн", "впм",
        "вбн", "фпн", "впэен", "впиэн"
    ]

    def __init__(self):
        self.core = CoreAdapter()
        self.gui = GuiAdapter()
        self.last_active_vpn = None

    def is_process_running(self, process_names: list) -> bool:
        """Проверяет, запущен ли хотя бы один процесс из списка."""
        low_names = [p.lower() for p in process_names]
        for proc in psutil.process_iter(['name']):
            try:
                pname = (proc.info['name'] or '').lower()
                if any(pname == target for target in low_names):
                    return True
            except (psutil.NoSuchProcess, psutil.AccessDenied):
                continue
        return False

    def detect_installed_vpns(self) -> list[str]:
        """Определяет, какие VPN-клиенты установлены в системе у пользователя."""
        installed = []
        is_win = sys.platform == "win32"

        browsec_procs = ["browsec.exe", "browbox.exe", "browray.exe"] if is_win else ["browsec", "browsec-desktop", "browbox", "browray"]
        sota_procs = ["sota connect.exe", "sotaconnect.exe", "sota.exe", "sotaconnectclient.exe"] if is_win else ["sota connect", "sotaconnect", "sota-connect", "sota", "sotaconnectclient"]
        happ_procs = ["happ.exe"] if is_win else ["happ", "happ-desktop"]

        # 1. Browsec
        try:
            if self.gui._find_browsec_target() or self.is_process_running(browsec_procs):
                installed.append("browsec")
        except Exception as e:
            logger.debug("Browsec VPN detection skipped: %s", e)

        # 2. Sota
        try:
            if self.gui._find_sota_target() or self.is_process_running(sota_procs):
                installed.append("sota")
        except Exception as e:
            logger.debug("Sota VPN detection skipped: %s", e)

        # 3. Happ
        try:
            if self.gui._find_happ_target() or self.is_process_running(happ_procs):
                installed.append("happ")
        except Exception as e:
            logger.debug("Happ VPN detection skipped: %s", e)

        if is_win:
            # 4. V2Ray / Xray (только Windows)
            try:
                if (os.path.exists(r"C:\v2ray\v2ray.exe")
                        or shutil.which("v2ray.exe")
                        or shutil.which("xray.exe")
                        or self.is_process_running(["v2ray.exe", "xray.exe"])):
                    installed.append("v2ray")
            except Exception as e:
                logger.debug("V2Ray VPN detection skipped: %s", e)

            # 5. WireGuard (только Windows)
            try:
                prog_files = os.environ.get("PROGRAMFILES", r"C:\Program Files")
                wg_path = os.path.join(prog_files, "WireGuard", "wireguard.exe")
                if (os.path.exists(wg_path)
                        or shutil.which("wireguard.exe")
                        or self.is_process_running(["wireguard.exe"])):
                    installed.append("wireguard")
            except Exception as e:
                logger.debug("WireGuard VPN detection skipped: %s", e)

        return installed

    def get_running_vpns(self) -> list[str]:
        """Возвращает список VPN-клиентов, которые запущены прямо сейчас."""
        running = []
        if sys.platform == "win32":
            checks = [
                ("browsec", ["browsec.exe", "browbox.exe", "browray.exe"]),
                ("sota", ["sota connect.exe", "sotaconnect.exe", "sota.exe", "sotaconnectclient.exe"]),
                ("happ", ["happ.exe"]),
                ("v2ray", ["v2ray.exe", "xray.exe"]),
                ("wireguard", ["wireguard.exe"]),
            ]
        else:
            checks = [
                ("browsec", ["browsec", "browsec-desktop", "browbox", "browray"]),
                ("sota", ["sota connect", "sotaconnect", "sota-connect", "sota", "sotaconnectclient"]),
                ("happ", ["happ", "happ-desktop"]),
            ]

        for key, procs in checks:
            if key == "browsec" and self.gui.is_browsec_tunnel_active():
                running.append(key)
            elif self.is_process_running(procs):
                running.append(key)
        return running

    def get_configured_vpn(self) -> str:
        cfg = load_config()
        val = cfg.get("vpn_service", "none").lower()
        if sys.platform != "win32" and val in ("v2ray", "wireguard"):
            return "none"
        return val

    def set_configured_vpn(self, vpn_type: str):
        cfg = load_config()
        cfg["vpn_service"] = vpn_type
        try:
            save_config(cfg)
        except Exception as e:
            logger.error("[VpnManager Save Error]: %s", e)

    def parse_vpn_name(self, text: str) -> str:
        text_low = text.lower().strip()
        for vpn_key, triggers in self.VPN_ALIASES.items():
            for trig in triggers:
                pattern = r'\b' + re.escape(trig) + r'\b' if ' ' not in trig else re.escape(trig)
                if re.search(pattern, text_low):
                    return vpn_key
        return "none"

    def is_generic_vpn_mention(self, text: str) -> bool:
        text_low = text.lower().strip()
        return any(re.search(r'\b' + re.escape(w) + r'\b', text_low) for w in self.GENERIC_VPN_TRIGGERS)

    def connect(self, specific_vpn: str = None) -> str:
        target = specific_vpn
        if not target or target == "none":
            installed = self.detect_installed_vpns()
            if len(installed) == 1:
                target = installed[0]
            else:
                target = self.get_configured_vpn()

        if sys.platform != "win32" and target in ("v2ray", "wireguard"):
            disp = self.VPN_DISPLAY_NAMES.get(target, target)
            return f"Клиент {disp} поддерживается только в Windows-версии. На Linux используй Sota Connect, Browsec или Happ."

        if target == "browsec":
            res = self.gui.connect_browsec()
            self.last_active_vpn = "browsec"
            return res
        elif target == "sota":
            res = self.gui.connect_sota()
            self.last_active_vpn = "sota"
            return res
        elif target == "happ":
            res = self.gui.connect_happ()
            self.last_active_vpn = "happ"
            return res
        elif target == "v2ray":
            res = self.core.connect_v2ray("C:\\v2ray\\v2ray.exe")
            self.last_active_vpn = "v2ray"
            return res
        elif target == "wireguard":
            res = self.core.connect_wireguard()
            self.last_active_vpn = "wireguard"
            return res
        else:
            return "none"

    def disconnect(self, specific_vpn: str = None) -> str:
        target = specific_vpn or self.last_active_vpn
        if not target or target == "none":
            running = self.get_running_vpns()
            if len(running) == 1:
                target = running[0]
            else:
                installed = self.detect_installed_vpns()
                if len(installed) == 1:
                    target = installed[0]
                else:
                    target = self.get_configured_vpn()

        if sys.platform != "win32" and target in ("v2ray", "wireguard"):
            disp = self.VPN_DISPLAY_NAMES.get(target, target)
            return f"Клиент {disp} поддерживается только в Windows-версии. На Linux используй Sota Connect, Browsec или Happ."

        if target == "browsec":
            res = self.gui.disconnect_browsec()
            self.last_active_vpn = None
            return res
        elif target == "sota":
            res = self.gui.disconnect_sota()
            self.last_active_vpn = None
            return res
        elif target == "happ":
            res = self.gui.disconnect_happ()
            self.last_active_vpn = None
            return res
        elif target == "v2ray":
            res = self.core.disconnect_v2ray()
            self.last_active_vpn = None
            return res
        elif target == "wireguard":
            res = self.core.disconnect_wireguard()
            self.last_active_vpn = None
            return res
        else:
            return "none"