"""Actual HTTP storage handoff: credentials, streaming, and retained integrity."""
import hashlib
import json
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import pytest
from click.testing import CliRunner
from moviestar import cloud
from moviestar.cli import cli
A='123e4567-e89b-42d3-a456-426614174002'
J='123e4567-e89b-42d3-a456-426614174003'

@pytest.mark.parametrize('fault', [None,'hash','truncated','untrusted_redirect'])
def test_watch_storage_handoff(monkeypatch,tmp_path,fault):
 media=b'\0\0\0\x18ftypisom'+b'x'*(3*1024*1024)
 digest=hashlib.sha256(media).hexdigest()
 seen=[]
 class Handler(BaseHTTPRequestHandler):
  def do_GET(self):
   seen.append((self.path,self.headers.get('Authorization'),self.headers.get('X-moviestar-client')))
   if self.path.endswith('/media'):
    self.send_response(303)
    self.send_header('Location','https://untrusted.invalid/file' if fault=='untrusted_redirect' else f'http://127.0.0.1:{self.server.server_port}/storage')
    self.send_header('X-Moviestar-Media-Bytes',str(len(media)))
    self.send_header('X-Moviestar-Media-Sha256',digest)
    self.end_headers()
   elif self.path=='/storage':
    self.send_response(200);self.send_header('Content-Type','video/mp4');self.end_headers()
    self.wfile.write(media[:-1] if fault=='truncated' else media)
   else:
    self.send_response(200);self.send_header('Content-Type','application/json');self.end_headers()
    self.wfile.write(json.dumps({'job':{'id':J,'asset_id':A,'state':'succeeded','from_ms':0,'to_ms':40000,'result':{'file_size_bytes':len(media),'sha256':'0'*64 if fault=='hash' else digest}}}).encode())
  def log_message(self,*args):pass
 server=ThreadingHTTPServer(('127.0.0.1',0),Handler)
 thread=threading.Thread(target=server.serve_forever,daemon=True);thread.start()
 monkeypatch.setattr(cloud,'_connection',lambda _: (f'http://127.0.0.1:{server.server_port}/api/v1/account/cloud','mvs_synthetic'))
 out=tmp_path/'watch.mp4'
 try:result=CliRunner().invoke(cli,['cloud','watch-show',A,J,'--out',str(out)])
 finally:server.shutdown();server.server_close();thread.join()
 if fault is None:
  assert result.exit_code==0,result.output
  assert out.read_bytes()==media
  assert json.loads(result.output)['file_saved'] is True
 else:
  assert result.exit_code==1,result.output
  assert not out.exists()
 assert not list(tmp_path.glob('*.part'))
 assert all(auth=='Bearer mvs_synthetic' for path,auth,_ in seen if path!='/storage')
 assert all(auth is None and marker is None for path,auth,marker in seen if path=='/storage')
