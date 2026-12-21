"""Trusted Docker-capable parser coordinator; no DB/token/object-store mounts."""
import argparse
import signal
from support_workbench.parser_rpc import serve

parser=argparse.ArgumentParser()
parser.add_argument('--socket',required=True)
args=parser.parse_args()
def stop(*_): raise SystemExit(0)
signal.signal(signal.SIGTERM,stop)
serve(args.socket)
