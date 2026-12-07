"""Build the display firmware inside ESP-IDF 5.5.2, and optionally flash it over USB.

    python scripts/build-firmware.py                          build into firmware/build
    python scripts/build-firmware.py --flash /dev/ttyACM0     and flash it (stop the host first)

Either of the board's ports flashes: its USB port (the PC link) or its UART port (the log).
"""
from pathlib import Path
import argparse, os, subprocess, sys

# idf.py and the generators need ESP-IDF's own Python, by the path the build was configured with (idf.py
# refuses its python3 for python): restart under it when started any other way, e.g. from linux/.venv.
idf_env = os.environ.get('IDF_PYTHON_ENV_PATH')
idf_python = Path(idf_env or '/') / 'bin/python'
if idf_env and idf_python.exists() and Path(sys.executable) != idf_python:
    os.execv(idf_python, [str(idf_python), __file__, *sys.argv[1:]])

root = Path(__file__).resolve().parents[1]
parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
parser.add_argument('--flash', metavar='PORT', help='flash the build over USB, e.g. /dev/ttyACM0')
args = parser.parse_args()
if 'IDF_PATH' not in os.environ:
    sys.exit('ESP-IDF not found: run this in the ESP-IDF environment (. /opt/esp/idf/export.sh)')

for generator in ('generate_languages.py', 'generate_themes.py', 'generate_shortcuts.py'):
    subprocess.run([sys.executable, str(root / 'scripts' / generator), '--check'], check=True)
os.environ['IDF_COMPONENT_MANAGER'] = '0'
idf = [sys.executable, str(Path(os.environ['IDF_PATH']) / 'tools/idf.py'), '-C', str(root / 'firmware'),
       '-B', str(root / 'firmware/build')]
subprocess.run([*idf, 'build'], check=True)
if args.flash:
    subprocess.run([*idf, '-p', args.flash, 'flash'], check=True)
