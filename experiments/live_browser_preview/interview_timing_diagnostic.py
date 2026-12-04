"""Retain one strict control and one instrumented interview-cut trial, in order."""
import argparse
from hashlib import sha256
import json
import os
from pathlib import Path
import subprocess
import sys
import time


def run_pair(out, *, driver=None, timeout_s=240):
    out=Path(out).resolve();out.mkdir(parents=True,exist_ok=False)
    driver=driver or [sys.executable,str(Path(__file__).with_name('interview_benchmark.py'))]
    result={'purpose':'diagnostic comparison; never replaces acceptance',
            'revision':os.environ.get('GITHUB_SHA'),'trials':[],'exit_code':0}
    for label,trace in [('control-trace-off','0'),('diagnostic-trace-on','1')]:
        command=[*driver,'--scene','all','--canvas','1920x1080','--history','50',
                 '--capture-pcm','--out',str(out/label)]
        started=time.monotonic()
        record={'label':label,'priority_trace':trace,'command':command,'timeout_s':timeout_s}
        with (out/(label+'.log')).open('w') as log:
            try:
                completed=subprocess.run(command,env={**os.environ,'MOVIESTAR_BROWSER_PRIORITY_TRACE':trace},
                    stdout=log,stderr=subprocess.STDOUT,timeout=timeout_s)
                record['exit_code']=completed.returncode
            except subprocess.TimeoutExpired:
                record.update(exit_code=None,error='diagnostic outer deadline exceeded')
            except OSError as exc:
                record.update(exit_code=None,error=str(exc))
        record['elapsed_s']=time.monotonic()-started
        project=out/label/'history-50/project'
        record['media_sha256']={p.name:sha256(p.read_bytes()).hexdigest()
                               for p in sorted(project.glob('*.mp4'))}
        result['trials'].append(record)
        if record['exit_code']!=0:
            result['exit_code']=1
        # Persist the first outcome before the second trial, including failure.
        (out/'comparison.json').write_text(json.dumps(result,indent=2))
    media=[r['media_sha256']for r in result['trials']]
    result['generated_media_identical']=media[0]==media[1] if all(media) else None
    (out/'comparison.json').write_text(json.dumps(result,indent=2))
    return result


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--out',type=Path,required=True)
    args=parser.parse_args()
    if args.out.exists():parser.error('--out must be new; retain previous evidence')
    result=run_pair(args.out)
    print(json.dumps(result))
    return result['exit_code']


if __name__=='__main__':
    raise SystemExit(main())
