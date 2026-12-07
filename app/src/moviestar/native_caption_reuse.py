"""Disposable caption candidates from completed requests; copies keep ownership local."""
from concurrent.futures import ThreadPoolExecutor
from hashlib import sha256
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import threading
from time import perf_counter

MAX_JOBS = 8
MAX_BYTES = 32 * 1024 * 1024
MAX_FILES = 8192
LOOKUP_SECONDS = .5
MISS_REASONS = frozenset({
    'cold_cache',
    'candidate_mismatch',
    'candidate_copy_failed',
    'environment_changed',
    'environment_unstable',
    'fingerprint_unavailable',
    'missing_tool',
    'timeout_ffmpeg',
    'timeout_fc_list',
    'timeout_fc_conflist',
    'timeout_discovery',
    'timeout_stat',
    'timeout_budget',
    'tool_error',
    'inventory_unavailable',
    'inventory_too_large',
    'stat_error',
})
_FINGERPRINT_STATE = threading.local()


def digest(value):
    return sha256(json.dumps(value,sort_keys=True,separators=(',',':')).encode()).hexdigest()


def file_stamp(path):
    raw=str(path) if isinstance(path,Path) else str(Path(path))
    s=os.stat(raw)
    return [raw,os.path.realpath(raw),s.st_dev,s.st_ino,s.st_size,s.st_mtime_ns,s.st_ctime_ns]


def _coretext_fonts():
    """Include fonts activated outside Fontconfig on macOS, without a dependency."""
    import ctypes as c
    core=c.CDLL('/System/Library/Frameworks/CoreText.framework/CoreText')
    cf=c.CDLL('/System/Library/Frameworks/CoreFoundation.framework/CoreFoundation')
    core.CTFontManagerCopyAvailableFontURLs.restype=c.c_void_p
    cf.CFArrayGetCount.argtypes=[c.c_void_p];cf.CFArrayGetCount.restype=c.c_long
    cf.CFArrayGetValueAtIndex.argtypes=[c.c_void_p,c.c_long];cf.CFArrayGetValueAtIndex.restype=c.c_void_p
    cf.CFURLGetFileSystemRepresentation.argtypes=[c.c_void_p,c.c_bool,c.c_void_p,c.c_long]
    cf.CFURLGetFileSystemRepresentation.restype=c.c_bool
    cf.CFRelease.argtypes=[c.c_void_p]
    array=core.CTFontManagerCopyAvailableFontURLs()
    if not array:raise ValueError('Font inventory unavailable')
    try:
        count=cf.CFArrayGetCount(array)
        if count>MAX_FILES:raise ValueError('Font inventory too large')
        paths=[]
        data=c.create_string_buffer(65536)
        for i in range(count):
            if not cf.CFURLGetFileSystemRepresentation(cf.CFArrayGetValueAtIndex(array,i),True,data,len(data)):
                raise ValueError('Font inventory unavailable')
            paths.append(Path(os.fsdecode(data.value)))
        return paths
    finally:cf.CFRelease(array)


def _tool(args,deadline):
    remaining=deadline-perf_counter()
    if remaining<=0:raise subprocess.TimeoutExpired(args,LOOKUP_SECONDS)
    return subprocess.run(args,capture_output=True,text=True,check=True,timeout=remaining).stdout


def _timeout_reason(exc):
    cmd=exc.cmd[0] if isinstance(exc.cmd,(list,tuple)) and exc.cmd else ''
    name=os.path.basename(str(cmd))
    if name=='fc-list':return 'timeout_fc_list'
    if name=='fc-conflist':return 'timeout_fc_conflist'
    return 'timeout_ffmpeg'


def _timed_call(fn,*args):
    started=perf_counter()
    return fn(*args),perf_counter()-started


