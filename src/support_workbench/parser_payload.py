"""Container-only UTF-8 text extractor. No rendering, includes or URL fetching."""
import json
from pathlib import Path
import sys


def main():
    raw = Path('/input').read_bytes()
    try:
        if not 1 <= len(raw) <= 256_000:
            raise ValueError()
        body = raw.decode('utf-8-sig')
        if not body.strip() or any(ord(c) < 32 and c not in '\t\r\n' for c in body):
            raise ValueError()
        print(json.dumps({'body': body}, ensure_ascii=False))
    except (UnicodeError, ValueError):
        sys.exit(20)


if __name__ == '__main__':
    main()
