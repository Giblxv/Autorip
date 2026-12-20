/* Movimento que segue o mouse (só apresentação; nenhuma API do painel muda).
   - Fundo de tinta: paralaxe leve, contra o ponteiro.
   - Brilho CMYK: uma luz difusa acompanha o ponteiro com atraso (follow-through).
   - Cartões: a borda acende onde o ponteiro está.
   - Botões do cabeçalho: puxão magnético de poucos pixels.
   Tudo em transform/translate/opacity (compositor) e num único requestAnimationFrame
   que para sozinho quando o movimento assenta: a CPU fica para o RIP.
   Desligado no toque, com "reduzir movimento" e com a aba oculta. */
(function(){
"use strict";
const fine=matchMedia("(hover:hover) and (pointer:fine)");
const calm=matchMedia("(prefers-reduced-motion:reduce)");
const enabled=()=>fine.matches&&!calm.matches;
const root=document.documentElement;
let ink=null,glow=null,frame=0,magnet=null;
// Superfícies acesas pelo ponteiro: o cartão e, dentro dele, a linha da fila ou a área de soltar.
const lit={card:null,item:null};
// Alvo (onde o ponteiro está) e posição atual, normalizados de -1 a 1.
const target={x:0,y:0,px:-9999,py:-9999},now={x:0,y:0,px:-9999,py:-9999};
const EASE=0.12; // fração percorrida por quadro: ~250 ms para assentar a 60 Hz

function setup(){
 ink=document.getElementById("ink");
 if(!glow){glow=document.createElement("div");glow.id="glow";glow.setAttribute("aria-hidden","true");ink?ink.after(glow):document.body.prepend(glow)}
 root.classList.toggle("motion-on",enabled());
}
function schedule(){if(!frame&&!document.hidden)frame=requestAnimationFrame(step)}
function step(){
 frame=0;
 let moving=false;
 for(const k of ["x","y","px","py"]){
  const d=target[k]-now[k];
  if(Math.abs(d)>(k.length>1?0.5:0.001)){now[k]+=d*EASE;moving=true}else now[k]=target[k];
 }
 if(ink)ink.style.translate=`${(-now.x*16).toFixed(2)}px ${(-now.y*11).toFixed(2)}px`;
 if(glow)glow.style.transform=`translate3d(${now.px.toFixed(1)}px,${now.py.toFixed(1)}px,0)`;
 if(moving)schedule();
}
function onMove(e){
 if(!enabled())return;
 target.x=e.clientX/innerWidth*2-1;target.y=e.clientY/innerHeight*2-1;
 target.px=e.clientX;target.py=e.clientY;
 if(now.px<-999){now.px=target.px;now.py=target.py} // primeira entrada: nasce no ponteiro, sem atravessar a tela
 glow&&glow.classList.add("on");
 // Cartão e linha sob o ponteiro: a luz da borda segue o mouse dentro deles.
 light("card",e.target.closest&&e.target.closest(".card"),e);
 light("item",e.target.closest&&e.target.closest(".job,#drop"),e);
 // Botões do cabeçalho: puxão de até 3 px na direção do ponteiro.
 const b=e.target.closest&&e.target.closest("header button");
 if(b!==magnet){if(magnet)magnet.style.translate="";magnet=b}
 if(magnet&&!magnet.disabled){const r=magnet.getBoundingClientRect();
  const dx=(e.clientX-r.left)/r.width*2-1,dy=(e.clientY-r.top)/r.height*2-1;
  magnet.style.translate=`${(dx*3).toFixed(1)}px ${(dy*2).toFixed(1)}px`}
 schedule();
}
function light(slot,el,e){
 const old=lit[slot];
 if(el!==old){if(old)old.classList.remove("lit");lit[slot]=el;if(el)el.classList.add("lit")}
 if(el&&e){const r=el.getBoundingClientRect();el.style.setProperty("--mx",(e.clientX-r.left).toFixed(0)+"px");el.style.setProperty("--my",(e.clientY-r.top).toFixed(0)+"px")}
}
function onLeave(){
 target.x=target.y=0;glow&&glow.classList.remove("on");
 light("card",null);light("item",null);
 if(magnet){magnet.style.translate="";magnet=null}
 schedule();
}
function reset(){
 root.classList.toggle("motion-on",enabled());
 if(!enabled()){onLeave();if(ink)ink.style.translate="";if(glow)glow.style.transform=""}
}
// Clique: um anel sai do ponto exato do clique (camada fixa própria; o botão não muda de estilo).
function onDown(e){
 if(!enabled()||e.button!==0)return;
 const b=e.target.closest&&e.target.closest("button,.btn,summary");
 if(!b||b.disabled)return;
 const ring=document.createElement("i");ring.className="tap-ring";ring.setAttribute("aria-hidden","true");
 ring.style.left=e.clientX+"px";ring.style.top=e.clientY+"px";
 ring.addEventListener("animationend",()=>ring.remove(),{once:true});
 setTimeout(()=>ring.remove(),800); // garantia se a animação for interrompida
 document.body.append(ring);
}
if(document.readyState==="loading")document.addEventListener("DOMContentLoaded",setup,{once:true});else setup();
addEventListener("pointermove",onMove,{passive:true});
addEventListener("pointerdown",onDown,{passive:true});
document.documentElement.addEventListener("pointerleave",onLeave);
addEventListener("blur",onLeave);
document.addEventListener("visibilitychange",()=>{if(document.hidden&&frame){cancelAnimationFrame(frame);frame=0}});
for(const q of [fine,calm])q.addEventListener("change",reset);
})();
