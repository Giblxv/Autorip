"use strict";
// Aba PrintExp: só na janela nativa do AutoRIP (pywebview). O Python encaixa a
// janela do PrintExp sobre #peArea; fechar a aba devolve o PrintExp ao normal.
let peOpen=false,peTimer=0,peBusy=false,pePending=false,peResize=null;
function peApi(){const api=window.pywebview&&window.pywebview.api;return api&&typeof api.printexp_show==="function"?api:null}
function peText(text){const el=document.getElementById("peMsg");if(el)el.textContent=text}
async function peSync(force){
 if(!peOpen)return;if(peBusy){if(force)pePending=true;return}const api=peApi();if(!api)return;peBusy=true;pePending=false;
 try{
  const st=await api.printexp_status();if(!peOpen)return;
  if(!st.ok){peText(st.error);return}
  if(!st.supported){peText("O PrintExp dentro do AutoRIP só funciona no Windows.");return}
  if(!st.running){peText("O PrintExp está fechado. Clique em “Abrir PrintExp”: ele abre pelo atalho que você já usa, com as configurações salvas.");return}
  if(st.embedded&&!force)return;
  const r=document.getElementById("peArea").getBoundingClientRect();
  const res=await api.printexp_show(r.left,r.top,r.width,r.height,window.innerWidth);if(!peOpen){await api.printexp_hide();return}
  peText(res.ok?"PrintExp encaixado. É o mesmo programa de sempre; “Voltar ao AutoRIP” devolve a janela normal dele.":res.error);
 }catch(e){peText("Não foi possível falar com o PrintExp: "+e)}
 finally{peBusy=false;if(pePending&&peOpen){pePending=false;peSync(true)}}}
async function openPrintExp(){if(!peApi())return;peOpen=true;document.getElementById("pePanel").hidden=false;peText("Procurando o PrintExp…");
 await peSync(true);clearInterval(peTimer);peTimer=setInterval(()=>peSync(false),1000)}
async function closePrintExp(){peOpen=false;clearInterval(peTimer);document.getElementById("pePanel").hidden=true;const api=peApi();if(api){try{await api.printexp_hide()}catch(e){}}}
async function launchPrintExp(){const api=peApi();if(!api)return;try{const r=await api.printexp_open();peText(r.ok?(r.launched?"Abrindo o PrintExp… (se o Windows pedir permissão de administrador, confirme)":"O PrintExp já está aberto."):r.error)}catch(e){peText(String(e))}peSync(true)}
function initPrintExpPanel(){
 const ready=()=>{if(!peApi())return;document.getElementById("openPrintExp").hidden=false;peApi().printexp_hide().catch(()=>{})};
 window.addEventListener("pywebviewready",ready);if(peApi())ready();
 const area=document.getElementById("peArea");
 if(area&&window.ResizeObserver){peResize=new ResizeObserver(()=>{if(peOpen)peSync(true)});peResize.observe(area)}
 document.addEventListener("keydown",e=>{if(peOpen&&e.key==="Escape")closePrintExp()})}
