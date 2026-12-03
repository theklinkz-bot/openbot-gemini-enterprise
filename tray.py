"""Gemini Enterprise Gateway: Windows tray entry point."""
from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parent
sys.path.insert(0, str(ROOT / 'vendor'))
import ctypes
from ctypes import wintypes
import logging
from logging.handlers import RotatingFileHandler
import threading
import time
import webbrowser
import os
import shutil

import pystray
from PIL import Image, ImageDraw
from http.server import ThreadingHTTPServer

def startup_enabled():
    return startup_file().exists()


def startup_file():
    return Path(os.environ['APPDATA'])/'Microsoft/Windows/Start Menu/Programs/Startup/Gemini Enterprise Gateway.vbs'


def set_startup(enabled):
    if enabled:
        startup_file().parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(ROOT/'Gemini Enterprise Gateway.vbs',startup_file())
    else:
        startup_file().unlink(missing_ok=True)


def icon_image(ready=True):
    image = Image.new('RGBA', (64,64))
    draw = ImageDraw.Draw(image)
    draw.rounded_rectangle((3,3,61,61), radius=16, fill='#204a88')
    draw.polygon([(32,10),(38,26),(54,32),(38,38),(32,54),(26,38),(10,32),(26,26)], fill='#ffffff')
    draw.ellipse((45,45,63,63), fill=('#54d29a' if ready else '#f6bd58'), outline='#173456', width=2)
    return image


def main():
    log_dir = ROOT / 'data'
    log_dir.mkdir(exist_ok=True)
    logging.basicConfig(level=logging.WARNING, handlers=[RotatingFileHandler(log_dir/'tray.log',maxBytes=100_000,backupCount=1,encoding='utf-8')])
    kernel = ctypes.WinDLL('kernel32', use_last_error=True)
    kernel.CreateMutexW.argtypes = [ctypes.c_void_p, wintypes.BOOL, wintypes.LPCWSTR]
    kernel.CreateMutexW.restype = wintypes.HANDLE
    mutex = kernel.CreateMutexW(None, False, 'Local\\GeminiEnterpriseGateway18789')
    if not mutex:
        raise ctypes.WinError(ctypes.get_last_error())
    if ctypes.get_last_error() == 183:
        kernel.CloseHandle.argtypes = [wintypes.HANDLE]
        kernel.CloseHandle(mutex)
        return
    import gateway as g
    try:
        server = ThreadingHTTPServer(('127.0.0.1', g.PORT), g.Handler)
    except OSError:
        ctypes.windll.user32.MessageBoxW(None, 'Gateway port is already in use. Close the previous Gateway before starting the tray app.', 'Gemini Enterprise Gateway', 0x30)
        return
    setup_url = 'http://127.0.0.1:%d/setup/%s' % (g.PORT, g.SETUP)
    (ROOT/'setup-url.txt').write_text(setup_url,encoding='utf-8')
    (log_dir/'tray.pid').write_text(str(__import__('os').getpid()),encoding='ascii')
    stop = threading.Event()
    labels = {'ready':'พร้อมใช้งาน', 'needs_setup':'รอเชื่อมต่อเซสชัน', 'needs_login':'กรุณาล็อกอินใหม่', 'error':'เชื่อมต่อไม่ได้'}
    def open_settings(icon=None, item=None):
        webbrowser.open(setup_url)
    def toggle_startup(icon, item):
        set_startup(not startup_enabled())
        icon.update_menu()
    def exit_app(icon, item):
        stop.set()
        server.shutdown()
        server.server_close()
        icon.stop()
    menu = pystray.Menu(
        pystray.MenuItem(lambda item:'Status: '+labels.get(g.STATUS['state'],'รอตรวจสอบ'),None,enabled=False),
        pystray.MenuItem('Open setup',open_settings,default=True),
        pystray.MenuItem('Start with Windows',toggle_startup,checked=lambda item:startup_enabled()),
        pystray.Menu.SEPARATOR,
        pystray.MenuItem('Exit Gateway',exit_app))
    icon = pystray.Icon('GeminiEnterpriseGateway',icon_image(bool(g.STATE)),'Gemini Enterprise Gateway',menu)
    def monitor():
        # Check the saved session once at start. Do not send a chat or consume model usage.
        if g.STATE.get('refresh'):
            try:
                g.renew(g.STATE['refresh'],g.STATE['chat']['headers']['authorization'])
                g.STATUS['state']='ready'
            except Exception:
                g.STATUS['state']='needs_login'
        previous = None
        while not stop.is_set():
            state = g.STATUS['state']
            if previous != state:
                icon.title = 'Gemini Enterprise - '+labels.get(state,state)
                icon.icon = icon_image(state=='ready')
                icon.update_menu()
                if state=='needs_login':
                    try:
                        icon.notify('กรุณาเชื่อมเซสชันใหม่จากเมนูเปิดหน้าตั้งค่า','Gemini Enterprise Gateway')
                    except Exception:
                        pass
                previous = state
            stop.wait(3)
    threading.Thread(target=server.serve_forever,daemon=True).start()
    threading.Thread(target=monitor,daemon=True).start()
    try:
        icon.run()
    finally:
        stop.set()
        kernel.CloseHandle.argtypes=[wintypes.HANDLE]
        kernel.CloseHandle(mutex)
        (log_dir/'tray.pid').unlink(missing_ok=True)


if __name__=='__main__':
    try:
        main()
    except Exception:
        # Log exception type only: configuration errors must not leak credentials.
        logging.exception('Tray startup failed')
        ctypes.windll.user32.MessageBoxW(None,'Gateway could not start. Please check data/tray.log.','Gemini Enterprise Gateway',0x10)
