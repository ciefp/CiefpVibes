# -*- coding: utf-8 -*-

from __future__ import print_function
from .picon_manager import PiconManager
import os
import json 
import shutil
import subprocess
import logging
import urllib.request
import uuid
import time
import urllib.parse
from ftplib import FTP
from Components.ActionMap import ActionMap
from Components.Label import Label
from Components.Sources.List import List
from Components.ServiceEventTracker import ServiceEventTracker
from Components.ProgressBar import ProgressBar
from Components.FileList import FileList
from Components.Pixmap import Pixmap
from Screens.Screen import Screen
from Screens.ChoiceBox import ChoiceBox
from Screens.MessageBox import MessageBox
from Screens.VirtualKeyBoard import VirtualKeyBoard
from Tools.Directories import fileExists
from enigma import eServiceReference, eTimer, iPlayableService, gFont, iServiceInformation, RT_HALIGN_LEFT, RT_VALIGN_CENTER, eConsoleAppContainer, eEPGCache
from Plugins.Plugin import PluginDescriptor
from urllib.parse import unquote
from Components.config import config, ConfigSelection, ConfigSubsection
# OpenDirectory Downloader
try:
    from .opendirdownloader import OpenDirDownloaderScreen
    OPENDIR_DOWNLOADER_AVAILABLE = True
except ImportError:
    OPENDIR_DOWNLOADER_AVAILABLE = False
    print("[CiefpVibes] OpenDirDownloader not available")
# Satellite Radio Lamedb Modul
try:
    from .CiefpSatelliteRadio import (
        CiefpSatelliteRadioScreen,
        CiefpDABRadioScreen,
        is_dab_available,
        get_satellite_name_from_service_ref  # <-- DODATO
    )
    SAT_RADIO_AVAILABLE = True
    DAB_RADIO_AVAILABLE = True
    print("[CiefpVibes] CiefpSatelliteRadio + DAB loaded!")
except ImportError as e:
    SAT_RADIO_AVAILABLE = False
    DAB_RADIO_AVAILABLE = False
    get_satellite_name_from_service_ref = lambda x: ""  # fallback
    print(f"[CiefpVibes] CiefpSatelliteRadio import error: {e}")

# Na vrhu fajla, posle import-ova:
try:
    from enigma import iServiceInformation
    # Proveri da li konstante postoje
    if not hasattr(iServiceInformation, 'sRdsRadioText'):
        # Definiši ih (brojevi su standardni za Enigma2)
        iServiceInformation.sRdsRadioText = 23
        iServiceInformation.sRdsProgramService = 24
        iServiceInformation.sRdsRadioTextPlus = 25
        iServiceInformation.sRdsProgramType = 26
        iServiceInformation.sRdsProgramIdentification = 27
        print("[CiefpVibes] RDS constants defined manually")
except Exception as e:
    print(f"[CiefpVibes] RDS constants error: {e}")

# DEBUG RDS CONSTANTS
try:
    from enigma import iServiceInformation
    print(f"[CiefpVibes] RDS constants: sRdsRadioText={iServiceInformation.sRdsRadioText}, sRdsProgramService={iServiceInformation.sRdsProgramService}")
except:
    pass

def is_satellite_radio_service(service_ref):
    if not service_ref:
        return False
    if isinstance(service_ref, str):
        parts = service_ref.split(':')
        if len(parts) >= 4:
            reftype = parts[0]
            # DAB+ — prihvati SVE service type-ove (1, 2, A, 10)
            if reftype == '4115':
                return True
            # DVB radio
            if reftype == '1' and parts[1] == '0':
                service_type = parts[2].upper() if len(parts) > 2 else ''
                if service_type in ('2', 'A', '10'):
                    return True
    return False

def create_dvb_service_reference(service_ref):
    """Kreira eServiceReference za DVB service (satelitski radio)"""
    # Format: 1:0:2:SID:TID:NID:Namespace:0:0:0:
    # Enigma2 očekuje: 1:0:2:XXXX:XXXX:XXXX:XXXXXXXX:0:0:0:
    return eServiceReference(service_ref)
# === EPG FUNKCIJE ===
def get_current_service():
    """Vraća trenutni servis (ref) koji se gleda"""
    try:
        from Screens.InfoBar import InfoBar
        if InfoBar.instance:
            playing_service = InfoBar.instance.session.nav.getCurrentlyPlayingServiceReference()
            if playing_service:
                return playing_service
    except Exception as e:
        print(f"[CiefpVibes] get_current_service error: {e}")
    return None

def get_current_epg_event():
    """Vraća trenutni EPG event kao dict"""
    service = get_current_service()
    if not service:
        return None

    try:
        epg = eEPGCache.getInstance()
        event = epg.lookupEventTime(service, -1, 0)  # current event
        if not event:
            return None

        # tuple format: (begin, duration, title, short, ext, ...)
        if isinstance(event, tuple) and len(event) >= 5:
            return {
                'name': str(event[2]) if len(event) > 2 else '',
                'short': str(event[3]) if len(event) > 3 else '',
                'ext': str(event[4]) if len(event) > 4 else '',
                'begin': int(event[0]) if len(event) > 0 and event[0] is not None else None,
                'duration': int(event[1]) if len(event) > 1 and event[1] is not None else None,
            }
        elif hasattr(event, 'getEventName'):
            return {
                'name': event.getEventName() or '',
                'short': event.getShortDescription() or '',
                'ext': event.getExtendedDescription() or '',
                'begin': event.getBeginTime() if hasattr(event, 'getBeginTime') else None,
                'duration': event.getDuration() if hasattr(event, 'getDuration') else None,
            }
    except Exception as e:
        print(f"[CiefpVibes] EPG lookup error: {e}")
    return None

def get_next_epg_events(max_items=5):
    """Vraća listu narednih EPG eventova"""
    service = get_current_service()
    if not service:
        return []

    epg = eEPGCache.getInstance()
    out = []

    try:
        # Trenutni event
        cur = epg.lookupEventTime(service, -1, 0)
        if not cur:
            return out

        cur_d = None
        if isinstance(cur, tuple) and len(cur) >= 5:
            cur_d = {
                'name': str(cur[2]),
                'begin': int(cur[0]) if cur[0] else None,
                'duration': int(cur[1]) if cur[1] else None,
            }
        elif hasattr(cur, 'getEventName'):
            cur_d = {
                'name': cur.getEventName() or '',
                'begin': cur.getBeginTime() if hasattr(cur, 'getBeginTime') else None,
                'duration': cur.getDuration() if hasattr(cur, 'getDuration') else None,
            }

        if not cur_d or not cur_d.get('name'):
            return out

        out.append(cur_d)

        # Naredni eventovi
        t = cur_d.get('begin')
        dur = cur_d.get('duration')
        if not t or not dur:
            return out

        next_time = int(t) + int(dur) + 1

        for _ in range(max_items - 1):
            ev = epg.lookupEventTime(service, next_time, 0)
            if not ev:
                break

            ev_d = None
            if isinstance(ev, tuple) and len(ev) >= 5:
                ev_d = {
                    'name': str(ev[2]),
                    'begin': int(ev[0]) if ev[0] else None,
                    'duration': int(ev[1]) if ev[1] else None,
                }
            elif hasattr(ev, 'getEventName'):
                ev_d = {
                    'name': ev.getEventName() or '',
                    'begin': ev.getBeginTime() if hasattr(ev, 'getBeginTime') else None,
                    'duration': ev.getDuration() if hasattr(ev, 'getDuration') else None,
                }

            if not ev_d or not ev_d.get('name'):
                break

            out.append(ev_d)

            b = ev_d.get('begin')
            d = ev_d.get('duration')
            if not b or not d:
                break
            next_time = int(b) + int(d) + 1

    except Exception as e:
        print(f"[CiefpVibes] get_next_epg_events error: {e}")

    return out


# === RDS FUNKCIJE ===
def get_current_rds_text():
    """
    Dohvata RDS RadioText sa trenutnog servisa
    """
    try:
        from Screens.InfoBar import InfoBar
        if not InfoBar.instance:
            return None

        service = InfoBar.instance.session.nav.getCurrentService()
        if not service:
            return None

        info = service.info()
        if not info:
            return None

        # Probaj sve RDS varijante
        rds_text = info.getInfoString(iServiceInformation.sRdsRadioText)
        if rds_text and rds_text.strip():
            return rds_text.strip()

        # Ako nema RadioText, probaj Program Service
        rds_ps = info.getInfoString(iServiceInformation.sRdsProgramService)
        if rds_ps and rds_ps.strip():
            return rds_ps.strip()

        # Probaj RadioText Plus
        rds_plus = info.getInfoString(iServiceInformation.sRdsRadioTextPlus)
        if rds_plus and rds_plus.strip():
            return rds_plus.strip()

    except Exception as e:
        print(f"[CiefpVibes] RDS error: {e}")

    return None

def get_current_rds_info():
    """
    Dohvata sve RDS informacije sa trenutnog servisa
    """
    try:
        service_handler = None
        from Screens.InfoBar import InfoBar
        if InfoBar.instance:
            service_handler = InfoBar.instance.session.nav.getCurrentService()

        if not service_handler:
            return None

        info = service_handler.info()
        if not info:
            return None

        rds_data = {
            'text': info.getInfoString(iServiceInformation.sRdsRadioText) or '',
            'ps': info.getInfoString(iServiceInformation.sRdsProgramService) or '',
            'plus': info.getInfoString(iServiceInformation.sRdsRadioTextPlus) or '',
            'pty': info.getInfoString(iServiceInformation.sRdsProgramType) or '',
            'pi': info.getInfoString(iServiceInformation.sRdsProgramIdentification) or '',
        }

        return rds_data
    except Exception as e:
        print(f"[CiefpVibes] RDS info error: {e}")
        return None

def get_rds_from_enigma2():
    """
    Dohvata RDS direktno iz Enigma2 RDS dekodera
    Koristi eDVBServicePlay RDS podatke
    """
    try:
        from Screens.InfoBar import InfoBar
        if not InfoBar.instance:
            return None

        service = InfoBar.instance.session.nav.getCurrentService()
        if not service:
            return None

        # Pokušaj preko RDS dekodera
        try:
            # Ovo je direktan pristup RDS podacima
            if hasattr(service, 'getRDS'):
                rds_data = service.getRDS()
                if rds_data:
                    # RDS data može biti tuple ili string
                    if isinstance(rds_data, tuple):
                        # (radiotext, program_service, ...)
                        if len(rds_data) > 0 and rds_data[0]:
                            return str(rds_data[0]).strip()
                    elif isinstance(rds_data, str):
                        return rds_data.strip()
        except:
            pass

        # Pokušaj preko info sa različitim indeksima
        info = service.info()
        if info:
            # Standardni RDS indeksi za Enigma2
            rds_indices = {
                23: 'sRdsRadioText',
                24: 'sRdsProgramService',
                25: 'sRdsRadioTextPlus',
                26: 'sRdsProgramType',
                27: 'sRdsProgramIdentification',
                28: 'sRdsRadioText2',  # Neke verzije
                29: 'sRdsProgramService2',  # Neke verzije
            }

            for idx, name in rds_indices.items():
                try:
                    val = info.getInfoString(idx)
                    if val and val.strip():
                        print(f"[CiefpVibes] RDS via idx {idx} ({name}): {val}")
                        return val.strip()
                except:
                    pass

        # Pokušaj preko event-a (ako je RDS u EPG-u)
        try:
            from enigma import eEPGCache
            ref = InfoBar.instance.session.nav.getCurrentlyPlayingServiceReference()
            if ref:
                epg = eEPGCache.getInstance()
                event = epg.lookupEventTime(ref, -1, 0)
                if event:
                    # Neki RDS podaci mogu biti u EPG-u
                    if hasattr(event, 'getRds'):
                        rds = event.getRds()
                        if rds:
                            return str(rds).strip()
        except:
            pass

    except Exception as e:
        print(f"[CiefpVibes] get_rds_from_enigma2 error: {e}")

    return None
