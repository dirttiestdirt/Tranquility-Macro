import tkinter as tk
from tkinter import ttk, messagebox
import os, signal, atexit
import subprocess as sp
import threading, time, json, io, queue, shutil
from pathlib import Path
from PIL import Image
import numpy as np

CONFIG = Path.home() / '.config/tranquility.json'
KEYS = [32, 33, 36, 37]
NAMES = ['D','F','J','K']
COLORS = ['#62e7ef','#a58aff','#ffe795','#ff83c5']
BG, PANEL, FG = '#11121a','#1c1e2a','#eeeefa'
TOL = 40
FPS = 120
COOLDOWN = .045
# Trigger this many milliseconds earlier to compensate for input latency.
LEAD_MS = 75
# Negative values move the hit point upward (earlier).
OFFSET_PX = -15
cfg = {'lanes':None,'targets':None,'picked_colors':{}}
try:
    data = json.loads(CONFIG.read_text())
    cfg.update({k:data[k] for k in cfg if k in data})
except (OSError, ValueError, TypeError):
    pass
stop = threading.Event()
events = queue.Queue()
worker = None
root = tk.Tk(className='Tranquility')
root.title('Tranquility')
root.geometry('460x440')
root.configure(bg=BG)
style = ttk.Style()
style.theme_use('clam')
style.configure('TFrame',background=BG)
style.configure('TLabel',background=BG,foreground=FG,font=('Sans',11))
style.configure('TButton',background=PANEL,foreground=FG,padding=8)
main = ttk.Frame(root,padding=16)
main.pack(fill='both',expand=True)
tk.Label(main,text='Tranquility',bg=BG,fg='#c1acff',font=('Sans',23,'bold')).pack(anchor='w')
status = tk.StringVar(value='Ready')
fps = tk.StringVar(value='Capture: idle')
cal = tk.StringVar()
lamps, swatches = [], []
def save():
    CONFIG.parent.mkdir(parents=True,exist_ok=True)
    CONFIG.write_text(json.dumps(cfg))
def refresh():
    cal.set('Lanes: '+('saved' if cfg['lanes'] else 'unset')+'   /   Targets: '+('saved' if cfg['targets'] else 'unset'))
def busy():
    return worker is not None and worker.is_alive()
def select(kind):
    if busy(): return
    root.withdraw(); root.update(); time.sleep(.25)
    try:
        p = sp.run(['slurp','-f','%x %y %w %h'],capture_output=True,text=True)
        if p.returncode == 0:
            box = list(map(int,p.stdout.split()))
            if len(box)==4 and min(box[2:])>0:
                cfg[kind]=box; save(); refresh()
    except Exception as e: status.set(str(e))
    finally: root.deiconify()
def pick(i):
    if busy(): return
    root.withdraw(); root.update(); time.sleep(.25)
    try:
        p=sp.run(['slurp','-p','-f','%x %y'],capture_output=True,text=True)
        if p.returncode: return
        x,y=map(int,p.stdout.split())
        raw=sp.check_output(['grim','-s','1','-g',f'{x},{y} 1x1','-'])
        rgb=Image.open(io.BytesIO(raw)).convert('RGB').getpixel((0,0))
        cfg['picked_colors'][str(i)]=list(rgb); save()
        swatches[i].configure(bg='#%02x%02x%02x'%rgb,fg='#111111')
        status.set(NAMES[i]+' saved')
    except Exception as e: status.set(str(e))
    finally: root.deiconify()
for label,kind in [('Select lane area','lanes'),('Select hit circles','targets')]:
    ttk.Button(main,text=label,command=lambda k=kind:select(k)).pack(fill='x',pady=3)
ttk.Label(main,textvariable=cal).pack(); refresh()
ttk.Label(main,text='Pick each moving note outline color').pack(anchor='w',pady=(10,3))
row=ttk.Frame(main); row.pack(fill='x')
for i,name in enumerate(NAMES):
    rgb=cfg['picked_colors'].get(str(i))
    b=tk.Button(row,text=name,bg=('#%02x%02x%02x'%tuple(rgb) if rgb else PANEL),fg=FG,command=lambda i=i:pick(i))
    b.pack(side='left',fill='x',expand=True,padx=3); swatches.append(b)
row=ttk.Frame(main); row.pack(fill='x',pady=8)
for name,color in zip(NAMES,COLORS):
    b=tk.Label(row,text=name,bg=PANEL,fg=color,font=('Sans',14,'bold'))
    b.pack(side='left',fill='x',expand=True,padx=3); lamps.append(b)