def _budget_timeout_reason(ffmpeg_s,discovery_s,stat_s):
    total=max(ffmpeg_s,discovery_s)+stat_s
    if total<=0:return 'timeout_budget'
    ranked=sorted(
        (('timeout_ffmpeg',ffmpeg_s),('timeout_discovery',discovery_s),('timeout_stat',stat_s)),
        key=lambda item:item[1],reverse=True)
    # Attribute to one stage only when it consumed >=60% of the sequential
    # wall budget and clearly led the runner-up; otherwise report budget exhaustion.
    if ranked[0][1]>=total*0.6 and ranked[0][1]>=ranked[1][1]*1.25:
        return ranked[0][0]
    return 'timeout_budget'


def _font_dependencies(jobs,deadline=None):
    deadline=perf_counter()+LOOKUP_SECONDS if deadline is None else deadline
    # Fontconfig controls aliases/fallback on Linux and may also be used by a
    # macOS FFmpeg build. Unknown inventories disable reuse, never painting.
    if sys.platform!='darwin' and not sys.platform.startswith('linux'):
        raise ValueError('Unknown font provider')
    with ThreadPoolExecutor(max_workers=2) as pool:
        listed_future=pool.submit(_tool,['fc-list','-f','%{file}\\n'],deadline)
        config_future=pool.submit(_tool,['fc-conflist'],deadline)
        paths=set(_coretext_fonts()) if sys.platform=='darwin' else set()
        for job in jobs:
            for plan in job['plans']:
                font=Path(plan['font']['path']);paths.add(font)
                # libass loads the entire supplied fontsdir, not only one font.
                paths.update(p for p in font.parent.iterdir()if p.is_file())
        listed=listed_future.result()
        config=config_future.result()
    font_paths={Path(p)for p in listed.splitlines()if p}
    if not font_paths:raise ValueError('Font inventory unavailable')
    paths.update(font_paths)
    for line in config.splitlines():
        if not line.startswith(('+ ','- ')):raise ValueError('Unknown font configuration inventory')
        path=Path(line[2:].split(': ',1)[0])
        if not path.is_absolute():raise ValueError('Unknown font configuration path')
        paths.add(path)
    if len(paths)>MAX_FILES:raise ValueError('Font inventory too large')
    return paths


def environment_fingerprint(jobs):
    """Fixed renderer/runtime plus complete discovered font/config file identities."""
    _FINGERPRINT_STATE.reason=None
    try:
        if not shutil.which('fc-list') or not shutil.which('fc-conflist'):
            _FINGERPRINT_STATE.reason='missing_tool'
            return None
        import av
        import numpy
        executable=shutil.which('ffmpeg')
        if executable is None:
            _FINGERPRINT_STATE.reason='missing_tool'
            return None
        deadline=perf_counter()+LOOKUP_SECONDS
        with ThreadPoolExecutor(max_workers=1) as pool:
            version_future=pool.submit(_timed_call,_tool,[executable,'-version'],deadline)
            deps_started=perf_counter()
            files=set(_font_dependencies(jobs,deadline))
            deps_elapsed=perf_counter()-deps_started
            version,ffmpeg_elapsed=version_future.result()
        extra_started=perf_counter()
        files.update(p for p in Path(__file__).parent.iterdir()if p.suffix in ('.py','.mjs'))
        files.add(Path(executable))
        ordered=sorted(files)
        discovery_elapsed=deps_elapsed+(perf_counter()-extra_started)
        if perf_counter()>deadline:
            _FINGERPRINT_STATE.reason=_budget_timeout_reason(ffmpeg_elapsed,discovery_elapsed,0.0)
            return None
        # Same-path/same-size replacements with restored mtime still change
        # inode/ctime. A symlink's resolved destination is part of the stamp.
        stamps=[]
        stat_started=perf_counter()
        for path in ordered:
            if perf_counter()>deadline:
                _FINGERPRINT_STATE.reason=_budget_timeout_reason(
                    ffmpeg_elapsed,discovery_elapsed,perf_counter()-stat_started)
                return None
            stamps.append(file_stamp(path))
        environment={k:v for k,v in os.environ.items()if k.startswith(('FONTCONFIG_','FC_','ASS_','LC_','DYLD_','LD_'))
            or k in {'LANG','HOME','XDG_CONFIG_HOME','XDG_DATA_HOME','XDG_DATA_DIRS','FREETYPE_PROPERTIES'}}
        return digest([version,stamps,environment,sys.version,av.__version__,av.library_versions,numpy.__version__])
    except subprocess.TimeoutExpired as exc:
        _FINGERPRINT_STATE.reason=_timeout_reason(exc)
        return None
    except subprocess.SubprocessError:
        _FINGERPRINT_STATE.reason='tool_error'
        return None
    except ValueError as exc:
        _FINGERPRINT_STATE.reason='inventory_too_large' if 'too large' in str(exc) else 'inventory_unavailable'
        return None
    except (OSError,AttributeError):
        _FINGERPRINT_STATE.reason='stat_error'
        return None


