"""The shipped native viewer must fit the complete authored canvas on screen."""
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from importlib.resources import files
import json
from pathlib import Path
import subprocess
import threading

import pytest
from moviestar.spatial_layout import browser_available, _chrome_path


@pytest.mark.skipif(not browser_available(), reason='Chrome and Node required')
@pytest.mark.parametrize('canvas', [(360, 640), (1280, 720), (1080, 1920), (1920, 1080)])
def test_native_viewer_fits_and_centers_canvas_on_resize(tmp_path, canvas):
    width, height = canvas
    item = {'request_id': 'viewport', 'state_id': 'sha256:'+'a'*64,
            'status': 'ready', 'requested_at': 1, 'range': {'from': 0, 'to': 5}}
    packet = {**item, 'canvas': {'width': width, 'height': height}, 'fps': 30}
    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *_): pass
        def do_GET(self):
            route = self.path.split('?', 1)[0].removeprefix('/projects/test/')
            kind = 'text/html'
            if route == '':
                body = files('moviestar').joinpath('preview_viewer.html').read_text().replace('data-preview-mode="rendered"', 'data-preview-mode="native"').encode()
            elif route in {'preview_native.mjs', 'preview_fullscreen.mjs'}:
                body = files('moviestar').joinpath(route).read_bytes(); kind = 'text/javascript'
            elif route == 'state':
                body = json.dumps({'mode': 'native', 'latest': item, 'displayed': item, 'history': [item]}).encode(); kind = 'application/json'
            elif route == 'stage':
                body = ('<style>body{margin:0;background:#16307d}</style><script>window.moviestarLiveStage={packet:'+json.dumps(packet)+',ready:Promise.resolve(),metrics:{finished:false},time:0,pause(){},dispose(){},play:async function(){this.played=true},seek:async()=>{}};</script>').encode()
            elif route.startswith('fonts/'):
                body = files('moviestar').joinpath(route).read_bytes(); kind = 'font/ttf'
            else: self.send_error(404); return
            self.send_response(200); self.send_header('Content-Type', kind); self.send_header('Content-Length', str(len(body))); self.end_headers(); self.wfile.write(body)
    server = ThreadingHTTPServer(('127.0.0.1', 0), Handler)
    thread = threading.Thread(target=server.serve_forever, daemon=True); thread.start()
    try:
        helper = (Path(__file__).parents[2]/'experiments/live_browser_preview/browser.mjs').as_uri()
        script = r'''
import assert from 'node:assert/strict';
const {Browser}=await import(HELPER),b=await Browser.launch(CHROME,OUT);
try{
 await b.send('Emulation.setEmulatedMedia',{features:[{name:'prefers-color-scheme',value:'light'}]});
 for(const [width,height] of [[1280,900],[390,844],[360,800],[1440,1000]]){
  await b.send('Emulation.setDeviceMetricsOverride',{width,height,deviceScaleFactor:1,mobile:false});
  if(!await b.evaluate('Boolean(window.movieStarPreview)'))await b.send('Page.navigate',{url:URL});
  await b.wait('window.movieStarPreview?.is_current',10000);
  await b.evaluate('document.fonts.ready');
  await new Promise(r=>setTimeout(r,100));
  const box=await b.evaluate(`(()=>{const stage=document.getElementById('stage'),frame=stage.querySelector('iframe:not(.pending)'),s=stage.getBoundingClientRect(),f=frame.getBoundingClientRect();return{stage:{x:s.x,y:s.y,width:s.width,height:s.height,bottom:s.bottom,right:s.right},frame:{width:f.width,height:f.height},viewport:{width:innerWidth,height:innerHeight}};})()`);
  assert.ok(box.stage.bottom<=height-20,'Complete canvas fits below the controls');
  assert.ok(box.stage.x>=0&&box.stage.right<=width,'No horizontal overflow');
  assert.ok(Math.abs(box.stage.x+box.stage.width/2-width/2)<=2,'Preview is centered');
  assert.ok(Math.abs(box.frame.width/box.frame.height-CANVAS[0]/CANVAS[1])<.001,'Authored picture proportions survive resize');
  assert.ok(box.frame.height<=box.stage.height+1,'Full frame is visible');
  const presentation=await b.evaluate(`(()=>{const stage=document.getElementById('stage').getBoundingClientRect(),controls=document.getElementById('native-controls').getBoundingClientRect();return{scheme:getComputedStyle(document.documentElement).colorScheme,background:getComputedStyle(document.documentElement).backgroundColor,controlsTop:controls.top,controlsBottom:controls.bottom,stageBottom:stage.bottom,overflow:document.documentElement.scrollWidth>innerWidth,diagnosticsOpen:document.querySelector('.diagnostics').open};})()`);
  assert.equal(presentation.scheme,'dark','Preview starts dark even with a light system preference');
  assert.notEqual(presentation.background,'rgb(255, 255, 255)');
  assert.ok(presentation.controlsTop>=presentation.stageBottom,'Transport sits below the picture');
  assert.ok(presentation.controlsBottom<=height,'Transport remains in the viewport');
  assert.equal(presentation.overflow,false,'Mobile controls do not cause horizontal scrolling');
  assert.equal(presentation.diagnosticsOpen,false,'Technical detail is secondary by default');
  const account=await b.evaluate(`Array.from(document.querySelectorAll('.topbar nav a')).filter(a=>['Log in','Create account'].includes(a.textContent)).map(a=>({text:a.textContent,href:a.href,target:a.target,visible:a.getBoundingClientRect().width>0}))`);
  assert.deepEqual(account,[{text:'Log in',href:'https://trymoviestar.com/account',target:'_blank',visible:true},{text:'Create account',href:'https://trymoviestar.com/account/sign-up',target:'_blank',visible:true}]);
 }
 await b.evaluate(`window.versionChanges=0;document.getElementById('version').focus();window.versionObserver=new MutationObserver(()=>window.versionChanges++);versionObserver.observe(document.getElementById('version'),{childList:true,subtree:true});`);
 await new Promise(resolve=>setTimeout(resolve,1000));
 assert.equal(await b.evaluate('window.versionChanges'),0,'Unchanged polls preserve a focused version picker');
 await b.send('Emulation.setDeviceMetricsOverride',{width:Math.max(1280,CANVAS[0]+100),height:1000,deviceScaleFactor:1,mobile:false});
 await b.expandReferenceShell();
 // Match the real reference drivers' explicit 1:1 override. CSS width alone
 // must not be silently reduced by a flex container, including at HD sizes.
 await b.evaluate(`(()=>{const stage=document.getElementById('stage'),style=document.createElement('style');style.textContent='#stage{max-width:none!important;width:'+(${CANVAS[0]}+stage.offsetWidth-stage.clientWidth)+'px!important}';document.head.append(style);})()`);
 await b.evaluate('new Promise(resolve=>requestAnimationFrame(()=>requestAnimationFrame(resolve)))');
 await new Promise(resolve=>setTimeout(resolve,100));
 const raster=await b.evaluate(`(()=>{const rect=document.querySelector('#stage iframe:not(.pending)').getBoundingClientRect();return{width:rect.width,height:rect.height};})()`);
 assert.deepEqual(raster,{width:CANVAS[0],height:CANVAS[1]},'Authored raster stays at 1x under the reference override');
 const clipped=await b.evaluate(`(()=>{const frame=document.querySelector('#stage iframe:not(.pending)').getBoundingClientRect();return Array.from(document.querySelectorAll('#preview,#stage-area')).some(node=>{const r=node.getBoundingClientRect();return ['hidden','clip'].includes(getComputedStyle(node).overflowX)&&(frame.left<r.left||frame.right>r.right);});})()`);
 assert.equal(clipped,false,'Reference picture edges remain visible inside clipping ancestors');
 await b.click('#play');
 await b.wait('window.movieStarPreview.stage.played === true',1000);
 const afterClick=await b.evaluate(`(()=>{const rect=document.querySelector('#stage iframe:not(.pending)').getBoundingClientRect();return{width:rect.width,height:rect.height};})()`);
 assert.deepEqual(afterClick,raster,'Reaching below-picture transport preserves the reference raster');
}finally{await b.close();}
'''
        prefix = ''.join('const '+k+'='+json.dumps(v)+';\n' for k,v in {'HELPER': helper, 'CHROME': str(_chrome_path()), 'OUT': str(tmp_path/'browser'), 'URL': f'http://127.0.0.1:{server.server_port}/projects/test/', 'CANVAS': canvas}.items())
        result = subprocess.run(['node', '--input-type=module', '-e', prefix+script], capture_output=True, text=True, timeout=35)
        assert result.returncode == 0, result.stdout+result.stderr
    finally:
        server.shutdown(); server.server_close(); thread.join(timeout=5)
