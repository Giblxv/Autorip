"use strict";
// Aba PrintExp: só na janela nativa do AutoRIP (pywebview). Com o PrintExp
// aberto, o Python o mantém encaixado sobre #peArea o tempo todo: na aba
// PrintExp ele fica na frente; na aba AutoRIP, logo atrás da janela do AutoRIP
// (troca instantânea, sem minimizar). "Desencaixar" devolve a janela normal.
let peOpen=false,peAuto=true,peTimer=0,peBusy=false,pePending=false,peResize=null;
function peApi(){const api=window.pywebview&&window.pywebview.api;return api&&typeof api.printexp_show==="function"?api:null}
function peText(text){const el=document.getElementById("peMsg");if(el)el.textContent=text}
function peRect(){
 // Com a aba fechada, mede a área sem mostrá-la (o encaixe atrás usa o mesmo lugar).
 const panel=document.getElementById("pePanel"),area=document.getElementById("peArea");
 if(!panel.hidden)return area.getBoundingClientRect();
 panel.style.visibility="hidden";panel.hidden=false;const r=area.getBoundingClientRect();panel.hidden=true;panel.style.visibility="";return r}
async function peSync(force){
 if(!peOpen&&!peAuto)return;if(peBusy){if(force)pePending=true;return}const api=peApi();if(!api)return;peBusy=true;pePending=false;
 try{
  const st=await api.printexp_status();
  if(!st.ok){if(peOpen)peText(st.error);return}
  if(!st.supported){peText("O PrintExp dentro do AutoRIP só funciona no Windows.");return}
  if(!peOpen&&st.wants_front){openPrintExp();return}
  if(!st.running){if(peOpen)peText("O PrintExp está fechado. Clique em “Abrir PrintExp”: ele abre pelo atalho que você já usa, com as configurações salvas.");return}
  if(st.embedded&&!force&&st.front===peOpen)return;
  if(!peOpen&&!peAuto)return;
  if(!peOpen&&!st.embedded&&!document.hasFocus())return;   // encaixe automático só com o AutoRIP em uso
  const r=peRect(),front=peOpen;
  const res=front||!st.embedded||force?await api.printexp_show(r.left,r.top,r.width,r.height,window.innerWidth,front):{ok:true};
  if(!front&&st.embedded&&!force)await api.printexp_back();
  if(peOpen!==front){peSync(true);return}
  if(front)peText(res.ok?"PrintExp encaixado. Ele fica aqui enquanto estiver aberto; “← AutoRIP” volta para a fila sem desencaixar.":res.error);
  else if(!res.ok)peAuto=false;       // não insista em segundo plano; a aba mostra o erro
 }catch(e){if(peOpen)peText("Não foi possível falar com o PrintExp: "+e)}
 finally{peBusy=false;if(pePending){pePending=false;peSync(true)}}}
function peLoop(){clearInterval(peTimer);peTimer=setInterval(()=>peSync(false),1000)}
async function openPrintExp(){if(!peApi())return;peOpen=true;peAuto=true;document.getElementById("pePanel").hidden=false;
 document.getElementById("peDiag").hidden=true;peText("Procurando o PrintExp…");await peSync(true);peLoop()}
async function closePrintExp(){
 // Volta para a aba AutoRIP: o PrintExp continua encaixado, atrás.
 peOpen=false;document.getElementById("pePanel").hidden=true;const api=peApi();if(api){try{await api.printexp_back()}catch(e){}}}
async function undockPrintExp(){peOpen=false;peAuto=false;document.getElementById("pePanel").hidden=true;const api=peApi();if(api){try{await api.printexp_hide()}catch(e){}}}
async function launchPrintExp(){const api=peApi();if(!api)return;try{const r=await api.printexp_open();peText(r.ok?(r.launched?"Abrindo o PrintExp… (se o Windows pedir permissão de administrador, confirme)":"O PrintExp já está aberto."):r.error)}catch(e){peText(String(e))}peSync(true)}
async function diagnosePrintExp(){const api=peApi();const box=document.getElementById("peDiag");if(!api||!box)return;
 try{const r=await api.printexp_diagnose();box.textContent=r.ok?r.text:r.error}catch(e){box.textContent=String(e)}
 box.hidden=false;try{await navigator.clipboard.writeText(box.textContent);peText("Diagnóstico copiado: cole numa mensagem para o suporte.")}catch(e){peText("Diagnóstico abaixo: selecione e copie o texto.")}}
function initPrintExpPanel(){
 const ready=()=>{if(!peApi())return;document.getElementById("openPrintExp").hidden=false;peLoop();peSync(true)};
 window.addEventListener("pywebviewready",ready);if(peApi())ready();
 const area=document.getElementById("peArea");
 if(area&&window.ResizeObserver){peResize=new ResizeObserver(()=>{if(peOpen)peSync(true)});peResize.observe(area)}
 window.addEventListener("resize",()=>{if(!peOpen&&peAuto)peSync(true)});
 document.addEventListener("keydown",e=>{if(peOpen&&e.key==="Escape")closePrintExp()})}
