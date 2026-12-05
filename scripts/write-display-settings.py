"""Write the display's look over USB, the way the Windows USB installer does (companion/Installer.cs).

Builds a fresh NVS settings partition holding plain `theme` and `accent` values in the "buddy"
namespace and flashes it with esptool. The firmware reads the look when no saved settings
(`display_cfg`) exist, which is the case after this: the whole partition is replaced, so any other
stored settings (Wi-Fi, saved display settings) are erased too. No pairing: over USB the display
takes the host's requests unsigned (docs/PROTOCOL.md).

Usage, in the ESP-IDF environment:
  python scripts/write-display-settings.py --port /dev/ttyACM0                  (studio look)
  python scripts/write-display-settings.py --theme crab --port /dev/ttyACM0
  python scripts/write-display-settings.py --output nvs.bin   (build the image only)
"""
from pathlib import Path
import argparse, csv, json, os, subprocess, sys, tempfile

# The NVS generator and esptool need ESP-IDF's own Python; restart under it when started any other
# way (such as from linux/.venv).
_IDF_ENV = os.environ.get('IDF_PYTHON_ENV_PATH')
if _IDF_ENV and (Path(_IDF_ENV) / 'bin/python').exists() and Path(sys.executable) != Path(_IDF_ENV) / 'bin/python':
    os.execv(Path(_IDF_ENV) / 'bin/python', [str(Path(_IDF_ENV) / 'bin/python'), __file__, *sys.argv[1:]])

ROOT = Path(__file__).resolve().parents[1]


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
    print(f'Display settings written: theme={args.theme}' + (f', accent={args.accent}' if args.accent else ''))


if __name__ == '__main__':
    main()
