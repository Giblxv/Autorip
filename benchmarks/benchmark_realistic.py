"""RIP de artes realistas: logo chapado com transparência, degradê com sombra suave
e "foto" com textura contínua, a 30 cm. Ruído aleatório é o pior caso do ICC e
superestima seu custo; use este script para comparar versões.

python benchmarks/benchmark_realistic.py <raiz-do-autorip> [perfil.icc]
"""
import sys,time,tempfile,os,shutil,atexit,json
root=sys.argv[1]; sys.path.insert(0,root)
import numpy as np
from PIL import Image, ImageDraw, ImageFilter
from autorip import engine
from autorip.config import Settings
d=tempfile.mkdtemp(); atexit.register(shutil.rmtree,d,True)
icc=sys.argv[2] if len(sys.argv) > 2 else ""
rng=np.random.default_rng(42)
W,H=3600,2400
# 1) logo chapado com transparência
logo=Image.new("RGBA",(W,H),(0,0,0,0)); dr=ImageDraw.Draw(logo)
for i in range(14):
    x0,y0=rng.integers(0,W-900),rng.integers(0,H-700)
    col=tuple(int(c) for c in rng.integers(0,255,3))+(255,)
    (dr.ellipse if i%2 else dr.rectangle)((x0,y0,x0+rng.integers(200,900),y0+rng.integers(150,700)),fill=col)
dr.text((200,200),"AUTORIP DTF",fill=(255,255,255,255))
# 2) degradê com sombra suave (alfa parcial)
yy,xx=np.mgrid[0:H,0:W]
grad=np.zeros((H,W,4),np.uint8); grad[...,0]=(xx*255//W); grad[...,1]=(yy*255//H); grad[...,2]=128
mask=Image.fromarray(((((xx-W/2)/(W/2.3))**2+((yy-H/2)/(H/2.3))**2<1)*255).astype(np.uint8)).filter(ImageFilter.GaussianBlur(40))
grad[...,3]=np.asarray(mask)
# 3) "foto": ruído suavizado (texturas contínuas), opaca
photo=Image.fromarray(rng.integers(0,255,(H//8,W//8,3),dtype=np.uint8),"RGB").resize((W,H),Image.BICUBIC).filter(ImageFilter.GaussianBlur(3))
arts={"logo":logo,"degrade":Image.fromarray(grad,"RGBA"),"foto":photo}
paths={}
for n,im in arts.items():
    p=os.path.join(d,n+".png"); im.save(p,dpi=(300,300)); paths[n]=p
r=engine.Rip(Settings(label_enabled=False,icc_path=icc))
r.process(paths["logo"],os.path.join(d,"aquece.prt"),width_cm=5)
out={}
for n,p in paths.items():
    t=time.perf_counter(); r.process(p,os.path.join(d,n+".prt"),width_cm=30); out[n]=time.perf_counter()-t
print(json.dumps(out))
