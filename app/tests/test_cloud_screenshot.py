import json
from click.testing import CliRunner
from moviestar.cli import cli
from moviestar import cloud
A='123e4567-e89b-42d3-a456-426614174002'
J='123e4567-e89b-42d3-a456-426614174003'
def test_request_replays_saved_key_after_lost_reply(monkeypatch,tmp_path):
 monkeypatch.setenv('MOVIESTAR_ACCOUNT_STATE',str(tmp_path/'account.json'))
 monkeypatch.setattr(cloud,'_connection',lambda _:('https://service.invalid/api/v1/account/cloud','synthetic'))
 calls=[]
 def request(url,credential,**kwargs):
  calls.append(kwargs)
  if len(calls)==1:return 0,{}
  return 202,{'job':{'id':J,'asset_id':A,'at_ms':83450,'state':'queued'},'idempotency_key':kwargs['key']}
 monkeypatch.setattr(cloud,'_request',request)
 runner=CliRunner()
 first=runner.invoke(cli,['cloud','screenshot',A,'--at','1:23.450'])
 assert first.exit_code==1
 second=runner.invoke(cli,['cloud','screenshot',A,'--at','83.45'])
 assert second.exit_code==0,second.output
 assert calls[0]['key']==calls[1]['key']
 assert calls[1]['payload']=={'at_ms':83450}
 assert json.loads(second.output)['job']['id']==J


def test_bad_timestamps_do_not_connect(monkeypatch):
 def connection(_):
  raise AssertionError('must validate before connecting')
 monkeypatch.setattr(cloud,'_connection',connection)
 for at in ['nan','inf','-1','9007199254741','0.0001']:
  result=CliRunner().invoke(cli,['cloud','screenshot',A,'--at',at])
  assert result.exit_code==1,result.output
  assert json.loads(result.output)['status']=='invalid_request'


def test_reopen_downloads_private_jpeg_without_overwriting(monkeypatch,tmp_path):
 from email.message import Message
 from moviestar import cloud_screenshot as screenshots
 monkeypatch.setattr(cloud,'_connection',lambda _:('https://service.invalid/api/v1/account/cloud','mvs_synthetic'))
 monkeypatch.setattr(cloud,'_request',lambda *a,**kw:(200,{'job':{'id':J,'asset_id':A,'at_ms':1234,'state':'succeeded'}}))
 class Response:
  status=200
  headers=Message()
  headers['Content-Type']='image/jpeg'
  def __enter__(self):return self
  def __exit__(self,*args):pass
  def read(self,limit):return b'\xff\xd8\xff\xd9'
 class Opener:
  def open(self,request,**kwargs):
   assert request.get_header('X-moviestar-client')=='moviestar-cli-v1'
   assert request.full_url==f'https://service.invalid/api/v1/assets/{A}/screenshots/{J}/image'
   return Response()
 monkeypatch.setattr(screenshots,'build_opener',lambda *_:Opener())
 out=tmp_path/'frame.jpg'
 args=['cloud','screenshot-show',A,J,'--out',str(out)]
 first=CliRunner().invoke(cli,args)
 assert first.exit_code==0,first.output
 assert out.read_bytes()==b'\xff\xd8\xff\xd9'
 out.write_bytes(b'keep')
 second=CliRunner().invoke(cli,args)
 assert second.exit_code==1
 assert out.read_bytes()==b'keep'


def test_batch_timestamps_and_ocr_options(monkeypatch,tmp_path):
 monkeypatch.setenv('MOVIESTAR_ACCOUNT_STATE',str(tmp_path/'account.json'))
 monkeypatch.setattr(cloud,'_connection',lambda _:('https://service.invalid/api/v1/account/cloud','synthetic'))
 calls=[]
 def request(url,credential,**kwargs):
  calls.append(kwargs)
  return 202,{'job':{'id':J,'asset_id':A,'at_ms':1000,'at_ms_list':[1000,5000,12500],'ocr_options':{'enabled':True,'boxed':True,'language':'eng'},'state':'queued'},'idempotency_key':kwargs['key']}
 monkeypatch.setattr(cloud,'_request',request)
 runner=CliRunner()
 res=runner.invoke(cli,['cloud','screenshot',A,'--at','1,5','--at','0:12.500','--ocr-boxed'])
 assert res.exit_code==0,res.output
 assert calls[0]['payload']=={'at_ms_list':[1000,5000,12500],'ocr':True,'ocr_boxed':True}
 body=json.loads(res.output)
 assert body['job']['at_ms_list']==[1000,5000,12500]