def press(keys):
    args=['ydotool','key','-d','1']
    args += [f'{k}:1' for k in keys]+[f'{k}:0' for k in keys]
    p=sp.run(args,stdout=sp.DEVNULL,stderr=sp.PIPE,timeout=2)
    if p.returncode: raise RuntimeError('ydotool: '+p.stderr.decode(errors='replace').strip())

def run(s):
    try:
        lx,ly,lw,lh=s['lanes']; tx,ty,tw,th=s['targets']
        hit=ty+th/2+OFFSET_PX
        # Include the hit line, so notes do not disappear at the edge of capture.
        left=lx; top=ly; width=lw
        bottom=min(ly+lh, int(hit+th*.65))
        height=bottom-top
        if height<20 or width<20 or not top<hit<bottom:
            raise ValueError('Lane area must cover the falling notes and the hit line.')
        geom=f'{left},{top} {width}x{height}'
        colors=[np.array(s['picked_colors'][str(i)],dtype=np.int32) for i in range(4)]
        regions=[]
        for i in range(4):
            x=tx+tw*(i+.5)/4
            half=max(4,tw/4*.28)
            a=max(0,int(x-left-half)); b=min(width,int(x-left+half))
            if b<=a: raise ValueError('Lane area does not overlap the targets.')
            regions.append((a,b))
        tracks=[[] for _ in range(4)]; last=[0.]*4
        frames=0; start=time.monotonic(); last_ui=0
        while not stop.is_set():
            tick=time.monotonic()
            raw=sp.check_output(['grim','-t','ppm','-s','1','-g',geom,'-'],stderr=sp.PIPE,timeout=2)
            end=time.monotonic(); stamp=(tick+end)/2
            img=np.asarray(Image.open(io.BytesIO(raw)).convert('RGB'))
            keys=[]; active=[]
            for i,(a,b) in enumerate(regions):
                crop=img[:,a:b,:].astype(np.int32)

                # Primary detector: preserve the original exact RGB matching.
                diff=crop-colors[i]
                mask=np.sum(diff*diff,axis=2)<=TOL*TOL

                def extract_candidates(pixel_mask):
                    counts=pixel_mask.sum(axis=1)
                    rows=np.flatnonzero(counts>=max(2,int((b-a)*.08)))
                    found=[]
                    if len(rows):
                        for group in np.split(rows,np.where(np.diff(rows)>max(3,int(th*.12)))[0]+1):
                            lo,hi=int(group[0]),int(group[-1]); span=hi-lo+1
                            if span<max(3,th*.20) or span>th*2.2: continue
                            found.append(top+(lo+hi)/2)
                    return found

                candidates=extract_candidates(mask)

                # Storm fallback: accept brightness/shade changes without
                # changing the normal detector. This only runs when exact RGB
                # matching finds no note in this lane.
                if not candidates:
                    rgb=crop.astype(np.float32)
                    ref=colors[i].astype(np.float32)

                    # Normalize RGB intensity so lighter and darker shades of
                    # the sampled color remain recognizable.
                    sums=rgb.sum(axis=2,keepdims=True)
                    ref_sum=max(float(ref.sum()),1.0)
                    chroma=rgb/np.maximum(sums,1.0)
                    ref_chroma=ref/ref_sum
                    chroma_dist=np.sqrt(np.sum((chroma-ref_chroma)**2,axis=2))
                    shade_mask=(chroma_dist<=0.24) & (sums[:,:,0]>=24)

                    # A second, wider hue path handles the storm's warm tint,
                    # including much less saturated and dimmer outlines.
                    hsv=np.asarray(Image.fromarray(crop.astype(np.uint8)).convert('HSV'),dtype=np.uint8)
                    ref_hsv=np.asarray(Image.new('RGB',(1,1),tuple(int(v) for v in colors[i])).convert('HSV'),dtype=np.uint8)[0,0]
                    hue_delta=np.abs(hsv[:,:,0].astype(np.int16)-int(ref_hsv[0]))
                    hue_delta=np.minimum(hue_delta,256-hue_delta)
                    sat=hsv[:,:,1]
                    val=hsv[:,:,2]
                    hue_mask=(hue_delta<=32) & (sat>=18) & (val>=28)
                    storm_mask=shade_mask | hue_mask
                    candidates=extract_candidates(storm_mask)
                lane=[t for t in tracks[i] if stamp-t['time']<.18]
                used=set()
                for cy in sorted(candidates,reverse=True):
                    options=[]
                    for j,t in enumerate(lane):
                        if j in used: continue
                        dt=stamp-t['time']
                        pred=t['y']+t['v']*dt
                        err=abs(cy-pred)
                        if err<max(th*1.6,35): options.append((err,j))
                    if not options:
                        lane.append({'y':cy,'time':stamp,'v':0.,'seen':1,'fired':False})
                        used.add(len(lane)-1); continue
                    _,j=min(options); used.add(j); t=lane[j]
                    dt=stamp-t['time']
                    if dt>.002:
                        v=(cy-t['y'])/dt
                        if 25<v<5000:
                            t['v']=v if not t['v'] else .5*t['v']+.5*v
                    t['y']=cy; t['time']=stamp; t['seen']+=1
                for t in lane:
                    if t['fired'] or t['seen']<2 or t['v']<25: continue
                    age=end-t['time']
                    if age>.09: continue
                    predicted=t['y']+t['v']*age
                    eta=(hit-predicted)/t['v']
                    # Allow for input delivery and the next capture interval.
                    if -.06<=eta<=(.012 + LEAD_MS/1000) and end-last[i]>=COOLDOWN:
                        keys.append(KEYS[i]); last[i]=end; t['fired']=True
                tracks[i]=lane; active.append(bool(candidates))
            if keys and not stop.is_set(): press(list(dict.fromkeys(keys)))
            frames+=1
            now=time.monotonic()
            if now-last_ui>.08:
                events.put(('lanes',active)); last_ui=now
            if now-start>=1:
                events.put(('fps',f'Capture: {frames/(now-start):.1f} FPS'))
                frames=0; start=now
            stop.wait(max(0,1/FPS-(time.monotonic()-tick)))
    except Exception as e: events.put(('error',str(e)))
    finally: events.put(('finished',None))