def job_key(job,packet,environment):
    if environment is None:return None
    packets=packet if isinstance(packet,list) else [packet]
    visual=[{k:p[k]for k in ('range','canvas','fps','initial','media','samples')}for p in packets]
    # Compile the current snapshot first; audio intent and revision identity
    # cannot invalidate identical pixels. Visual/range changes are conservative
    # misses even where a particular caption happens to look the same.
    return digest([job,visual,environment])


def copy_candidate(record,directory,count):
    """Validate every byte and copy; a disappearing old request is just a miss."""
    try:
        if not isinstance(record,dict) or len(record['files'])!=count:return None
        directory.mkdir()
        outputs=[];total=0
        for i,item in enumerate(record['files']):
            source=Path(item['path'])
            if source.is_symlink() or source.parent.is_symlink() or source.parent.parent.is_symlink():
                raise ValueError('Caption candidate ownership changed')
            if source.stat().st_size>MAX_BYTES-total:raise ValueError('Caption candidate too large')
            with source.open('rb') as stream:data=stream.read(MAX_BYTES-total+1)
            total+=len(data)
            if total>MAX_BYTES or len(data)!=item['bytes'] or sha256(data).hexdigest()!=item['sha256']:
                raise ValueError('Caption candidate no longer matches')
            if not data.startswith(b'\x89PNG\r\n\x1a\n'):raise ValueError('Caption candidate is not PNG')
            rect=item['rect']
            if set(rect)!={'x','y','width','height'} or any(type(v)is not int or v<0 for v in rect.values()) or not rect['width'] or not rect['height']:
                raise ValueError('Invalid caption rectangle')
            target=directory/f'state-{i+1:03d}.png';target.write_bytes(data)
            outputs.append((target,dict(rect)))
        return outputs
    except (OSError,ValueError,TypeError,KeyError):
        shutil.rmtree(directory,ignore_errors=True)
        return None


def describe(paths):
    files=[];total=0
    for path,rect in paths:
        if path.stat().st_size>MAX_BYTES-total:return None
        data=path.read_bytes();total+=len(data)
        if total>MAX_BYTES:return None
        files.append({'path':str(path),'rect':dict(rect),'bytes':len(data),'sha256':sha256(data).hexdigest()})
    return {'files':files,'bytes':total}


