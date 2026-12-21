"""Pin a Chinese font for browser QA only; no system font installation."""
import hashlib
import json
from pathlib import Path
from urllib.request import urlopen
from xml.sax.saxutils import escape

ROOT = Path(__file__).resolve().parents[1]
REVISION = 'f8d157532fbfaeda587e826d4cd5b21a49186f7c'
directory = ROOT / 'runtime/browser-fonts'
directory.mkdir(parents=True, exist_ok=True)
records = []
for upstream, filename in [('Sans/OTF/SimplifiedChinese/NotoSansCJKsc-Regular.otf', 'NotoSansCJKsc-Regular.otf'), ('Sans/LICENSE', 'LICENSE')]:
    url = f'https://raw.githubusercontent.com/notofonts/noto-cjk/{REVISION}/{upstream}'
    path = directory / filename
    if not path.exists():
        with urlopen(url, timeout=60) as response:
            data = response.read(20_000_000)
        path.write_bytes(data)
    records.append({'url':url, 'path':str(path.relative_to(ROOT)), 'bytes':path.stat().st_size,
                    'sha256':hashlib.sha256(path.read_bytes()).hexdigest()})
config = f'''<?xml version="1.0"?>
<!DOCTYPE fontconfig SYSTEM "urn:fontconfig:fonts.dtd">
<fontconfig>
  <cachedir>{escape(str(directory / 'cache'))}</cachedir>
  <dir>{escape(str(directory))}</dir>
  <include>/etc/fonts/fonts.conf</include>
</fontconfig>
'''
(directory / 'fonts.conf').write_text(config)
manifest = ROOT / 'evidence/browser-font-manifest.json'
if manifest.exists():
    if json.loads(manifest.read_text())['files'] != records:
        raise RuntimeError('Font provenance differs from the recorded manifest')
else:
    manifest.write_text(json.dumps({'revision':REVISION, 'purpose':'Local browser QA only', 'files':records}, indent=2) + '\n')
print('Prepared isolated Chinese browser font and retained upstream license.')
