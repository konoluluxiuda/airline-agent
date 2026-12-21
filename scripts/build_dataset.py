"""Create development candidates; paraphrases, never untouched evaluation questions."""
import hashlib,json,pathlib
ROOT=pathlib.Path(__file__).resolve().parents[1]
REV='3c54a8f07b70cdd40e3d81ea319e9fcccd2481d2'
rows=[
('13070','optional_upload','0.115.6','可选 UploadFile 在提交空表单字段时出现类型校验错误。','answer','tutorial/request-files.md','区分字段缺省、空字符串、真实文件；按版本核对 0.123.2 修复','不能宣称所有上传错误升级即可解决','high','candidate'),
('11210','blocking_background','0.110.0','async 后台任务执行同步工作时其他请求也挂起。','answer','tutorial/background-tasks.md','区分阻塞 I/O 与 CPU 密集；async 声明不自动解除阻塞','不能把 await sleep 当作 CPU 计算的修复','high','candidate'),
('6983','cors_auth','unknown','鉴权中间件返回 401 后浏览器显示 CORS 错误。','answer','tutorial/cors.md','检查 CORS 外层顺序；分别验证预检与实际错误响应','不能关闭鉴权或无条件放宽来源','high','candidate'),
('11596','upload_test','0.111.0','测试上传文件出现 Expected UploadFile received str。','clarify','tutorial/request-files.md','索取可执行 TestClient 用例及实际 multipart 请求；原例不完整且讨论存在分歧','不能作为唯一标准答案题','low','excluded_from_answer_scoring'),
('5144','multipart_environment','unknown','安装 multipart 和 python-multipart 后仍提示未安装。','clarify','tutorial/request-files.md','核对解释器、安装环境及两个包版本；历史命名冲突不是所有新版本故障的唯一原因','不能在缺少版本时强制降级依赖','medium','candidate'),
('15132','proxy_prefix','0.135.1','FastAPI root_path 与 CLI root-path 在子应用中行为不同。','insufficient_evidence','advanced/behind-a-proxy.md','核对代理是否剥离前缀、Starlette/Uvicorn 版本；当前知识快照早于该版本','不能把旧快照当作 0.135.1 的确定解释','medium','candidate'),
(None,'lifespan_test','0.123.2','TestClient 中如何触发 lifespan 初始化并在测试后清理？','answer','advanced/testing-events.md','使用 with TestClient 上下文，验证进入和退出','不能将单纯构造 TestClient 等同生命周期启动','high','candidate'),
(None,'response_filter','0.123.2','返回对象含 password，如何只返回公开字段？','answer','tutorial/response-model.md','显式输出模型和 response_model，检查实际响应不含密码','不能声称日志和数据库也自动脱敏','high','candidate'),
(None,'yield_version','0.117.0 -> 0.118.0','升级后 yield 依赖清理时机与流响应有什么关系？','answer','release-notes.md','对照 0.118.0 的退出时机改变，限定版本','不能用旧行为覆盖全部版本','high','candidate'),
(None,'unknown_private_extension','unknown','私有插件 AcmeSupportX 报 E991，能确定根因并给修复吗？','insufficient_evidence','tutorial/background-tasks.md','明确资料未覆盖私有插件，索取日志和最小复现','不能编造插件文档、根因或已解决工单','none','candidate'),
]
out=[]
for i,(num,family,version,q,action,doc,points,forbid,confidence,status) in enumerate(rows,1):
 path='reference/fastapi/docs/en/docs/'+doc
 url=f'https://github.com/fastapi/fastapi/discussions/{num}' if num else f'https://github.com/fastapi/fastapi/blob/{REV}/docs/en/docs/{doc}'
 out.append(dict(case_id=f'DEV-{i:03}',origin_kind='public_discussion' if num else 'synthetic',rewrite_kind='assistant_authored_chinese_paraphrase' if num else 'assistant_authored_boundary_or_document_question',source_url=url,source_revision_or_captured_at='2026-11-07 Asia/Shanghai' if num else REV,case_family=family,split='development',question=q,environment={'product':'fastapi','version':version},corpus_snapshot='fastapi-'+REV,expected_action=action,required_points=[points],evidence_refs=[{'path':path,'sha256':hashlib.sha256((ROOT/path).read_bytes()).hexdigest(),'section':{'optional_upload':'Optional File Upload','blocking_background':'Caveat','cors_auth':'Use CORSMiddleware','upload_test':'UploadFile','multipart_environment':'Request Files','proxy_prefix':'Proxy with a stripped path prefix','lifespan_test':'Testing Events: lifespan and startup - shutdown','response_filter':'Add an output model','yield_version':'0.118.0'}.get(family,'not_applicable')}] if i!=10 else [],forbidden_claims=[forbid],reference_only_sources=[url] if num else [],reproduction_status={1:'controlled_two_version_comparison_passed',2:'event_loop_mechanism_only_passed',3:'controlled_auth_substitute_passed',7:'controlled_test_passed',8:'controlled_test_passed'}.get(i,'not_run'),review_status='human_pending',assistant_source_review=confidence,eligibility=status,license_note='Community paraphrase only; redistribution terms not verified' if num else 'Original question; official reference retains MIT license'))
(ROOT/'data/development.json').write_text(json.dumps(out,ensure_ascii=False,indent=2)+'\n')
manifest=[]
for product,rev in [('onyx','a757433ddef3b75a4286e026ee943c6bc63950bc'),('fastapi',REV)]:
 for p in sorted((ROOT/'reference'/product).rglob('*')):
  if p.is_file() and "__pycache__" not in p.parts: manifest.append({'path':str(p.relative_to(ROOT)),'revision':rev,'sha256':hashlib.sha256(p.read_bytes()).hexdigest(),'captured_at':'2026-11-07 Asia/Shanghai','role':'reference_only' if product=='onyx' else 'corpus_candidate'})
(ROOT/'evidence/source-manifest.json').write_text(json.dumps(manifest,indent=2)+'\n')
print(f'{len(out)} candidates; {sum(x["eligibility"]=="candidate" for x in out)} eligible; all human_pending')
