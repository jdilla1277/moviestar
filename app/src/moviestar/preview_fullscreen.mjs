// Presentation only: the fullscreen root owns every player and its controls.
const preview=document.getElementById('preview'),stage=document.getElementById('stage');
const button=document.getElementById('fullscreen'),error=document.getElementById('fullscreen-error');
function fit(){
  if(document.body.dataset.previewMode==='native')return;
  const fullscreen=document.fullscreenElement===preview;
  const video=stage.querySelector('video:not(.pending)'),area=stage.parentElement;
  if(!video?.videoWidth||!video.videoHeight)return;
  const css=getComputedStyle(area);
  const width=area.clientWidth-parseFloat(css.paddingLeft)-parseFloat(css.paddingRight);
  const top=stage.getBoundingClientRect().top+window.scrollY;
  const height=fullscreen?area.clientHeight:Math.max(140,Math.min(720,window.innerHeight-top-60));
  const scale=Math.min(width/video.videoWidth,height/video.videoHeight);
  stage.style.width=video.videoWidth*scale+'px';stage.style.height=video.videoHeight*scale+'px';
  stage.style.aspectRatio=`${video.videoWidth}/${video.videoHeight}`;
}
function sync(){
  const active=document.fullscreenElement===preview;
  button.textContent=active?'Exit fullscreen':'Fullscreen';
  button.setAttribute('aria-pressed',String(active));fit();
}
if(!document.fullscreenEnabled||!preview.requestFullscreen){
  button.disabled=true;button.title='Fullscreen is unavailable in this browser.';
}
button.addEventListener('click',async()=>{
  error.textContent='';
  try{
    if(document.fullscreenElement===preview)await document.exitFullscreen();
    else await preview.requestFullscreen();
  }catch{error.textContent='Fullscreen could not open. Try the Fullscreen button again.';}
  finally{sync();}
});
document.addEventListener('fullscreenchange',sync);
new ResizeObserver(fit).observe(stage.parentElement);
new MutationObserver(fit).observe(stage,{childList:true,subtree:true,attributes:true,attributeFilter:['class']});
window.addEventListener('resize',fit);
sync();