def test_batch_limits_and_ocr_language_validation(monkeypatch):
 monkeypatch.setattr(cloud,'_connection',lambda _:(_ for _ in ()).throw(AssertionError('must validate before connecting')))
 runner=CliRunner()
 too_many=runner.invoke(cli,['cloud','screenshot',A,'--at',','.join(str(i) for i in range(25))])
 assert too_many.exit_code==1
 assert json.loads(too_many.output)['status']=='invalid_request'
 bad_lang=runner.invoke(cli,['cloud','screenshot',A,'--at','1','--ocr-language','eng'])
 assert bad_lang.exit_code==1
 assert json.loads(bad_lang.output)['status']=='invalid_request'
 srt=runner.invoke(cli,['cloud','screenshot',A,'--at','00:00:01,250'])
 assert srt.exit_code==1
 assert json.loads(srt.output)['status']=='invalid_request'


def test_batch_screenshot_show_downloads_paged_frames_and_rejects_out(monkeypatch,tmp_path):
 from email.message import Message
 from moviestar import cloud_screenshot as screenshots
 monkeypatch.setattr(cloud,'_connection',lambda _:('https://service.invalid/api/v1/account/cloud','mvs_synthetic'))
 img=b'\xff\xd8\xff\xd9'
 pages={
  f'https://service.invalid/api/v1/assets/{A}/screenshots/{J}':(200,{'job':{'id':J,'asset_id':A,'at_ms':1000,'at_ms_list':[1000,2000],'state':'succeeded','result':{'mode':'batch_screenshot','time_basis':'source_time','count':2,'frames':[{'index':0,'at_ms':1000,'width':64,'height':64,'file_size_bytes':4,'mime_type':'image/jpeg','image_mode':'clean'}],'frame_page':{'from_index':0,'returned_count':1,'total':2,'next_index':1}}}}),
  f'https://service.invalid/api/v1/assets/{A}/screenshots/{J}?start_index=1':(200,{'job':{'id':J,'asset_id':A,'at_ms':1000,'at_ms_list':[1000,2000],'state':'succeeded','result':{'mode':'batch_screenshot','time_basis':'source_time','count':2,'frames':[{'index':1,'at_ms':2000,'width':64,'height':64,'file_size_bytes':4,'mime_type':'image/jpeg','image_mode':'clean'}],'frame_page':{'from_index':1,'returned_count':1,'total':2,'next_index':None}}}}),
 }
 monkeypatch.setattr(cloud,'_request',lambda url,cred,**kw:pages[url])
 fetched=[]
 class Response:
  status=200
  headers=Message()
  headers['Content-Type']='image/jpeg'
  def __enter__(self):return self
  def __exit__(self,*args):pass
  def read(self,limit):return img
 class Opener:
  def open(self,request,**kwargs):
   fetched.append(request.full_url)
   return Response()
 monkeypatch.setattr(screenshots,'build_opener',lambda *_:Opener())
 runner=CliRunner()
 bad=runner.invoke(cli,['cloud','screenshot-show',A,J,'--out',str(tmp_path/'one.jpg')])
 assert bad.exit_code==1
 assert json.loads(bad.output)['status']=='invalid_request'
 out_dir=tmp_path/'batch'
 ok=runner.invoke(cli,['cloud','screenshot-show',A,J,'--out-dir',str(out_dir)])
 assert ok.exit_code==0,ok.output
 assert fetched==[f'https://service.invalid/api/v1/assets/{A}/screenshots/{J}/images/0',f'https://service.invalid/api/v1/assets/{A}/screenshots/{J}/images/1']
 assert (out_dir/'screenshot_00_1000ms.jpg').read_bytes()==img
 assert (out_dir/'screenshot_01_2000ms.jpg').read_bytes()==img
 assert len(json.loads(ok.output)['saved'])==2


