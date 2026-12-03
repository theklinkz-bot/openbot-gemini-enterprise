"""Interactive Windows setup. No account credentials are requested here."""
from pathlib import Path
import os
import subprocess
import sys

ROOT = Path(__file__).resolve().parent


def launcher_command():
    executable = Path(sys.executable).with_name('pythonw.exe')
    if not executable.exists():
        raise RuntimeError('pythonw.exe was not found next to Python. Install standard Windows Python first.')
    return f'"{executable}" "{ROOT / "tray.py"}"'


def main():
    if os.name != 'nt' or sys.version_info < (3, 10):
        raise SystemExit('Windows and Python 3.10+ are required.')
    print('Gemini Enterprise Gateway for OpenBot (community text adapter)')
    print('Packages will be downloaded from PyPI into this folder. No administrator access is needed.')
    if input('Continue with setup? [y/N]: ').strip().lower() != 'y':
        return
    remember = input('Save your session and bridge key encrypted for this Windows account? [y/N]: ').strip().lower() == 'y'
    auto = False
    if remember:
        auto = input('Start hidden in the tray at Windows sign-in? [y/N]: ').strip().lower() == 'y'
    subprocess.check_call([sys.executable, '-m', 'pip', 'install', '--target', str(ROOT/'vendor'), '-r', str(ROOT/'requirements.txt')])
    command = launcher_command()
    (ROOT/'Gemini Enterprise Gateway.vbs').write_text('CreateObject("WScript.Shell").Run "'+command.replace('"','""')+'", 0, False\r\n', encoding='utf-16')
    if remember:
        (ROOT/'remember-session.enabled').touch()
    else:
        (ROOT/'remember-session.enabled').unlink(missing_ok=True)
    sys.path.insert(0,str(ROOT))
    import tray
    tray.set_startup(auto)
    print('Setup complete. Keep this folder in place. Double-click start.cmd.')
    print('Open the tray menu > Open setup. Connect your own Gemini Enterprise session there.')


if __name__ == '__main__':
    main()
