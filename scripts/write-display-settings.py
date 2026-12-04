"""Write the display's look and pairing token over USB, the way the Windows USB installer does
(companion/Installer.cs).

Builds a fresh NVS settings partition holding plain `theme`, `accent` and `token` values in the
"buddy" namespace and flashes it with esptool. The firmware reads the look when no saved settings
(`display_cfg`) exist, which is the case after this: the whole partition is replaced, so any other
stored settings (Wi-Fi, saved display settings) are erased too. The token pairs the display with the
Linux host process (linux/clawpal_linux), which reads it from the same config file: it is made on the
first run and reused after, so rewriting the look keeps the pairing.

Usage, in the ESP-IDF environment:
  python scripts/write-display-settings.py --port /dev/ttyACM0                  (studio look)
  python scripts/write-display-settings.py --theme crab --port /dev/ttyACM0
  python scripts/write-display-settings.py --output nvs.bin   (build the image only)
"""
from pathlib import Path
import argparse, csv, json, os, secrets, subprocess, sys, tempfile

# The NVS generator and esptool need ESP-IDF's own Python; restart under it when another venv
# (such as linux/.venv) is active in this terminal.
_IDF_ENV = os.environ.get('IDF_PYTHON_ENV_PATH')
if _IDF_ENV and (Path(_IDF_ENV) / 'bin/python').exists() and Path(sys.prefix).resolve() != Path(_IDF_ENV).resolve():
    os.execv(Path(_IDF_ENV) / 'bin/python', [str(Path(_IDF_ENV) / 'bin/python'), __file__, *sys.argv[1:]])

ROOT = Path(__file__).resolve().parents[1]
# Shared with linux/clawpal_linux/config.py.
DEFAULT_CONFIG = Path(os.environ.get('XDG_CONFIG_HOME') or Path.home() / '.config') / 'clawpal' / 'linux.json'


def pairing_token(config_path: Path) -> str:
    """The host's pairing token, made (64 lowercase hex, like the installer's) and saved on first use."""
    config = json.loads(config_path.read_text(encoding='utf-8')) if config_path.exists() else {}
    token = config.get('token', '')
    if len(token) != 64 or any(c not in '0123456789abcdef' for c in token):
        token = config['token'] = secrets.token_hex(32)
        config_path.parent.mkdir(parents=True, exist_ok=True)
        config_path.write_text(json.dumps(config, indent=2) + '\n', encoding='utf-8')
        config_path.chmod(0o600)
        print(f'New pairing token saved in {config_path}')
    return token


def nvs_partition():
    """Offset and size of the NVS partition; every partition table keeps it in the same place."""
    found = set()
    for table in sorted((ROOT / 'firmware').glob('partitions*.csv')):
        for row in csv.reader(line for line in table.read_text(encoding='utf-8').splitlines() if line.strip() and not line.startswith('#')):
            cells = [cell.strip() for cell in row]
            if cells[0] == 'nvs':
                found.add((cells[3], cells[4]))
    if len(found) != 1:
        sys.exit(f'Expected one NVS partition placement across firmware/partitions*.csv, found {sorted(found)}')
    return found.pop()


def main():
    looks = json.loads((ROOT / 'themes/themes.json').read_text(encoding='utf-8'))
    themes = {theme['id']: theme for theme in looks['themes']}
    accents = [accent['id'] for accent in looks['accents']]
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument('--theme', default='studio', choices=list(themes))
    parser.add_argument('--accent', choices=accents, help='used by looks with accents (see themes/themes.json)')
    parser.add_argument('--config', type=Path, default=DEFAULT_CONFIG, help=f'host config holding the pairing token (default {DEFAULT_CONFIG})')
    target = parser.add_mutually_exclusive_group(required=True)
    target.add_argument('--port', help='flash over USB, e.g. /dev/ttyACM0')
    target.add_argument('--output', type=Path, help='only write the NVS image to this file')
    args = parser.parse_args()
    if args.accent and not themes[args.theme]['flags'].get('accents'):
        print(f'Note: the {args.theme} look ignores accents; saving {args.accent} anyway for a later look.')

    idf = os.environ.get('IDF_PATH')
    generator = Path(idf or '') / 'components/nvs_flash/nvs_partition_generator/nvs_partition_gen.py'
    if not generator.exists():
        sys.exit('ESP-IDF not found: run this in the ESP-IDF environment (. /opt/esp/idf/export.sh)')
    offset, size = nvs_partition()
    with tempfile.TemporaryDirectory() as folder:
        values = Path(folder) / 'settings.csv'
        rows = [['key', 'type', 'encoding', 'value'], ['buddy', 'namespace', '', ''], ['theme', 'data', 'string', args.theme]]
        if args.accent:
            rows.append(['accent', 'data', 'string', args.accent])
        rows.append(['token', 'data', 'string', pairing_token(args.config)])
        with values.open('w', newline='', encoding='utf-8') as out:
            csv.writer(out).writerows(rows)
        image = args.output or Path(folder) / 'nvs.bin'
        subprocess.run([sys.executable, str(generator), 'generate', str(values), str(image), size], check=True,
                       stdout=subprocess.DEVNULL)
        if args.output:
            print(f'Wrote {image} for the NVS partition at {offset}')
            return
        # default_reset puts the display into download mode over its USB port; hard_reset restarts it.
        subprocess.run([sys.executable, '-m', 'esptool', '--chip', 'esp32s3', '--port', args.port,
                        '--before', 'default_reset', '--after', 'hard_reset', 'write_flash', offset, str(image)], check=True)
    print(f'Display settings written: theme={args.theme}' + (f', accent={args.accent}' if args.accent else '') + ', paired with this PC')


if __name__ == '__main__':
    main()