def test_ocr_unavailable_error_code_preserved(monkeypatch,tmp_path):
 monkeypatch.setenv('MOVIESTAR_ACCOUNT_STATE',str(tmp_path/'account.json'))
 monkeypatch.setattr(cloud,'_connection',lambda _:('https://service.invalid/api/v1/account/cloud','synthetic'))
 monkeypatch.setattr(cloud,'_request',lambda *a,**kw:(503,{'error':{'code':'ocr_unavailable'}}))
 res=CliRunner().invoke(cli,['cloud','screenshot',A,'--at','1','--ocr'])
 assert res.exit_code==1
 assert json.loads(res.output)['status']=='ocr_unavailable'


def test_batch_screenshot_show_rejects_null_result_and_malformed_manifest(monkeypatch,tmp_path):
 from moviestar import cloud_screenshot as screenshots
 monkeypatch.setattr(cloud,'_connection',lambda _:('https://service.invalid/api/v1/account/cloud','mvs_synthetic'))
 def fail_open(*args,**kwargs):
  raise AssertionError('must not download images for invalid manifests')
 monkeypatch.setattr(screenshots,'build_opener',fail_open)
 runner=CliRunner()
 bad_jobs=[
  {'id':J,'asset_id':A,'at_ms':1000,'at_ms_list':[1000,2000],'state':'succeeded','result':None},
  {'id':J,'asset_id':A,'at_ms':1000,'at_ms_list':[1000,2000],'state':'succeeded','result':{'frames':[{'index':0,'at_ms':1000,'file_size_bytes':4}],'frame_page':None}},
  {'id':J,'asset_id':A,'at_ms':1000,'at_ms_list':[1000,2000],'state':'succeeded','result':{'frames':[{'index':0,'at_ms':1000,'file_size_bytes':4}],'frame_page':{'from_index':0,'returned_count':1,'total':2,'next_index':0}}},
  {'id':J,'asset_id':A,'at_ms':1000,'at_ms_list':[1000,2000],'state':'succeeded','result':{'frames':[{'index':'../0','at_ms':1000,'file_size_bytes':4}],'frame_page':{'from_index':0,'returned_count':1,'total':2,'next_index':1}}},
  {'id':J,'asset_id':A,'at_ms':1000,'at_ms_list':[1000,2000],'state':'succeeded','result':{'frames':[{'index':0,'at_ms':9999,'file_size_bytes':4}],'frame_page':{'from_index':0,'returned_count':1,'total':2,'next_index':1}}},
  {'id':J,'asset_id':A,'at_ms':1000,'at_ms_list':[1000,2000],'state':'succeeded','result':{'frames':[{'index':0,'at_ms':1000,'file_size_bytes':True}],'frame_page':{'from_index':0,'returned_count':1,'total':2,'next_index':1}}},
  {'id':J,'asset_id':A,'at_ms':1000,'at_ms_list':[1000,2000],'state':'succeeded','result':{'frames':[],'frame_page':{'from_index':0,'returned_count':0,'total':2,'next_index':0}}},
 ]
 for idx,job in enumerate(bad_jobs):
  monkeypatch.setattr(cloud,'_request',lambda *a,_job=job,**kw:(200,{'job':_job}))
  out_dir=tmp_path/f'bad_{idx}'
  res=runner.invoke(cli,['cloud','screenshot-show',A,J,'--out-dir',str(out_dir)])
  assert res.exit_code==1,res.output
  assert res.exception is None or isinstance(res.exception,SystemExit)
  assert json.loads(res.output)['status']=='image_unavailable'
  assert not out_dir.exists()


