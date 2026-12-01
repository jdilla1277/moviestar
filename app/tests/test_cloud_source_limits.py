import json
import pytest
from click.testing import CliRunner
from moviestar import cloud
from moviestar.cli import cli
A='123e4567-e89b-42d3-a456-426614174002'
J='123e4567-e89b-42d3-a456-426614174003'

@pytest.mark.parametrize('command,args,expected',[
 ('screenshot',['--at','25:00:00'],{'at_ms':90000000}),
 ('watch',['--from','0','--to','180'],{'from_ms':0,'to_ms':180000}),
 ('watch',['--from','25:00:00','--to','25:00:10'],{'from_ms':90000000,'to_ms':90010000}),
 ('inspect',['--from','25:00:00','--to','25:00:10'],{'from_ms':90000000,'to_ms':90010000,'interval_ms':500,'width':640}),
 ('inspect',['--from','0','--to','300','--interval','30'],{'from_ms':0,'to_ms':300000,'interval_ms':30000,'width':640}),
])
def test_long_source_requests_retain_exact_options_and_recovery_identity(monkeypatch,tmp_path,command,args,expected):
 monkeypatch.setenv('MOVIESTAR_ACCOUNT_STATE',str(tmp_path/'account.json'))
 monkeypatch.setattr(cloud,'_connection',lambda _:('https://service.invalid/api/v1/account/cloud','synthetic'))
 calls=[]
 def request(url,credential,**kw):
  calls.append(kw)
  return 202,{'job':{'id':J,'asset_id':A,'state':'queued','options':kw['payload'],**kw['payload']},'idempotency_key':kw['key']}
 monkeypatch.setattr(cloud,'_request',request)
 result=CliRunner().invoke(cli,['cloud',command,A,*args,'--idempotency-key','retained'])
 assert result.exit_code==0,result.output
 assert calls==[{'payload':expected,'key':'retained'}]
 assert json.loads(result.output)['job']['id']==J

def test_file_activity_engine_accepts_source_clocks_beyond_one_day_without_widening_sample_batches():
 from moviestar.activity_file import normalize_options
 from moviestar.activity_file import ActivityError
 options=normalize_options({'from_seconds':90000,'to_seconds':90010,'interval_seconds':1})
 assert options['from_seconds']==90000 and options['to_seconds']==90010
 with pytest.raises(ActivityError):normalize_options({'from_seconds':0,'to_seconds':5001,'interval_seconds':1})