def start():
    global worker
    if busy(): return
    if not cfg['lanes'] or not cfg['targets'] or any(str(i) not in cfg['picked_colors'] for i in range(4)):
        messagebox.showwarning('Calibration','Select both boxes and all four colors first.'); return
    for exe in ('grim','slurp','ydotool'):
        if not shutil.which(exe):
            messagebox.showerror('Missing dependency',exe+' is not installed.'); return
    stop.clear(); status.set('Starting...')
    s=json.loads(json.dumps(cfg))
    def immediate():
        events.put(('running',None)); run(s)
    worker=threading.Thread(target=immediate,daemon=True); worker.start()
def halt():
    stop.set(); status.set('Stopping...')
def poll():
    try:
        while True:
            kind,val=events.get_nowait()
            if kind=='close':
                close(); return
            if kind=='toggle':
                if busy(): halt()
                else: start()
            elif kind=='lanes':
                for i,b in enumerate(lamps): b.configure(bg=COLORS[i] if val[i] else PANEL,fg=BG if val[i] else COLORS[i])
            elif kind=='fps': fps.set(val)
            elif kind=='running': status.set('Running')
            elif kind=='error': status.set('Error'); messagebox.showerror('Macro error',val)
            elif kind=='finished':
                if status.get()!='Error': status.set('Stopped')
                fps.set('Capture: idle')
                for i,b in enumerate(lamps): b.configure(bg=PANEL,fg=COLORS[i])
    except queue.Empty: pass
    root.after(30,poll)
row=ttk.Frame(main); row.pack(fill='x',pady=6)
ttk.Button(row,text='Start',command=start).pack(side='left',fill='x',expand=True,padx=3)
ttk.Button(row,text='Stop',command=halt).pack(side='left',fill='x',expand=True,padx=3)
ttk.Label(main,textvariable=status).pack(); ttk.Label(main,textvariable=fps).pack()
# Hyprland F1 binding sends SIGUSR1 to this process to toggle Start/Stop.
pidfile = Path.home() / '.cache/tranquility.pid'
pidfile.parent.mkdir(parents=True, exist_ok=True)
pidfile.write_text(str(os.getpid()))
def cleanup_pid():
    try:
        if pidfile.read_text().strip() == str(os.getpid()):
            pidfile.unlink()
    except OSError:
        pass
atexit.register(cleanup_pid)
signal.signal(signal.SIGUSR1, lambda *_: events.put(('toggle', None)))
def close():
    stop.set(); cleanup_pid(); root.destroy()
signal.signal(signal.SIGTERM, lambda *_: events.put(('close', None)))
signal.signal(signal.SIGINT, lambda *_: events.put(('close', None)))
root.protocol('WM_DELETE_WINDOW',close)
root.after(30,poll); root.mainloop()
