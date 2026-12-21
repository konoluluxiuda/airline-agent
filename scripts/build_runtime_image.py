"""Build only from cached base and explicit local source/dependency allowlist."""
import hashlib
import argparse
import json
import os
from pathlib import Path
import shutil
import subprocess
import tempfile
import sys
import re
ROOT=Path(__file__).resolve().parents[1]
sys.path.insert(0,str(ROOT/'src'))
from support_workbench.parsing import IMAGE as BASE
TAG='support-workbench-runtime:local-fixture'
LABEL='support-workbench.runtime-image'


def retain_previous(record):
    """Keep a named reference before replacing the mutable local build tag.

    Some containerd stores drop an unreferenced manifest-list ID on retagging.
    Do not assume that its content cache makes the old ID runnable afterward.
    """
    previous = record['image']
    if not re.fullmatch(r'sha256:[0-9a-f]{64}', previous) or record['root'] != str(ROOT):
        raise ValueError('previous_runtime_identity_invalid')
    result = subprocess.run(['docker', 'image', 'inspect', previous], capture_output=True, text=True)
    if result.returncode:
        raise ValueError('previous_runtime_image_missing_do_not_overwrite_build_tag')
    info = json.loads(result.stdout)[0]
    if info['Config'].get('Labels', {}).get(LABEL) != 'fixture-v1':
        raise ValueError('previous_runtime_label_invalid')
    tag = 'support-workbench-runtime:retained-' + previous.removeprefix('sha256:')[:24]
    existing = subprocess.run(['docker', 'image', 'inspect', tag], capture_output=True, text=True)
    if existing.returncode == 0 and json.loads(existing.stdout)[0]['Id'] != previous:
        raise ValueError('retained_runtime_tag_collision')
    subprocess.run(['docker', 'image', 'tag', previous, tag], check=True)
    retained = json.loads(subprocess.check_output(['docker', 'image', 'inspect', tag], text=True))[0]
    if retained['Id'] != previous:
        raise ValueError('retained_runtime_identity_mismatch')
    return {'image': previous, 'tag': tag}


def main():
    subprocess.run(['docker','image','inspect',BASE],stdout=subprocess.DEVNULL,check=True)
    parser=argparse.ArgumentParser();parser.add_argument('--output',default='evidence/container-image-build')
    args=parser.parse_args();output=(ROOT/args.output).resolve()
    if output.parent != ROOT/'evidence': raise ValueError('new_evidence_child_required')
    if output.exists(): raise ValueError('build_evidence_already_exists')
    output.mkdir()
    pointer=ROOT/'runtime/container-image.json'
    if pointer.exists():
        retained=retain_previous(json.loads(pointer.read_text()))
        (output/'retained-previous-image.json').write_text(json.dumps(retained,indent=2)+'\n')
    with tempfile.TemporaryDirectory(prefix='runtime-image-',dir=ROOT/'runtime') as directory:
        context=Path(directory); app=context/'app'; app.mkdir()
        for name in ['src','web/dist','reference/onyx','integration/onyx_probe/fixture.py','integration/workflow_probe/business_policy.py',
                     'scripts/queued_web.py','scripts/local_worker.py','scripts/local_imports.py','scripts/parser_broker.py','runtime/tokenizer-cache']:
            source=ROOT/name; dest=app/name; dest.parent.mkdir(parents=True,exist_ok=True)
            if source.is_dir(): shutil.copytree(source,dest,ignore=shutil.ignore_patterns('__pycache__','*.pyc'))
            else: shutil.copy2(source,dest)
        shutil.copytree(ROOT/'.venv-onyx/lib/python3.13/site-packages',context/'deps',
                        ignore=shutil.ignore_patterns('__pycache__','*.pyc'))
        hashes={str(p.relative_to(app)):hashlib.sha256(p.read_bytes()).hexdigest() for p in sorted(app.rglob('*')) if p.is_file()}
        (app/'image-sources.json').write_text(json.dumps(hashes,sort_keys=True))
        dockerfile=f'''FROM {BASE}
LABEL {LABEL}="fixture-v1"
COPY deps /opt/support-deps
COPY app {ROOT}
ENV PYTHONPATH="/opt/support-deps:{ROOT}/src:{ROOT}/reference/onyx/backend" PYTHONDONTWRITEBYTECODE=1 ONYX_AIRGAPPED=true LOG_TO_FILE=false LITELLM_LOCAL_MODEL_COST_MAP=True TIKTOKEN_CACHE_DIR="{ROOT}/runtime/tokenizer-cache" GOMAXPROCS=2
WORKDIR {ROOT}
USER 1000:1000
ENTRYPOINT ["python", "-B"]
'''
        (context/'Dockerfile').write_text(dockerfile)
        with (output/'build.log').open('w') as log:
            subprocess.run(['docker','build','--pull=false','--network=none','--tag',TAG,str(context)],stdout=log,stderr=subprocess.STDOUT,check=True,timeout=240)
        info=json.loads(subprocess.check_output(['docker','image','inspect',TAG]))[0]
        record={'image':info['Id'],'size_bytes':info['Size'],'base':BASE,'root':str(ROOT),'source_hashes':hashes,
                'dependencies':'copied existing cp313 site-packages; no pip install','network_during_build':'none',
                'credentials_or_state_included':False}
        (output/'image.json').write_text(json.dumps(record,indent=2)+'\n')
        temporary=ROOT/'runtime/container-image.json.tmp'
        temporary.write_text(json.dumps(record));temporary.chmod(0o600)
        temporary.replace(ROOT/'runtime/container-image.json')
        (output/'Dockerfile').write_text(dockerfile)
        lock=subprocess.check_output([str(ROOT/'.venv-onyx/bin/python'),'-m','pip','freeze','--all'],text=True)
        (output/'requirements.lock').write_text(lock)
        print(json.dumps({'image':info['Id'],'size_bytes':info['Size'],'evidence':str(output)}))

if __name__=='__main__':main()
