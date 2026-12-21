"""Check reference bytes against the fixed Git tree, independent of our manifest."""
import argparse,hashlib,json,pathlib
root=pathlib.Path(__file__).resolve().parents[1]
parser=argparse.ArgumentParser()
parser.add_argument('--normalize-capture-newline',action='store_true')
args=parser.parse_args()
tree={x['path']:x for x in json.loads((root/'evidence/onyx-tree.json').read_text())['tree']}
rows=[]
for p in sorted((root/'reference/onyx').rglob('*')):
    if not p.is_file() or '__pycache__' in p.parts:continue
    key=str(p.relative_to(root/'reference/onyx'))
    expected=tree[key]['sha']
    def git_hash(b):return hashlib.sha1(b'blob '+str(len(b)).encode()+b'\0'+b).hexdigest()
    b=p.read_bytes(); normalized=False
    if git_hash(b)!=expected and args.normalize_capture_newline and b.endswith(b'\n') and git_hash(b[:-1])==expected:
        p.write_bytes(b[:-1]); b=b[:-1]; normalized=True
    assert git_hash(b)==expected, key
    rows.append({'path':key,'git_blob':expected,'sha256':hashlib.sha256(b).hexdigest(),'capture_extra_newline_removed':normalized})
print(json.dumps({'upstream_revision':'a757433ddef3b75a4286e026ee943c6bc63950bc','verified_files':len(rows),'files':rows},indent=2))
