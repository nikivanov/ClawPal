"""Build one exact board, or the complete release matrix, inside ESP-IDF 5.5.2."""
from pathlib import Path
import argparse,json,os,subprocess,sys,time
# idf.py and the generators need ESP-IDF's own Python, by the path the build was configured with (idf.py
# refuses its python3 for python): restart under it when started any other way, e.g. from linux/.venv.
idf_env=os.environ.get('IDF_PYTHON_ENV_PATH');idf_python=Path(idf_env or '/')/'bin/python'
if idf_env and idf_python.exists() and Path(sys.executable)!=idf_python:os.execv(idf_python,[str(idf_python),__file__,*sys.argv[1:]])
root=Path(__file__).resolve().parents[1]
catalog=json.loads((root/'boards/catalog.json').read_text(encoding='utf-8'))
p=argparse.ArgumentParser();g=p.add_mutually_exclusive_group();g.add_argument('--board',default=catalog['Default']);g.add_argument('--all',action='store_true')
# --unsigned: a USB-only development build (firmware/unsigned.defaults). It starts without a
# signature, accepts any Wi-Fi update, builds in its own folder and is never packaged.
p.add_argument('--unsigned',action='store_true',help='USB-only build without signed updates; not packaged');p.add_argument('--flash',metavar='PORT',help='flash the built board over USB, e.g. /dev/ttyACM0')
p.add_argument('--waveshare-4.3',dest='waveshare_43',action='store_true',help='Waveshare 4.3 without the B (4.3B profile): keep its USB port')
p.add_argument('--demo-feed',action='store_true',help='no Wi-Fi: made-up PC data drives the display (needs --unsigned)')
# --usb-link: the PC reaches the display through its USB port (firmware/usb-link.defaults moves the console to
# UART0). Unsigned, in its own folder so the console settings start from a fresh sdkconfig.
p.add_argument('--usb-link',action='store_true',help='PC link over the USB port instead of Wi-Fi; implies --unsigned');args=p.parse_args()
if args.usb_link:args.unsigned=True
# Release tags are signed in GitHub Actions (scripts/sign-firmware.py --payload). Local builds
# sign only when CLAWPAL_SIGNING_KEY is set. Displays refuse to start unsigned firmware (it checks
# Wi-Fi updates against its own signature), so unsigned builds are for the simulator and size checks.
sign=bool(os.environ.get('CLAWPAL_SIGNING_KEY'))
if args.unsigned and (sign or args.all):p.error('--unsigned builds one board for USB only; unset CLAWPAL_SIGNING_KEY and drop --all')
if args.flash and args.all:p.error('--flash needs one --board')
if args.demo_feed and args.usb_link:p.error('--demo-feed and --usb-link are different ways to feed the display; pick one')
if args.demo_feed and not args.unsigned:p.error('--demo-feed needs --unsigned: a demo build is never packaged')
if args.waveshare_43 and (args.all or args.board!='waveshare-esp32-s3-touch-lcd-4.3b' or not args.unsigned):p.error('--waveshare-4.3 is for an --unsigned build of --board waveshare-esp32-s3-touch-lcd-4.3b')
if args.flash and not (sign or args.unsigned):p.error('a display cannot start this build unsigned; set CLAWPAL_SIGNING_KEY or use --unsigned')
ids=[b['Id'] for b in catalog['Boards']];selected=ids if args.all else [args.board]
if any(b not in ids for b in selected):p.error('Unknown exact board ID')
idf=Path(os.environ['IDF_PATH'])/'tools/idf.py';os.environ['IDF_COMPONENT_MANAGER']='0'
subprocess.run([sys.executable,str(root/'scripts/generate-boards.py'),'--check'],check=True)
subprocess.run([sys.executable,str(root/'scripts/generate_languages.py'),'--check'],check=True)
subprocess.run([sys.executable,str(root/'scripts/generate_themes.py'),'--check'],check=True)
subprocess.run([sys.executable,str(root/'scripts/generate_shortcuts.py'),'--check'],check=True)
for board in selected:
 build=root/'firmware'/('build-'+board+('-usb' if args.usb_link else '-unsigned' if args.unsigned else ''))
 idf_args=[sys.executable,str(idf),'-C',str(root/'firmware'),'-B',str(build),'-DCLAWPAL_BOARD='+board,'-DSDKCONFIG='+str(build/'sdkconfig'),'-DCLAWPAL_UNSIGNED='+('ON' if args.unsigned else 'OFF'),'-DCLAWPAL_WAVESHARE_43='+('ON' if args.waveshare_43 else 'OFF'),'-DCLAWPAL_DEMO_FEED='+('ON' if args.demo_feed else 'OFF'),'-DCLAWPAL_USB_LINK='+('ON' if args.usb_link else 'OFF')]
 if args.demo_feed:idf_args.append(f'-DCLAWPAL_DEMO_EPOCH={int(time.time())}')
 subprocess.run([*idf_args,'build'],check=True)
 if args.unsigned:
  print(f'Unsigned USB-only build in {build.relative_to(root)}; not packaged.',flush=True)
  if args.flash:subprocess.run([*idf_args,'-p',args.flash,'flash'],check=True)
  continue
 if sign:subprocess.run([sys.executable,str(root/'scripts/sign-firmware.py'),str(build/'clawpal.bin')],check=True)
 else:print('Unsigned build: a display cannot start it, even over USB. Set CLAWPAL_SIGNING_KEY to sign it, or use --unsigned for a USB-only build.')
 subprocess.run([sys.executable,str(root/'scripts/package-firmware.py'),'--board',board,'--build',str(build)],check=True)
 if args.flash:subprocess.run([*idf_args,'-p',args.flash,'flash'],check=True)
# Every packaged board's room left in its OTA slot, together; fails under 256 KB.
if args.all:subprocess.run([sys.executable,str(root/'scripts/check-image-space.py')],check=True)
subprocess.run([sys.executable,str(root/'scripts/collect-sdk-licenses.py')],check=True)
