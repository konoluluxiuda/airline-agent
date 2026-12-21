import json,platform
import fastapi,pydantic,starlette
from fastapi import FastAPI,UploadFile
from fastapi.testclient import TestClient
app=FastAPI()
@app.post('/')
def upload(file:UploadFile|None=None): return {'name':file.filename if file else None}
with TestClient(app) as c:
 result={'python':platform.python_version(),'fastapi':fastapi.__version__,'pydantic':pydantic.__version__,'starlette':starlette.__version__,'cases':{}}
 for name,kwargs in [('missing',{}),('empty_text',{'files':{'file':(None,'')}}),('file',{'files':{'file':('x.txt',b'x')}})]:
  r=c.post('/',**kwargs); result['cases'][name]={'status':r.status_code,'body':r.json()}
print(json.dumps(result,ensure_ascii=False,indent=2))
expected=422 if fastapi.__version__=='0.115.6' else 200
assert result['cases']['empty_text']['status']==expected
assert result['cases']['missing']['status']==200
assert result['cases']['file']['status']==200
