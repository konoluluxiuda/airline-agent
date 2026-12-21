import concurrent.futures,sys,tempfile,unittest
from pathlib import Path
sys.path.insert(0,str(Path(__file__).resolve().parents[1]/'src'))
from support_workbench.guard import Ledger,Rejected,validate_tool
from support_workbench.baseline import fixed_rag

class Contract(unittest.TestCase):
 def setUp(self):
  self.tmp=tempfile.TemporaryDirectory(); self.addCleanup(self.tmp.cleanup)
  self.path=Path(self.tmp.name)/'ledger.db'; self.l=Ledger(self.path)
  self.l.create('q','a'); self.l.start('q','a','r',1)
 def test_concurrent_budget(self):
  def reserve(i):
   try: Ledger(self.path).reserve('r','a',str(i),'models'); return True
   except Rejected: return False
  with concurrent.futures.ThreadPoolExecutor(max_workers=8) as p:
   self.assertEqual(sum(p.map(reserve,range(12))),4)
 def test_unknown_dispatch_counted_and_no_replay(self):
  self.l.reserve('r','a','x','models')
  with self.assertRaisesRegex(Rejected,'already_reserved'): self.l.reserve('r','a','x','models')
  for i in range(3): self.l.reserve('r','a',str(i),'models')
  with self.assertRaisesRegex(Rejected,'budget'): self.l.reserve('r','a','extra','models')
 def test_scope_and_cancel(self):
  with self.assertRaisesRegex(Rejected,'scope'): self.l.reserve('r','b','x','models')
  self.l.reserve('r','a','x','models'); self.l.stop('r','a','cancelled')
  with self.assertRaisesRegex(Rejected,'cancelled'): self.l.receipt('r','a','x',{})
 def test_clarification_cumulative_budget_survives_reopen(self):
  for n in range(3):
   run='r' if n==0 else f'r{n}'
   if n: self.l.start('q','a',run,n+1)
   for j in range(4): self.l.reserve(run,'a',str(j),'models')
   self.l.stop(run,'a','needs_info'); self.l.supplement('q','a',n+1)
   self.l=Ledger(self.path)
  self.l.start('q','a','last',4)
  with self.assertRaisesRegex(Rejected,'budget'): self.l.reserve('last','a','x','models')
 def test_old_revision_cannot_publish(self):
  self.l.reserve('r','a','x','models'); self.l.supplement('q','a',1)
  with self.assertRaisesRegex(Rejected,'stale_revision'): self.l.receipt('r','a','x',{'answer':'old'})
 def test_no_parallel_run(self):
  with self.assertRaisesRegex(Rejected,'already_running'): self.l.start('q','a','r2',1)
 def test_tool_allowlist(self):
  for name,args in [('shell',{}),('search_knowledge',{'query':'a','version':'x','workspace':'b'}),('read_evidence',{'evidence_id':1})]:
   with self.assertRaises(Rejected): validate_tool(name,args)
  self.assertEqual(validate_tool('read_evidence',{'evidence_id':'x'}),{'evidence_id':'x'})
 def test_fixed_control_has_one_search_and_one_generation(self):
  events=[]
  def search(**kw): events.append(('search',kw)); return [{'id':'doc'}]
  def generate(ctx): events.append(('generate',ctx)); return 'fixture'
  self.assertEqual(fixed_rag('q','v',search,generate),'fixture')
  self.assertEqual([e[0] for e in events],['search','generate'])
  self.assertEqual(events[1][1]['evidence'],[{'id':'doc'}])
if __name__=='__main__': unittest.main()