def test_batch_screenshot_show_rejects_bad_continuation_page(monkeypatch,tmp_path):
 from email.message import Message
 from moviestar import cloud_screenshot as screenshots
 monkeypatch.setattr(cloud,'_connection',lambda _:('https://service.invalid/api/v1/account/cloud','mvs_synthetic'))
 img=b'\xff\xd8\xff\xd9'
 pages={
  f'https://service.invalid/api/v1/assets/{A}/screenshots/{J}':(200,{'job':{'id':J,'asset_id':A,'at_ms':1000,'at_ms_list':[1000,2000],'state':'succeeded','result':{'frames':[{'index':0,'at_ms':1000,'file_size_bytes':4}],'frame_page':{'from_index':0,'returned_count':1,'total':2,'next_index':1}}}}),
  f'https://service.invalid/api/v1/assets/{A}/screenshots/{J}?start_index=1':(200,{'job':{'id':J,'asset_id':A,'at_ms':1000,'at_ms_list':[1000,2000],'state':'succeeded','result':{'frames':[{'index':0,'at_ms':1000,'file_size_bytes':4}],'frame_page':{'from_index':0,'returned_count':1,'total':2,'next_index':1}}}}),
 }
 monkeypatch.setattr(cloud,'_request',lambda url,cred,**kw:pages[url])
 class Response:
  status=200
  headers=Message()
  headers['Content-Type']='image/jpeg'
  def __enter__(self):return self
  def __exit__(self,*args):pass
  def read(self,limit):return img
 class Opener:
  def open(self,request,**kwargs):return Response()
 monkeypatch.setattr(screenshots,'build_opener',lambda *_:Opener())
 res=CliRunner().invoke(cli,['cloud','screenshot-show',A,J,'--out-dir',str(tmp_path/'cont')])
 assert res.exit_code==1
 body=json.loads(res.output)
 assert body['status']=='image_unavailable'
 assert len(body['saved'])==1


def test_single_frame_show_start_index_and_ocr_parity(monkeypatch,tmp_path):
 from email.message import Message
 from moviestar import cloud_screenshot as screenshots
 monkeypatch.setattr(cloud,'_connection',lambda _:('https://service.invalid/api/v1/account/cloud','mvs_synthetic'))
 img=b'\xff\xd8\xff\xd9'
 job={'id':J,'asset_id':A,'at_ms':1234,'state':'succeeded','result':{'file_size_bytes':4,'image_mode':'ocr_boxed'}}
 monkeypatch.setattr(cloud,'_request',lambda *a,**kw:(200,{'job':job}))
 class Response:
  status=200
  headers=Message()
  headers['Content-Type']='image/jpeg'
  def __enter__(self):return self
  def __exit__(self,*args):pass
  def read(self,limit):return img
 class Opener:
  def open(self,request,**kwargs):return Response()
 monkeypatch.setattr(screenshots,'build_opener',lambda *_:Opener())
 runner=CliRunner()
 bad_start=runner.invoke(cli,['cloud','screenshot-show',A,J,'--start-index','2','--out-dir',str(tmp_path/'skip')])
 assert bad_start.exit_code==1
 assert json.loads(bad_start.output)['status']=='invalid_request'
 assert not (tmp_path/'skip').exists()
 out_dir=tmp_path/'single'
 ok=runner.invoke(cli,['cloud','screenshot-show',A,J,'--out-dir',str(out_dir)])
 assert ok.exit_code==0,ok.output
 payload=json.loads(ok.output)
 assert payload['saved']==[{'index':0,'at_ms':1234,'path':str((out_dir/'screenshot_00_1234ms.jpg').resolve()),'image_mode':'ocr_boxed'}]
 bad_size_job={'id':J,'asset_id':A,'at_ms':1234,'state':'succeeded','result':{'file_size_bytes':99,'image_mode':'ocr_boxed'}}
 monkeypatch.setattr(cloud,'_request',lambda *a,**kw:(200,{'job':bad_size_job}))
 mismatch=runner.invoke(cli,['cloud','screenshot-show',A,J,'--out-dir',str(tmp_path/'mismatch')])
 assert mismatch.exit_code==1
 assert json.loads(mismatch.output)['status']=='image_unavailable'