class CaptionCandidates:
    """References only: no shared artifacts, and never more than 8 jobs / 32 MiB."""
    def __init__(self):self.entries={}

    def prune(self):
        def available(record):
            try:return all(Path(f['path']).is_file()for f in record['files'])
            except (OSError,ValueError,TypeError,KeyError):return False
        self.entries={k:v for k,v in self.entries.items()if available(v)}

    def snapshot(self):
        self.prune()
        return dict(self.entries)

    def accept(self,records,folder):
        if not isinstance(records,dict):return
        for key,record in list(records.items())[:MAX_JOBS]:
            try:
                if not re.fullmatch('[a-f0-9]{64}',key):continue
                files=record['files']
                if not isinstance(files,list) or not 0<len(files)<=600:continue
                total=0;safe=[]
                for item in files:
                    path=Path(item['path'])
                    if (path.parent.parent!=folder or not path.resolve().is_relative_to(folder.resolve())
                            or path.is_symlink() or path.parent.is_symlink()
                            or not re.fullmatch('captions-[a-f0-9]{24}',path.parent.name)
                            or path.suffix!='.png' or not path.is_file()):
                        raise ValueError('Caption candidate outside its request')
                    if type(item['bytes'])is not int or item['bytes']!=path.stat().st_size:raise ValueError('Invalid caption size')
                    total+=item['bytes'];safe.append(dict(item))
                if total>MAX_BYTES:continue
                entry={'files':safe,'bytes':total}
                env=record.get('environment')
                if isinstance(env,str) and re.fullmatch('[a-f0-9]{64}',env):
                    entry['environment']=env
                self.entries.pop(key,None);self.entries[key]=entry
                while len(self.entries)>MAX_JOBS or sum(x['bytes']for x in self.entries.values())>MAX_BYTES:
                    self.entries.pop(next(iter(self.entries)))
            except (OSError,ValueError,TypeError,KeyError):continue
        self.prune()


def prepare_jobs(jobs,contexts,folder,candidates,timing):
    from moviestar.native_captions import paint_plane
    from moviestar.preview_timing import phase
    stats={'hits':0,'misses':0,'copied_bytes':0,'eligible_jobs':0,'candidates':len(candidates)}
    if not jobs:return {},{},stats
    with phase(timing,'caption_reuse_check'):
        _FINGERPRINT_STATE.reason=None
        environment=environment_fingerprint(list(jobs.values()))
        pre_reason=_FINGERPRINT_STATE.reason
    outputs={};keys={};hits=set();copy_failed=False
    for identity,job in jobs.items():
        keys[identity]=job_key(job,contexts[identity],environment)
        directory=folder/('captions-'+identity)
        paths=None
        if keys[identity] and keys[identity] in candidates:
            with phase(timing,'caption_reuse_copy'):
                paths=copy_candidate(candidates[keys[identity]],directory,len(job['frames']))
            if paths is None:copy_failed=True
        if paths is None:
            with phase(timing,'caption_paint'):paths=paint_plane(job,directory)
        else:hits.add(identity)
        outputs[identity]=paths
    post_reason=None;after=None
    with phase(timing,'caption_reuse_check'):
        if environment is not None:
            _FINGERPRINT_STATE.reason=None
            after=environment_fingerprint(list(jobs.values()))
            post_reason=_FINGERPRINT_STATE.reason
        stable=environment is not None and after==environment
    if not stable:
        # A font/config/tool change during copy is a miss. Repaint hit jobs
        # normally and publish no new candidates from this unstable request.
        for identity in hits:
            shutil.rmtree(folder/('captions-'+identity),ignore_errors=True)
            with phase(timing,'caption_paint'):
                outputs[identity]=paint_plane(jobs[identity],folder/('captions-'+identity))
        hits.clear()
    records={}
    if stable:
        for identity,paths in outputs.items():
            item=describe(paths)
            if item is not None:
                item['environment']=environment
                records[keys[identity]]=item
    misses=len(jobs)-len(hits)
    stats.update(hits=len(hits),misses=misses,eligible_jobs=len(records),
        copied_bytes=sum(p.stat().st_size for identity in hits for p,_ in outputs[identity]))
    if misses:
        if environment is None:
            reason=pre_reason or 'fingerprint_unavailable'
        elif not stable:
            reason=(post_reason or 'fingerprint_unavailable') if after is None else 'environment_unstable'
        elif copy_failed:
            reason='candidate_copy_failed'
        elif not candidates:
            reason='cold_cache'
        else:
            candidate_envs={rec.get('environment') for rec in candidates.values()
                if isinstance(rec,dict) and isinstance(rec.get('environment'),str)}
            if candidate_envs and environment not in candidate_envs:
                reason='environment_changed'
            else:
                reason='candidate_mismatch'
        if reason in MISS_REASONS:
            stats['miss_reason']=reason
    return outputs,records,stats
