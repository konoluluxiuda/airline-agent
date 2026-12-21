"""Controlled local reproductions, not execution of community code."""
import asyncio,time,unittest
from contextlib import asynccontextmanager
from fastapi import FastAPI, UploadFile
from fastapi.testclient import TestClient
from fastapi.middleware.cors import CORSMiddleware
from starlette.responses import Response
from pydantic import BaseModel

class DataReproductions(unittest.TestCase):
 def test_optional_file(self):
  app=FastAPI()
  @app.post('/upload')
  def upload(file: UploadFile | None=None): return {'filename':file.filename if file else None}
  with TestClient(app) as c:
   self.assertEqual(c.post('/upload').json(),{'filename':None})
   self.assertEqual(c.post('/upload',files={'file':(None,'')}).json(),{'filename':None})
   self.assertEqual(c.post('/upload',files={'file':('test.txt',b'hello')}).json(),{'filename':'test.txt'})
 def test_cors_order(self):
  def make(outer):
   app=FastAPI()
   def cors(): app.add_middleware(CORSMiddleware,allow_origins=['https://support.example'],allow_methods=['GET'],allow_headers=['Authorization'])
   if not outer: cors()
   @app.middleware('http')
   async def auth(request,call_next): return Response(status_code=401)
   if outer: cors()
   return TestClient(app)
  h={'Origin':'https://support.example'}
  with make(True) as good, make(False) as bad:
   self.assertEqual(good.get('/',headers=h).headers['access-control-allow-origin'],h['Origin'])
   self.assertNotIn('access-control-allow-origin',bad.get('/',headers=h).headers)
   self.assertEqual(good.options('/',headers={**h,'Access-Control-Request-Method':'GET'}).status_code,200)
   self.assertEqual(bad.options('/',headers={**h,'Access-Control-Request-Method':'GET'}).status_code,401)
 def test_lifespan(self):
  seen=[]
  @asynccontextmanager
  async def lifespan(app):
   seen.append('start'); yield; seen.append('end')
  app=FastAPI(lifespan=lifespan)
  client=TestClient(app)
  self.assertEqual(seen,[])
  with client: self.assertEqual(seen,['start'])
  self.assertEqual(seen,['start','end'])
 def test_response_filter(self):
  class Public(BaseModel): name:str
  app=FastAPI()
  @app.get('/',response_model=Public)
  def get(): return {'name':'test','password':'dummy-not-a-secret'}
  with TestClient(app) as c: self.assertEqual(c.get('/').json(),{'name':'test'})
 def test_blocking_event_loop(self):
  async def scenario(blocking):
   events=[]
   async def work():
    events.append('start')
    if blocking: time.sleep(.02)
    else: await asyncio.sleep(.02)
    events.append('end')
   async def probe(): events.append('probe')
   await asyncio.gather(work(),probe())
   return events
  self.assertEqual(asyncio.run(scenario(True)),['start','end','probe'])
  self.assertEqual(asyncio.run(scenario(False)),['start','probe','end'])
if __name__=='__main__': unittest.main()
