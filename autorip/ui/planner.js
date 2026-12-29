/* Planejamento explícito: não participa do polling ou da fila de RIP. */
let sheetVersion=0,sheetLoadRequest=0,sheetComputeRequest=0,sheetPlan=null,sheetObjectURL=null;
let sheetLoading=false,sheetComputing=false;
function sheetButtons(){document.getElementById("sheetCompute").disabled=sheetLoading||sheetComputing;document.getElementById("sheetRefresh").disabled=sheetLoading||sheetComputing;document.getElementById("sheetFillButton").disabled=sheetLoading||sheetComputing;document.getElementById("sheetSend").disabled=sheetComputing}
function sheetRequest(items){return{items,sheet_width_cm:Number(document.getElementById("sheetWidth").value),margin_cm:Number(document.getElementById("sheetMargin").value),gap_cm:Number(document.getElementById("sheetGap").value),allow_rotation:document.getElementById("sheetRotate").checked,trim:document.getElementById("sheetTrim").checked}}

function invalidateSheetPlan(){
 sheetVersion++;sheetPlan=null;
 if(sheetObjectURL){URL.revokeObjectURL(sheetObjectURL);sheetObjectURL=null}
 document.getElementById("sheetPreview").removeAttribute("src");
 document.getElementById("sheetPreview").hidden=true;
 document.getElementById("sheetSvg").removeAttribute("href");
 document.getElementById("sheetSvg").hidden=true;
 document.getElementById("sheetJson").hidden=true;
 document.getElementById("sheetCompose").hidden=true;
 document.getElementById("sheetSummary").textContent="";
}
function resetSheetPlanner(){
 invalidateSheetPlan();sheetLoadRequest++;sheetComputeRequest++;
 const dlg=document.getElementById("sheetDlg");if(dlg.open)dlg.close();
 document.getElementById("sheetSources").replaceChildren();
 document.getElementById("sheetMessage").textContent="";
 document.getElementById("sheetCount").textContent="0 peças selecionadas";
 sheetLoading=sheetComputing=false;sheetButtons();
}
function sheetSelection(){
 return [...document.getElementById("sheetSources").children].filter(row=>row.querySelector("input[type=checkbox]").checked)
  .map(row=>({name:row.dataset.name,quantity:Number(row.querySelector(".sheet-quantity").value),width_cm:row.querySelector(".sheet-width").value||null}));
}
// Folha, margem, espaço e giro ficam como o operador deixou: quase sempre é o mesmo filme.
async function restoreSheet(){
 const r=await api("/api/layout/last");if(r.stale||!r.ok||!r.d.sheet_width_cm)return;
 for(const [id,value] of [["sheetWidth",r.d.sheet_width_cm],["sheetMargin",r.d.margin_cm],["sheetGap",r.d.gap_cm]])document.getElementById(id).value=value;
 document.getElementById("sheetRotate").checked=r.d.allow_rotation;document.getElementById("sheetTrim").checked=r.d.trim;
}
function markSheetRows(wanted){
 for(const row of document.getElementById("sheetSources").children)if(wanted(row.dataset.name))row.querySelector("input[type=checkbox]").checked=true;
 document.getElementById("sheetSources").dispatchEvent(new Event("input",{bubbles:true}));
}
// O pedido pronto da página "Confira sua arte": "10 × logo.png: 8,0 × 6,5 cm", mais Cliente e Observação.
function readOrder(text){
 const items=[],number=value=>Number(value.replace(",","."));let customer="",note="";
 for(const raw of String(text).split(/\r?\n/)){
  const line=raw.replace(/[\u200b-\u200f\u202a-\u202e]/g,"").trim(),found=/^\*?(\d{1,3})\s*[×xX]\s+(.+):\s*(\d{1,3}(?:[.,]\d+)?)\s*[×xX]\s*(\d{1,3}(?:[.,]\d+)?)\s*cm\b/.exec(line);
  if(found){const quantity=Number(found[1]),width=number(found[3]);if(quantity>0&&width>0)items.push({name:found[2].trim(),quantity,width});continue}
  const extra=/^(Cliente|Observação):\s*(.+)$/i.exec(line);if(extra){if(/^c/i.test(extra[1]))customer=extra[2].trim();else note=extra[2].trim()}
 }
 return{items,note:[customer,note].filter(Boolean).join(" · ").slice(0,80)};
}
// "Logo (1).PNG" e "logo-sem-fundo.png" são a mesma arte que "logo.png" quando não há outra com o nome exato.
const orderKey=name=>String(name).normalize("NFKD").replace(/[\u0300-\u036f]/g,"").toLowerCase().replace(/\s+/g," ").trim();
const looseKey=name=>orderKey(name).replace(/\.[a-z0-9]{2,4}$/,"").replace(/(?:-sem-fundo|-recortada|\s*\(\d+\)|_\d{3})+$/,"").trim();
function useOrder(){
 const message=document.getElementById("sheetMessage"),order=readOrder(document.getElementById("sheetOrderText").value);
 if(!order.items.length){message.textContent="Não achei nenhuma arte nessa mensagem. Cole o pedido inteiro, como ele chegou.";return}
 const rows=[...document.getElementById("sheetSources").children],missing=[],repeated=[],used=new Set();
 for(const row of rows)row.querySelector("input[type=checkbox]").checked=false;
 for(const item of order.items){
  let options=rows.filter(row=>orderKey(row.dataset.name)===orderKey(item.name));
  if(!options.length)options=rows.filter(row=>looseKey(row.dataset.name)===looseKey(item.name));
  const row=options.find(row=>!used.has(row));
  if(!row){(options.length?repeated:missing).push(item.name);continue}
  used.add(row);row.querySelector("input[type=checkbox]").checked=true;row.querySelector(".sheet-quantity").value=item.quantity;row.querySelector(".sheet-width").value=item.width;
 }
 document.getElementById("sheetTrim").checked=true;                 // a medida do pedido é a do desenho, sem a sobra
 document.getElementById("sheetSources").dispatchEvent(new Event("input",{bubbles:true}));
 if(order.note)document.getElementById("sheetNote").value=order.note;
 const list=names=>names.slice(0,5).join(", ")+(names.length>5?` e mais ${names.length-5}`:"");
 message.textContent=`${used.size} de ${order.items.length} ${order.items.length===1?"arte":"artes"} do pedido na folha.`+(missing.length?` Falta na pasta de entrada: ${list(missing)}. Peça como documento, para o nome não mudar.`:"")+(repeated.length?` A mesma arte aparece de novo no pedido, em outro tamanho: ${list(repeated)}. Faça outra folha para ela.`:"")+(used.size?" Confira e calcule o encaixe.":"");
 if(!missing.length&&!repeated.length)document.getElementById("sheetOrder").open=false;
}
async function openSheetPlanner(selected=[]){
 if(!token){openCfg();return}
 const dlg=document.getElementById("sheetDlg");if(!dlg.open){dlg.showModal();await restoreSheet()}
 await loadSheetSources();
 if(selected.length&&dlg.open){const names=new Set(selected);markSheetRows(name=>names.has(name));document.getElementById("sheetMessage").textContent="Artes marcadas. Ajuste as quantidades e calcule o encaixe."}
}
async function loadSheetSources(){
 if(sheetComputing)return;
 const request=++sheetLoadRequest;invalidateSheetPlan();
 sheetLoading=true;sheetButtons();document.getElementById("sheetSources").replaceChildren();document.getElementById("sheetCount").textContent="0 peças selecionadas";
 document.getElementById("sheetMessage").textContent="Consultando artes…";
 try{
  const r=await api("/api/hot-files");
  if(r.stale||r.session!==token||request!==sheetLoadRequest||!document.getElementById("sheetDlg").open)return;
  if(!r.ok){document.getElementById("sheetMessage").textContent=r.d.error||"Não foi possível consultar as artes.";return}
  const rows=[];
  for(const file of r.d){
   const row=document.createElement("tr");row.dataset.name=file.name;
   const nameCell=document.createElement("td"),label=document.createElement("label"),check=document.createElement("input");
   check.type="checkbox";check.setAttribute("aria-label","Selecionar "+file.name);const filename=document.createElement("span");filename.className="sheet-name";filename.title=file.name;filename.textContent=file.name;label.append(check,filename);nameCell.append(label);row.append(nameCell);
   for(const [className,value,max,placeholder,caption] of [["sheet-quantity","1","300","","Quantidade de "],["sheet-width","","300","auto","Largura de "]]){
    const td=document.createElement("td"),input=document.createElement("input");input.className=className;input.type="number";input.value=value;input.max=max;input.min=className==="sheet-quantity"?"1":"0.001";input.step=className==="sheet-quantity"?"1":"any";input.placeholder=placeholder;input.required=className==="sheet-quantity";input.disabled=true;input.setAttribute("aria-label",caption+file.name);td.append(input);row.append(td);
   }
   rows.push(row);
  }
  document.getElementById("sheetSources").replaceChildren(...rows);
  document.getElementById("sheetCount").textContent="0 peças selecionadas";
  document.getElementById("sheetMessage").textContent=rows.length?"Selecione as artes para calcular o encaixe.":"Nenhuma arte na hot folder. Salve imagens na pasta de entrada e atualize.";
 }finally{if(request===sheetLoadRequest){sheetLoading=false;sheetButtons()}}
}
async function computeSheetPlan(event){
 event?.preventDefault();if(sheetLoading||sheetComputing)return;const items=sheetSelection();
 if(!items.length){document.getElementById("sheetMessage").textContent="Selecione pelo menos uma arte.";return}
 const request=++sheetComputeRequest;invalidateSheetPlan();const version=sheetVersion;
 sheetComputing=true;sheetButtons();
 document.getElementById("sheetMessage").textContent="Calculando encaixe…";
 try{
  const r=await api("/api/layout/plan",{method:"POST",body:JSON.stringify(sheetRequest(items))});
  if(r.stale||r.session!==token||request!==sheetComputeRequest||version!==sheetVersion||!document.getElementById("sheetDlg").open)return;
  if(!r.ok){document.getElementById("sheetMessage").textContent=r.d.error||"Não foi possível calcular o encaixe.";return}
  sheetPlan=r.d;sheetObjectURL=URL.createObjectURL(new Blob([r.d.svg],{type:"image/svg+xml"}));
  const preview=document.getElementById("sheetPreview");preview.src=sheetObjectURL;preview.hidden=false;
  const svg=document.getElementById("sheetSvg");svg.href=sheetObjectURL;svg.hidden=false;document.getElementById("sheetJson").hidden=false;document.getElementById("sheetCompose").hidden=false;
  const number=value=>Number(value).toLocaleString("pt-BR",{maximumFractionDigits:2});
  document.getElementById("sheetSummary").textContent=`Folha: ${number(r.d.sheet_width_cm)} × ${number(r.d.sheet_height_cm)} cm · Aproveitamento: ${number(r.d.utilization*100)}% · ${r.d.items.length} peças`+(salePrice>0?` · A cobrar: ${reais(r.d.sheet_height_cm/100*salePrice)}`:"");
  document.getElementById("sheetMessage").textContent="Planejamento pronto. Confira o desenho e monte a folha.";
 }finally{if(request===sheetComputeRequest){sheetComputing=false;sheetButtons()}}
}
// O "metro" que a loja vende: repete o conjunto marcado até completar o comprimento.
async function fillSheet(){
 if(sheetLoading||sheetComputing)return;const items=sheetSelection(),message=document.getElementById("sheetMessage"),fill=Number(document.getElementById("sheetFill").value);
 if(!items.length){message.textContent="Marque pelo menos uma arte para encher a folha.";return}
 if(!(fill>=1&&fill<=3000)){message.textContent="Informe até quantos centímetros de rolo encher (1 metro = 100).";return}
 const request=++sheetComputeRequest;invalidateSheetPlan();const version=sheetVersion;sheetComputing=true;sheetButtons();message.textContent="Vendo quantas cabem…";let times=0;
 try{
  const r=await api("/api/layout/fill",{method:"POST",body:JSON.stringify({...sheetRequest(items),fill_cm:fill})});
  if(r.stale||r.session!==token||request!==sheetComputeRequest||version!==sheetVersion||!document.getElementById("sheetDlg").open)return;
  if(!r.ok){message.textContent=r.d.error||"Não foi possível encher a folha.";return}
  times=r.d.times;for(const row of document.getElementById("sheetSources").children)if(row.querySelector("input[type=checkbox]").checked){const input=row.querySelector(".sheet-quantity");input.value=Number(input.value)*times}
  document.getElementById("sheetSources").dispatchEvent(new Event("input",{bubbles:true}));
 }finally{if(request===sheetComputeRequest){sheetComputing=false;sheetButtons()}}
 if(times)await computeSheetPlan();
}
async function composeSheet(){
 if(!sheetPlan||sheetComputing)return;
 const message=document.getElementById("sheetMessage"),items=sheetSelection(),archive=document.getElementById("sheetArchive").checked;
 sheetComputing=true;sheetButtons();message.textContent="Montando a folha… pode levar um minuto em folhas compridas.";
 try{
  const r=await api("/api/layout/compose",{method:"POST",body:JSON.stringify({...sheetRequest(items),archive,note:document.getElementById("sheetNote").value.trim()})});
  if(r.stale||r.session!==token)return;
  if(!r.ok){message.textContent=r.d.error||"Não foi possível montar a folha.";return}
  notify(`${r.d.name} entrou na fila de RIP: ${r.d.pieces} ${r.d.pieces===1?"peça":"peças"} a ${r.d.dpi} dpi.`+(r.d.left.length?` Não consegui tirar da pasta: ${r.d.left.join(", ")}.`:""));
  document.getElementById("sheetNote").value="";document.getElementById("sheetOrderText").value="";document.getElementById("sheetDlg").close();pollHotFiles(true);poll(true);
 }finally{sheetComputing=false;sheetButtons()}
}
function initSheetPlanner(){
 document.getElementById("sheetAll").addEventListener("click",()=>markSheetRows(()=>true));
 document.getElementById("sheetSend").addEventListener("click",composeSheet);
 document.getElementById("sheetFillButton").addEventListener("click",fillSheet);
 document.getElementById("sheetOrderUse").addEventListener("click",useOrder);
 for(const id of ["sheetFill","sheetNote","sheetOrderText"])document.getElementById(id).addEventListener("input",event=>event.stopPropagation());
 document.getElementById("sheetForm").addEventListener("submit",computeSheetPlan);
 document.getElementById("sheetRefresh").addEventListener("click",loadSheetSources);
 document.getElementById("sheetForm").addEventListener("input",event=>{
  invalidateSheetPlan();document.getElementById("sheetMessage").textContent="Calcule novamente após editar as opções.";
  for(const row of document.getElementById("sheetSources").children){const enabled=row.querySelector("input[type=checkbox]").checked;for(const input of row.querySelectorAll("input[type=number]"))input.disabled=!enabled}
  const count=sheetSelection().reduce((sum,item)=>sum+item.quantity,0);document.getElementById("sheetCount").textContent=`${Number.isFinite(count)?count:0} peças selecionadas`;
 });
 document.getElementById("sheetDlg").addEventListener("close",()=>{sheetLoadRequest++;sheetComputeRequest++;invalidateSheetPlan();sheetLoading=sheetComputing=false;sheetButtons()});
 document.getElementById("sheetJson").addEventListener("click",()=>{
  if(!sheetPlan)return;const url=URL.createObjectURL(new Blob([JSON.stringify(sheetPlan,null,2)],{type:"application/json"}));
  const link=document.createElement("a");link.href=url;link.download="AutoRIP-planejamento.json";link.click();setTimeout(()=>URL.revokeObjectURL(url),1000);
 });
}
