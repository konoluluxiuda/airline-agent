"""Host-owned dispatch ledger. No model credentials, network or agent scheduler.

This class is the SQLite backend. postgres.PostgresLedger shares these rules and
adds transaction-scoped workspace locks for independent database connections.
"""
import json, sqlite3, time
from contextlib import contextmanager

class Rejected(RuntimeError): pass

class Ledger:
 def __init__(self,path):
  self.path=str(path)
  with self.transaction() as db:
   db.executescript('''
   CREATE TABLE IF NOT EXISTS request(id TEXT PRIMARY KEY, workspace TEXT NOT NULL,
     revision INTEGER NOT NULL, models INTEGER NOT NULL DEFAULT 0, tools INTEGER NOT NULL DEFAULT 0);
   CREATE TABLE IF NOT EXISTS run(id TEXT PRIMARY KEY, request_id TEXT NOT NULL,
     revision INTEGER NOT NULL, state TEXT NOT NULL, models INTEGER NOT NULL DEFAULT 0,
     tools INTEGER NOT NULL DEFAULT 0, deadline REAL NOT NULL);
   CREATE TABLE IF NOT EXISTS dispatch(run_id TEXT NOT NULL, id TEXT NOT NULL, kind TEXT NOT NULL,
     status TEXT NOT NULL, result TEXT, PRIMARY KEY(run_id,id));
   ''')
 @contextmanager
 def transaction(self, *, workspace=None):
  db=sqlite3.connect(self.path,timeout=5,isolation_level=None)
  db.row_factory=sqlite3.Row
  try:
   db.execute('BEGIN IMMEDIATE'); yield db; db.commit()
  except BaseException: db.rollback(); raise
  finally: db.close()
 def create(self,request,workspace):
  with self.transaction(workspace=workspace) as db:
   db.execute('INSERT INTO request(id,workspace,revision) VALUES(?,?,1)',(request,workspace))
 def start(self,request,workspace,run,revision):
  with self.transaction(workspace=workspace) as db:
   r=db.execute('SELECT * FROM request WHERE id=? AND workspace=?',(request,workspace)).fetchone()
   if r is None or r['revision']!=revision: raise Rejected('scope_or_revision')
   if db.execute("SELECT 1 FROM run WHERE request_id=? AND state='running'",(request,)).fetchone(): raise Rejected('already_running')
   db.execute('INSERT INTO run(id,request_id,revision,state,deadline) VALUES(?,?,?,\'running\',?)',(run,request,revision,time.time()+60))
 def _active(self,db,run,workspace):
  r=db.execute('SELECT r.*,q.workspace,q.revision AS current_revision,q.models AS total_models,q.tools AS total_tools FROM run r JOIN request q ON q.id=r.request_id WHERE r.id=?',(run,)).fetchone()
  if r is None or r['workspace']!=workspace: raise Rejected('scope')
  if r['revision']!=r['current_revision']: raise Rejected('stale_revision')
  if r['state']!='running': raise Rejected(r['state'])
  if time.time()>=r['deadline']: raise Rejected('deadline')
  return r
 def reserve(self,run,workspace,dispatch_id,kind):
  if kind not in ('models','tools'): raise Rejected('unknown_dispatch_kind')
  with self.transaction(workspace=workspace) as db:
   r=self._active(db,run,workspace)
   if db.execute('SELECT 1 FROM dispatch WHERE run_id=? AND id=?',(run,dispatch_id)).fetchone(): raise Rejected('already_reserved_do_not_redispatch')
   limit,total=(4,12) if kind=='models' else (6,18)
   if r[kind]>=limit or r['total_'+kind]>=total: raise Rejected('budget')
   db.execute(f'UPDATE run SET {kind}={kind}+1 WHERE id=?',(run,))
   db.execute(f'UPDATE request SET {kind}={kind}+1 WHERE id=?',(r['request_id'],))
   # Reserved before dispatch: uncertain provider receipt remains counted.
   db.execute('INSERT INTO dispatch VALUES(?,?,?,?,NULL)',(run,dispatch_id,kind,'reserved_unknown'))
 def receipt(self,run,workspace,dispatch_id,result):
  with self.transaction(workspace=workspace) as db:
   self._active(db,run,workspace)
   c=db.execute("UPDATE dispatch SET status='completed',result=? WHERE run_id=? AND id=? AND status='reserved_unknown'",(json.dumps(result),run,dispatch_id))
   if c.rowcount!=1: raise Rejected('missing_or_completed_dispatch')
 def stop(self,run,workspace,state):
  if state not in ('needs_info','cancelled','completed','failed','limit'): raise Rejected('invalid_state')
  with self.transaction(workspace=workspace) as db:
   self._active(db,run,workspace)
   db.execute('UPDATE run SET state=? WHERE id=?',(state,run))
 def supplement(self,request,workspace,revision):
  with self.transaction(workspace=workspace) as db:
   r=db.execute('SELECT * FROM request WHERE id=? AND workspace=?',(request,workspace)).fetchone()
   if r is None or r['revision']!=revision: raise Rejected('scope_or_revision')
   db.execute('UPDATE request SET revision=revision+1 WHERE id=?',(request,))
   db.execute("UPDATE run SET state='cancelled' WHERE request_id=? AND state='running'",(request,))
   return revision+1

# The authenticated workspace is bound by the host, never accepted in model args.
def validate_tool(name,args):
 fields={'search_knowledge':{'query','version'},'read_evidence':{'evidence_id'}}
 if name not in fields: raise Rejected('illegal_tool')
 if not isinstance(args,dict) or set(args)!=fields[name]: raise Rejected('invalid_fields')
 if any(not isinstance(v,str) or not v.strip() or len(v)>2048 for v in args.values()): raise Rejected('invalid_argument')
 return dict(args)
