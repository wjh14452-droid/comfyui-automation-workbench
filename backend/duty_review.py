"""Local, bounded uniform screening. Never write into the source clip.
Only repeated, high-confidence marks on dark workwear prevent auto-selection.
Unknown pixels are not a visual approval of a clip.
"""
from pathlib import Path
import json, subprocess

def shot_windows(request):
    try:
        raw = (request.get('prompt_assembly') or {}).get('raw_prompt')
        wire = json.loads(raw) if isinstance(raw, str) else raw
        marks = (wire or {}).get('navy_wardrobe_shots') or {}
        shots = (request.get('segment') or {}).get('shots') or []
        return [(index, float(s['start']), float(s['end'])) for index, s in enumerate(shots, 1)
                if str(index) in marks and float(s['end']) > float(s['start'])]
    except (ValueError, KeyError, TypeError, AttributeError):
        return []

def review(job, path):
    req = job.get('request') or {}
    if job.get('media_mode') != 'real':
        return
    bounds = shot_windows(req.get('original_request') or req)
    if not bounds:
        return
    try:
        from .local_companions import STTN_PYTHON
        python = STTN_PYTHON
        if not python.is_file():
            return {'state':'unavailable', 'reason':'runtime'}
        proc = subprocess.run([str(python), '-I','-B','-X','utf8',str(Path(__file__).resolve()),
                               str(path),json.dumps(bounds)], capture_output=True,timeout=24,
                              creationflags=getattr(subprocess,'CREATE_NO_WINDOW',0))
        if proc.returncode == 0:
            return json.loads(proc.stdout)
    except (OSError, ValueError, ImportError, KeyError, subprocess.SubprocessError):
        pass
    return {'state':'unavailable', 'reason':'decode'}

def markers(frame, cv, np):
    # Sample on a fixed long side. Aspect is preserved for horizontal clips.
    scale = 720/max(frame.shape[:2])
    f = cv.resize(frame, None, fx=scale,fy=scale,interpolation=cv.INTER_AREA)
    b,g,r = cv.split(f.astype('int16'))
    h,w = b.shape
    navy = (g<65)&(r<61)&(b>r+5)&(b>g+2)&(b<98)
    red = (r>121)&(r-g>68)&(r-b>76)
    silver = (g>63)&(g<186)&(abs(g-b)<15)&(abs(g-r)<14)
    for code,mask in [('red_tab',red), ('grey_band',silver)]:
        stats = cv.connectedComponentsWithStats(mask.astype('uint8'))[2]
        for x,y,a,d,count in stats[1:]:
            if not (x>6 and x+a+6<w and y>h*.19 and y+d<h*.85): continue
            if code=='red_tab':
                if not (5<=a<=44 and 3<=d<=21 and 1.35<=a/d<=3.6 and count>=.60*a*d): continue
                px,py=max(5,a//2),max(5,d)
                block = navy[y-py:y+d+py,x-px:x+a+px]
                if block.size==0 or block.mean()<.50: continue
                if min(navy[y-py:y,x:x+a].mean(),navy[y+d:y+d+py,x:x+a].mean())<.45: continue
            else:
                if not (21<=a<=134 and 4<=d<=24 and a/d>=3 and .40*a*d<=count<=.99*a*d):continue
                if min(navy[y-7:y,x+2:x+a-2].mean(),navy[y+d:y+d+7,x+2:x+a-2].mean())<.56:continue
            yield code, int(x+a//2), int(y+d//2)

def scan(path,bounds):
    import cv2 as cv
    import numpy as np
    cv.setNumThreads(1)
    cap=cv.VideoCapture(str(path),cv.CAP_FFMPEG,[cv.CAP_PROP_N_THREADS,1])
    try:
        fps=cap.get(cv.CAP_PROP_FPS)
        if not cap.isOpened() or not 1<=fps<=120: raise ValueError('fps')
        stride=max(1,round(fps/4))
        seen=0
        evidence={}
        for i in range(min(int(cap.get(cv.CAP_PROP_FRAME_COUNT)),int(30*fps))):
            if not cap.grab():break
            if i%stride: continue
            t=round(i/fps,3)
            shot=next((k for k,start,end in bounds if start<=t<end),None)
            if shot is None:continue
            ok,f=cap.retrieve()
            if not ok:continue
            seen+=1
            for code,x,y in markers(f,cv,np):
                evidence.setdefault((shot,code),[]).append((t,x,y))
        hits=[]
        for (shot,code), points in evidence.items():
            # Repeated points must move like one item, within the same cut.
            best=[]
            chains=[]
            for p in points:
                prior=max((c for c in chains if 0<p[0]-c[-1][0]<=.55
                           and abs(c[-1][1]-p[1])<=35 and abs(c[-1][2]-p[2])<=38),key=len,default=[])
                chain=prior+[p]
                chains.append(chain)
                if len(chain)>len(best):best=chain
            if len(best)>=4:
                hits.append(dict(shot=shot,code=code,seconds=[p[0] for p in best]))
        return {'state':'flagged' if hits else ('no_match' if seen else 'unavailable'),
                'samples':seen,'evidence':hits,'detector':'plain_navy_v1'}
    finally:
        cap.release()

if __name__=='__main__':
    import sys
    print(json.dumps(scan(sys.argv[1],json.loads(sys.argv[2]))))
