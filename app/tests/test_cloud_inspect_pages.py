"""A retained collection may span multiple bounded metadata pages."""
import json
from click.testing import CliRunner
from moviestar import cloud
from moviestar.cli import cli
A='123e4567-e89b-42d3-a456-426614174002'
J='123e4567-e89b-42d3-a456-426614174003'

def test_dense_request_and_metadata_page_after_frame_240(monkeypatch,tmp_path):
 monkeypatch.setenv('MOVIESTAR_ACCOUNT_STATE',str(tmp_path/'account.json'))
 monkeypatch.setattr(cloud,'_connection',lambda _: ('https://service.invalid/api/v1/account/cloud','synthetic'))
 calls=[]
 def request(url,credential,**kw):
  calls.append((url,kw))
  options={'from_ms':0,'to_ms':300000,'interval_ms':500,'width':640}
  if 'payload' in kw:
   return 202,{'idempotency_key':kw['key'],'job':{'id':J,'asset_id':A,'state':'queued','options':options}}
  return 200,{'job':{'id':J,'asset_id':A,'state':'succeeded','options':options,'result':{'frame_page':{'from_index':480,'returned_count':120,'total':600,'next_index':None}}}}
 monkeypatch.setattr(cloud,'_request',request)
 runner=CliRunner()
 r=runner.invoke(cli,['cloud','inspect',A,'--from','0','--to','300','--idempotency-key','dense'])
 assert r.exit_code==0,r.output
 r=runner.invoke(cli,['cloud','inspect-show',A,J,'--start-index','480'])
 assert r.exit_code==0,r.output
 assert calls[1]==(f'https://service.invalid/api/v1/assets/{A}/inspections/{J}?start_index=480',{})
