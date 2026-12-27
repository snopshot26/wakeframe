"""Render the recorded demo with Pillow and DejaVu fonts."""
from pathlib import Path
import json
from PIL import Image,ImageDraw,ImageFont

runs=json.loads(Path('examples/storm.json').read_text())['runs']
worst=[max(r['probes'],key=lambda p:p['lag_ms']) for r in runs]
peak=max(p['lag_ms'] for p in worst)
frames=[]
for step in range(30):
    im=Image.new('RGB',(1000,400),'#181626')
    d=ImageDraw.Draw(im)
    def text(x,y,s,color='#f7f2ff',size=16,bold=False):
        face='DejaVuSans-Bold.ttf' if bold else 'DejaVuSansMono.ttf'
        d.text((x,y),s,color,ImageFont.truetype(face,size))
    text(36,23,'Wakeframe',size=32,bold=True)
    text(638,36,'ASYNCIO   /   LONGEST PROBE DELAY','#bcb3de')
    end=round(916*step/29)
    for i,(r,p) in enumerate(zip(runs,worst)):
        y=90+i*128
        c=('#ff8d68','#a5a0ff')[i]
        d.rounded_rectangle((39,y+40,960,y+87),5,'#2e2944')
        text(39,y,r['name'],size=22,bold=True)
        text(825,y,f"{p['lag_ms']:6.1f} ms",c,22)
        scale=916/peak
        for sp in p['spans']:
            x=round((sp['start_ms']-p['deadline_ms'])*scale)
            w=max(1,round((sp['end_ms']-sp['start_ms'])*scale)-2)
            d.rectangle((42+x,y+43,42+x+w,y+84),c if x<=end or step==0 else '#514964')
        marker=42+min(end,round(scale*p['lag_ms']))
        if step: d.line((marker,y+37,marker,y+91),'#ffffff',2)
        text(39,y+93,f"{len(p['spans'])} overlapping callbacks",'#c3bad9',14)
    text(39,358,'Same work. Different queue depth.','#ffe6ca',20,True)
    text(745,362,'ONE RECORDED RUN','#c3bad9',16)
    frames.append(im)
frames[0].save('assets/queue.gif',save_all=True,append_images=frames[1:],duration=[1150]+[100]*28+[1550],loop=0)