def get_signal_info():
    """
    Čita signal info iz frontend-a (isto kao CiefpSignalInfo plugin).
    Vraća dict: {"snr": int, "agc": int, "ber": int, "db": float}
    """
    try:
        from Screens.InfoBar import InfoBar

        if not InfoBar.instance:
            return None

        service = InfoBar.instance.session.nav.getCurrentService()
        if not service:
            return None

        frontendInfo = service.frontendInfo()
        if not frontendInfo:
            return None

        fd = frontendInfo.getAll(True)
        if not fd:
            return None

        # Signal kvalitet (0-65535)
        quality = fd.get("tuner_signal_quality", 0)
        snr_percent = min(100, quality // 655)

        # DB vrednost
        snr_db = fd.get("tuner_signal_quality_db", 0) / 100.0

        # BER
        ber = fd.get("tuner_bit_error_rate", 0)

        # AGC / Signal power (0-65535)
        power = fd.get("tuner_signal_power", 0)
        agc_percent = min(100, power // 655)

        # Ako DB nije dostupan, aproksimiraj iz SNR-a
        if snr_db <= 0.0 and snr_percent > 0:
            snr_db = (snr_percent / 100.0) * 20.0

        return {
            "snr": snr_percent,
            "agc": agc_percent,
            "ber": ber,
            "db": snr_db,
        }
    except Exception as e:
        print(f"[CiefpVibes] get_signal_info error: {e}")
        return None
    
# TMP cache config
config.plugins.ciefpTmpCache = ConfigSubsection()
config.plugins.ciefpTmpCache.auto_clear = ConfigSelection(default="500", choices=[
    ("0", "Disabled"),
    ("100", "100 MB"),
    ("200", "200 MB"),
    ("300", "300 MB"),
    ("500", "500 MB"),
    ("1000", "1 GB")
])

PLUGIN_NAME = "CiefpVibes"
PLUGIN_DESC = "Jukebox play music locally and online"
PLUGIN_VERSION = "3.0"
PLUGIN_DIR = os.path.dirname(__file__) or "/usr/lib/enigma2/python/Plugins/Extensions/CiefpVibes"
CACHE_DIR = "/tmp/ciefpvibes_cache"
os.makedirs(CACHE_DIR, exist_ok=True)

# === UPDATE SYSTEM VARIABLES ===
UPDATE_VERSION_URL = "https://raw.githubusercontent.com/ciefp/CiefpVibes/main/version.txt"
UPDATE_COMMAND = "wget -q --no-check-certificate https://raw.githubusercontent.com/ciefp/CiefpVibes/main/installer.sh -O - | /bin/sh"
BACKUP_FILE = "/tmp/ciefpvibes_backup.txt"

# Setup logging for updates
LOG_FILE = "/tmp/ciefpvibes_update.log"
def setup_update_logging():
    logger = logging.getLogger("CiefpVibesUpdate")
    logger.propagate = False
    if logger.handlers:
        logger.handlers.clear()
    
    logger.setLevel(logging.INFO)
    formatter = logging.Formatter('%(asctime)s - %(levelname)s - %(message)s')
    
    try:
        handler = logging.FileHandler(LOG_FILE, mode='a', encoding='utf-8')
        handler.setFormatter(formatter)
        logger.addHandler(handler)
    except Exception as e:
        pass
    
    return logger

update_logger = setup_update_logging()
# === END UPDATE SYSTEM ===

# MREŽNI MOUNT POINT
NETWORK_MOUNT = "/media/network"
os.makedirs(NETWORK_MOUNT, exist_ok=True)

# GitHub URL-ovi
GITHUB_M3U_ARTIST_URL = "https://api.github.com/repos/ciefp/CiefpVibesFiles/contents/M3U-ARTIST"
GITHUB_M3U_MIX_URL = "https://api.github.com/repos/ciefp/CiefpVibesFiles/contents/M3U-MIX"
GITHUB_M3U_EXYU_URL = "https://api.github.com/repos/ciefp/CiefpVibesFiles/contents/M3U-EXYU"
GITHUB_TV_URL = "https://api.github.com/repos/ciefp/CiefpVibesFiles/contents/TV"
GITHUB_RADIO_URL = "https://api.github.com/repos/ciefp/CiefpVibesFiles/contents/RADIO"
# GitHub URL za DAB+ bukete
GITHUB_DAB_URL = "https://api.github.com/repos/ciefp/CiefpVibesFiles/contents/DAB_RADIO"

# Lokalni folder za DAB+ bukete (za OpenATV Radio listu)
DAB_BOUQUET_DIR = "/etc/enigma2"

# Cache folder za privremene DAB+ bukete
DAB_CACHE_DIR = "/tmp/ciefpvibes_dab_cache"
os.makedirs(DAB_CACHE_DIR, exist_ok=True)

class CiefpVibesMain(Screen):
    def buildSkin(self):
        bg = getattr(self, "current_bg", "background4.png")
        ib = getattr(self, "current_ib", "infobar4.png")

        return '''<?xml version="1.0" encoding="utf-8"?>
        <screen position="center,center" size="1920,1080" flags="wfNoBorder" backgroundColor="transparent">
            <ePixmap pixmap="%s/backgrounds/%s" position="0,0" size="1920,1080" alphatest="blend" zPosition="-1"/>

            <!-- Gornji deo sa listom pesama (sada malo manji da bi infobar bio veći) -->
            <widget name="source_label" position="50,20" size="1150,45"
                    font="Regular;42" foregroundColor="#FFFFFF"
                    transparent="1" zPosition="4"/>
            <widget source="playlist" render="Listbox" position="50,70" size="1150,700" transparent="1" scrollbarMode="showOnDemand" zPosition="2">
                <convert type="TemplatedMultiContent">
                    {"template": [
                        MultiContentEntryText(pos=(20, 5), size=(1080, 36), font=0, flags=RT_HALIGN_LEFT|RT_VALIGN_CENTER, text=0),
                        MultiContentEntryText(pos=(20, 42), size=(1080, 24), font=1, flags=RT_HALIGN_LEFT, text=1)
                    ],
                    "fonts": [gFont("Regular", 30), gFont("Regular", 20)],
                    "itemHeight": 70}
                </convert>
            </widget>

            <!-- Pozadina postera (ostaje ista) -->
            <widget name="poster" position="1250,70" size="600,700" alphatest="on" zPosition="1"/>

            <!-- NOVI INFOBAR - POZADINA -->
            <ePixmap pixmap="%s/infobars/%s" position="0,820" size="1920,200" alphatest="blend" zPosition="1"/>

            <!-- PIKON (Logo stanice) - levo -->
            <widget name="picon" position="20,850" size="220,132" alphatest="on" zPosition="3"/>

            <!-- TEKST 1. RED - Naziv stanice / EPG -->
            <widget name="nowplaying" position="260,840" size="1300,45" font="Bold;36" foregroundColor="#FFFFFF" transparent="1" zPosition="4"/>

            <!-- VIBE DEO - Pulsirajuća linija između redova -->
            <widget name="progress_vibe" position="260,900" size="1300,10" pixmap="%s/progress_green.png" zPosition="3"/>

            <!-- TEKST 2. RED - Trenutna pesma / RDS -->
            <widget name="current_song" position="260,920" size="1300,45" font="Bold;36" foregroundColor="#FFDD55" transparent="1" zPosition="4"/>

            <!-- VREME - desno -->
            <widget name="time" position="1600,840" size="300,60" font="Regular;48" halign="right" valign="center" foregroundColor="#ffffff" transparent="1" zPosition="3"/>

            <!-- STATUS OFFLINE -->
            <widget name="offline_status" position="260,950" size="1200,15" font="Regular;18" foregroundColor="#ff3333" halign="center" valign="center" transparent="0" backgroundColor="#000000" zPosition="4"/>
            
            <!-- SIGNAL INFO - treći red (SNR, AGC, DB) sa mini progress bar-ima -->
            <widget name="signal_snr_label" position="260,970" size="50,30"
                    font="Bold;22" foregroundColor="#00ff00"
                    transparent="1" zPosition="4" text="SNR"/>
            <widget name="signal_snr_bar" position="330,975" size="300,10"
                    pixmap="%s/progress_mini.png"
                    borderWidth="1" borderColor="#000000" zPosition="4"/>
            <widget name="signal_snr_value" position="660,970" size="100,30"
                    font="Bold;22" foregroundColor="#00ff00"
                    transparent="1" zPosition="4"/>

            <widget name="signal_agc_label" position="830,970" size="50,30"
                    font="Bold;22" foregroundColor="#00ff00"
                    transparent="1" zPosition="4" text="AGC"/>
            <widget name="signal_agc_bar" position="910,975" size="300,10"
                    pixmap="%s/progress_mini.png"
                    borderWidth="1" borderColor="#000000" zPosition="4"/>
            <widget name="signal_agc_value" position="1250,970" size="100,30"
                    font="Bold;22" foregroundColor="#00ff00"
                    transparent="1" zPosition="4"/>
             <!-- NOVI LABEL ZA IME SATELITA -->
            <widget name="satellite_name_label" position="1200,970" size="700,30"
                    font="Bold;24" foregroundColor="#00ff00"
                    transparent="1" zPosition="4" halign="center"/>        

            <!-- DONJI RED SA TASTERIMA -->
            <widget name="key_red"    position="60,1020"  size="260,60" font="Regular;32" foregroundColor="#ff5555" transparent="1" zPosition="3"/>
            <widget name="key_green"  position="350,1020" size="260,60" font="Regular;32" foregroundColor="#55ff55" transparent="1" zPosition="3"/>
            <widget name="key_yellow" position="640,1020" size="300,60" font="Regular;32" foregroundColor="#ffdd55" transparent="1" zPosition="3"/>
            <widget name="key_blue"   position="930,1020" size="260,60" font="Regular;32" foregroundColor="#5599ff" transparent="1" zPosition="3"/>
            <widget name="key_menu"   position="1200,1020" size="300,60" font="Regular;32" foregroundColor="#ffffff" transparent="1" zPosition="3"/>
            <widget name="update_status" position="1250,1020" size="400,60" font="Regular;28" foregroundColor="#ffffff" halign="right" transparent="1" zPosition="3"/>
        </screen>''' % (PLUGIN_DIR, bg, PLUGIN_DIR, ib, PLUGIN_DIR, PLUGIN_DIR, PLUGIN_DIR)

    def __init__(self, session):
        self["poster"] = Pixmap()
        self.current_bg = "background4.png"
        self.current_ib = "infobar4.png"
        self.current_poster = "poster6.png"
        self.last_playlist_path = "/etc/enigma2/ciefpvibes_last.txt"
        self.loadConfig()

        self.metadata_history = []  # Čuva poslednjih 5 naslova
        self.metadata_change_counter = 0

        # Update sistem varijable
        self.version_check_in_progress = False
        self.version_buffer = b''
        self.container = eConsoleAppContainer()
        self.container.appClosed.append(self.command_finished)
        self.container.dataAvail.append(self.version_data_avail)

        # Dodaj ove varijable za kontrolu postera
        self.current_poster_path = ""  # Putanja trenutno prikazanog postera
        self.poster_locked = False  # Da li je poster zaključan (ne menjati)
        self.poster_change_count = 0  # Broj promena postera za ovu pesmu
        self.max_poster_changes = 3  # Maksimalno dozvoljeno promena
        self.last_poster_change = 0  # Vreme poslednje promene postera
        self.folderCoverCache = {}

        # DODAJTE OVE NOVE VARIJABLE:
        # U __init__ metodi:
        self.poster_search_timer = eTimer()  # Timer za odloženo traženje
        self.poster_setup_timer = eTimer()  # Novi timer za postavljanje callback-a
        self.poster_setup_timer.callback.append(self.setupPosterTimer)
        self.poster_setup_timer.start(100, True)  # 100ms kasnije

        self.is_current_stream_online = False  # Već postoji, samo potvrda
        self.last_displayed_title = ""  # Za praćenje promene na infobaru
        self.last_displayed_desc = ""
        self.last_rds_text = ""  # <-- DODAJ OVO
        self.poster_search_delay = 10  # sekundi za online radio
        self.last_title_change_time = 0  # Kada je poslednji put promenjen naslov
        self.auto_title_update_timer = eTimer()

        # Timer za force refresh
        self.force_refresh_timer = eTimer()
        self.force_refresh_timer.callback.append(self.forceRefreshMetadata)

        # Timer za zaključavanje postera
        self.lock_timer = eTimer()
        self.lock_timer.callback.append(self.lockCurrentPoster)

        # Timer za EPG refresh (svake 3 sekunde)
        self.epg_timer = eTimer()
        self.epg_timer.callback.append(self.updateEPG)
        self.epg_timer.start(2000, False)  # 2 sekunde

        #FTP konekcija
        self.ftp_ip = "192.168.1."
        self.ftp_port = "2121"
        self.ftp_user = "root"
        self.ftp_pass = "admin"
        self.ftp_current_path = "/"
        self.is_ftp_mode = False  # Pratimo da li smo u FTP modu

        self.skin = self.buildSkin()
        Screen.__init__(self, session)
        self.session = session
        self.playlist = []
        self.currentIndex = -1
        self.repeat_mode = "off"
        self.shuffle_enabled = False
        self.network_timeout = 30
        self.is_dvb_radio = False
        self["playlist"] = List([])
        self["nowplaying"] = Label("🌀 Loading...")
        self["current_song"] = Label("")
        self["signal_snr_label"] = Label("SNR")
        self["signal_snr_bar"] = ProgressBar()
        self["signal_snr_value"] = Label("")
        self["signal_agc_label"] = Label("AGC")
        self["signal_agc_bar"] = ProgressBar()
        self["signal_agc_value"] = Label("")
        self["signal_db"] = Label("")
        self["satellite_name_label"] = Label("")  # <-- DODATO
        self.current_satellite_name = ""          # <-- DODATO
        self["source_label"] = Label("")
        self["picon"] = Pixmap()
        self["key_red"] = Label("EXIT")
        self["key_green"] = Label("FOLDER")
        self["key_yellow"] = Label("SETTINGS")
        self["key_blue"] = Label("Online Files")
        self["key_menu"] = Label("Menu:Network")

        # Dodajte ovo u __init__ metodi, negde posle ostalih widget definicija:
        self["update_status"] = Label("")
        self["progress_real"] = ProgressBar()
        self["progress_vibe"] = ProgressBar()
        self["progress_real"].setValue(0)
        self["progress_vibe"].setValue(0)
        # Automatski proveri update 4 sekunde posle starta
        self.update_timer = eTimer()
        self.update_timer.callback.append(self.check_for_updates)
        self.update_timer.start(4000, True)  # jednokratno

        
        self["offline_status"] = Label("")
        self["offline_status"].hide()
        self["time"] = Label("")
        self["remaining"] = Label("+0:00")
        self["elapsed"] = Label("0:00")
        self["selected_folder"] = Label("")
        self.current_source_name = ""

        self.stream_active = False
        self.stream_check_counter = 0
        self.last_audio_data_time = 0
        self.vibe_direction = 1
        self.vibe_value = 0
        self["actions"] = ActionMap(["ColorActions", "WizardActions", "DirectionActions", "MenuActions"], {
            "ok": self.playSelected,
            "back": self.exit,
            "up": self.up,
            "down": self.down,
            "red": self.exit,
            "green": self.openFileBrowser,
            "yellow": self.openSettings,
            "blue": self.openGitHubLists,
            "menu": self.openNetworkMenu,
        }, -1)

        self.__event_tracker = ServiceEventTracker(screen=self, eventmap={
            iPlayableService.evEOF: self.nextTrack,
            iPlayableService.evUpdatedInfo: self.updateProgress,
            iPlayableService.evStart: self.resetProgress,
            iPlayableService.evUser+10: self.onAudioData
        })

        # Putanja do tvog default pikona u folderu plugina
        plugin_dir = os.path.dirname(os.path.abspath(__file__))
        default_picon_path = os.path.join(plugin_dir, "picons", "picon_default.png")

        # Inicijalizacija sa /picon/ kao primarnom lokacijom za OpenATV
        self.picon_mgr = PiconManager(
            picon_path="/picon/",
            default_picon_path=default_picon_path
        )
        
        self.time_update_timer = eTimer()
        self.time_update_timer.callback.append(self.updateTime)
        self.time_update_timer.start(1000)
        self.onClose.append(self.time_update_timer.stop)
        # Timer za signal info (svake 1 sekunde)
        self.signal_timer = eTimer()
        self.signal_timer.callback.append(self.updateSignalInfo)
        self.signal_timer.start(1000, False)
        self.onClose.append(self.signal_timer.stop)
        
        self.progress_timer = eTimer()
        self.progress_timer.callback.append(self.updateProgress)
        self.vibe_timer = eTimer()
        self.vibe_timer.callback.append(self.updateVibeProgress)
        self.stream_check_timer = eTimer()
        self.stream_check_timer.callback.append(self.checkStreamStatus)

        self.current_duration = 0
        self.current_position = 0
        self.onFirstExecBegin.append(self.loadLastOrDefault)
        self.current_song_info = {"artist": "", "title": ""}
        self.onLayoutFinish.append(self.showDefaultPoster)
        self.onLayoutFinish.append(self.showDefaultPicon)

    def updateTime(self):
        try:
            import time
            t = time.strftime("%H:%M:%S")
            self["time"].setText(t)
        except:
            pass
    def updateSignalInfo(self):
        """Ažurira prikaz signala na infobaru (SNR, AGC, DB) - samo za satelitski i DAB+ radio."""
        try:
            # Prikaži signal SAMO za satelitski radio i DAB+
            if not self.is_dvb_radio:
                if "signal_snr_label" in self:
                    self["signal_snr_label"].setText("")
                    self["signal_snr_bar"].setValue(0)
                    self["signal_snr_value"].setText("")
                    self["signal_agc_label"].setText("")
                    self["signal_agc_bar"].setValue(0)
                    self["signal_agc_value"].setText("")
                    self["signal_db"].setText("")
                    self["satellite_name_label"].setText("") # <-- DODATO
                return

            signal = get_signal_info()
            if not signal:
                if "signal_snr_label" in self:
                    self["signal_snr_label"].setText("SNR")
                    self["signal_snr_bar"].setValue(0)
                    self["signal_snr_value"].setText("--")
                    self["signal_agc_label"].setText("AGC")
                    self["signal_agc_bar"].setValue(0)
                    self["signal_agc_value"].setText("--")
                    self["signal_db"].setText("DB --")
                    self["satellite_name_label"].setText(self.current_satellite_name) # <-- DODATO
                return

            snr = signal.get("snr", 0)
            agc = signal.get("agc", 0)
            db = signal.get("db", 0.0)

            # Prikaz
            if "signal_snr_label" in self:
                self["signal_snr_label"].setText("SNR")
                self["signal_snr_bar"].setValue(int(snr))
                self["signal_snr_value"].setText(f"{snr}%")

                self["signal_agc_label"].setText("AGC")
                self["signal_agc_bar"].setValue(int(agc))
                self["signal_agc_value"].setText(f"{agc}%")

                self["signal_db"].setText(f"DB:{db:.2f}")
                # Prikaži ime satelita ako postoji
                self["satellite_name_label"].setText(self.current_satellite_name) # <-- DODATO

        except Exception as e:
            print(f"[CiefpVibes] updateSignalInfo error: {e}")

    def showDefaultPicon(self):
        """Prikaži default pikon odmah pri otvaranju plugina"""
        try:
            default_path = self.picon_mgr.get_default_picon()
            if default_path and os.path.isfile(default_path):
                from Tools.LoadPixmap import LoadPixmap
                pixmap = LoadPixmap(default_path)
                if pixmap and "picon" in self and self["picon"].instance:
                    self["picon"].instance.setPixmap(pixmap)
                    self["picon"].show()
                    print(f"[CiefpVibes] Default picon shown: {default_path}")
        except Exception as e:
            print(f"[CiefpVibes] showDefaultPicon error: {e}")

    def updatePicon(self, service_ref="", channel_name=""):
        """Prikazuje pikon iz /picon/ ili učitava default pikon iz plugina ako pikon ne postoji"""
        try:
            pixmap = self.picon_mgr.get_picon_pixmap(service_ref, channel_name)
            if pixmap and "picon" in self and self["picon"].instance:
                self["picon"].instance.setPixmap(pixmap)
                self["picon"].show()
                print(f"[CiefpVibes] Picon updated for: {service_ref[:40]} / {channel_name}")
            else:
                print(f"[CiefpVibes] No pixmap for: {service_ref[:40]} / {channel_name}")
        except Exception as e:
            print(f"[CiefpVibes] updatePicon error: {e}")

    def selectionChanged(self):
        current = self["list"].getCurrent()
        if current:
            # Primer provere iz liste: current[1] = service_ref, current[0] = channel_name
            service_ref = current[1] if len(current) > 1 else ""
            channel_name = current[0] if len(current) > 0 else ""

            self.updatePicon(service_ref, channel_name)

    def setSourceLabel(self, filepath="", display_name=""):
        """Prikazuje samo naziv (bez Online/Local), sa skraćivanjem dugih naziva."""
        try:
            if "source_label" not in self:
                return

            name = (display_name or "").strip()

            # Ako nema display_name, izvuci iz putanje
            if not name and filepath:
                name = os.path.basename(filepath).strip()

            # Ukloni ekstenzije radi lepšeg prikaza
            for ext in (".m3u", ".m3u8", ".pls", ".txt"):
                if name.lower().endswith(ext):
                    name = name[:-len(ext)].strip()

            # Skraćivanje dugih naziva
            MAX_LEN = 65  # slobodno povećaj na 70-80 ako staje na tvom skinu
            if len(name) > MAX_LEN:
                name = name[:MAX_LEN - 3] + "..."

            self["source_label"].setText(name)

        except Exception as e:
            print(f"[CiefpVibes] setSourceLabel error: {e}")

    def setupPosterTimer(self):
        """Postavi callback za poster timer (zamenjeno od ranije)"""
        print(f"[CiefpVibes] Poster timer setup")
        # Postavi callback za timer ako nije već postavljen
        if not self.poster_search_timer.callback:
            self.poster_search_timer.callback.append(self.delayedPosterSearch)

    # === UPDATE SYSTEM METHODS ===
    def startVersionCheck(self):
        if self.version_check_in_progress:
            return
        print("[CiefpVibes-UPDATE] Checking for updates...")
        self.version_check_in_progress = True
        self.version_buffer = b''
        self.container.execute(f"wget -q --no-check-certificate -O - {UPDATE_VERSION_URL}")

    def showUpdateStatus(self, text="", color="#ffcc00"):
        """Prikazuje tekst u update_status labelu na dnu ekrana"""
        if "update_status" in self:
            if text:
                self["update_status"].setText(text)
                self["update_status"].show()
                print(f"[CiefpVibes-UPDATE] Status shown: {text}")
            else:
                self["update_status"].setText("")
                self["update_status"].hide()

    def check_for_updates(self):
        """Proveri da li postoji nova verzija plugina"""
        try:
            if self.version_check_in_progress:
                return

            self.version_check_in_progress = True
            self.showUpdateStatus("Checking update...", "#ffcc00")

            update_logger.info("Starting version check")
            self.version_buffer = b''
            self.container.execute(f"wget -q --no-check-certificate -O - {UPDATE_VERSION_URL}")

        except Exception as e:
            self.version_check_in_progress = False
            update_logger.error(f"Error starting update check: {str(e)}")
            self.showUpdateStatus("Update error", "#ff5555")

    def version_data_avail(self, data):
        if not self.version_check_in_progress:
            return

        self.version_buffer += data

        # Ako dobijemo kraj (version.txt ima samo jednu liniju)
        if b'\n' in data or len(self.version_buffer) > 20:
            try:
                remote_version = self.version_buffer.decode('utf-8').strip()
                print(f"[CiefpVibes-UPDATE] Remote: '{remote_version}' | Local: '{PLUGIN_VERSION}'")

                if remote_version and remote_version > PLUGIN_VERSION:  # Nova verzija?
                    self.showUpdateStatus(f"Update: v{remote_version}", "#ffaa00")
                    # Pokreni MessageBox za update (pretpostavljam da već imaš ovo)
                    self.session.openWithCallback(
                        self.doUpdateCallback,
                        MessageBox,
                        f"New version: v{remote_version}\nCurrent: v{PLUGIN_VERSION}\n\nUpdate now?",
                        MessageBox.TYPE_YESNO
                    )
                else:
                    # Sve OK – prikaži status
                    self.showUpdateStatus("Up to date ✓", "#55ff55")

            except Exception as e:
                print(f"[CiefpVibes-UPDATE] Error: {e}")
                self.showUpdateStatus("Check failed", "#ff5555")

            finally:
                self.version_check_in_progress = False
                self.version_buffer = b''

    def command_finished(self, retval):
        """Obradi završetak wget komande za proveru verzije ili update"""
        if not hasattr(self, 'version_check_in_progress') or not self.version_check_in_progress:
            # Ako je ovo kraj update komande (ne provere)
            if retval == 0:
                self.update_completed(0)
            else:
                self.update_completed(retval)
            return

        self.version_check_in_progress = False

        if retval == 0:
            try:
                remote_version = self.version_buffer.decode('utf-8').strip()
                update_logger.info(f"Remote version: {remote_version}, Local: {PLUGIN_VERSION}")

                if remote_version and remote_version != PLUGIN_VERSION:
                    self.showUpdateStatus(f"Update v{remote_version}!", "#ffaa00")
                    self.session.openWithCallback(
                        self.start_update,
                        MessageBox,
                        f"📥 New version available!\n\n"
                        f"Current: v{PLUGIN_VERSION}\n"
                        f"Available: v{remote_version}\n\n"
                        f"Install now?",
                        MessageBox.TYPE_YESNO
                    )
                else:
                    self.showUpdateStatus("Up to date ✓", "#55ff55")
                    update_logger.info("Plugin is up to date")

            except Exception as e:
                update_logger.error(f"Error parsing version: {str(e)}")
                self.showUpdateStatus("Version error", "#ff5555")
        else:
            update_logger.error(f"Version check failed (retval: {retval})")
            self.showUpdateStatus("No internet", "#ff5555")

    def start_update(self, answer):
        """Pokreni update ako je korisnik potvrdio"""
        if answer:
            try:
                update_logger.info("User accepted update")
                
                # Backup config fajla
                config_file = "/etc/enigma2/ciefpvibes.cfg"
                if os.path.exists(config_file):
                    shutil.copy2(config_file, BACKUP_FILE)
                    update_logger.info(f"Backed up config to {BACKUP_FILE}")
                
                # Prikaži status
                if hasattr(self, "update_status"):
                    self["update_status"].setText("Updating...")
                
                # Pokreni update komandu
                self.container.execute(UPDATE_COMMAND)
                
            except Exception as e:
                update_logger.error(f"Error starting update: {str(e)}")
                if hasattr(self, "update_status"):
                    self["update_status"].setText("Update error")
                self.session.open(
                    MessageBox,
                    f"❌ Error starting update:\n{str(e)[:100]}",
                    MessageBox.TYPE_ERROR
                )

    def update_completed(self, retval):
        """Obradi završetak update-a"""
        try:
            # Restore backup ako postoji
            if os.path.exists(BACKUP_FILE):
                config_file = "/etc/enigma2/ciefpvibes.cfg"
                shutil.move(BACKUP_FILE, config_file)
                update_logger.info(f"Restored config from backup")
            
            if retval == 0:
                update_logger.info("Update completed successfully")
                
                # Prikaži poruku i ponudi restart
                self.session.openWithCallback(
                    self.restart_plugin,
                    MessageBox,
                    "✅ Update successful!\n\nRestart plugin now?",
                    MessageBox.TYPE_YESNO
                )
            else:
                update_logger.error(f"Update failed with retval: {retval}")
                if hasattr(self, "update_status"):
                    self["update_status"].setText("Update failed")
                
                self.session.open(
                    MessageBox,
                    "❌ Update failed!\n\nPlease try again later.",
                    MessageBox.TYPE_ERROR
                )
                
        except Exception as e:
            update_logger.error(f"Error in update_completed: {str(e)}")

    def restart_plugin(self, answer):
        """Restartuje plugin ako je korisnik potvrdio"""
        if answer:
            # Zatvori trenutni ekran i ponovo otvori plugin
            self.close()
            self.session.openWithCallback(
                lambda x: None,
                CiefpVibesMain
            )
        else:
            if hasattr(self, "update_status"):
                self["update_status"].setText("Restart needed")

    def showUpdateStatus(self, text="", color="#ffcc00"):
        """Prikazuje tekst u donjem desnom uglu (update status)"""
        if "update_status" not in self:
            return

        if text:
            self["update_status"].setText(text)
            self["update_status"].show()
            print(f"[CiefpVibes-UPDATE] Status shown: {text}")
        else:
            self["update_status"].setText("")
            self["update_status"].hide()

    def updateEPG(self):
        """Poseban timer za EPG i RDS osvežavanje"""
        if not hasattr(self, 'is_dvb_radio') or not self.is_dvb_radio:
            return

        epg_title = ""
        rds_text = ""

        try:
            # 1. Dohvati EPG
            try:
                epg_event = get_current_epg_event()
                if epg_event and epg_event.get('name'):
                    epg_title = epg_event['name']
            except Exception as e:
                print(f"[CiefpVibes] EPG error: {e}")

            # 2. Dohvati RDS preko rdsDecoder
            try:
                from Screens.InfoBar import InfoBar
                if InfoBar.instance:
                    service = InfoBar.instance.session.nav.getCurrentService()
                    if service and hasattr(service, "rdsDecoder"):
                        decoder = service.rdsDecoder()
                        if decoder:
                            try:
                                txt = decoder.getText()
                                if txt:
                                    rds_text = txt.strip()
                                    if hasattr(self, 'last_rds_text') and rds_text != self.last_rds_text:
                                        self.last_rds_text = rds_text
                                        print(f"[CiefpVibes] NEW RDS: {rds_text}")
                            except Exception as e:
                                print(f"[CiefpVibes] getText error: {e}")
            except Exception as e:
                print(f"[CiefpVibes] RDS decoder error: {e}")

            # Ako nismo pročitali nov RDS, koristi sačuvani
            if not rds_text and hasattr(self, 'last_rds_text'):
                rds_text = self.last_rds_text

            # 3. Formiraj prikaz u dva reda
            if self.playlist and 0 <= self.currentIndex < len(self.playlist):
                station_name = self.playlist[self.currentIndex][0]
                # Ukloni stare EPG dodatke iz imena stanice ako postoje
                if " • " in station_name:
                    station_name = station_name.split(" • ")[0]

                # 1. RED: Naziv radio stanice
                line1 = f"📻 {station_name}"

                # 2. RED: EPG / RDS podaci (emisija, izvođač, pesma...)
                line2_parts = []
                if epg_title:
                    line2_parts.append(epg_title)
                if rds_text:
                    line2_parts.append(rds_text)

                line2 = " • ".join(line2_parts) if line2_parts else "There is no additional information."

                self["nowplaying"].setText(line1)
                self["current_song"].setText(line2)
                print(f"[CiefpVibes] Sat Radio: {line1} | {line2}")

        except Exception as e:
            print(f"[CiefpVibes] EPG/RDS timer error: {e}")


# ==== TMP cache manage ===
    def get_tmp_cache_size(self):
        """Vraća veličinu TMP cache-a u MB"""
        try:
            total_size = 0
            # FTP cache folder
            ftp_cache = "/tmp/ciefpvibes_ftp_cache"
            if os.path.exists(ftp_cache):
                for f in os.listdir(ftp_cache):
                    fp = os.path.join(ftp_cache, f)
                    if os.path.isfile(fp):
                        total_size += os.path.getsize(fp)

            # ciefp_ prefiks fajlovi u /tmp
            for f in os.listdir("/tmp"):
                if f.startswith("ciefp_") and os.path.isfile(os.path.join("/tmp", f)):
                    total_size += os.path.getsize(os.path.join("/tmp", f))

            return round(total_size / (1024 * 1024), 1)
        except:
            return 0

    def clear_tmp_cache(self):
        """Briše sve TMP cache fajlove"""
        try:
            count = 0
            # Briši FTP cache folder
            ftp_cache = "/tmp/ciefpvibes_ftp_cache"
            if os.path.exists(ftp_cache):
                for f in os.listdir(ftp_cache):
                    file_path = os.path.join(ftp_cache, f)
                    try:
                        if os.path.isfile(file_path):
                            os.unlink(file_path)
                            count += 1
                    except:
                        pass

            # Briši ciefp_ prefiks fajlove u /tmp
            for f in os.listdir("/tmp"):
                if f.startswith("ciefp_") and os.path.isfile(os.path.join("/tmp", f)):
                    try:
                        os.unlink(os.path.join("/tmp", f))
                        count += 1
                    except:
                        pass

            return True, count
        except Exception as e:
            print(f"[CiefpVibes] Error clearing TMP cache: {e}")
            return False, 0

    def check_and_clear_tmp_cache(self):
        """Automatski čisti TMP cache ako pređe limit"""
        limit_mb = int(config.plugins.ciefpTmpCache.auto_clear.value)
        if limit_mb == 0:
            return

        current_size = self.get_tmp_cache_size()
        if current_size > limit_mb:
            self.clear_tmp_cache()
            print(f"[CiefpVibes] TMP cache auto-cleared at {current_size}MB (limit {limit_mb}MB)")
                                
    # === MREŽNE METODE ===
    
    def openNetworkMenu(self):
        """Otvori meni za mrežne opcije"""
        from Screens.ChoiceBox import ChoiceBox
        
        self.session.openWithCallback(
            self.networkMenuSelected,
            ChoiceBox,
            title="🌐 Network Options",
            list=[
                ("📱 Connect to Phone (Android FTP)", "connect_phone"),
                ("💻 Connect to Laptop (SMB)", "connect_laptop"),
                ("📡 Browse Network", "browse_network"),
                ("➕ Add Network Share", "add_share"),
                ("🔌 Disconnect All", "disconnect"),
                ("🔍 Auto-Scan", "autoscan"),
            ]
        )
    
    def networkMenuSelected(self, choice):
        if not choice:
            return
        if choice[1] == "connect_phone":
            self.connectToPhone()
        elif choice[1] == "connect_laptop":
            self.connectToLaptop()
        elif choice[1] == "browse_network":
            self.browseNetworkShares()
        elif choice[1] == "add_share":
            self.addNetworkShare()
        elif choice[1] == "disconnect":
            self.disconnectNetwork()
        elif choice[1] == "autoscan":
            self.autoScanNetwork()

    def connectToPhone(self):
        """Korak 1: Unos IP adrese"""
        from Screens.VirtualKeyBoard import VirtualKeyBoard
        self.session.openWithCallback(
            self.phoneIPEntered,
            VirtualKeyBoard,
            title="Enter Phone FTP IP:",
            text=self.ftp_ip
        )

    def phoneIPEntered(self, res):
        if res:
            self.ftp_ip = res
            """Korak 2: Unos Porta"""
            from Screens.VirtualKeyBoard import VirtualKeyBoard
            self.session.openWithCallback(
                self.phonePortEntered,
                VirtualKeyBoard,
                title="Enter FTP Port:",
                text=self.ftp_port
            )

    def phonePortEntered(self, res):
        if res:
            self.ftp_port = res
            """Korak 3: Unos Korisničkog imena"""
            from Screens.VirtualKeyBoard import VirtualKeyBoard
            self.session.openWithCallback(
                self.phoneUserEntered,
                VirtualKeyBoard,
                title="Enter FTP Username:",
                text=self.ftp_user
            )

    def phoneUserEntered(self, res):
        if res:
            self.ftp_user = res
            """Korak 4: Unos Lozinke"""
            from Screens.VirtualKeyBoard import VirtualKeyBoard
            self.session.openWithCallback(
                self.phonePassEntered,
                VirtualKeyBoard,
                title="Enter FTP Password:",
                text=self.ftp_pass
            )

            
    def phonePassEntered(self, res):
        if res:
            self.ftp_pass = res
            # Direktno učitaj FTP sadržaj, bez dodatnog menija (kao u PicturePlayer)
            self.loadPhoneFTPContent("/")

    def ftpActionSelected(self, choice):
        if not choice:
            return

        if choice[1] == "scan":
            self.loadPhoneFTPPlaylist("/")
        else:
            # Otvori browser za ručno biranje
            self.session.openWithCallback(
                self.fileBrowserClosed,
                CiefpFileBrowser,
                initial_dir="/",
                mode="ftp",
                ftp_data={
                    "ip": self.ftp_ip,
                    "port": self.ftp_port,
                    "user": self.ftp_user,
                    "pass": self.ftp_pass
                }
            )

    def loadPhoneFTPPlaylist(self, remote_path):
        """Učitaj MP3 fajlove sa FTP telefona direktno u playlistu"""
        self["nowplaying"].setText(f"📱 Connecting to {self.ftp_ip}...")
        self.setSourceLabel("", f"FTP: {self.ftp_ip}")

        try:
            from ftplib import FTP
            ftp = FTP()
            ftp.connect(self.ftp_ip, int(self.ftp_port), timeout=10)
            ftp.login(self.ftp_user, self.ftp_pass)
            ftp.set_pasv(True)

            self.playlist = []

            # Rekurzivno skeniranje foldera za MP3 fajlove
            self.scan_ftp_folder(ftp, remote_path)

            ftp.quit()

            if self.playlist:
                # Sortiraj po imenu
                self.playlist.sort(key=lambda x: x[0].lower())

                self["playlist"].setList(self.playlist)
                self["playlist"].index = 0
                self.currentIndex = 0

                self["nowplaying"].setText(f"📱 Phone • {len(self.playlist)} songs")
                self.playCurrent()
            else:
                self.session.open(MessageBox, "No MP3 files found on phone!", MessageBox.TYPE_WARNING)
                self["nowplaying"].setText("No music found")

        except Exception as e:
            print(f"[CiefpVibes] FTP error: {e}")
            self.session.open(MessageBox, f"FTP Error:\n{str(e)}", MessageBox.TYPE_ERROR)
            self["nowplaying"].setText("Connection failed")

    def scan_ftp_folder(self, ftp, path):
        """Rekurzivno skenira FTP folder za MP3 fajlove"""
        try:
            # Sačuvaj trenutnu putanju
            current = ftp.pwd()

            # Pokušaj da uđeš u folder
            try:
                ftp.cwd(path)
            except:
                return

            # Dohvati listu stavki
            items = []
            ftp.retrlines('LIST', items.append)

            for line in items:
                if line.startswith('d'):
                    # Ovo je folder - uđi u njega
                    parts = line.split()
                    if len(parts) >= 9:
                        folder_name = " ".join(parts[8:])
                        if folder_name not in ('.', '..'):
                            try:
                                self.scan_ftp_folder(ftp, folder_name)
                            except:
                                pass
                elif line.startswith('-'):
                    # Ovo je fajl - proveri da li je MP3
                    parts = line.split()
                    if len(parts) >= 9:
                        filename = " ".join(parts[8:])
                        if filename.lower().endswith(('.mp3', '.flac', '.m4a', '.aac', '.wav', '.ogg')):
                            # Napravi FTP URL sa kredencijalima
                            current_path = ftp.pwd()
                            if current_path == '/':
                                full_path = '/' + filename
                            else:
                                full_path = current_path + '/' + filename

                            # FTP URL
                            url = f"ftp://{self.ftp_user}:{self.ftp_pass}@{self.ftp_ip}:{self.ftp_port}{full_path}"

                            # Ime za prikaz
                            song_name = os.path.splitext(filename)[0].replace('_', ' ').replace('-', ' - ')

                            self.playlist.append((song_name, url))
                            print(f"[FTP] Found: {song_name}")

            # Vrati se nazad
            ftp.cwd(current)

        except Exception as e:
            print(f"[FTP] Scan error in {path}: {e}")

    def loadPhoneFTPContent(self, remote_path):
        """Učitaj MP3 fajlove sa FTP telefona - SKIDA SVE ODMAH"""
        self["nowplaying"].setText(f"📱 Connecting to {self.ftp_ip}...")
        self.setSourceLabel("", f"FTP: {self.ftp_ip}")

        try:
            from ftplib import FTP
            ftp = FTP()
            ftp.connect(self.ftp_ip, int(self.ftp_port), timeout=10)
            ftp.login(self.ftp_user, self.ftp_pass)
            ftp.set_pasv(True)

            self.playlist = []
            audio_extensions = (".mp3", ".flac", ".m4a", ".aac", ".wav", ".ogg")

            # Kreiraj folder za keširanje FTP fajlova
            ftp_cache_dir = "/tmp/ciefpvibes_ftp_cache"
            os.makedirs(ftp_cache_dir, exist_ok=True)

            # Rekurzivno skeniranje i skidanje
            self.scan_and_download_ftp(ftp, remote_path, audio_extensions, ftp_cache_dir)

            ftp.quit()

            if self.playlist:
                self["playlist"].setList(self.playlist)
                self["playlist"].index = 0
                self.currentIndex = 0
                self["nowplaying"].setText(f"📱 Phone • {len(self.playlist)} songs")
                self.playCurrent()
            else:
                self.session.open(MessageBox, "No audio files found!", MessageBox.TYPE_WARNING)

        except Exception as e:
            print(f"[CiefpVibes] FTP error: {e}")
            self.session.open(MessageBox, f"FTP Error:\n{str(e)}", MessageBox.TYPE_ERROR)

    def scan_and_download_ftp(self, ftp, folder_path, audio_extensions, cache_dir):
        """Skenira FTP folder i skida MP3 fajlove"""
        try:
            current = ftp.pwd()
            ftp.cwd(folder_path)

            listing = []
            ftp.retrlines('LIST', listing.append)

            for line in listing:
                parts = line.split(None, 8)
                if len(parts) < 9:
                    continue
                name = parts[8].strip()
                if name in (".", ".."):
                    continue

                is_dir = parts[0].startswith('d')

                if is_dir:
                    if folder_path.endswith('/'):
                        new_path = folder_path + name
                    else:
                        new_path = folder_path + '/' + name
                    self.scan_and_download_ftp(ftp, new_path, audio_extensions, cache_dir)
                else:
                    ext = os.path.splitext(name)[1].lower()
                    if ext in audio_extensions:
                        # Napravi jedinstveno ime za keš
                        import hashlib
                        full_path = folder_path + '/' + name if not folder_path.endswith('/') else folder_path + name
                        cache_name = hashlib.md5(full_path.encode()).hexdigest() + ext
                        local_path = os.path.join(cache_dir, cache_name)

                        # Skini fajl ako ne postoji u kešu
                        if not os.path.exists(local_path):
                            self["nowplaying"].setText(f"📥 Downloading: {name}...")
                            with open(local_path, "wb") as f:
                                ftp.retrbinary(f"RETR {name}", f.write)
                            print(f"[FTP] Downloaded: {name}")

                        song_name = os.path.splitext(name)[0].replace("_", " ").replace("-", " - ")
                        self.playlist.append((song_name, local_path))

            ftp.cwd(current)

        except Exception as e:
            print(f"[FTP] Scan error: {e}")

    def download_ftp_file(self, ftp_url):
        """Skida fajl sa FTP servera i vraća lokalnu putanju"""
        try:
            from urllib.parse import urlparse
            import tempfile

            # Parsiraj FTP URL
            parsed = urlparse(ftp_url)
            # ftp://user:pass@host:port/path/to/file.mp3
            host = parsed.hostname
            port = parsed.port or 21
            user = parsed.username or "anonymous"
            password = parsed.password or ""
            path = parsed.path

            print(f"[FTP] Downloading: {path}")
            self["nowplaying"].setText(f"📥 Downloading: {os.path.basename(path)}...")

            # Poveži se na FTP
            from ftplib import FTP
            ftp = FTP()
            ftp.connect(host, port, timeout=15)
            ftp.login(user, password)
            ftp.set_pasv(True)

            # Kreiraj privremeni fajl
            ext = os.path.splitext(path)[1]
            fd, local_path = tempfile.mkstemp(suffix=ext, prefix="ciefp_", dir="/tmp")
            os.close(fd)

            # Skini fajl
            with open(local_path, "wb") as f:
                ftp.retrbinary(f"RETR {path}", f.write, blocksize=8192)

            ftp.quit()

            print(f"[FTP] Download complete: {local_path}")
            return local_path

        except Exception as e:
            print(f"[FTP] Download error: {e}")
            self.session.open(MessageBox, f"Download failed:\n{str(e)}", MessageBox.TYPE_ERROR)
            return None

    def scan_ftp_folder_for_audio(self, ftp, folder_path, audio_extensions):
        """Rekurzivno skenira FTP folder za audio fajlove"""
        try:
            current = ftp.pwd()
            ftp.cwd(folder_path)

            listing = []
            ftp.retrlines('LIST', listing.append)

            for line in listing:
                parts = line.split(None, 8)
                if len(parts) < 9:
                    continue
                name = parts[8].strip()
                if name in (".", ".."):
                    continue

                is_dir = parts[0].startswith('d')

                if is_dir:
                    # Rekurzivno skeniraj podfolder
                    if folder_path.endswith('/'):
                        new_path = folder_path + name
                    else:
                        new_path = folder_path + '/' + name
                    self.scan_ftp_folder_for_audio(ftp, new_path, audio_extensions)
                else:
                    ext = os.path.splitext(name)[1].lower()
                    if ext in audio_extensions:
                        if folder_path.endswith('/'):
                            full_path = folder_path + name
                        else:
                            full_path = folder_path + '/' + name

                        url = f"ftp://{self.ftp_user}:{self.ftp_pass}@{self.ftp_ip}:{self.ftp_port}{full_path}"
                        song_name = os.path.splitext(name)[0].replace("_", " ").replace("-", " - ")
                        self.playlist.append((song_name, url))
                        print(f"[FTP] Found in subfolder: {song_name}")

            ftp.cwd(current)

        except Exception as e:
            print(f"[FTP] Scan error: {e}")

    # Ovo je opcioni meni - možeš ga dodati ako želiš
    def phonePassEnteredWithMenu(self, res):
        if res:
            self.ftp_pass = res
            # Koristi MessageBox umesto ChoiceBox da izbegneš modal error
            self.session.openWithCallback(
                self.ftpActionSelected,
                MessageBox,
                "FTP Phone Connected!\n\nSelect option:",
                [
                    ("Scan all folders for music", 1),
                    ("Browse folders manually", 2)
                ]
            )

    def ftpActionSelected(self, result):
        if result == 1:
            self.loadPhoneFTPContent("/")
        elif result == 2:
            # Ovo zahteva ispravan CiefpFileBrowser - za sada koristi scan
            self.loadPhoneFTPContent("/")

    def connectToLaptop(self):
        """Poveži se sa laptop-om"""
        from Screens.VirtualKeyBoard import VirtualKeyBoard
        
        self.session.openWithCallback(
            self.laptopIPEntered,
            VirtualKeyBoard,
            title="Enter Laptop IP Address",
            text="192.168.1."
        )
    
    def laptopIPEntered(self, ip_address):
        if not ip_address:
            return
        
        self.session.openWithCallback(
            lambda share_name: self.mountLaptopShare(ip_address, share_name),
            VirtualKeyBoard,
            title="Enter Share Name (or leave empty for default)",
            text=""
        )
    
    def mountLaptopShare(self, ip_address, share_name=""):
        """Mount-uj SMB share sa laptop-a"""
        mount_point = os.path.join(NETWORK_MOUNT, "laptop")
        os.makedirs(mount_point, exist_ok=True)
        
        if share_name:
            smb_path = f"//{ip_address}/{share_name}"
        else:
            smb_path = f"//{ip_address}"
        
        self["nowplaying"].setText(f"🔗 Connecting to {ip_address}...")
        
        if self.mountSMBShare(smb_path, mount_point):
            self.session.open(
                MessageBox,
                f"✅ Successfully connected!\n\nPath: {mount_point}",
                MessageBox.TYPE_INFO
            )
            self.session.openWithCallback(
                self.fileBrowserClosed,
                CiefpFileBrowser,
                initial_dir=mount_point
            )
        else:
            self.session.open(
                MessageBox,
                f"❌ Cannot connect!\n\nTry:\n1. Check IP\n2. Enable sharing\n3. Check share name",
                MessageBox.TYPE_ERROR
            )
    
    def mountSMBShare(self, smb_path, mount_point):
        """Mount SMB/CIFS share"""
        try:
            if os.path.ismount(mount_point):
                subprocess.run(["umount", "-l", mount_point], capture_output=True)
            
            cmd = [
                "mount", "-t", "cifs",
                smb_path,
                mount_point,
                "-o", "ro,guest,iocharset=utf8"
            ]
            
            result = subprocess.run(cmd, capture_output=True, text=True)
            
            if result.returncode == 0:
                print(f"[CiefpVibes] SMB mount successful")
                return True
            else:
                cmd2 = [
                    "mount", "-t", "cifs",
                    smb_path,
                    mount_point,
                    "-o", "ro,user=guest,password="
                ]
                result2 = subprocess.run(cmd2, capture_output=True, text=True)
                return result2.returncode == 0
                
        except Exception as e:
            print(f"[CiefpVibes] Mount error: {e}")
            return False
    
    def browseNetworkShares(self):
        """Pregled postojećih mrežnih deljenja"""
        mounted_shares = []
        
        try:
            with open("/proc/mounts", "r") as f:
                for line in f:
                    if "cifs" in line or "nfs" in line or NETWORK_MOUNT in line:
                        parts = line.split()
                        if len(parts) >= 2:
                            mounted_shares.append(parts[1])
        
            if mounted_shares:
                choices = []
                for share in mounted_shares:
                    choices.append((f"📂 {share}", share))
                
                choices.append(("➕ Add New Share", "add_new"))
                
                self.session.openWithCallback(
                    self.shareSelected,
                    ChoiceBox,
                    title="🌐 Network Shares",
                    list=choices
                )
            else:
                self.session.open(
                    MessageBox,
                    "No network shares found!",
                    MessageBox.TYPE_INFO
                )
                self.connectToLaptop()
                
        except Exception as e:
            print(f"[CiefpVibes] Error reading mounts: {e}")
    
    def shareSelected(self, choice):
        if not choice:
            return
        
        if choice[1] == "add_new":
            self.connectToLaptop()
        else:
            self.session.openWithCallback(
                self.fileBrowserClosed,
                CiefpFileBrowser,
                initial_dir=choice[1]
            )
    
    def addNetworkShare(self):
        """Dodaj ručno mrežni share"""
        from Screens.ChoiceBox import ChoiceBox
        
        self.session.openWithCallback(
            self.shareTypeSelected,
            ChoiceBox,
            title="➕ Add Network Share",
            list=[
                ("💻 Windows SMB/CIFS", "smb"),
                ("🐧 Linux NFS", "nfs"),
            ]
        )
    
    def shareTypeSelected(self, choice):
        if not choice:
            return
        
        share_type = choice[1]
        
        self.session.openWithCallback(
            lambda details: self.configureShare(share_type, details),
            VirtualKeyBoard,
            title=f"Enter {share_type.upper()} path",
            text="192.168.1.100/Music"
        )
    
    def configureShare(self, share_type, path):
        if not path:
            return
        
        mount_name = path.replace("/", "_").replace(".", "_")
        mount_point = os.path.join(NETWORK_MOUNT, mount_name)
        os.makedirs(mount_point, exist_ok=True)
        
        if share_type == "smb":
            success = self.mountSMBShare(f"//{path}", mount_point)
        elif share_type == "nfs":
            success = self.mountNFSShare(f"{path}", mount_point)
        else:
            self.session.open(
                MessageBox,
                f"Share type {share_type} not yet implemented",
                MessageBox.TYPE_INFO
            )
            return
        
        if success:
            self.session.open(
                MessageBox,
                f"✅ {share_type.upper()} share mounted!",
                MessageBox.TYPE_INFO
            )
            self.session.openWithCallback(
                self.fileBrowserClosed,
                CiefpFileBrowser,
                initial_dir=mount_point
            )
    
    def mountNFSShare(self, nfs_path, mount_point):
        """Mount NFS share"""
        try:
            cmd = ["mount", "-t", "nfs", nfs_path, mount_point, "-o", "ro"]
            result = subprocess.run(cmd, capture_output=True, text=True)
            return result.returncode == 0
        except Exception as e:
            print(f"[CiefpVibes] NFS mount error: {e}")
            return False
    
    def disconnectNetwork(self):
        """Unmount sve mrežne share-ove"""
        try:
            for item in os.listdir(NETWORK_MOUNT):
                mount_point = os.path.join(NETWORK_MOUNT, item)
                if os.path.ismount(mount_point):
                    subprocess.run(["umount", "-l", mount_point], capture_output=True)
            
            self.session.open(
                MessageBox,
                "✅ All network shares disconnected",
                MessageBox.TYPE_INFO
            )
        except Exception as e:
            print(f"[CiefpVibes] Unmount error: {e}")
    
    def autoScanNetwork(self):
        """Automatsko skeniranje mreže za SMB share-ove"""
        import socket
        import threading
        
        self["nowplaying"].setText("🔍 Scanning network...")
        
        def scan_job():
            found_devices = []
            
            try:
                s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
                s.connect(("8.8.8.8", 80))
                my_ip = s.getsockname()[0]
                s.close()
                
                base_ip = ".".join(my_ip.split(".")[:3]) + "."
            except:
                base_ip = "192.168.1."
            
            for i in range(1, 255):
                ip = base_ip + str(i)
                try:
                    sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
                    sock.settimeout(0.3)
                    result = sock.connect_ex((ip, 445))
                    
                    if result == 0:
                        try:
                            hostname = socket.gethostbyaddr(ip)[0]
                        except:
                            hostname = ip
                        
                        found_devices.append((hostname, ip))
                    
                    sock.close()
                except:
                    pass
            
            if found_devices:
                choices = []
                for hostname, ip in found_devices:
                    choices.append((f"💻 {hostname} ({ip})", ip))
                
                self.session.openWithCallback(
                    self.scannedDeviceSelected,
                    ChoiceBox,
                    title="🌐 Found Devices",
                    list=choices
                )
            else:
                self.session.open(
                    MessageBox,
                    "No SMB devices found!",
                    MessageBox.TYPE_INFO
                )
            
            self["nowplaying"].setText("Ready")
        
        thread = threading.Thread(target=scan_job)
        thread.daemon = True
        thread.start()
    
    def scannedDeviceSelected(self, choice):
        if choice:
            self.laptopIPEntered(choice[1])
            
    # === FILE BROWSER METODE ===
    def openFileBrowser(self):
        from Screens.ChoiceBox import ChoiceBox

        tmp_files_count = self.count_tmp_audio_files()

        # Proveri dostupnost DAB+
        dab_available = DAB_RADIO_AVAILABLE and is_dab_available()

        menu_items = [
            ("💾 Local Storage", "local"),
            ("💻 Network (Laptop)", "network"),
            ("📡 Online Streams", "online"),
            ("📻 Satellite Radio (lamedb)", "sat_radio"),
        ]

        if dab_available:
            menu_items.append(("📶 DAB+ Radio (Bouquets)", "dab_radio"))

        menu_items.append((f"🗑️ TMP/FTP Files ({tmp_files_count} files)", "tmp"))

        self.session.openWithCallback(
            self.browserTypeSelected,
            ChoiceBox,
            title="📁 Select Source",
            list=menu_items
        )

    def count_tmp_audio_files(self):
        """Broji audio fajlove u /tmp/ciefpvibes_ftp_cache i /tmp"""
        count = 0
        audio_extensions = (".mp3", ".flac", ".m4a", ".aac", ".wav", ".ogg")

        # Broji u FTP cache folderu
        ftp_cache = "/tmp/ciefpvibes_ftp_cache"
        if os.path.exists(ftp_cache):
            for f in os.listdir(ftp_cache):
                if f.lower().endswith(audio_extensions):
                    count += 1

        # Broji i direktno u /tmp (ciefp_ prefiks)
        for f in os.listdir("/tmp"):
            if f.startswith("ciefp_") and f.lower().endswith(audio_extensions):
                count += 1

        return count

    def browserTypeSelected(self, choice):
        if not choice:
            return

        if choice[1] == "sat_radio":
            if not SAT_RADIO_AVAILABLE:
                self.session.open(MessageBox, "❌ Satellite Radio module not available!", MessageBox.TYPE_ERROR)
                return
            self.session.openWithCallback(self.satelliteRadioClosed, CiefpSatelliteRadioScreen)
            return

        if choice[1] == "dab_radio":
            if not DAB_RADIO_AVAILABLE:
                self.session.open(MessageBox, "❌ DAB+ module not available!", MessageBox.TYPE_ERROR)
                return
            self.session.openWithCallback(self.dabRadioClosed, CiefpDABRadioScreen)
            return

        if choice[1] == "local":
            self.session.openWithCallback(
                self.localLocationSelected,
                ChoiceBox,
                title="💾 Local Storage",
                list=[
                    ("📁 Media/HDD", "/media/hdd"),
                    ("📁 USB", "/media/usb"),
                    ("📁 USB2", "/media/usb2"),
                    ("📁 Root", "/"),
                    ("📁 Home", "/home/root"),
                ]
            )
        elif choice[1] == "network":
            self.openNetworkMenu()
        elif choice[1] == "online":
            self.openGitHubLists()
        elif choice[1] == "tmp":
            self.loadTmpFiles()

    def loadTmpFiles(self):
        """Učitava sve audio fajlove iz /tmp i FTP cache foldera"""
        self.check_and_clear_tmp_cache()

        self.playlist = []
        audio_extensions = (".mp3", ".flac", ".m4a", ".aac", ".wav", ".ogg")

        # Lista za čuvanje svih fajlova
        tmp_files = []

        # 1. FTP cache folder
        ftp_cache = "/tmp/ciefpvibes_ftp_cache"
        if os.path.exists(ftp_cache):
            for f in os.listdir(ftp_cache):
                if f.lower().endswith(audio_extensions):
                    full_path = os.path.join(ftp_cache, f)
                    # Pokušaj da izvučeš originalno ime iz MD5? Ne možemo, koristi MD5 kao ime
                    song_name = os.path.splitext(f)[0][:20]  # Prvih 20 karaktera MD5
                    tmp_files.append((song_name, full_path, os.path.getmtime(full_path)))

        # 2. Direktno /tmp sa ciefp_ prefiksom
        for f in os.listdir("/tmp"):
            if f.startswith("ciefp_") and f.lower().endswith(audio_extensions):
                full_path = os.path.join("/tmp", f)
                # Pokušaj da izvučeš originalno ime iz fajla?
                # Pošto je hash, koristi deo hasha
                song_name = f.replace("ciefp_", "")[:30]
                tmp_files.append((song_name, full_path, os.path.getmtime(full_path)))

        # Sortiraj po vremenu (najnoviji prvi)
        tmp_files.sort(key=lambda x: x[2], reverse=True)

        # Dodaj u playlistu
        for song_name, full_path, _ in tmp_files:
            self.playlist.append((song_name, full_path))

        if self.playlist:
            self["playlist"].setList(self.playlist)
            self["playlist"].index = 0
            self.currentIndex = 0
            self.setSourceLabel("", f"🗑️ TMP Files ({len(self.playlist)} files)")
            self["nowplaying"].setText(f"🗑️ TMP Files • {len(self.playlist)} songs")
            self.playCurrent()
        else:
            self.session.open(MessageBox, "No temporary audio files found!", MessageBox.TYPE_WARNING)

    def localLocationSelected(self, choice):
        if choice:
            self.session.openWithCallback(
                self.fileBrowserClosed,
                CiefpFileBrowser,
                initial_dir=choice[1]
            )

    def fileBrowserClosed(self, result):
        if not result:
            return

        # FTP folder load
        if isinstance(result, tuple) and result[0] == "__folder__":
            self.playlist = result[1]
            self["playlist"].list = self.playlist
            self.currentIndex = 0
            self.playCurrent()
            return

        # normal file / m3u
        path, name = result

        if path:
            self.loadPlaylistFromFile(path, name)

    def satelliteRadioClosed(self, result):
        if result:
            # result je lista u formatu: [("Ime Stanice", "1:0:2:..."), ...]

            playlist_with_epg = []

            for station_name, service_ref in result:
                epg_text = ""
                try:
                    ref = eServiceReference(service_ref)
                    if ref:
                        epg = eEPGCache.getInstance()
                        event = epg.lookupEventTime(ref, -1, 0)
                        if event:
                            if isinstance(event, tuple) and len(event) >= 5:
                                epg_text = str(event[2]) if len(event) > 2 else ""
                            elif hasattr(event, 'getEventName'):
                                epg_text = event.getEventName() or ""

                            if len(epg_text) > 30:
                                epg_text = epg_text[:27] + "..."
                            # Prikaži pikon za prvu stanicu
                            if self.playlist:
                                first_service_ref = self.playlist[0][1]
                                first_name = self.playlist[0][0]
                                self.updatePicon(first_service_ref, first_name)
                except Exception as e:
                    print(f"[CiefpVibes] EPG lookup error for {station_name}: {e}")

                # Čuvanje čistog imena i EPG-a u strukturi liste
                playlist_with_epg.append((station_name, service_ref, epg_text))

            # Postavi playlistu
            self.playlist = playlist_with_epg
            self["playlist"].setList([(sp[0], sp[2] if len(sp) > 2 else "") for sp in self.playlist])
            self["playlist"].index = 0
            self.currentIndex = 0

            # Resetuj DVB radio flag
            self.is_dvb_radio = True
            self.last_rds_text = ""

            # === RESETUJ PRIKAZ U DVA ZASEBNA REDA ===
            self.setSourceLabel("", f"📡 Satellite Radio ({len(self.playlist)} stations)")

            if self.playlist:
                station_name = self.playlist[0][0]
                epg_info = self.playlist[0][2] if len(self.playlist[0]) > 2 and self.playlist[0][
                    2] else "Satelitski Radio"

                # 1. Red -> Naziv stanice
                if "nowplaying" in self:
                    self["nowplaying"].setText(f"📻 {station_name}")

                # 2. Red -> EPG / RDS podaci
                if "current_song" in self:
                    self["current_song"].setText(epg_info)
            else:
                if "nowplaying" in self:
                    self["nowplaying"].setText("📻 Satellite Radio")
                if "current_song" in self:
                    self["current_song"].setText("Odaberite stanicu")

            # === RESETUJ POSTER ===
            self.current_poster_path = ""
            self.poster_locked = False
            self.poster_change_count = 0
            self.showDefaultPoster()

            self.is_current_stream_online = True

            print(f"[CiefpVibes] Satellite radio loaded: {len(self.playlist)} stations")

    def dabRadioClosed(self, result):
        if not result:
            return

        # Jedan prolaz - dodaj stanice sa EPG-om
        playlist_with_epg = []
        for station_name, service_ref in result:
            epg_text = ""
            try:
                ref = eServiceReference(service_ref)
                if ref:
                    epg = eEPGCache.getInstance()
                    event = epg.lookupEventTime(ref, -1, 0)
                    if event:
                        if isinstance(event, tuple) and len(event) >= 5:
                            epg_text = str(event[2]) if len(event) > 2 else ""
                        elif hasattr(event, 'getEventName'):
                            epg_text = event.getEventName() or ""
                        if len(epg_text) > 30:
                            epg_text = epg_text[:27] + "..."
            except Exception as e:
                print("[CiefpVibes] DAB EPG lookup error: %s" % str(e))

            playlist_with_epg.append((station_name, service_ref, epg_text))

        self.playlist = playlist_with_epg
        self["playlist"].setList([(sp[0], sp[2] if len(sp) > 2 else "") for sp in self.playlist])
        self["playlist"].index = 0
        self.currentIndex = 0

        self.is_dvb_radio = True
        self.last_rds_text = ""

        self.setSourceLabel("", f"📶 DAB+ Radio ({len(self.playlist)} stations)")

        if self.playlist:
            station_name = self.playlist[0][0]
            epg_info = self.playlist[0][2] if len(self.playlist[0]) > 2 and self.playlist[0][2] else "DAB+ Radio"
            if "nowplaying" in self:
                self["nowplaying"].setText(f"📶 {station_name}")
            if "current_song" in self:
                self["current_song"].setText(epg_info)
        else:
            if "nowplaying" in self:
                self["nowplaying"].setText("📶 DAB+ Radio")
            if "current_song" in self:
                self["current_song"].setText("Odaberite stanicu")

        self.current_poster_path = ""
        self.poster_locked = False
        self.poster_change_count = 0
        self.showDefaultPoster()

        self.is_current_stream_online = True

        print("[CiefpVibes] DAB+ radio loaded: %d stations" % len(self.playlist))

    # === POSTER METODE ===
    def showDefaultPoster(self):
        # Ako već prikazujemo PRAVI poster (nije default), ne vraćaj na default
        default_posters = [f"poster{i}.png" for i in range(1, 11)]
        if self.current_poster_path and os.path.basename(self.current_poster_path) not in default_posters:
            print("[CiefpVibes-DEBUG] showDefaultPoster blocked (keeping non-default cover)")
            return

        # Putanja do trenutnog default postera (placeholder)
        default_poster = os.path.join(PLUGIN_DIR, "posters", self.current_poster)

        # Ako već prikazujemo baš taj default, ne radi ništa
        if self.current_poster_path == default_poster:
            return

        # Prikaži default poster
        self.showPoster(default_poster)

        # Resetuj zaključavanje kada prikazujemo default poster
        self.poster_locked = False
        self.poster_change_count = 0

        # Postavi callback za poster search timer ako nije već postavljen
        try:
            if not self.poster_search_timer.callback:
                self.poster_search_timer.callback.append(self.delayedPosterSearch)
        except Exception as e:
            print(f"[CiefpVibes-DEBUG] poster_search_timer callback error: {e}")

        # Retry iz cache-a posle 2.5s (jedan pokušaj)
        try:
            if not hasattr(self, "cache_retry_timer") or self.cache_retry_timer is None:
                self.cache_retry_timer = eTimer()

            # Dodaj callback samo jednom
            if self.retryPosterFromCache not in self.cache_retry_timer.callback:
                self.cache_retry_timer.callback.append(self.retryPosterFromCache)

            # Restart timer
            self.cache_retry_timer.stop()
            self.cache_retry_timer.start(2500, True)  # 2500ms = 2.5s
            print("[CiefpVibes-DEBUG] Cache retry timer started")
        except Exception as e:
            print(f"[CiefpVibes-DEBUG] Cache retry timer error: {e}")

    def showPoster(self, path):
        print(f"[CiefpVibes-DEBUG] showPoster called with path: {path}")
        if not path or not os.path.exists(path):
            print(f"[CiefpVibes-DEBUG] Invalid or missing file")
            return

        file_size = os.path.getsize(path)
        if file_size < 1024:
            print(f"[CiefpVibes-DEBUG] File too small ({file_size} bytes)")
            return

        # Otključaj ako je trenutni poster default
        default_posters = [f"poster{i}.png" for i in range(1, 11)]
        if self.current_poster_path and os.path.basename(self.current_poster_path) in default_posters:
            self.poster_locked = False
            self.poster_change_count = 0
            print(f"[CiefpVibes-DEBUG] Unlocked default poster")

        if self.poster_locked:
            print(f"[CiefpVibes-DEBUG] Poster locked, skipping change")
            return

        if self.current_poster_path == path:
            print(f"[CiefpVibes-DEBUG] Same poster already shown")
            return

        # Slabiji throttle: dozvoli promenu ako je prošlo bar 0.5 sekundi (ili ako je default)
        current_time = time.time()
        if not self.current_poster_path or os.path.basename(self.current_poster_path) in default_posters:
            # Ako je trenutni default ili nema poster – dozvoli ODMAH
            pass
        elif current_time - self.last_poster_change < 0.5:
            print(f"[CiefpVibes-DEBUG] Throttled: too soon ({current_time - self.last_poster_change:.2f}s)")
            return

        self.last_poster_change = current_time
        self.poster_change_count += 1

        if self.poster_change_count > self.max_poster_changes:
            print(f"[CiefpVibes-DEBUG] Max changes reached, locking poster")
            self.poster_locked = True
            return

        try:
            self["poster"].instance.setPixmapFromFile(path)
            self["poster"].show()
            self.current_poster_path = path
            print(
                f"[CiefpVibes-DEBUG] SUCCESS: Poster displayed #{self.poster_change_count} → {os.path.basename(path)}")

            # Zaključaj samo ako je dobar (ne-default) poster
            if os.path.basename(path) not in default_posters:
                self.poster_locked = True
                print(f"[CiefpVibes-DEBUG] Good poster → locked for 3 seconds")

        except Exception as e:
            print(f"[CiefpVibes-DEBUG] ERROR displaying poster: {e}")
            import traceback
            traceback.print_exc()

    def findLocalCover(self, media_path):
        """
        Traži cover u folderu gde se nalazi lokalni audio fajl
        Prioritet:
        1. cover.jpg / folder.jpg / front.jpg / album.jpg / Cover.jpg / Folder.jpg
        2. prvi .jpg/.png iz foldera
        """
        try:
            print(f"[CiefpVibes] Looking for local cover for: {media_path}")

            if not media_path or not os.path.isfile(media_path):
                print(f"[CiefpVibes] Invalid media path")
                return None

            folder = os.path.dirname(media_path)
            if not os.path.isdir(folder):
                print(f"[CiefpVibes] Folder doesn't exist: {folder}")
                return None

            # Keš po folderu (da ne skeniramo stalno)
            if folder in self.folderCoverCache:
                cached = self.folderCoverCache[folder]
                print(f"[CiefpVibes] Cache hit for folder: {folder} -> {cached}")
                return cached

            # Lista prioriteta za cover fajlove
            priority_names = [
                "cover.jpg", "folder.jpg", "front.jpg", "album.jpg", "artwork.jpg",
                "Cover.jpg", "Folder.jpg", "Front.jpg", "Album.jpg", "Artwork.jpg",
                "cover.png", "folder.png", "front.png", "album.png", "artwork.png",
                "Cover.png", "Folder.png", "Front.png", "Album.png", "Artwork.png"
            ]

            # Proveri prioritetne fajlove
            for name in priority_names:
                cover_path = os.path.join(folder, name)
                print(f"[CiefpVibes] Checking: {cover_path}")
                if os.path.isfile(cover_path):
                    file_size = os.path.getsize(cover_path)
                    if file_size > 1024:  # Minimalna veličina 1KB
                        print(f"[CiefpVibes] Found priority cover: {cover_path} ({file_size} bytes)")
                        self.folderCoverCache[folder] = cover_path
                        return cover_path
                    else:
                        print(f"[CiefpVibes] File too small: {file_size} bytes")

            # Fallback: traži bilo koji JPG/PNG u folderu (osim default postera)
            print(f"[CiefpVibes] Searching all images in folder...")
            default_posters = [f"poster{i}.png" for i in range(1, 11)]

            for filename in os.listdir(folder):
                if filename.lower().endswith(('.jpg', '.jpeg', '.png')):
                    # Preskoči default postere iz plugina
                    if filename in default_posters:
                        continue

                    cover_path = os.path.join(folder, filename)
                    if os.path.isfile(cover_path):
                        file_size = os.path.getsize(cover_path)
                        if 1024 < file_size < 10 * 1024 * 1024:  # 1KB do 10MB
                            print(f"[CiefpVibes] Found fallback image: {filename} ({file_size} bytes)")
                            self.folderCoverCache[folder] = cover_path
                            return cover_path

            # Proveri parent folder (za albume gde su pesme u podfolderima)
            parent_folder = os.path.dirname(folder)
            if parent_folder and os.path.isdir(parent_folder):
                for name in priority_names:
                    cover_path = os.path.join(parent_folder, name)
                    if os.path.isfile(cover_path) and os.path.getsize(cover_path) > 1024:
                        print(f"[CiefpVibes] Found cover in parent folder: {cover_path}")
                        self.folderCoverCache[folder] = cover_path
                        return cover_path

            print(f"[CiefpVibes] No local cover found")
            self.folderCoverCache[folder] = None
            return None

        except Exception as e:
            print(f"[CiefpVibes] ERROR in findLocalCover: {e}")
            import traceback
            traceback.print_exc()
            return None

    def forceUnlockAndShowPoster(self, path):
        """Forsira otključavanje i prikaz postera (za test)"""
        print(f"[CiefpVibes-FORCE] Forcing poster display: {path}")

        if not os.path.exists(path):
            print(f"[CiefpVibes-FORCE] ERROR: File does not exist")
            return False

        # Otključaj poster
        self.poster_locked = False
        self.poster_change_count = 0

        # Pokušaj direktno
        try:
            self["poster"].instance.setPixmapFromFile(path)
            self["poster"].show()
            self.current_poster_path = path

            print(f"[CiefpVibes-FORCE] SUCCESS: Poster forced to display")

            # Prikaži poruku
            self["nowplaying"].setText(f"📸 Showing: {os.path.basename(path)}")

            return True
        except Exception as e:
            print(f"[CiefpVibes-FORCE] ERROR: {str(e)}")
            return False

    # === CONFIG METODE ===
    
    def loadConfig(self):
        cfg_path = "/etc/enigma2/ciefpvibes.cfg"
        if os.path.isfile(cfg_path):
            try:
                with open(cfg_path, "r") as f:
                    for line in f:
                        if line.startswith("bg="):
                            self.current_bg = line[3:].strip() or "background1.png"
                        elif line.startswith("poster="):
                            self.current_poster = line[7:].strip() or "poster5.png"
                        elif line.startswith("ib="):
                            self.current_ib = line[3:].strip() or "infobar5.png"
                        elif line.startswith("repeat="):
                            self.repeat_mode = line[7:].strip() or "off"
                        elif line.startswith("shuffle="):
                            self.shuffle_enabled = line[8:].strip().lower() == "true"
                        elif line.startswith("timeout="):
                            try:
                                self.network_timeout = int(line[8:].strip())
                            except:
                                pass
            except:
                pass

    def saveConfig(self):
        cfg_path = "/etc/enigma2/ciefpvibes.cfg"
        try:
            with open(cfg_path, "w") as f:
                f.write(f"bg={self.current_bg}\n")
                f.write(f"ib={self.current_ib}\n")
                f.write(f"poster={self.current_poster}\n")
                f.write(f"repeat={self.repeat_mode}\n")
                f.write(f"shuffle={self.shuffle_enabled}\n")
                f.write(f"timeout={self.network_timeout}\n")
        except:
            pass

    def saveLastPlaylist(self, filepath=None, display_name=""):
        if filepath:
            try:
                with open(self.last_playlist_path, "w") as f:
                    f.write(f"{filepath}\n{display_name}")
            except:
                pass

    # === PLAYLIST LOADING ===
    
    def loadLastOrDefault(self):
        if os.path.isfile(self.last_playlist_path):
            try:
                with open(self.last_playlist_path, "r") as f:
                    lines = f.read().strip().split("\n")
                    if len(lines) >= 2:
                        path, name = lines[0], lines[1]
                        if os.path.isfile(path):
                            self.fileBrowserClosed((path, name))
                            return
            except:
                pass
        self.loadPlaylist()

    def fileBrowserClosed(self, result):
        if result:
            filepath, display_name = result
            print(f"[CiefpVibes] Loading: '{filepath}'")
            if not os.path.isfile(filepath):
                self.session.open(MessageBox, f"File does not exist:\n{filepath}", MessageBox.TYPE_ERROR)
                return
            self.setSourceLabel(filepath, display_name)
            self.loadPlaylistFromFile(filepath, display_name)

    def loadPlaylistFromFile(self, filepath, display_name="Lista"):
        """Učitaj playlistu iz fajla"""
        self.playlist = []
        ext = os.path.splitext(filepath)[1].lower()
        
        # Proveri da li je direktan audio fajl
        audio_extensions = (".mp3", ".flac", ".m4a", ".aac", ".wav", ".ogg")
        
        if ext in audio_extensions:
            # DIREKTAN AUDIO FAJL
            success = self.parseDirectAudioFile(filepath)
            if success:
                display_name = f"🎵 {os.path.basename(filepath)}"
            else:
                self.session.open(MessageBox, f"Cannot play audio file:\n{filepath}", MessageBox.TYPE_ERROR)
                return
                
        elif ext == ".tv" or ext == ".radio": 
            # TV/RADIO BOUQUET
            self.parseTVBouquet(filepath)
            
        elif ext in (".m3u", ".m3u8"):
            # M3U PLAYLIST
            self.parseM3U(filepath)
            
        else:
            self.session.open(MessageBox, 
                             f"Unsupported file type: {ext}\n\n"
                             f"Supported formats:\n"
                             f"• Audio: .mp3 .flac .m4a .aac\n"
                             f"• Playlists: .m3u .m3u8 .tv .radio", 
                             MessageBox.TYPE_ERROR)
            return

        # Proveri da li ima pesama
        if not self.playlist:
            self["nowplaying"].setText("Nema pesama")
            self.session.open(MessageBox, 
                             "The file contains no playable music!",
                             MessageBox.TYPE_WARNING)
            return

        # Postavi listu
        self["playlist"].list = self.playlist
        self["playlist"].index = 0
        self.currentIndex = 0
        
        # Prikaži informacije
        if len(self.playlist) == 1:
            self["nowplaying"].setText(f"🎵 {self.playlist[0][0]}")
        else:
            self["nowplaying"].setText(f"📁 {display_name} • {len(self.playlist)} pesama")
        # === DODAJ OVO ===
        self.setSourceLabel(filepath, display_name)
        self.saveLastPlaylist(filepath, display_name)
        self.playCurrent()

    def parseDirectAudioFile(self, path):
        """Parsira direktan audio fajl (mp3, flac, m4a)"""
        print(f"[CiefpVibes] Parsing direct audio file: {path}")
        
        if not os.path.isfile(path):
            print(f"[CiefpVibes] File does not exist: {path}")
            return False
        
        # Uzmi ime pesme iz fajla
        filename = os.path.basename(path)
        song_name = os.path.splitext(filename)[0]
        # Ako ime fajla sadrži " - ", automatski izvuci artist + title
        if " - " in song_name:
            parts = song_name.split(" - ", 1)
            artist = parts[0].strip()
            title = parts[1].strip()
            song_name = f"{artist} - {title}"

            # Sačuvaj info za dalju obradu
            self.current_song_info = {
                "artist": artist,
                "title": title
            }
        else:
            # ako nije u formatu "artist - title", neka ostane kao prije
            self.current_song_info = {
                "artist": "",
                "title": song_name
            }

        # Čišćenje imena
        song_name = song_name.replace("_", " ").replace("  ", " ")
        song_name = song_name.replace("-", " - ")
        song_name = song_name.replace(".", " ")
        
        # Dodaj u playlistu
        self.playlist = [(song_name, path)]
        print(f"[CiefpVibes] Added direct audio: {song_name}")
        return True

    def parseTVBouquet(self, path):
        """Parsira .tv ili .radio bouquet fajl"""
        try:
            with open(path, "r", encoding="utf-8", errors="ignore") as f:
                lines = [line.strip() for line in f.readlines()]
        except Exception as e:
            print(f"[CiefpVibes] Error reading bouquet: {e}")
            return

        try:
            from urllib.parse import unquote
        except ImportError:
            from urllib import unquote

        i = 0
        entries = 0
        
        while i < len(lines):
            line = lines[i]
            if line.startswith("#SERVICE 4097:"):
                try:
                    parts = line[9:].split(":")
                    if len(parts) >= 11:
                        if len(parts) > 11:
                            url_encoded = ":".join(parts[10:-1])
                            name = parts[-1].strip()
                        else:
                            url_encoded = parts[10]
                            name = None

                        url = unquote(url_encoded).strip()

                        if not name and i + 1 < len(lines) and lines[i + 1].startswith("#DESCRIPTION"):
                            name = lines[i + 1][13:].strip()
                            i += 1

                        name = name or "Unknown"
                        name = name.replace(" external stream link", "").strip()
                        for ext in [".mp3", ".flac", ".m4a", ".aac"]:
                            name = name.replace(ext, "")
                        name = name.strip()

                        audio_indicators = [
                            ".mp3", ".flac", ".m4a", ".aac", ".ogg", ".wav", 
                            ".m3u8", ".m3u", ".pls", ".nsv",
                            "/stream", "/;", "/live", "/audio", "/radio", "/listen",
                            "rtmp://", "rtsp://", "http://", "https://"
                        ]
                        is_audio = any(ind in url.lower() for ind in audio_indicators)

                        video_indicators = [".ts", ".mp4", ".mkv", ".avi", ".mov", "/video", "video=", "?video"]
                        is_video = any(ind in url.lower() for ind in video_indicators)

                        if is_audio and not is_video:
                            self.playlist.append((name, url))
                            entries += 1

                except Exception as ex:
                    print(f"[CiefpVibes] Error parsing bouquet line: {ex}")
                i += 1
            else:
                i += 1
        
        print(f"[CiefpVibes] Bouquet parsed: {entries} entries")

    def parseM3U(self, path):
        """Parsira M3U playlist fajl"""
        print(f"[CiefpVibes] Parsing M3U playlist: {path}")
        
        try:
            with open(path, "r", encoding="utf-8", errors="ignore") as f:
                lines = [line.strip() for line in f.readlines()]
        except Exception as e:
            print(f"[CiefpVibes] Error reading M3U: {e}")
            self.session.open(MessageBox, f"Cannot read playlist:\n{path}", MessageBox.TYPE_ERROR)
            return
        
        current_title = ""
        entries_found = 0
        
        for line in lines:
            if not line:
                continue
                
            if line.startswith("#EXTINF:"):
                if "," in line:
                    current_title = line.split(",", 1)[1].strip()
            elif line.startswith("http") and any(ext in line.lower() for ext in [".mp3", ".flac", ".m4a", ".aac"]):
                # Online audio fajl
                title = (current_title or os.path.basename(line))
                
                for ext in [".mp3", ".flac", ".m4a", ".aac"]:
                    title = title.replace(ext, "")
                title = title.strip()
                
                self.playlist.append((title, line))
                entries_found += 1
                current_title = ""
            elif line and not line.startswith("#") and any(ext in line.lower() for ext in [".mp3", ".flac", ".m4a", ".aac"]):
                # Lokalni audio fajl
                title = os.path.basename(line)
                for ext in [".mp3", ".flac", ".m4a", ".aac"]:
                    title = title.replace(ext, "")
                title = title.strip()
                
                if not os.path.isabs(line):
                    m3u_dir = os.path.dirname(path)
                    absolute_path = os.path.join(m3u_dir, line)
                    if os.path.exists(absolute_path):
                        line = absolute_path
                    else:
                        print(f"[CiefpVibes] File not found: {line}")
                        continue
                
                self.playlist.append((title, line))
                entries_found += 1
                current_title = ""
        
        print(f"[CiefpVibes] M3U parsed: {entries_found} entries")
        
        if entries_found == 0:
            for line in lines:
                if line and not line.startswith("#"):
                    if line.startswith("http") or any(line.lower().endswith(ext) for ext in [".mp3", ".flac", ".m4a", ".aac"]):
                        title = os.path.basename(line)
                        for ext in [".mp3", ".flac", ".m4a", ".aac"]:
                            title = title.replace(ext, "")
                        title = title.strip()
                        self.playlist.append((title, line))
                        entries_found += 1
            
            if entries_found == 0:
                print(f"[CiefpVibes] No valid entries in M3U")

    # === WELCOME PLAYLIST ===
    
    def loadPlaylist(self):
        """Učitaj welcome playlistu sa GitHub-a"""
        welcome_url = "https://raw.githubusercontent.com/ciefp/CiefpVibesFiles/main/TV/userbouquet.ciefpvibes_welcome.tv"
        tmp_path = "/tmp/ciefpvibes_welcome.tv"
        self["nowplaying"].setText("🌐 Loading welcome playlist...")
        self.setSourceLabel(tmp_path, "Welcome Playlist")

        try:
            urllib.request.urlretrieve(welcome_url, tmp_path)
            print(f"[CiefpVibes] Downloaded welcome playlist")
        except Exception as e:
            print(f"[CiefpVibes] Download error: {e}")
            self["nowplaying"].setText("⚠ Download failed")
            self.session.open(MessageBox, f"Can't download welcome playlist:\n{e}", MessageBox.TYPE_ERROR)
            return

        try:
            with open(tmp_path, "r", encoding="utf-8", errors="ignore") as f:
                lines = f.readlines()
        except Exception as e:
            print(f"[CiefpVibes] File read error: {e}")
            self["nowplaying"].setText("⚠ File error")
            return

        entries = []
        i = 0

        while i < len(lines):
            line = lines[i].strip()
            if line.startswith("#SERVICE"):
                try:
                    parts = line[9:].split(":")
                    if len(parts) >= 11:
                        url_encoded = ":".join(parts[10:-1]) if len(parts) > 11 else parts[10]
                        url = unquote(url_encoded)
                        name = "Unknown"

                        if i + 1 < len(lines) and lines[i + 1].strip().startswith("#DESCRIPTION"):
                            name = lines[i + 1].strip()[13:]
                            for ext in [".mp3", ".flac", ".m4a", ".aac"]:
                                name = name.replace(ext, "")
                            name = name.strip()
                            i += 1
                        else:
                            name = parts[-1]
                            for ext in [".mp3", ".flac", ".m4a", ".aac"]:
                                name = name.replace(ext, "")
                            name = name.strip()

                        if any(ext in url.lower() for ext in [".mp3", ".flac", ".m4a", ".aac"]):
                            clean_name = name if name != "Unknown" else os.path.basename(url)
                            entries.append((clean_name, url))
                except Exception as ex:
                    print(f"[CiefpVibes] Error parsing line: {ex}")
            i += 1

        self.playlist = entries
        self["playlist"].list = self.playlist

        if self.playlist:
            self.currentIndex = 0
            self["playlist"].index = 0
            self["nowplaying"].setText(f"🎵 Welcome Playlist • {len(self.playlist)} songs")
            print(f"[CiefpVibes] Loaded {len(self.playlist)} songs")
            self.playCurrent()
        else:
            self["nowplaying"].setText("⚠ Empty playlist")
            self.session.open(MessageBox, "Welcome playlist is empty!",
                              MessageBox.TYPE_WARNING)

    # === ALBUM COVER ==
    def fetchAlbumCover(self, artist, title):
        print(f"[CiefpVibes] Searching cover for: {artist or 'Unknown'} - {title or 'Unknown'}")

        if not artist and not title:
            return None

        def clean_string(text):
            if not text:
                return ""
            import re
            text = re.sub(r'[<>:"/\\|?*]', '', text)
            return text.strip()

        clean_artist = clean_string(artist)
        clean_title = clean_string(title)

        cache_dir = CACHE_DIR

        # === PRVO: Provera keša (postojeći HOTFIX, ostaje isti) ===
        if os.path.exists(cache_dir):
            for filename in os.listdir(cache_dir):
                if filename.lower().endswith(('.jpg', '.jpeg', '.png')):
                    full_path = os.path.join(cache_dir, filename)
                    if not os.path.isfile(full_path) or os.path.getsize(full_path) < 1024:
                        continue

                    filename_lower = filename.lower()

                    if clean_artist and clean_title:
                        artist_words = [w for w in clean_artist.lower().split() if len(w) > 2]
                        title_words = [w for w in clean_title.lower().split() if len(w) > 2]
                        artist_match = any(w in filename_lower for w in artist_words)
                        title_match = any(w in filename_lower for w in title_words)
                        if artist_match and title_match:
                            print(f"[CiefpVibes-HOTFIX] Perfect cache match: {filename}")
                            return full_path
                        if artist_match or title_match:
                            print(f"[CiefpVibes-HOTFIX] Partial cache match: {filename}")
                            return full_path

                    elif clean_title:
                        title_words = [w for w in clean_title.lower().split() if len(w) > 2]
                        if title_words and any(w in filename_lower for w in title_words):
                            print(f"[CiefpVibes-HOTFIX] Title-only cache match: {filename}")
                            return full_path

                    elif clean_artist:
                        artist_words = [w for w in clean_artist.lower().split() if len(w) > 2]
                        if artist_words and any(w in filename_lower for w in artist_words):
                            print(f"[CiefpVibes-HOTFIX] Artist-only cache match: {filename}")
                            return full_path

        # === DRUGO: iTunes pretraga sa fallback logikom ===
        import urllib.parse

        base_url = "https://itunes.apple.com/search"
        queries = []

        if clean_artist and clean_title:
            queries.append((f"{clean_artist} {clean_title}", "song"))
        if clean_title:
            queries.append((clean_title, "song"))
        if clean_artist:
            queries.append((clean_artist, "album"))  # Fallback: traži albume izvođača

        for query, entity in queries:
            print(f"[CiefpVibes] Trying iTunes query: '{query}' (entity={entity})")
            params = {
                "term": query,
                "entity": entity,
                "limit": 5,
                "country": "US",
                "media": "music"
            }
            url = base_url + "?" + urllib.parse.urlencode(params)

            try:
                with urllib.request.urlopen(url, timeout=8) as response:
                    data = json.loads(response.read().decode())
                    if data.get("resultCount", 0) == 0:
                        continue

                    for result in data["results"]:
                        artwork100 = result.get("artworkUrl100")
                        if not artwork100:
                            continue

                        artwork = artwork100.replace("100x100bb", "600x600bb")

                        res_artist = result.get("artistName", "").lower()
                        res_title = result.get("trackName", "") or result.get("collectionName", "")

                        # Provera match-a
                        good_match = True
                        if clean_artist and clean_artist.lower() not in res_artist:
                            good_match = False
                        if entity == "song" and clean_title and clean_title.lower() not in res_title.lower():
                            good_match = False

                        if good_match:
                            cache_name = f"{clean_artist or 'Unknown'}_{clean_title or 'Single'}.jpg".replace(' ', '_')
                            if entity == "album" and not clean_title:
                                cache_name = f"{clean_artist}_artist.jpg".replace(' ', '_')

                            cover_path = self.downloadAndCacheCover(artwork, cache_name)
                            if cover_path:
                                print(f"[CiefpVibes] Downloaded cover: {os.path.basename(cover_path)}")
                                return cover_path

            except Exception as e:
                print(f"[CiefpVibes] iTunes error for '{query}': {e}")
                continue

        print(f"[CiefpVibes] No cover found for {artist} - {title}")
        return None

    def findCoverInCacheOnly(self, artist, title):
        """Traži cover SAMO u /tmp/ciefpvibes_cache (bez interneta)."""

        def clean_string(text):
            if not text:
                return ""
            import re
            text = re.sub(r'[<>:"/\\|?*]', '', text)
            return text.strip()

        clean_artist = clean_string(artist)
        clean_title = clean_string(title)

        cache_dir = CACHE_DIR
        if not os.path.exists(cache_dir):
            return None

        for filename in os.listdir(cache_dir):
            if not filename.lower().endswith(('.jpg', '.jpeg', '.png')):
                continue

            full_path = os.path.join(cache_dir, filename)
            if (not os.path.isfile(full_path)) or os.path.getsize(full_path) < 1024:
                continue

            filename_lower = filename.lower()

            if clean_artist and clean_title:
                artist_words = [w for w in clean_artist.lower().split() if len(w) > 2]
                title_words = [w for w in clean_title.lower().split() if len(w) > 2]
                artist_match = any(w in filename_lower for w in artist_words)
                title_match = any(w in filename_lower for w in title_words)
                if artist_match and title_match:
                    return full_path
                if artist_match or title_match:
                    return full_path

            elif clean_title:
                title_words = [w for w in clean_title.lower().split() if len(w) > 2]
                if title_words and any(w in filename_lower for w in title_words):
                    return full_path

            elif clean_artist:
                artist_words = [w for w in clean_artist.lower().split() if len(w) > 2]
                if artist_words and any(w in filename_lower for w in artist_words):
                    return full_path

        return None

    def retryPosterFromCache(self):
        """Poziva se kad je prikazan placeholder: pokuša još jednom poster iz cache."""
        # Retry samo ako i dalje prikazujemo default/placeholder
        default_posters = [f"poster{i}.png" for i in range(1, 11)]
        if not self.current_poster_path or os.path.basename(self.current_poster_path) not in default_posters:
            print("[CiefpVibes-DEBUG] Cache retry skipped (not on default anymore)")
            return

        artist = self.current_song_info.get("artist", "")
        title = self.current_song_info.get("title", "")

        cover = self.findCoverInCacheOnly(artist, title)
        if cover and os.path.isfile(cover):
            print(f"[CiefpVibes-DEBUG] Cache retry found cover: {cover}")
            # Otključaj da bi showPoster mogao da zameni default
            self.poster_locked = False
            self.poster_change_count = 0
            self.showPoster(cover)
        else:
            print("[CiefpVibes-DEBUG] Cache retry: no cover in cache")

    def getCacheSize(self):
        try:
            total_size = 0
            for dirpath, dirnames, filenames in os.walk(CACHE_DIR):
                for f in filenames:
                    fp = os.path.join(dirpath, f)
                    if os.path.isfile(fp):
                        total_size += os.path.getsize(fp)
            return round(total_size / (1024 * 1024), 1)
        except:
            return 0

    def clearCache(self):
        try:
            for filename in os.listdir(CACHE_DIR):
                file_path = os.path.join(CACHE_DIR, filename)
                try:
                    if os.path.isfile(file_path):
                        os.unlink(file_path)
                except Exception as e:
                    print(f"[CiefpVibes] Error deleting {file_path}: {e}")
            
            return True, self.getCacheSize()
        except Exception as e:
            print(f"[CiefpVibes] Error clearing cache: {e}")
            return False, self.getCacheSize()

    # === DAB RADIO  ===
    def openDABOnlineBukets(self):
        """Prikazuje listu DAB+ buketa sa GitHub-a."""
        self["nowplaying"].setText("📶 Loading DAB+ bukets from GitHub...")

        try:
            req = urllib.request.Request(GITHUB_DAB_URL)
            req.add_header("User-Agent", f"{PLUGIN_NAME}/{PLUGIN_VERSION}")

            with urllib.request.urlopen(req, timeout=15) as response:
                data = json.loads(response.read().decode('utf-8'))

            if not data:
                self.session.open(MessageBox, "No DAB+ bukets found on GitHub!", MessageBox.TYPE_WARNING)
                self["nowplaying"].setText("Ready")
                return

            # Napravi listu za ChoiceBox
            choices = []
            for item in data:
                if item.get("type") != "file":
                    continue

                name = item.get("name", "")
                if not name.endswith(".radio"):
                    continue

                # Prelepo ime iz fajla
                display = self._format_dab_buket_name(name)
                dl_url = item.get("download_url", "")

                if dl_url:
                    choices.append((display, (dl_url, name)))

            if not choices:
                self.session.open(MessageBox, "No .radio files found!", MessageBox.TYPE_WARNING)
                self["nowplaying"].setText("Ready")
                return

            choices.sort(key=lambda x: x[0].lower())

            self.session.openWithCallback(
                self.dabOnlineBuketSelected,
                ChoiceBox,
                title=f"📶 DAB+ Online Bukets ({len(choices)} available)",
                list=choices
            )

            self["nowplaying"].setText(f"📶 {len(choices)} DAB+ bukets available")

        except Exception as e:
            print(f"[CiefpVibes] DAB online error: {e}")
            self.session.open(MessageBox, f"❌ Error:\n{str(e)[:150]}", MessageBox.TYPE_ERROR)
            self["nowplaying"].setText("Ready")

    def _format_dab_buket_name(self, filename):
        """Pretvara 'userbouquet.dab_bayern_7e_12567.radio' u 'Bayern (7°E)'."""
        name = filename

        # Ukloni ekstenziju
        if name.endswith(".radio"):
            name = name[:-6]

        # Ukloni prefiks
        name = name.replace("userbouquet.", "").replace("userbouquet_", "")

        # Ukloni 'dab_' prefiks
        if name.startswith("dab_"):
            name = name[4:]

        # Izvuci satelitsku poziciju ako postoji (npr. _7e_, _19e_, _23e_, _5w_)
        import re
        sat_match = re.search(r'_(\d+)([ew])_', name, re.IGNORECASE)
        sat_info = ""

        if sat_match:
            deg = sat_match.group(1)
            direction = sat_match.group(2).upper()
            sat_info = f" ({deg}°{direction})"
            # Ukloni iz imena
            name = re.sub(r'_\d+[ew]_\d+', '', name, flags=re.IGNORECASE)
            name = re.sub(r'_\d+[ew]', '', name, flags=re.IGNORECASE)

        # Ukloni frekvenciju (brojeve na kraju)
        name = re.sub(r'_\d+$', '', name)

        # Zameni donje crte razmacima
        name = name.replace("_", " ").strip()

        # Kapitalizuj reči
        name = " ".join(w.capitalize() for w in name.split())

        return f"📶 {name}{sat_info}"

    def dabOnlineBuketSelected(self, choice):
        """Korisnik je izabrao DAB+ buket — pitaj gde da ga sačuva."""
        if not choice:
            return

        dl_url, filename = choice[1]

        # Pitaj korisnika šta želi
        self.session.openWithCallback(
            lambda answer: self._processDabBuket(answer, dl_url, filename),
            ChoiceBox,
            title=f"📶 {choice[0]}",
            list=[
                ("▶ Load and play now (temporary)", "play"),
                ("💾 Save to /etc/enigma2/ (for OpenATV Radio list)", "save"),
                ("💾 Save + Load now", "save_play"),
            ]
        )

    def _processDabBuket(self, choice, dl_url, filename):
        """Download i obrada DAB+ buketa."""
        if not choice:
            return

        action = choice[1]
        target_path = None

        # Download u cache
        cache_path = os.path.join(DAB_CACHE_DIR, filename)
        try:
            self["nowplaying"].setText(f"📥 Downloading {filename}...")

            # Pošto folder nema razmak, URL je direktno upotrebljiv
            req = urllib.request.Request(dl_url)
            req.add_header("User-Agent", f"{PLUGIN_NAME}/{PLUGIN_VERSION}")

            with urllib.request.urlopen(req, timeout=20) as response:
                with open(cache_path, "wb") as f:
                    shutil.copyfileobj(response, f)

            # Proveri da je fajl stvarno skinut
            if not os.path.exists(cache_path) or os.path.getsize(cache_path) < 50:
                raise Exception("Downloaded file is empty or too small")

            print(f"[CiefpVibes] DAB+ buket skinut: {cache_path} ({os.path.getsize(cache_path)} bytes)")

        except Exception as e:
            print(f"[CiefpVibes] Download error: {e}")
            self.session.open(MessageBox, f"❌ Download failed:\n{str(e)[:150]}", MessageBox.TYPE_ERROR)
            self["nowplaying"].setText("Download failed")
            return

        # Ako je 'save' ili 'save_play' — kopiraj u /etc/enigma2/
        if action in ("save", "save_play"):
            target_path = os.path.join(DAB_BOUQUET_DIR, filename)
            try:
                shutil.copy2(cache_path, target_path)
                print(f"[CiefpVibes] DAB+ buket sačuvan: {target_path}")

                # Dodaj u bouquets.radio (opciono)
                self._addToRadioBouquets(filename)

                self.session.open(
                    MessageBox,
                    f"✅ DAB+ buket sačuvan!\n\n"
                    f"Fajl: {filename}\n"
                    f"Lokacija: /etc/enigma2/\n\n"
                    f"Buket će se pojaviti u OpenATV Radio listi\n"
                    f"nakon restarta GUI-ja ili odmah u CiefpVibes-u.",
                    MessageBox.TYPE_INFO,
                    timeout=5
                )
            except Exception as e:
                print(f"[CiefpVibes] Save error: {e}")
                self.session.open(MessageBox, f"⚠ Saved to cache only:\n{str(e)[:100]}", MessageBox.TYPE_WARNING)

        # Učitaj buket u playlistu (za 'play' i 'save_play')
        if action in ("play", "save_play"):
            stations = self._parseDabBuketFile(cache_path)
            if stations:
                self._loadDabStationsToPlaylist(stations, filename)
            else:
                self.session.open(MessageBox, "⚠ No stations found in buket!", MessageBox.TYPE_WARNING)

    def _addToRadioBouquets(self, filename):
        """Dodaje DAB+ buket u bouquets.radio da se pojavi u OpenATV Radio listi."""
        bouquets_path = "/etc/enigma2/bouquets.radio"

        try:
            # Proveri da nije već dodat
            if os.path.exists(bouquets_path):
                with open(bouquets_path, "r", encoding="utf-8", errors="ignore") as f:
                    content = f.read()
                if filename in content:
                    print(f"[CiefpVibes] {filename} već u bouquets.radio")
                    return

            # Dodaj unos
            with open(bouquets_path, "a", encoding="utf-8") as f:
                f.write(f'#SERVICE 1:7:2:0:0:0:0:0:0:0:FROM BOUQUET "{filename}" ORDER BY bouquet\n')
                f.write(f'#DESCRIPTION DAB+ {filename}\n')

            print(f"[CiefpVibes] Dodato u bouquets.radio: {filename}")

        except Exception as e:
            print(f"[CiefpVibes] bouquets.radio error: {e}")

    def _parseDabBuketFile(self, filepath):
        """Parsira .radio fajl i vraća listu (station_name, service_ref)."""
        stations = []

        try:
            with open(filepath, "r", encoding="utf-8", errors="ignore") as f:
                lines = f.readlines()

            for i, line in enumerate(lines):
                line = line.strip()

                if line.startswith("#SERVICE 4115:"):
                    service_line = line[9:].strip()  # ukloni "#SERVICE "

                    # Ime stanice iz DESCRIPTION
                    station_name = ""
                    if i + 1 < len(lines) and lines[i + 1].strip().startswith("#DESCRIPTION"):
                        station_name = lines[i + 1].strip()[13:].strip()

                    # Fallback: iz zadnjeg dela reference
                    if not station_name:
                        rest = service_line.split(":", 10)
                        if len(rest) > 10:
                            station_name = rest[-1]

                    if station_name:
                        stations.append((station_name, service_line))

            print(f"[CiefpVibes] Parsed {len(stations)} stations from {filepath}")

        except Exception as e:
            print(f"[CiefpVibes] Parse error: {e}")

        return stations

    def _loadDabStationsToPlaylist(self, stations, buket_name):
        """Učitava DAB+ stanice u glavnu playlistu."""
        if not stations:
            return

        playlist_with_epg = []
        for station_name, service_ref in stations:
            # EPG lookup (opciono)
            epg_text = ""
            try:
                ref = eServiceReference(service_ref)
                if ref:
                    epg = eEPGCache.getInstance()
                    event = epg.lookupEventTime(ref, -1, 0)
                    if event:
                        if isinstance(event, tuple) and len(event) >= 5:
                            epg_text = str(event[2]) if len(event) > 2 else ""
                        elif hasattr(event, 'getEventName'):
                            epg_text = event.getEventName() or ""
                        if len(epg_text) > 30:
                            epg_text = epg_text[:27] + "..."
            except:
                pass

            playlist_with_epg.append((station_name, service_ref, epg_text))

        self.playlist = playlist_with_epg
        self["playlist"].setList([(sp[0], sp[2] if len(sp) > 2 else "") for sp in self.playlist])
        self["playlist"].index = 0
        self.currentIndex = 0

        # Resetuj stanje
        self.is_dvb_radio = True
        self.last_rds_text = ""
        self.current_poster_path = ""
        self.poster_locked = False
        self.poster_change_count = 0
        self.showDefaultPoster()
        self.is_current_stream_online = True

        # Prikaz
        self.setSourceLabel("", f"📶 DAB+ {buket_name} ({len(self.playlist)} stations)")

        if self.playlist:
            first_name = self.playlist[0][0]
            first_epg = self.playlist[0][2] if len(self.playlist[0]) > 2 else ""
            if "nowplaying" in self:
                self["nowplaying"].setText(f"📶 {first_name}")
            if "current_song" in self and first_epg:
                self["current_song"].setText(first_epg)

        self.playCurrent()

        print(f"[CiefpVibes] DAB+ buket loaded: {len(self.playlist)} stations")

    # === PLAYBACK ===
    def playCurrent(self):
        if not self.playlist or not (0 <= self.currentIndex < len(self.playlist)):
            return
        # Resetuj pikon na default za novu pesmu/stanicu
        self.showDefaultPicon()

        # Playlist može imati 2 elementa (name, url) ili 3 za satelitski radio
        # (name, service_ref, epg). U oba slučaja uzimamo samo prva dva.
        current_item = self.playlist[self.currentIndex]
        name = current_item[0]
        url = current_item[1]

        # === OBRADA FTP URL-ova ===
        if url.startswith('ftp://'):
            print(f"[CiefpVibes] FTP file detected: {url}")
            local_path = self.download_ftp_file(url)
            if local_path:
                url = local_path
                print(f"[CiefpVibes] Downloaded to: {local_path}")
            else:
                self["nowplaying"].setText(f"⚠ Download failed: {name}")
                return

        if not self.playlist or not (0 <= self.currentIndex < len(self.playlist)):
            return

        # RESETUJ kontrolu postera za novu pesmu
        self.poster_locked = False
        self.poster_change_count = 0
        self.folderCoverCache = {}

        # Playlist može imati 2 elementa (name, url) ili 3 za satelitski radio
        # (name, service_ref, epg). U oba slučaja uzimamo samo prva dva.
        current_item = self.playlist[self.currentIndex]
        name = current_item[0]
        url = current_item[1]

        # Da li je satelitski radio? (format 1:0:2:... ili 1:0:A:...)
        is_satellite_radio = False
        if isinstance(url, str):
            parts = url.split(':')
            if len(parts) >= 4:
                reftype = parts[0]
                # DAB+ — bilo koji service type (1, 2, A, 10)
                if reftype == '4115':
                    is_satellite_radio = True
                    print(f"[CiefpVibes] DAB+ detected (reftype=4115, stype={parts[2]})")
                # DVB radio
                elif reftype == '1' and parts[1] == '0':
                    service_type = parts[2].upper() if len(parts) > 2 else ''
                    if service_type in ('2', 'A', '10'):
                        is_satellite_radio = True
        # Da li je lokalni fajl?
        is_local_file = url.startswith('/') or url.startswith('file://')
        # Da li je online stream?
        is_online_stream = url.startswith('http://') or url.startswith('https://')

        if is_local_file:
            self.current_poster_path = ""

        # ZA ONLINE STREAM, POSTAVI POSEBNA PRAVILA
        if is_online_stream:
            self.is_current_stream_online = True
            self.max_poster_changes = 10
            self.poster_search_delay = 8
            self.last_displayed_title = ""

            if not self.poster_search_timer.callback:
                self.poster_search_timer.callback.append(self.delayedPosterSearch)

            if not hasattr(self, 'auto_title_update_timer') or self.auto_title_update_timer is None:
                self.auto_title_update_timer = eTimer()
                self.auto_title_update_timer.callback.append(self.autoUpdateTitle)

            if hasattr(self, 'force_refresh_timer'):
                self.force_refresh_timer.stop()
            else:
                self.force_refresh_timer = eTimer()
                self.force_refresh_timer.callback.append(self.forceRefreshMetadata)

            self.force_refresh_timer.start(10000, False)
            print(f"[CiefpVibes] Online stream detected - auto title updates enabled")
        else:
            self.is_current_stream_online = False
            self.max_poster_changes = 3
            self.poster_locked = False

        # === OBRADA LOKALNIH FAJLOVA ===
        if is_local_file:
            filepath = url.replace('file://', '')
            if os.path.isfile(filepath):
                print(f"[CiefpVibes] Local file detected: {filepath}")
                print(f"[CiefpVibes] Full path: {filepath}")

                # PRVO: Proveri da li postoji lokalni cover u folderu
                cover_found = False
                local_cover = self.findLocalCover(filepath)
                if local_cover and os.path.isfile(local_cover):
                    print(f"[CiefpVibes] Found local cover, displaying: {local_cover}")
                    print(f"[CiefpVibes] Local cover size: {os.path.getsize(local_cover)} bytes")

                    # Otključaj za lokalni cover
                    self.poster_locked = False
                    self.poster_change_count = 0
                    self.showPoster(local_cover)
                    # Zaključaj lokalni poster
                    self.poster_locked = True
                    cover_found = True
                else:
                    print(f"[CiefpVibes] No local cover found")
                    cover_found = False

                # Učitavanje tagova
                tags = self.read_audio_tags(filepath)

                # Sačuvaj tagove
                self.current_song_info = tags

                # Formiranje imena za prikaz
                if tags["title"]:
                    if tags["artist"]:
                        display_name = f"{tags['artist']} - {tags['title']}"
                    else:
                        display_name = tags["title"]

                    self["nowplaying"].setText(f"▶ {display_name}")

                    # Pokušaj online cover samo ako nema lokalnog
                    if not cover_found:
                        if tags["artist"]:
                            print(f"[CiefpVibes] Trying online cover search for: {tags['artist']} - {tags['title']}")
                            cover = self.fetchAlbumCover(tags["artist"], tags["title"])
                        else:
                            print(f"[CiefpVibes] No artist tag, using title only: {tags['title']}")
                            cover = self.fetchAlbumCover("", tags["title"])

                        if cover and os.path.isfile(cover):
                            print(f"[CiefpVibes] Using online cover: {cover}")
                            # Otključaj za online cover
                            self.poster_locked = False
                            self.poster_change_count = 0
                            self.showPoster(cover)
                            # Zaključaj poster nakon online pretrage
                            self.poster_locked = True
                        else:
                            print(f"[CiefpVibes] No online cover found, showing default")
                            self.showDefaultPoster()
                else:
                    # Nema tagova - koristi ime fajla
                    self["nowplaying"].setText(f"▶ {name}")
                    if not cover_found:
                        # Pokušaj cover na osnovu imena fajla
                        filename = os.path.basename(filepath)
                        song_name = os.path.splitext(filename)[0]
                        if " - " in song_name:
                            parts = song_name.split(" - ", 1)
                            if len(parts) == 2:
                                artist_from_name = parts[0].strip()
                                title_from_name = parts[1].strip()
                                cover = self.fetchAlbumCover(artist_from_name, title_from_name)
                                if cover and os.path.isfile(cover):
                                    print(f"[CiefpVibes] Found cover from filename: {cover}")
                                    self.poster_locked = False
                                    self.poster_change_count = 0
                                    self.showPoster(cover)
                                    self.poster_locked = True
                                else:
                                    self.showDefaultPoster()
                        else:
                            self.showDefaultPoster()

            else:
                # Fajl ne postoji
                self["nowplaying"].setText(f"▶ {name}")
                self.showDefaultPoster()
                self.current_satellite_name = ""  # Resetuj ime satelita

        # === OBRADA ONLINE STREAMOVA ===
        elif is_online_stream:
            self["nowplaying"].setText(f"▶ {name}")
            # Za online stream - pokušaj po imenu stanice
            if is_online_stream:
                self.updatePicon("", name)  # name je ime stanice iz playliste
            self.current_song_info = {"artist": "", "title": ""}
            self.showDefaultPoster()

            artist_from_name, title_from_name = self.parseArtistTitle(name)
            if artist_from_name or title_from_name:
                self.current_song_info["artist"] = artist_from_name
                self.current_song_info["title"] = title_from_name
                print(f"[CiefpVibes] Fallback metadata from playlist name: {artist_from_name} - {title_from_name}")
                self.updateNowPlayingText()
                self.updatePosterFromMetadata(force_update=True)

            self.is_current_stream_online = True
            self.current_satellite_name = ""  # Resetuj ime satelita

        # === OBRADA SATELITSKOG RADIJA ===
        elif is_satellite_radio:
            print(f"[CiefpVibes] Satellite radio detected: {url}")

            # Resetuj poster
            self.current_poster_path = ""
            self.poster_locked = False
            self.poster_change_count = 0
            self.showDefaultPoster()
            # Prikaži pikon za ovu stanicu
            self.updatePicon(url, name)

            # Resetuj RDS
            self.last_rds_text = ""

            # Postavi naziv
            self["nowplaying"].setText(f"📻 {name}")
            self.is_current_stream_online = True
            self.is_dvb_radio = True
            self.current_dvb_service_ref = url
            # === DODATO: Izvuci ime satelita iz service reference ===
            try:
                self.current_satellite_name = get_satellite_name_from_service_ref(url)
                if self.current_satellite_name:
                    print(f"[CiefpVibes] Satellite name set to: {self.current_satellite_name}")
                else:
                    self.current_satellite_name = ""
            except Exception as e:
                print(f"[CiefpVibes] Error getting satellite name: {e}")
                self.current_satellite_name = ""

            # === ODMAH POKUŠAJ DA DOHVATIŠ EPG I RDS ===
            try:
                epg_event = get_current_epg_event()
                epg_title = epg_event.get('name') if epg_event else ""

                # Dohvati RDS
                rds_text = ""
                try:
                    from Screens.InfoBar import InfoBar
                    if InfoBar.instance:
                        service = InfoBar.instance.session.nav.getCurrentService()
                        if service and hasattr(service, "rdsDecoder"):
                            decoder = service.rdsDecoder()
                            if decoder:
                                txt = decoder.getText()
                                if txt:
                                    rds_text = txt.strip()
                                    self.last_rds_text = rds_text
                except:
                    pass

                display = f"📻 {name}"
                if epg_title:
                    display += f" • {epg_title}"
                if rds_text:
                    if len(rds_text) > 35:
                        rds_short = rds_text[:32] + "..."
                    else:
                        rds_short = rds_text
                    display += f" • {rds_short}"

                self["nowplaying"].setText(display)
                print(f"[CiefpVibes] Immediate: {display}")
            except Exception as e:
                print(f"[CiefpVibes] Immediate error: {e}")

        # STREAM STATUS RESET
        self.stream_active = True
        self.stream_check_counter = 0
        self.last_audio_data_time = 0
        self.vibe_value = 0
        self.vibe_direction = 1

        self["offline_status"].hide()
        self["progress_real"].show()
        self["progress_vibe"].show()

        try:
            service = self.session.nav.getCurrentService()
            if service:
                seek = service.seek()
                if seek:
                    seek.seekTo(0)
        except:
            pass
        # === POKRENI PESMU ===
        if is_satellite_radio:
            # SATELITSKI RADIO - koristi DVB service (NE HTTP)
            try:
                # Postavi flag PRE nego što se pokrene service
                self.is_dvb_radio = True  # <-- DODAJ OVO OVDE

                # Direktno kreiraj eServiceReference iz service_ref stringa
                ref = eServiceReference(url)
                print(f"[CiefpVibes] Playing satellite radio with DVB service: {url}")
            except Exception as e:
                print(f"[CiefpVibes] Error creating DVB service: {e}")
                ref = eServiceReference(4097, 0, url)
                ref.setName(name)
                self.is_dvb_radio = False
        else:
            # HTTP stream ili lokalni fajl
            ref = eServiceReference(4097, 0, url)
            ref.setName(name)
            self.is_dvb_radio = False

        self.session.nav.playService(ref)

        # Probaj da ukloniš pauzu
        service = self.session.nav.getCurrentService()
        if service:
            pauseable = service.pause()
            if pauseable:
                pauseable.unpause()

        self.resetProgress()
        self.progress_timer.start(200, False)
        self.vibe_timer.start(200, False)
        self.stream_check_timer.start(2000, False)

    def playSelected(self):
        idx = self["playlist"].index
        if 0 <= idx < len(self.playlist):
            self.currentIndex = idx
            self.playCurrent()

    def nextTrack(self):
        if not self.playlist:
            return
        if self.repeat_mode == "one":
            pass
        else:
            self.currentIndex = (self.currentIndex + 1) % len(self.playlist)
            self["playlist"].index = self.currentIndex
        self.playCurrent()

    def up(self):    self["playlist"].selectPrevious()
    def down(self):  self["playlist"].selectNext()

    def resetProgress(self):
        self.current_duration = 0
        self.current_position = 0
        self["progress_real"].setValue(0)
        self["progress_vibe"].setValue(0)
        self["remaining"].setText("+0:00")
        self.progress_timer.start(1000, False)

    def onAudioData(self):
        import time
        self.last_audio_data_time = time.time()
        self.stream_active = True
        self.stream_check_counter = 0

    def checkStreamStatus(self):
        import time
        
        if not self.stream_active:
            return
            
        self.stream_check_counter += 1
        
        if self.last_audio_data_time > 0 and time.time() - self.last_audio_data_time > 10:
            self.stream_active = False
            self.showOfflineStatus()
        
        elif self.stream_check_counter > 10:
            service = self.session.nav.getCurrentService()
            if service:
                seek = service.seek()
                if seek:
                    pos = seek.getPlayPosition()
                    if pos[0]:
                        if self.current_position == pos[1] and self.current_position > 0:
                            self.stream_active = False
                            self.showOfflineStatus()
                        else:
                            self.current_position = pos[1]
                            self.stream_check_counter = 0
        
        self.stream_check_timer.start(2000, False)

    def showOfflineStatus(self):
        self["offline_status"].setText("OFFLINE")
        self["offline_status"].show()
        self["progress_vibe"].hide()
        self.vibe_timer.stop()
        
        if self.playlist and 0 <= self.currentIndex < len(self.playlist):
            name = self.playlist[self.currentIndex][0]
            self["nowplaying"].setText(f"⭕ {name} [OFFLINE]")

    def updateProgress(self):
        service = self.session.nav.getCurrentService()
        if not service:
            if self.stream_active:
                self.stream_active = False
                self.showOfflineStatus()
            return

        info = service.info()
        new_metadata = False

        if info:
            # === ZA DVB RADIO (SATELITSKI) - EPG + RDS ===
            if hasattr(self, 'is_dvb_radio') and self.is_dvb_radio:
                # Dohvati EPG
                epg_title = ""
                try:
                    epg_event = get_current_epg_event()
                    if epg_event and epg_event.get('name'):
                        epg_title = epg_event['name']
                except:
                    pass

                # KORISTI SAČUVANI RDS (iz updateEPG)
                rds_text = self.last_rds_text if hasattr(self, 'last_rds_text') else ""

                # Formiraj razdvojeni prikaz u DVA REDA za Satelitski Radio
                if self.playlist and 0 <= self.currentIndex < len(self.playlist):
                    station_name = self.playlist[self.currentIndex][0]
                    if " • " in station_name:
                        station_name = station_name.split(" • ")[0]

                    line1 = f"📻 {station_name}"

                    line2_parts = []
                    if epg_title:
                        line2_parts.append(epg_title)
                    if rds_text:
                        line2_parts.append(rds_text)

                    line2 = " • ".join(line2_parts) if line2_parts else "There is no additional information."

                    self["nowplaying"].setText(line1)
                    self["current_song"].setText(line2)

                    if epg_title and epg_title != self.last_displayed_title:
                        self.last_displayed_title = epg_title
                        print(f"[CiefpVibes] Sat EPG: {epg_title}")
                else:
                    self["nowplaying"].setText("📻 Satelitski Radio")
                    if "current_song" in self:
                        self["current_song"].setText(epg_title if epg_title else "Odaberite stanicu")

                # Progress bar
                seek = service.seek()
                if seek:
                    pos = seek.getPlayPosition()
                    dur = seek.getLength()
                    if pos[0] and dur[0]:
                        self.current_position = pos[1]
                        self.current_duration = dur[1]
                        if self.current_duration > 0:
                            percentage = int((self.current_position * 100) / self.current_duration)
                            self["progress_real"].setValue(percentage)
                return

            # === OSTATAK KODA ZA HTTP STREAMOVE ===
            raw_title = info.getInfoString(iServiceInformation.sTagTitle).strip()
            artist_tag = info.getInfoString(iServiceInformation.sTagArtist)
            title_tag = info.getInfoString(iServiceInformation.sTagTitle)

            # ===== 1. PROVERA PROMENE NA INFOBARU (ZA ONLINE RADIO) =====
            if raw_title and raw_title != self.last_displayed_title:
                print(f"[CiefpVibes] Infobar title changed: {raw_title[:50]}")
                self.last_displayed_title = raw_title

                if self.is_current_stream_online:
                    # Sačuvaj parsirane podatke za poster, ali za Infobar
                    # drugi red koristi originalni raw title sa streama.
                    artist, title = self.parseArtistTitle(raw_title)
                    if artist or title:
                        self.current_song_info["artist"] = artist
                        self.current_song_info["title"] = title
                        if "current_song" in self:
                            self["current_song"].setText(raw_title)
                        self.updateNowPlayingText()
                        if "current_song" in self:
                            self["current_song"].setText(raw_title)

                        self.poster_search_timer.stop()
                        self.poster_search_timer.start(8000, True)
                        self.showDefaultPoster()

            artist = ""
            title = ""

            if raw_title:
                if raw_title.startswith("ICY: "):
                    raw_title = raw_title[5:].strip()
                artist, title = self.parseArtistTitle(raw_title)

                if artist or title:
                    if artist != self.current_song_info["artist"] or title != self.current_song_info["title"]:
                        self.current_song_info["artist"] = artist
                        self.current_song_info["title"] = title
                        new_metadata = True

            elif artist_tag and artist_tag.strip():
                if artist_tag.strip() != self.current_song_info["artist"]:
                    self.current_song_info["artist"] = artist_tag.strip()
                    new_metadata = True

            elif title_tag and title_tag.strip():
                if " • " in title_tag:
                    parts = title_tag.split(" • ", 1)
                    if len(parts) > 1:
                        a, t = self.parseArtistTitle(parts[1])
                        if a or t:
                            if a != self.current_song_info["artist"] or t != self.current_song_info["title"]:
                                self.current_song_info["artist"] = a
                                self.current_song_info["title"] = t
                                new_metadata = True

            # Fallback iz playliste
            if not self.current_song_info["artist"] and self.current_song_info["title"]:
                if self.playlist and 0 <= self.currentIndex < len(self.playlist):
                    name = self.playlist[self.currentIndex][0]
                    fallback_artist, fallback_title = self.parseArtistTitle(name)
                    if fallback_artist:
                        self.current_song_info["artist"] = fallback_artist
                        if fallback_title:
                            self.current_song_info["title"] = fallback_title
                        new_metadata = True

            # ===== 2. OBRADA NOVIH METAPODATAKA =====
            if new_metadata:
                self.updateNowPlayingText()

                if self.is_current_stream_online:
                    self.poster_search_timer.stop()
                    self.poster_search_timer.start(8000, True)
                    self.showDefaultPoster()

                    if not hasattr(self, 'auto_title_update_timer') or not self.auto_title_update_timer.isActive():
                        self.auto_title_update_timer = eTimer()
                        self.auto_title_update_timer.callback.append(self.autoUpdateTitle)
                        self.auto_title_update_timer.start(5000, False)
                else:
                    self.updatePosterFromMetadata(force_update=True)

        # ===== 3. PROGRESS BAR UPDATE =====
        seek = service.seek()
        if not seek:
            return
        pos = seek.getPlayPosition()
        dur = seek.getLength()
        if pos[0] and dur[0]:
            self.current_position = pos[1]
            self.current_duration = dur[1]
            if self.current_duration > 0:
                percentage = int((self.current_position * 100) / self.current_duration)
                self["progress_real"].setValue(percentage)
                elapsed_sec = self.current_position // 1000
                emin, esec = divmod(elapsed_sec, 60)
                self["elapsed"].setText(f"{emin}:{esec:02d}")
                remaining_sec = (self.current_duration - self.current_position) // 1000
                mins, secs = divmod(remaining_sec, 60)
                self["remaining"].setText(f"-{mins}:{secs:02d}")

    def autoUpdateTitle(self):
        """Automatski ažurira naziv pesme za online radio"""
        if self.is_current_stream_online and self.stream_active:
            service = self.session.nav.getCurrentService()
            if service:
                info = service.info()
                if info:
                    raw_title = info.getInfoString(iServiceInformation.sTagTitle).strip()
                    if raw_title and raw_title != self.last_displayed_title:
                        print(f"[CiefpVibes] Auto-update detected new title: {raw_title[:50]}")
                        self.last_displayed_title = raw_title

                        artist, title = self.parseArtistTitle(raw_title)
                        if artist or title:
                            # Ažuriraj samo ako su se stvarno promenili
                            if (artist != self.current_song_info["artist"] or
                                    title != self.current_song_info["title"]):
                                self.current_song_info["artist"] = artist
                                self.current_song_info["title"] = title
                                self.updateNowPlayingText()
                                if "current_song" in self:
                                    self["current_song"].setText(raw_title)

                                # Resetuj poster kontrolu
                                self.poster_locked = False
                                self.poster_change_count = 0

                                # Pokreni odloženo traženje postera
                                self.poster_search_timer.stop()
                                self.poster_search_timer.start(5000, True)

                                print(f"[CiefpVibes] Auto-updated: {artist} - {title}")

        # Ponovi za 5 sekundi
        if self.is_current_stream_online:
            self.auto_title_update_timer.start(5000, False)

    def updateNowPlayingText(self):
        # Za online radio:
        # 1. red = naziv stanice iz playliste
        # 2. red = trenutni title/metapodatak sa streama
        if self.is_current_stream_online:
            self.last_title_change_time = time.time()

        if not self.playlist or self.currentIndex < 0:
            return

        name = self.playlist[self.currentIndex][0] if self.playlist else "Radio"

        # Prvi red ostaje čist naziv stanice iz playliste.
        self["nowplaying"].setText(f"▶ {name}")

        # Drugi red prikazuje trenutno očitan stream metadata.
        artist = self.current_song_info.get("artist", "")
        title = self.current_song_info.get("title", "")

        if artist and title:
            line2 = f"{artist} - {title}"
        elif title:
            line2 = title
        elif artist:
            line2 = artist
        else:
            line2 = ""

        if "current_song" in self:
            self["current_song"].setText(line2)

    def updatePosterFromMetadata(self, force_update=False):
        print(f"[CiefpVibes-DEBUG] updatePosterFromMetadata called, force_update={force_update}")
        print(f"[CiefpVibes-DEBUG] is_current_stream_online: {self.is_current_stream_online}")

        # === LOKALNI FAJLOVI: PRVO TRAŽI COVER U FOLDERU ===
        if not self.is_current_stream_online:
            # Dobavi putanju trenutno sviranog fajla
            ref = self.session.nav.getCurrentlyPlayingServiceReference()
            if ref:
                path = ref.getPath()
                if path:
                    print(f"[CiefpVibes-DEBUG] Local file path: {path}")

                    # Prvo pokušaj lokalni cover u folderu
                    local_cover = self.findLocalCover(path)
                    if local_cover and os.path.isfile(local_cover):
                        print(f"[CiefpVibes] Using LOCAL folder cover: {local_cover}")
                        # Otključaj za lokalne fajlove da bi mogao da prikaže
                        self.poster_locked = False
                        self.poster_change_count = 0
                        self.showPoster(local_cover)

                        # Zaključaj lokalni poster nakon uspešnog prikaza
                        self.poster_locked = True
                        return  # Prekini dalju obradu, već imamo lokalni cover
                    else:
                        print(f"[CiefpVibes] No local cover found, trying online...")

        # POSEBNA LOGIKA ZA ONLINE RADIO
        if self.is_current_stream_online:
            # Za online radio, uvek dozvoli promenu
            self.poster_locked = False
            self.max_poster_changes = 10  # Više pokušaja za online radio
            print(f"[CiefpVibes] Online radio mode - posters unlocked")

        # Otključaj ako je trenutni poster default (da dozvoli novi pokušaj)
        default_posters = ["poster1.png", "poster2.png", "poster3.png", "poster4.png", "poster5.png",
                           "poster6.png", "poster7.png", "poster8.png", "poster9.png", "poster10.png"]
        if self.current_poster_path and os.path.basename(self.current_poster_path) in default_posters:
            self.poster_locked = False
            self.poster_change_count = 0
            print(f"[CiefpVibes-DEBUG] Unlocked default poster for new attempt")

        # === FALLBACK: Ako nemamo artist, pokušaj da ekstraktuješ iz title-a ===
        if not self.current_song_info["artist"] and self.current_song_info["title"]:
            title = self.current_song_info["title"]
            print(f"[CiefpVibes-URGENT] No artist, but have title: '{title}'")
            # Pokušaj da izvučeš artist iz title-a ako je u formatu "Artist - Title"
            if " - " in title:
                parts = title.split(" - ", 1)
                if len(parts) == 2:
                    potential_artist = parts[0].strip()
                    potential_title = parts[1].strip()

                    # Proveri da li je "artist" stvarno artist (nije prazan, ima smisla)
                    if potential_artist and len(potential_artist) > 1:
                        print(f"[CiefpVibes-URGENT] Extracted artist from title: '{potential_artist}'")
                        self.current_song_info["artist"] = potential_artist
                        self.current_song_info["title"] = potential_title
                        # Ažuriraj i prikaz
                        self.updateNowPlayingText()

        # SAMO ZA LOKALNE FAJLOVE ZAKLJUČAVAJ
        if not self.is_current_stream_online and self.poster_locked and not force_update:
            print(f"[CiefpVibes-DEBUG] Local file poster locked, skipping")
            return

        artist = self.current_song_info["artist"]
        title = self.current_song_info["title"]

        print(f"[CiefpVibes-DEBUG] Artist: '{artist}', Title: '{title}'")

        if not artist and not title:
            # Nemoj automatski prikazivati default poster
            # Ako već imamo poster, ostavi ga
            if not self.current_poster_path:
                print(f"[CiefpVibes-DEBUG] No artist/title, showing default poster")
                self.showDefaultPoster()
            else:
                print(f"[CiefpVibes-DEBUG] No artist/title, but have existing poster")
                return

        # Za online stream-ove, uvek pokušaj da nađeš novi poster
        print(f"[CiefpVibes-DEBUG] Calling fetchAlbumCover...")
        cover = self.fetchAlbumCover(artist, title)
        print(f"[CiefpVibes-DEBUG] fetchAlbumCover returned: {cover}")

        if cover and os.path.isfile(cover):
            print(f"[CiefpVibes-DEBUG] Cover found, calling showPoster...")
            # Prikaži novi poster
            self.showPoster(cover)

            # NOVO: Zaključaj poster nakon što se potvrdi da je dobar
            # Dodaj timer koji će zaključati poster nakon 3 sekunde
            if self.is_current_stream_online:
                # Postavi timer za 3 sekunde
                self.lock_timer = eTimer()
                self.lock_timer.callback.append(self.lockCurrentPoster)
                self.lock_timer.start(3000, True)  # 3000ms = 3s
                print(f"[CiefpVibes-DEBUG] Setting lock timer for 3 seconds...")
        else:
            # Ako nije nađen poster:
            # - ako već prikazujemo NE-default (pravi) poster, NE diraj ga
            default_posters = [f"poster{i}.png" for i in range(1, 11)]

            if self.current_poster_path and os.path.basename(self.current_poster_path) not in default_posters:
                print("[CiefpVibes-DEBUG] Cover not found, keeping existing non-default poster")
                return

            # inače (ako nemamo ništa ili već je default) pokaži default
            self.showDefaultPoster()


    def delayedPosterSearch(self):
        """Traži poster 10 sekundi nakon promene pesme (za online radio)"""
        print(f"[CiefpVibes] Delayed poster search triggered")

        artist = self.current_song_info["artist"]
        title = self.current_song_info["title"]

        if artist or title:
            print(f"[CiefpVibes] Searching for: {artist} - {title}")

            # Resetuj kontrolu postera
            self.poster_locked = False
            self.poster_change_count = 0

            # Pokušaj da nađeš poster
            cover = self.fetchAlbumCover(artist, title)
            if cover and os.path.isfile(cover):
                self.showPoster(cover)
                print(f"[CiefpVibes] Delayed search SUCCESS: {os.path.basename(cover)}")
            else:
                print(f"[CiefpVibes] Delayed search failed")
        else:
            print(f"[CiefpVibes] No metadata for delayed search")

    # Nova metoda:
    def detectMetadataChange(self, raw_title):
        """Detektuje da li su se metapodaci promenili"""
        if not raw_title:
            return False

        # Dodaj u istoriju (zadržavamo poslednjih 5)
        self.metadata_history.append(raw_title)
        if len(self.metadata_history) > 5:
            self.metadata_history.pop(0)

        # Proveri da li se naslov promenio
        if len(self.metadata_history) >= 2:
            if self.metadata_history[-1] != self.metadata_history[-2]:
                self.metadata_change_counter += 1
                print(f"[CiefpVibes] Metadata change #{self.metadata_change_counter}")
                return True

        return False

    # Nova metoda:
    def forceRefreshMetadata(self):
        """Forsira osvežavanje metapodataka i naziva"""
        print(f"[CiefpVibes] Force refreshing metadata...")

        service = self.session.nav.getCurrentService()
        if not service:
            return

        info = service.info()
        if info:
            raw_title = info.getInfoString(iServiceInformation.sTagTitle).strip()

            if raw_title and raw_title != self.last_displayed_title:
                print(f"[CiefpVibes] Force refresh found new title: {raw_title[:50]}")
                self.last_displayed_title = raw_title

                # Parsiraj
                artist, title = self.parseArtistTitle(raw_title)
                if artist or title:
                    # Ažuriraj
                    self.current_song_info["artist"] = artist
                    self.current_song_info["title"] = title
                    self.updateNowPlayingText()

                    # Traži novi poster
                    self.poster_locked = False
                    self.poster_change_count = 0
                    self.updatePosterFromMetadata(force_update=True)

    def autoUpdateNowPlaying(self):
        """Automatski ažurira naziv pesme svakih 5 sekundi za online radio"""
        if self.is_current_stream_online and self.stream_active:
            # Proveri da li imamo novije metapodatke
            service = self.session.nav.getCurrentService()
            if service:
                info = service.info()
                if info:
                    raw_title = info.getInfoString(iServiceInformation.sTagTitle).strip()
                    if raw_title and raw_title != self.last_displayed_title:
                        print(f"[CiefpVibes] Auto-update: new title detected")
                        self.last_displayed_title = raw_title

                        # Parsiraj i ažuriraj
                        artist, title = self.parseArtistTitle(raw_title)
                        if artist or title:
                            self.current_song_info["artist"] = artist
                            self.current_song_info["title"] = title
                            self.updateNowPlayingText()

        # Ponovi za 5 sekundi
        self.auto_title_update_timer.start(5000, False)

    def downloadAndCacheCover(self, artwork_url, cache_name):
        """Skida artwork sa URL-a i kešuje ga u /tmp/ciefpvibes_cache"""
        if not artwork_url:
            return None

        try:
            # Normalizuj ime fajla za keš
            safe_name = "".join(c for c in cache_name if c.isalnum() or c in (" ", "_", "-")).rstrip()
            if not safe_name:
                safe_name = "cover"
            cache_path = os.path.join(CACHE_DIR, safe_name + ".jpg")

            # Ako već postoji u kešu, vrati putanju
            if os.path.exists(cache_path) and os.path.getsize(cache_path) > 1024:
                print(f"[CiefpVibes] Using existing cached cover: {cache_path}")
                return cache_path

            # Skini sliku
            print(f"[CiefpVibes] Downloading cover from: {artwork_url}")
            req = urllib.request.Request(artwork_url)
            req.add_header("User-Agent", f"{PLUGIN_NAME}/{PLUGIN_VERSION}")

            with urllib.request.urlopen(req, timeout=10) as response:
                with open(cache_path, "wb") as f:
                    f.write(response.read())

            file_size = os.path.getsize(cache_path)
            if file_size > 1024:
                print(f"[CiefpVibes] Cover saved: {cache_path} ({file_size} bytes)")
                return cache_path
            else:
                print(f"[CiefpVibes] Downloaded file too small ({file_size} bytes), deleting")
                os.remove(cache_path)
                return None

        except Exception as e:
            print(f"[CiefpVibes] Error downloading cover: {str(e)}")
            if os.path.exists(cache_path):
                try:
                    os.remove(cache_path)
                except:
                    pass
            return None

    def parse_id3v1(self, filepath):
        """Parsira ID3v1 tag iz MP3 fajla"""
        try:
            with open(filepath, 'rb') as f:
                f.seek(-128, 2)  # ID3v1 je poslednjih 128 bajtova
                tag_data = f.read(128)

                if len(tag_data) == 128 and tag_data[:3] == b'TAG':
                    title = tag_data[3:33].decode('iso-8859-1', errors='ignore').strip('\x00').strip()
                    artist = tag_data[33:63].decode('iso-8859-1', errors='ignore').strip('\x00').strip()
                    album = tag_data[63:93].decode('iso-8859-1', errors='ignore').strip('\x00').strip()

                    return {
                        "artist": artist,
                        "title": title,
                        "album": album,
                        "version": "ID3v1"
                    }
        except Exception as e:
            print(f"[CiefpVibes] ID3v1 parse error: {e}")

        return {"artist": "", "title": "", "album": "", "version": ""}

    def parse_id3v2_header(self, filepath):
        """Parsira ID3v2 header i traži tagove"""
        try:
            with open(filepath, 'rb') as f:
                header = f.read(10)

                if len(header) >= 10 and header[:3] == b'ID3':
                    # ID3v2 tag
                    major_version = header[3]
                    revision = header[4]
                    flags = header[5]
                    size = (header[6] << 21) | (header[7] << 14) | (header[8] << 7) | header[9]

                    print(f"[CiefpVibes] Found ID3v2.{major_version}.{revision}, size: {size}")

                    # Preskoči extended header ako postoji
                    if flags & 0x40:
                        ext_header_size_data = f.read(4)
                        if len(ext_header_size_data) == 4:
                            ext_header_size = (ext_header_size_data[0] << 21) | (ext_header_size_data[1] << 14) | (
                                        ext_header_size_data[2] << 7) | ext_header_size_data[3]
                            f.seek(ext_header_size, 1)

                    # Parsiraj frame-ove
                    artist = ""
                    title = ""
                    album = ""

                    while True:
                        frame_header = f.read(10)
                        if len(frame_header) < 10:
                            break

                        frame_id = frame_header[:4].decode('ascii', errors='ignore')
                        frame_size = (frame_header[4] << 24) | (frame_header[5] << 16) | (frame_header[6] << 8) | \
                                     frame_header[7]
                        frame_flags = frame_header[8:10]

                        if frame_size <= 0 or frame_size > 1024 * 1024:  # Ograniči veličinu
                            break

                        frame_data = f.read(frame_size)
                        if len(frame_data) != frame_size:
                            break

                        # TPE1 = Artist
                        if frame_id == 'TPE1':
                            encoding = frame_data[0]
                            if encoding == 0:  # ISO-8859-1
                                artist = frame_data[1:].decode('iso-8859-1', errors='ignore').strip('\x00')
                            elif encoding == 1 or encoding == 2:  # UTF-16 with BOM
                                try:
                                    artist = frame_data[3:].decode('utf-16', errors='ignore').strip('\x00')
                                except:
                                    artist = frame_data[1:].decode('utf-16-le', errors='ignore').strip('\x00')
                            elif encoding == 3:  # UTF-8
                                artist = frame_data[1:].decode('utf-8', errors='ignore').strip('\x00')

                        # TIT2 = Title
                        elif frame_id == 'TIT2':
                            encoding = frame_data[0]
                            if encoding == 0:
                                title = frame_data[1:].decode('iso-8859-1', errors='ignore').strip('\x00')
                            elif encoding == 1 or encoding == 2:
                                try:
                                    title = frame_data[3:].decode('utf-16', errors='ignore').strip('\x00')
                                except:
                                    title = frame_data[1:].decode('utf-16-le', errors='ignore').strip('\x00')
                            elif encoding == 3:
                                title = frame_data[1:].decode('utf-8', errors='ignore').strip('\x00')

                        # TALB = Album
                        elif frame_id == 'TALB':
                            encoding = frame_data[0]
                            if encoding == 0:
                                album = frame_data[1:].decode('iso-8859-1', errors='ignore').strip('\x00')
                            elif encoding == 1 or encoding == 2:
                                try:
                                    album = frame_data[3:].decode('utf-16', errors='ignore').strip('\x00')
                                except:
                                    album = frame_data[1:].decode('utf-16-le', errors='ignore').strip('\x00')
                            elif encoding == 3:
                                album = frame_data[1:].decode('utf-8', errors='ignore').strip('\x00')

                    if artist or title or album:
                        return {
                            "artist": artist.strip(),
                            "title": title.strip(),
                            "album": album.strip(),
                            "version": f"ID3v2.{major_version}"
                        }

        except Exception as e:
            print(f"[CiefpVibes] ID3v2 parse error: {e}")

        return {"artist": "", "title": "", "album": "", "version": ""}

    def read_id3_tags(self, filepath):
        """Glavna funkcija za čitanje ID3 tagova"""
        if not filepath or not os.path.isfile(filepath):
            return {"artist": "", "title": "", "album": ""}

        # Prvo pokušaj ID3v2
        tags = self.parse_id3v2_header(filepath)
        if tags["artist"] or tags["title"]:
            print(f"[CiefpVibes] Found ID3v2 tags: Artist='{tags['artist']}', Title='{tags['title']}'")
            return tags

        # Onda pokušaj ID3v1
        tags = self.parse_id3v1(filepath)
        if tags["artist"] or tags["title"]:
            print(f"[CiefpVibes] Found ID3v1 tags: Artist='{tags['artist']}', Title='{tags['title']}'")
            return tags

        print(f"[CiefpVibes] No ID3 tags found in: {os.path.basename(filepath)}")
        return {"artist": "", "title": "", "album": ""}

    def read_audio_tags(self, filepath):
        """Čita tagove iz audio fajla (MP3, FLAC, M4A)"""
        if not filepath or not os.path.isfile(filepath):
            return {"artist": "", "title": "", "album": ""}

        ext = os.path.splitext(filepath)[1].lower()

        # MP3
        if ext == '.mp3':
            return self.read_id3_tags(filepath)

        # FLAC (Vorbis comment)
        elif ext == '.flac':
            return self.read_flac_tags(filepath)

        # M4A/AAC (MP4)
        elif ext in ['.m4a', '.aac']:
            return self.read_mp4_tags(filepath)

        # OGG
        elif ext == '.ogg':
            return self.read_ogg_tags(filepath)

        return {"artist": "", "title": "", "album": ""}

    def read_flac_tags(self, filepath):
        """Parsira FLAC Vorbis komentare"""
        try:
            with open(filepath, 'rb') as f:
                # Proveri FLAC header
                header = f.read(4)
                if header != b'fLaC':
                    return {"artist": "", "title": "", "album": ""}

                artist = ""
                title = ""
                album = ""

                # Traži METADATA_BLOCK_VORBIS_COMMENT
                while True:
                    block_header = f.read(4)
                    if len(block_header) < 4:
                        break

                    is_last = (block_header[0] >> 7) & 1
                    block_type = block_header[0] & 0x7F
                    block_size = (block_header[1] << 16) | (block_header[2] << 8) | block_header[3]

                    if block_type == 4:  # VORBIS_COMMENT
                        # Preskoči vendor string length
                        vendor_len_data = f.read(4)
                        if len(vendor_len_data) == 4:
                            vendor_len = (vendor_len_data[0] | (vendor_len_data[1] << 8) |
                                          (vendor_len_data[2] << 16) | (vendor_len_data[3] << 24))
                            f.seek(vendor_len, 1)

                        # Pročitaj broj komentara
                        comment_count_data = f.read(4)
                        if len(comment_count_data) == 4:
                            comment_count = (comment_count_data[0] | (comment_count_data[1] << 8) |
                                             (comment_count_data[2] << 16) | (comment_count_data[3] << 24))

                            for _ in range(comment_count):
                                comment_len_data = f.read(4)
                                if len(comment_len_data) < 4:
                                    break
                                comment_len = (comment_len_data[0] | (comment_len_data[1] << 8) |
                                               (comment_count_data[2] << 16) | (comment_count_data[3] << 24))

                                comment_data = f.read(comment_len)
                                if len(comment_data) == comment_len:
                                    comment = comment_data.decode('utf-8', errors='ignore')
                                    if '=' in comment:
                                        key, value = comment.split('=', 1)
                                        key = key.upper()

                                        if key == 'ARTIST':
                                            artist = value
                                        elif key == 'TITLE':
                                            title = value
                                        elif key == 'ALBUM':
                                            album = value

                        return {
                            "artist": artist.strip(),
                            "title": title.strip(),
                            "album": album.strip()
                        }

                    elif is_last:
                        break
                    else:
                        f.seek(block_size, 1)

        except Exception as e:
            print(f"[CiefpVibes] FLAC parse error: {e}")

        return {"artist": "", "title": "", "album": ""}

    def read_mp4_tags(self, filepath):
        """Parsira MP4/M4A tagove"""
        try:
            with open(filepath, 'rb') as f:
                # Pročitaj atoms do "moov"
                while True:
                    atom_header = f.read(8)
                    if len(atom_header) < 8:
                        break

                    atom_size = (atom_header[0] << 24) | (atom_header[1] << 16) | (atom_header[2] << 8) | atom_header[3]
                    atom_type = atom_header[4:8].decode('ascii', errors='ignore')

                    if atom_type == 'moov':
                        moov_start = f.tell() - 8

                        while f.tell() < moov_start + atom_size:
                            sub_header = f.read(8)
                            if len(sub_header) < 8:
                                break

                            sub_size = (sub_header[0] << 24) | (sub_header[1] << 16) | (sub_header[2] << 8) | \
                                       sub_header[3]
                            sub_type = sub_header[4:8].decode('ascii', errors='ignore')

                            if sub_type == 'udta':  # User data
                                udta_start = f.tell() - 8

                                while f.tell() < udta_start + sub_size:
                                    meta_header = f.read(8)
                                    if len(meta_header) < 8:
                                        break

                                    meta_size = (meta_header[0] << 24) | (meta_header[1] << 16) | (
                                                meta_header[2] << 8) | meta_header[3]
                                    meta_type = meta_header[4:8].decode('ascii', errors='ignore')

                                    # Traži tagove (pojednostavljeno)
                                    if meta_type == '©ART':
                                        artist_data = f.read(meta_size - 8)
                                        artist = artist_data.decode('utf-8', errors='ignore').strip('\x00')
                                    elif meta_type == '©nam':
                                        title_data = f.read(meta_size - 8)
                                        title = title_data.decode('utf-8', errors='ignore').strip('\x00')
                                    elif meta_type == '©alb':
                                        album_data = f.read(meta_size - 8)
                                        album = album_data.decode('utf-8', errors='ignore').strip('\x00')
                                    else:
                                        f.seek(meta_size - 8, 1)

                                return {
                                    "artist": artist.strip() if 'artist' in locals() else "",
                                    "title": title.strip() if 'title' in locals() else "",
                                    "album": album.strip() if 'album' in locals() else ""
                                }
                            else:
                                f.seek(sub_size - 8, 1)
                    else:
                        if atom_size < 8:
                            break
                        f.seek(atom_size - 8, 1)

        except Exception as e:
            print(f"[CiefpVibes] MP4 parse error: {e}")

        return {"artist": "", "title": "", "album": ""}

    def read_ogg_tags(self, filepath):
        """Parsira OGG Vorbis komentare"""
        try:
            with open(filepath, 'rb') as f:
                # Proveri OGG header
                header = f.read(4)
                if header != b'OggS':
                    return {"artist": "", "title": "", "album": ""}

                artist = ""
                title = ""
                album = ""

                # Traži Vorbis comment packet
                while True:
                    # Čitaj page header
                    page_header = f.read(27)
                    if len(page_header) < 27:
                        break

                    # Proveri capture pattern
                    if page_header[0:4] != b'OggS':
                        break

                    # Dohvati type i granice
                    page_type = page_header[5]
                    segments = page_header[26]

                    # Čitaj segment table
                    segment_table = f.read(segments)
                    if len(segment_table) < segments:
                        break

                    # Izračunaj ukupnu veličinu paketa na ovoj stranici
                    total_packet_size = sum(segment_table)

                    # Čitaj podatke paketa
                    packet_data = f.read(total_packet_size)
                    if len(packet_data) < total_packet_size:
                        break

                    # Prvi packet u OGG fajlu je obično Vorbis header
                    # Tražimo comment packet (tip 3)
                    if len(packet_data) > 7 and packet_data[0:7] == b'\x03vorbis':
                        # Ovo je comment packet
                        # Preskoči vorbis string
                        pos = 7

                        # Vendor string length
                        vendor_len = int.from_bytes(packet_data[pos:pos + 4], 'little')
                        pos += 4 + vendor_len

                        # Broj komentara
                        comment_count = int.from_bytes(packet_data[pos:pos + 4], 'little')
                        pos += 4

                        # Parsiraj svaki komentar
                        for _ in range(comment_count):
                            if pos + 4 > len(packet_data):
                                break
                            comment_len = int.from_bytes(packet_data[pos:pos + 4], 'little')
                            pos += 4
                            if pos + comment_len > len(packet_data):
                                break
                            comment = packet_data[pos:pos + comment_len].decode('utf-8', errors='ignore')
                            pos += comment_len

                            if '=' in comment:
                                key, value = comment.split('=', 1)
                                key = key.upper()

                                if key == 'ARTIST':
                                    artist = value
                                elif key == 'TITLE':
                                    title = value
                                elif key == 'ALBUM':
                                    album = value

                        # Ako smo našli comment packet, izađi
                        if artist or title:
                            break

                    # Ako nije last page, nastavi
                    if page_type & 0x04:  # Last page
                        break

                return {
                    "artist": artist.strip(),
                    "title": title.strip(),
                    "album": album.strip()
                }

        except Exception as e:
            print(f"[CiefpVibes] OGG parse error: {e}")

        return {"artist": "", "title": "", "album": ""}

    def parseArtistTitle(self, text):
        if not text:
            return "", ""

        import re

        original_text = text
        text = text.strip()
        print(f"[CiefpVibes-DEBUG] parseArtistTitle input: '{text}'")

        # 1. Ukloni godinu na kraju
        text = re.sub(r'\s*\(\d{4}\)\s*$', '', text).strip()
        text = re.sub(r'\s*\[\w+\s*\d{4}\]\s*$', '', text).strip()  # [April 1988]

        # 2. Ukloni track number
        text = re.sub(r'^\d{1,4}\s*[\.\-\_\s]+\s*', '', text, flags=re.IGNORECASE).strip()

        print(f"[CiefpVibes-DEBUG] After cleaning track/year: '{text}'")

        # 3. Ukloni " • " prefiks
        if " • " in text:
            parts = text.split(" • ", 1)
            text = parts[1].strip() if len(parts) > 1 else parts[0].strip()

        # 4. STANDARDNI separatori
        separators = [" - ", " – ", " — ", " | ", " :: ", " › ", " / ", " ~ "]
        for sep in separators:
            if sep in text:
                parts = text.split(sep, 1)
                artist = parts[0].strip()
                title = parts[1].strip()

                # Očisti title
                title = re.sub(r'\s*[\[\(][^\]\)]*[\]\)]\s*$', '', title).strip()
                title = re.sub(r'\s*(Official|Video|Audio|Remix|Live|HD|Extended|Mix|Version).*?$', '', title,
                               flags=re.IGNORECASE).strip()

                if artist and title:
                    # Korekcija poznatih grešaka
                    artist = self._correctArtistName(artist)
                    print(f"[CiefpVibes-DEBUG] SUCCESS (standard '{sep}') → artist='{artist}', title='{title}'")
                    return artist, title

        # 5. DUPLI RAZMAK (2+ whitespace)
        if re.search(r'[ \t\xa0]{2,}', text):
            parts = re.split(r'[ \t\xa0]{2,}', text, maxsplit=1)

            if len(parts) == 2:
                artist = parts[0].strip()
                title = parts[1].strip()

                if artist and title and len(artist) > 1 and len(title) > 1:
                    # Očisti title
                    title = re.sub(r'\s*[\[\(][^\]\)]*[\]\)]\s*$', '', title).strip()
                    title = re.sub(r'\s*(Official|Video|Audio|Remix|Live|HD|Extended|Mix|Version).*?$', '', title,
                                   flags=re.IGNORECASE).strip()

                    # Korekcija poznatih grešaka
                    artist = self._correctArtistName(artist)

                    print(f"[CiefpVibes-DEBUG] SUCCESS (double space) → artist='{artist}', title='{title}'")
                    return artist, title

        # 6. Nema separatora → title only
        print(f"[CiefpVibes-DEBUG] No separator → title only: '{text}'")
        return "", text

    def _correctArtistName(self, artist):
        """Ispravlja poznate greške u imenima izvođača."""
        corrections = {
            "be gees": "Bee Gees",
            "bee gees": "Bee Gees",
            "beattles": "The Beatles",
            "beatles": "The Beatles",
            "rolling stones": "The Rolling Stones",
            "pink floyd": "Pink Floyd",
            "abba": "ABBA",
            "bananarama": "Bananarama",
            "billy ocean": "Billy Ocean",
            "bad boys blue": "Bad Boys Blue",
            "berlin": "Berlin",
            "tina turner": "Tina Turner",
            "phil collins": "Phil Collins",
            "bryan adams": "Bryan Adams",
            "george michael": "George Michael",
            "elton john": "Elton John",
            "michael jackson": "Michael Jackson",
            "madonna": "Madonna",
            "prince": "Prince",
            "queen": "Queen",
            "bon jovi": "Bon Jovi",
            "u2": "U2",
            "roxette": "Roxette",
            "ace of base": "Ace of Base",
            "eurythmics": "Eurythmics",
            "duran duran": "Duran Duran",
            "depeche mode": "Depeche Mode",
            "the police": "The Police",
            "dire straits": "Dire Straits",
            "fleetwood mac": "Fleetwood Mac",
            "eagles": "Eagles",
            "ccr": "Creedence Clearwater Revival",
        }

        artist_lower = artist.lower().strip()
        if artist_lower in corrections:
            corrected = corrections[artist_lower]
            if corrected != artist:
                print(f"[CiefpVibes] Artist corrected: '{artist}' → '{corrected}'")
            return corrected

        return artist

    def lockCurrentPoster(self):
        """Zaključaj trenutni poster (samo za lokalne fajlove)"""
        if self.current_poster_path and not self.poster_locked:
            # ZAKLJUČAJ SAMO LOKALNE FAJLOVE
            if not self.is_current_stream_online:
                # Proveri da li je poster "dobro" ime (da nije default)
                default_posters = [f"poster{i}.png" for i in range(1, 11)]
                current_basename = os.path.basename(self.current_poster_path)

                if current_basename not in default_posters:
                    print(f"[CiefpVibes] Locking local poster: {current_basename}")
                    self.poster_locked = True
                else:
                    print(f"[CiefpVibes] Not locking default poster for local file")
            else:
                # ONLINE RADIO - NIKAD NE ZAKLJUČAVAJ
                print(f"[CiefpVibes] Online radio - keeping poster unlocked")

    def updateVibeProgress(self):
        if not self.stream_active:
            return
            
        speed = 10  # Možete menjati ovo od 1 (sporo) do 10 (brzo)
        self.vibe_value += self.vibe_direction * speed
        
        if self.vibe_value >= 100:
            self.vibe_value = 100
            self.vibe_direction = -1
        elif self.vibe_value <= 0:
            self.vibe_value = 0
            self.vibe_direction = 1
            
        self["progress_vibe"].setValue(self.vibe_value)

    # === EXIT ===
    def exit(self):
        # Zaustavi sve aktivne timere
        for timer_name in [
            'progress_timer', 'vibe_timer', 'stream_check_timer',
            'epg_timer', 'signal_timer', 'time_update_timer',
            'update_timer', 'poster_search_timer', 'poster_setup_timer',
            'force_refresh_timer', 'lock_timer', 'auto_title_update_timer',
            'cache_retry_timer'
        ]:
            if hasattr(self, timer_name):
                try:
                    getattr(self, timer_name).stop()
                except:
                    pass

        self.session.nav.stopService()
        self.saveConfig()
        self.close()

    # === SETTINGS ===
    def openSettings(self):
        cache_size = self.getCacheSize()
        tmp_cache_size = self.get_tmp_cache_size()

        from Screens.ChoiceBox import ChoiceBox
        self.session.openWithCallback(
            self.settingsCategorySelected,
            ChoiceBox,
            title=f"🔧 Settings • Cache: ({cache_size}MB) • TMP: ({tmp_cache_size}MB)",
            list=[
                ("▶ Playback", "playback"),
                ("🌐 Network", "network"),
                ("🎨 Background", "background"),
                ("🖼️ Poster", "poster"),
                ("📊 Infobar", "infobar"),
                ("🧹 Clear Image Cache", "clear_cache"),
                ("🗑️ Clear TMP/FTP Cache", "clear_tmp_cache"),
                ("⚙️ TMP Cache Auto-Limit", "tmp_cache_limit"),
                ("💾 Save & Load", "save")
            ]
        )

    def settingsCategorySelected(self, choice):
        if not choice:
            return
        key = choice[1]
        if key == "playback":
            self.session.openWithCallback(
                self.playbackSettingChosen,
                ChoiceBox,
                title="▶ Playback",
                list=[
                    ("🔁 Repeat: Off", "repeat_off"),
                    ("🔁 Repeat: One", "repeat_one"),
                    ("🔁 Repeat: All", "repeat_all"),
                    ("🔀 Shuffle: Off", "shuffle_off"),
                    ("🔀 Shuffle: On", "shuffle_on"),
                ]
            )
        elif key == "network":
            self.session.openWithCallback(
                self.networkSettingChosen,
                ChoiceBox,
                title="🌐 Network",
                list=[
                    ("⏱ Timeout: 10s", "timeout_10"),
                    ("⏱ Timeout: 20s", "timeout_20"),
                    ("⏱ Timeout: 30s", "timeout_30"),
                    ("⏱ Timeout: 60s", "timeout_60"),
                    ("📥 Učitaj iz URL-a", "load_url"),
                ]
            )
        elif key == "background":
            self.session.openWithCallback(
                self.backgroundChosen,
                ChoiceBox,
                title="🎨 Background",
                list=[
                    ("Background 1", "bg1"),
                    ("Background 2", "bg2"),
                    ("Background 3", "bg3"),
                    ("Background 4", "bg4"),
                    ("Background 5", "bg5"),
                    ("Background 6", "bg6"),
                    ("Background 7", "bg7"),
                    ("Background 8", "bg8"),
                    ("Background 9", "bg9"),
                    ("Background 10", "bg10"),
                ]
            )
        elif key == "poster":
            self.session.openWithCallback(
                self.posterChosen,
                ChoiceBox,
                title="🖼️ Poster",
                list=[
                    ("Poster 1", "poster1"),
                    ("Poster 2", "poster2"),
                    ("Poster 3", "poster3"),
                    ("Poster 4", "poster4"),
                    ("Poster 5", "poster5"),
                    ("Poster 6", "poster6"),
                    ("Poster 7", "poster7"),
                    ("Poster 8", "poster8"),
                    ("Poster 9", "poster9"),
                    ("Poster 10", "poster10"),
                ]
            )
        elif key == "infobar":
            self.session.openWithCallback(
                self.infobarChosen,
                ChoiceBox,
                title="📊 Infobar",
                list=[
                    ("Infobar 1", "ib1"),
                    ("Infobar 2", "ib2"),
                    ("Infobar 3", "ib3"),
                    ("Infobar 4", "ib4"),
                    ("Infobar 5", "ib5"),
                    ("Infobar 6", "ib6"),
                    ("Infobar 7", "ib7"),
                    ("Infobar 8", "ib8"),
                    ("Infobar 9", "ib9"),
                    ("Infobar 10", "ib10"),
                ]
            )
        elif key == "clear_cache":
            cache_size = self.getCacheSize()
            self.session.openWithCallback(
                self.clearCacheConfirmed,
                MessageBox,
                f"🧹 Clear all cached files?\n\nCurrent cache size: {cache_size}MB",
                MessageBox.TYPE_YESNO
            )

        elif key == "clear_tmp_cache":
            self.confirmClearTmpCache()
        elif key == "tmp_cache_limit":
            self.changeTmpCacheLimit()
        elif key == "save":
            self.saveConfig()
            self.saveLastPlaylist()
            self.session.open(MessageBox, "💾 Configuration saved.", MessageBox.TYPE_INFO)

    def clearCacheConfirmed(self, result):
        if result:
            success, new_size = self.clearCache()
            if success:
                self.session.open(MessageBox, f"✅ Cache cleared!\n\nNew size: {new_size}MB", MessageBox.TYPE_INFO)
            else:
                self.session.open(MessageBox, "❌ Error clearing cache!", MessageBox.TYPE_ERROR)

    def confirmClearTmpCache(self):
        tmp_size = self.get_tmp_cache_size()
        self.session.openWithCallback(
            self.clearTmpCacheConfirmed,
            MessageBox,
            f"🗑️ Clear TMP/FTP cache?\n\nCurrent size: {tmp_size} MB\n\nThis will delete all downloaded FTP files.",
            MessageBox.TYPE_YESNO
        )
    def clearTmpCacheConfirmed(self, result):
        if result:
            success, count = self.clear_tmp_cache()
            if success:
                self.session.open(MessageBox, f"✅ TMP cache cleared!\n\n{count} files deleted.", MessageBox.TYPE_INFO, timeout=2)
                # Izbrisana linija sa self["status"] - umesto toga prikaži u nowplaying
                self["nowplaying"].setText(f"🗑️ TMP cache cleared • {count} files")
            else:
                self.session.open(MessageBox, "❌ Error clearing TMP cache!", MessageBox.TYPE_ERROR)

    def changeTmpCacheLimit(self):
        cache_options = [
            ("0", "Disabled"),
            ("100", "100 MB"),
            ("200", "200 MB"),
            ("500", "500 MB"),
            ("1000", "1 GB"),
            ("2000", "2 GB")
        ]

        self.session.openWithCallback(
            self.tmpCacheLimitChanged,
            ChoiceBox,
            title="Select TMP Cache Auto-Clear Limit",
            list=cache_options
        )

    def tmpCacheLimitChanged(self, choice):
        if choice:
            config.plugins.ciefpTmpCache.auto_clear.value = choice[0]
            config.plugins.ciefpTmpCache.save()
            self.session.open(MessageBox, f"TMP cache limit set to: {choice[0]} MB", MessageBox.TYPE_INFO, timeout=2)

    def playbackSettingChosen(self, choice):
        if not choice: return
        key = choice[1]
        if key == "repeat_off": self.repeat_mode = "off"
        elif key == "repeat_one": self.repeat_mode = "one"
        elif key == "repeat_all": self.repeat_mode = "all"
        elif key == "shuffle_off": self.shuffle_enabled = False
        elif key == "shuffle_on": self.shuffle_enabled = True

    def networkSettingChosen(self, choice):
        if not choice: return
        key = choice[1]
        if key.startswith("timeout_"):
            self.network_timeout = int(key.split("_")[1])
        elif key == "load_url":
            self.session.openWithCallback(self.urlEntered, VirtualKeyBoard, title="Enter .m3u URL", text="http://")

    def urlEntered(self, url):
        if url and (".m3u" in url.lower() or ".m3u8" in url.lower()):
            tmp_path = os.path.join(CACHE_DIR, "url_playlist.m3u")
            try:
                urllib.request.urlretrieve(url, tmp_path)
                self.fileBrowserClosed((tmp_path, "URL Playlist"))
            except Exception as e:
                self.session.open(MessageBox, f"❌ Error:\n{e}", MessageBox.TYPE_ERROR)

    def backgroundChosen(self, choice):
        if not choice: return
        bg_map = {
            "bg1": "background1.png",
            "bg2": "background2.png",
            "bg3": "background3.png",
            "bg4": "background4.png",
            "bg5": "background5.png",
            "bg6": "background6.png",
            "bg7": "background7.png",
            "bg8": "background8.png",
            "bg9": "background9.png",
            "bg10": "background10.png",
        }
        bg = bg_map.get(choice[1], "background1.png")
        bg_path = os.path.join(PLUGIN_DIR, "backgrounds", bg)
        if os.path.isfile(bg_path):
            self.current_bg = bg
            self.saveConfig()
            self.showDefaultPoster()
            self.session.open(CiefpVibesMain)
            self.close()
        else:
            self.session.open(MessageBox, f"❗ Missing:\n{bg_path}", MessageBox.TYPE_ERROR)

    def posterChosen(self, choice):
        if not choice: return
        poster_map = {
            "poster1": "poster1.png",
            "poster2": "poster2.png",
            "poster3": "poster3.png",
            "poster4": "poster4.png",
            "poster5": "poster5.png",
            "poster6": "poster6.png",
            "poster7": "poster7.png",
            "poster8": "poster8.png",
            "poster9": "poster9.png",
            "poster10": "poster10.png",
        }
        poster = poster_map.get(choice[1], "poster1.png")
        poster_path = os.path.join(PLUGIN_DIR, "posters", poster)
        if os.path.isfile(poster_path):
            self.current_poster = poster
            self.saveConfig()
            self.showDefaultPoster()
            self.session.open(CiefpVibesMain)
            self.close()
        else:
            self.session.open(MessageBox, f"❗ Missing:\n{poster_path}", MessageBox.TYPE_ERROR)

    def infobarChosen(self, choice):
        if not choice: return
        ib_map = {
            "ib1": "infobar1.png",
            "ib2": "infobar2.png",
            "ib3": "infobar3.png",
            "ib4": "infobar4.png",
            "ib5": "infobar5.png",
            "ib6": "infobar6.png",
            "ib7": "infobar7.png",
            "ib8": "infobar8.png",
            "ib9": "infobar9.png",
            "ib10": "infobar10.png"
        }
        ib = ib_map.get(choice[1], "infobar-fhd1.png")
        ib_path = os.path.join(PLUGIN_DIR, "infobars", ib)
        if os.path.isfile(ib_path):
            self.current_ib = ib
            self.saveConfig()
            self.session.open(CiefpVibesMain)
            self.close()
        else:
            self.session.open(MessageBox, f"❗ Nedostaje:\n{ib_path}", MessageBox.TYPE_ERROR)
    # ===  OpenDirectory ===
    def openOpenDirectory(self):
        """Otvara OpenDirectory browser"""
        try:
            # Koristi apsolutnu putanju
            import sys
            plugin_dir = "/usr/lib/enigma2/python/Plugins/Extensions/CiefpVibes"
            if plugin_dir not in sys.path:
                sys.path.insert(0, plugin_dir)
            from OpenDir import OpenDirectoryMain
            self.session.open(OpenDirectoryMain, self)
        except ImportError as e:
            print(f"[CiefpVibes] Import error: {e}")
            self.session.open(MessageBox, "OpenDirectory module not found!\nPlease install OpenDir.py",
                              MessageBox.TYPE_ERROR)
        except Exception as e:
            print(f"[CiefpVibes] OpenDir error: {e}")
            self.session.open(MessageBox, f"OpenDirectory error:\n{str(e)[:80]}", MessageBox.TYPE_ERROR)

    def openOpenDirDownloader(self):
        """Otvara OpenDirectory Downloader"""
        if not OPENDIR_DOWNLOADER_AVAILABLE:
            self.session.open(MessageBox,
                              "OpenDirectory Downloader module not found!\n"
                              "Please install opendirdownloader.py in plugin folder.",
                              MessageBox.TYPE_ERROR)
            return

        try:
            # Uvezi samo kada je potrebno da izbjegnemo circular import
            from .opendirdownloader import OpenDirDownloaderScreen
            self.session.open(OpenDirDownloaderScreen)
        except Exception as e:
            print(f"[CiefpVibes] Error opening OpenDirDownloader: {e}")
            self.session.open(MessageBox,
                              f"Error opening OpenDirectory Downloader:\n{str(e)[:100]}",
                              MessageBox.TYPE_ERROR)

    # === ONLINE FILES ===
    def openGitHubLists(self):
        opendir_label = "📥 OpenDirectory Downloader" if OPENDIR_DOWNLOADER_AVAILABLE else "📥 OpenDirectory (not available)"
        opendir_value = "OPENDIR_DOWNLOADER" if OPENDIR_DOWNLOADER_AVAILABLE else "OPENDIR_UNAVAILABLE"

        # Proveri DAB+ dostupnost
        dab_available = DAB_RADIO_AVAILABLE and is_dab_available()

        menu_items = [
            ("🎶 M3U ARTIST Playlists", "M3U ARTIST"),
            ("🎶 M3U MIX Playlists", "M3U MIX"),
            ("🎶 M3U EXYU Playlists", "M3U EXYU"),
            ("📺 .tv Bouquets", "TV"),
            ("📻 Radio Lists", "RADIO"),
        ]

        if dab_available:
            menu_items.append(("📶 DAB+ Online Bukets", "DAB_ONLINE"))

        menu_items.extend([
            ("🌐 OpenDirectory Browser", "OPENDIR"),
            (opendir_label, opendir_value),
        ])

        self.session.openWithCallback(
            self.githubCategorySelected,
            ChoiceBox,
            title="📥 Online Files",
            list=menu_items
        )

    def githubCategorySelected(self, choice):
        if not choice:
            return
        cat = choice[1]

        # Specijalne kategorije koje ne koriste fetchGitHubLists
        if cat == "OPENDIR_UNAVAILABLE":
            self.session.open(MessageBox, "OpenDirectory Downloader module not found!", MessageBox.TYPE_ERROR)
            return
        if cat == "DAB_ONLINE":
            self.openDABOnlineBukets()
            return
        if cat == "OPENDIR":
            self.openOpenDirectory()
            return
        if cat == "OPENDIR_DOWNLOADER":
            self.openOpenDirDownloader()
            return

        # Standardne GitHub liste
        url_map = {
            "M3U ARTIST": GITHUB_M3U_ARTIST_URL,
            "M3U MIX": GITHUB_M3U_MIX_URL,
            "M3U EXYU": GITHUB_M3U_EXYU_URL,
            "TV": GITHUB_TV_URL,
            "RADIO": GITHUB_RADIO_URL,
        }

        url = url_map.get(cat)
        if not url:
            return

        items = self.fetchGitHubLists(url, cat)
        if not items:
            self.session.open(MessageBox, f"No lists in {cat} category.", MessageBox.TYPE_INFO)
            return

        self.session.openWithCallback(
            self.githubListSelected,
            ChoiceBox,
            title=f"📥 Choose {cat} list",
            list=[(display, (dl_url, filename)) for display, dl_url, filename in items]
        )

    def fetchGitHubLists(self, url, category):
        try:
            req = urllib.request.Request(url)
            req.add_header("User-Agent", f"{PLUGIN_NAME}/{PLUGIN_VERSION}")
            with urllib.request.urlopen(req, timeout=10) as response:
                data = json.loads(response.read())
                items = []
                for item in data:
                    if item.get("type") == "file":
                        name = item.get("name", "")
                        dl_url = item.get("download_url")
                        if dl_url and name.lower().endswith((".m3u", ".m3u8", ".tv", ".radio")):
                            clean = name
                            if clean.startswith("userbouquet."):
                                clean = clean[12:]
                            clean = clean.replace("IPTV_OPD_", "").replace("IPTV ", "")
                            clean = clean.replace("_mp3", "").replace("_flac", "").replace("_m4a", "")
                            for date in [" 08.11.2025", "_08112025", "_03112025", "_29112025", "_0909_1"]:
                                clean = clean.replace(date, "")
                            clean = clean.replace("_", " ").replace(".", " ").strip()
                            clean = clean.replace(".tv", "").replace(".radio", "").replace(".m3u", "").replace(".m3u8", "")
                            words = []
                            for w in clean.split():
                                if w.upper() == "VA":
                                    words.append("VA")
                                else:
                                    words.append(w.capitalize())
                            display = " ".join(words)
                            items.append((display, dl_url, name))
                return sorted(items, key=lambda x: x[0].lower())
        except Exception as e:
            print(f"[CiefpVibes] GitHub error: {e}")
            return []

    def githubListSelected(self, choice):
        if not choice:
            return
        
        dl_url, filename = choice[1]
        display_name = choice[0]
        
        tmp_path = os.path.join(CACHE_DIR, filename)
        
        try:
            urllib.request.urlretrieve(dl_url, tmp_path)
            print(f"[CiefpVibes] Downloaded: {filename}")
            self.setSourceLabel(tmp_path, display_name)

            
            # Debug: pročitaj prvih nekoliko linija
            with open(tmp_path, "r", encoding="utf-8", errors="ignore") as f:
                first_lines = f.readlines()[:10]
                print(f"[CiefpVibes] First 10 lines:")
                for i, line in enumerate(first_lines):
                    print(f"  {i}: {line.strip()}")
            
            # Učitaj playlistu
            self.loadPlaylistFromFile(tmp_path, display_name)
            
        except Exception as e:
            print(f"[CiefpVibes] Error: {e}")
            self.session.open(MessageBox, 
                             f"❌ Error:\n{str(e)[:100]}", 
                             MessageBox.TYPE_ERROR)

    def showAbout(self):
        self.session.open(MessageBox, 
                         f"""{PLUGIN_NAME} v{PLUGIN_VERSION}
✅ Features:
• Direct MP3/FLAC/M4A playback
• Network shares (SMB/NFS)
• Online playlists
• Album covers
• 10 backgrounds/infobars/posters
• Repeat/Shuffle modes""",
                         MessageBox.TYPE_INFO)

# === FILE BROWSER ===
class CiefpFileBrowser(Screen):
    skin = '''
    <screen position="center,140" size="1600,800" title="..:: FILE BROWSER ::..">
        <widget name="filelist" position="10,10" size="1180,620" scrollbarMode="showOnDemand"/>
        <widget name="background" position="1200,0" size="400,800" pixmap="/usr/lib/enigma2/python/Plugins/Extensions/CiefpVibes/fileexplorer.png" zPosition="-1" alphatest="on" />
        <widget name="curr_dir" position="10,650" size="1180,40" font="Regular;30" halign="center"/>
        <widget name="key_red"   position="40,700" size="200,50" font="Regular;32" halign="center" backgroundColor="#300000" foregroundColor="#ff5555"/>
        <widget name="key_green" position="280,700" size="200,50" font="Regular;32" halign="center" backgroundColor="#003000" foregroundColor="#55ff55"/>
        <widget name="key_yellow" position="520,700" size="200,50" font="Regular;32" halign="center" backgroundColor="#303000" foregroundColor="#ffff55" text="🌐 Network"/>
        <widget name="key_blue"   position="760,700" size="200,50" font="Regular;32" halign="center" backgroundColor="#000030" foregroundColor="#5599ff" text="📁 Folder"/>
    </screen>
    '''
    
    def __init__(self, session, initial_dir="/tmp"):
        Screen.__init__(self, session)
        self["background"] = Pixmap()
        self["filelist"] = FileList(initial_dir, showDirectories=True, showFiles=True)
        self["curr_dir"] = Label(initial_dir)
        self["key_red"] = Label("Cancel")
        self["key_green"] = Label("Play")
        self["key_yellow"] = Label("🌐 Network")
        self["key_blue"] = Label("📁 Folder")
        
        self["actions"] = ActionMap(["OkCancelActions", "WizardActions", "DirectionActions", "ColorActions"], {
            "ok": self.ok,
            "cancel": self.cancel,
            "red": self.cancel,
            "green": self.ok,
            "yellow": self.network,
            "blue": self.selectFolder,
            "up": self.up,
            "down": self.down,
            "pageUp": self["filelist"].pageUp,
            "pageDown": self["filelist"].pageDown,
        }, -1)
        self.onLayoutFinish.append(self.updateDir)
    
    def selectFolder(self):
        """Učitaj sve audio fajlove u trenutnom folderu"""
        current_dir = self["filelist"].getCurrentDirectory()
        
        if not os.path.isdir(current_dir):
            self.session.open(MessageBox, "This is not a folder!", MessageBox.TYPE_WARNING)
            return
        
        folder_name = os.path.basename(current_dir.rstrip('/'))
        self.session.openWithCallback(
            lambda result: self.createFolderPlaylist(result, current_dir, folder_name),
            MessageBox,
            f"Create playlist from ALL audio files?\n\n"
            f"Folder: {folder_name}\n"
            f"Files will be sorted by name.",
            MessageBox.TYPE_YESNO
        )

    def createFolderPlaylist(self, result, folder_path, folder_name):
        if not result:
            return

        audio_files = []
        supported_extensions = (".mp3", ".flac", ".m4a", ".aac", ".wav", ".ogg")

        print(f"[CiefpVibes] Scanning folder: {folder_path}")

        try:
            # Kolekcija za hijerarhijsko sortiranje
            folder_structure = {}  # folder -> lista fajlova

            for root, dirs, files in os.walk(folder_path):
                dirs[:] = [d for d in dirs if not d.startswith('.')]

                current_files = []
                for file in files:
                    file_lower = file.lower()
                    if any(file_lower.endswith(ext) for ext in supported_extensions):
                        full_path = os.path.join(root, file)
                        current_files.append((file, full_path))

                if current_files:
                    # Sortiraj fajlove u folderu po imenu
                    current_files.sort(key=lambda x: x[0].lower())

                    # Dodaj u strukturu
                    rel_path = os.path.relpath(root, folder_path)
                    if rel_path == ".":
                        rel_path = ""  # root folder

                    folder_structure[rel_path] = [f[1] for f in current_files]

            # Sada kreiraj playlistu sa hijerarhijom
            import hashlib
            import time

            timestamp = int(time.time())
            folder_hash = hashlib.md5(folder_path.encode()).hexdigest()[:8]
            temp_dir = "/tmp/ciefpvibes_folders"
            os.makedirs(temp_dir, exist_ok=True)

            temp_path = os.path.join(temp_dir, f"folder_{folder_hash}_{timestamp}.m3u")

            with open(temp_path, "w", encoding="utf-8") as f:
                f.write("#EXTM3U\n")

                # Prvo root folder fajlovi
                if "" in folder_structure:
                    for audio_file in folder_structure[""]:
                        self.writeSongToM3U(f, audio_file, folder_path)

                # Onda ostali folderi sortirani po imenu
                sorted_folders = sorted([f for f in folder_structure.keys() if f != ""])

                for folder in sorted_folders:
                    # Dodaj separator za folder
                    folder_display = folder.replace("\\", "/")
                    if folder_display:
                        # Dodaj komentar za folder u M3U
                        f.write(f"# Folder: {folder_display}\n")

                    for audio_file in folder_structure[folder]:
                        self.writeSongToM3U(f, audio_file, folder_path)

            print(f"[CiefpVibes] Created hierarchical playlist")

            # Prebroji ukupno fajlova
            total_files = sum(len(files) for files in folder_structure.values())
            display_name = f"📁 {folder_name} ({total_files} songs)"
            self.close((temp_path, display_name))

        except Exception as e:
            print(f"[CiefpVibes] Error: {e}")
            self.session.open(MessageBox, f"Error:\n{str(e)[:100]}", MessageBox.TYPE_ERROR)

    def writeSongToM3U(self, file_handle, audio_file, base_folder):
        """Pomoćna funkcija za pisanje pesme u M3U"""
        filename = os.path.basename(audio_file)
        song_name = os.path.splitext(filename)[0]

        # Dodaj folder ime ako nije u root-u
        rel_path = os.path.relpath(os.path.dirname(audio_file), base_folder)
        if rel_path != ".":
            folder_name = os.path.basename(rel_path)
            song_name = f"[{folder_name}] {song_name}"

        song_name = song_name.replace("_", " ").replace("  ", " ")
        song_name = song_name.replace("-", " - ")
        song_name = song_name.replace(".", " ")

        file_handle.write(f"#EXTINF:-1,{song_name}\n")
        file_handle.write(f"{audio_file}\n")
    
    def createSingleM3U(self, audio_file):
        import hashlib
        import time
        
        try:
            timestamp = int(time.time())
            file_hash = hashlib.md5(audio_file.encode()).hexdigest()[:8]
            temp_dir = "/tmp/ciefpvibes_singles"
            os.makedirs(temp_dir, exist_ok=True)
            
            temp_path = os.path.join(temp_dir, f"single_{file_hash}_{timestamp}.m3u")
            
            filename = os.path.basename(audio_file)
            song_name = os.path.splitext(filename)[0]
            song_name = song_name.replace("_", " ").replace("-", " - ").strip()
            
            m3u_content = f"""#EXTM3U
#EXTINF:-1,{song_name}
{audio_file}
"""
            
            with open(temp_path, "w", encoding="utf-8") as f:
                f.write(m3u_content)
            
            return temp_path
            
        except Exception as e:
            print(f"[CiefpVibes] Error: {e}")
            return None
    
    def network(self):
        from Screens.ChoiceBox import ChoiceBox
        
        self.session.openWithCallback(
            self.networkActionSelected,
            ChoiceBox,
            title="🌐 Network Actions",
            list=[
                ("💻 Connect to Laptop", "laptop"),
                ("📡 Go to Network Folder", "network_folder"),
                ("🔌 Disconnect", "disconnect"),
                ("🏠 Back to Home", "home"),
            ]
        )
    
    def networkActionSelected(self, choice):
        if not choice:
            return
        
        if choice[1] == "laptop":
            self.close((None, "network"))
        elif choice[1] == "network_folder":
            if os.path.isdir("/media/network"):
                self["filelist"].changeDir("/media/network")
                self.updateDir()
        elif choice[1] == "disconnect":
            import subprocess
            try:
                subprocess.run(["umount", "-a", "-t", "cifs,nfs"], capture_output=True)
                self.session.open(MessageBox, "Network shares disconnected", MessageBox.TYPE_INFO)
            except:
                pass
        elif choice[1] == "home":
            self["filelist"].changeDir("/")
            self.updateDir()
    
    def updateDir(self):
        self["curr_dir"].setText(self["filelist"].getCurrentDirectory() or "/")
    
    def up(self):
        self["filelist"].up()
        self.updateDir()
    
    def down(self):
        self["filelist"].down()
        self.updateDir()
    
    def ok(self):
        if self["filelist"].canDescent():
            self["filelist"].descent()
            self.updateDir()
        else:
            selection = self["filelist"].getSelection()
            if selection and selection[0]:
                path = selection[0]
                fn = os.path.basename(path).lower()
                
                audio_ext = (".mp3", ".flac", ".m4a", ".aac", ".wav", ".ogg")
                playlist_ext = (".tv", ".radio", ".m3u", ".m3u8")
                
                if any(fn.endswith(ext) for ext in playlist_ext):
                    self.close((path, os.path.basename(path)))
                elif any(fn.endswith(ext) for ext in audio_ext):
                    temp_m3u = self.createSingleM3U(path)
                    if temp_m3u:
                        display_name = os.path.splitext(os.path.basename(path))[0]
                        self.close((temp_m3u, display_name))
                    else:
                        self.session.open(MessageBox, f"Cannot play:\n{path}", MessageBox.TYPE_ERROR)
                else:
                    self.session.open(MessageBox, 
                                     f"Select music file or playlist!\n\n"
                                     f"Supported:\n.mp3 .flac .m4a .aac\n.tv .radio .m3u", 
                                     MessageBox.TYPE_WARNING)
            else:
                self.session.open(MessageBox, "No file selected!", MessageBox.TYPE_WARNING)

    def cancel(self):
        self.close(None)

# === PLUGIN ENTRY ===
def main(session, **kwargs):
    session.open(CiefpVibesMain)
    
def Plugins(**kwargs):
    return [PluginDescriptor(
        name=f"{PLUGIN_NAME} v{PLUGIN_VERSION}",
        description=PLUGIN_DESC,
        where=PluginDescriptor.WHERE_PLUGINMENU,
        icon="plugin.png",
        fnc=main
    )]