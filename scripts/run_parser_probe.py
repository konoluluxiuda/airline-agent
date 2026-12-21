#!/usr/bin/env python3
"""Real bounded containers, independent SQLite state, no model or HTTP calls."""
import argparse
import hashlib
import json
import os
from pathlib import Path
import subprocess
import sys

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'src'))
from support_workbench import parsing


def main():
    cli = argparse.ArgumentParser()
    cli.add_argument('output')
    args = cli.parse_args()
    output = Path(args.output).resolve()
    if not output.is_relative_to(ROOT / 'evidence'):
        raise SystemExit('project_evidence_directory_required')
    output.mkdir(mode=0o700, parents=True, exist_ok=False)
    report = {'image': parsing.IMAGE, 'real_model_calls': 0, 'new_ports': [], 'exit_code': None}
    try:
        # No inherited API keys, provider configuration or Python startup hooks.
        env = {'PATH': '/usr/bin:/bin', 'LANG': 'C.UTF-8', 'PYTHONPATH': str(ROOT / 'src'),
               'SUPPORT_PARSER_EVIDENCE': str(output)}
        with (output / 'tests.log').open('w') as log:
            result = subprocess.run([sys.executable, '-m', 'unittest', 'discover', '-s',
                'integration/parser_probe', '-v'], cwd=ROOT, env=env, stdout=log,
                stderr=subprocess.STDOUT, timeout=180)
        report['exit_code'] = result.returncode
    finally:
        report['remaining_containers'] = parsing._docker('ps', '-a', '--filter',
            'label=' + parsing.LABEL, '--format', '{{.Names}}').splitlines()
        report['remaining_inputs'] = [p.name for p in parsing.STATE.glob('job-*')]
        report['image_size_bytes'] = int(parsing._docker('image', 'inspect', '--format', '{{.Size}}', parsing.IMAGE))
        files = [* (ROOT / 'src/support_workbench').glob('pars*.py'),
                 ROOT / 'src/support_workbench/knowledge.py', Path(__file__).resolve(),
                 ROOT / 'integration/parser_probe/test_parser.py']
        (output / 'implementation-sha256.json').write_text(json.dumps({str(p.relative_to(ROOT)):
            hashlib.sha256(p.read_bytes()).hexdigest() for p in files}, indent=2))
        (output / 'result.json').write_text(json.dumps(report, indent=2))
    print(json.dumps(report))
    return report['exit_code'] or int(bool(report['remaining_containers'] or report['remaining_inputs']))


if __name__ == '__main__':
    sys.exit(main())
