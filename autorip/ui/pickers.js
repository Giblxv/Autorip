"use strict";
// Botões das Configurações que poupam digitar caminhos: perfil ICC, pastas e volta ao padrão.
const FOLDER_FIELDS={hot_folder:"a pasta de entrada",output_folder:"a pasta de saída",printed_folder:"a pasta dos já impressos",done_folder:"a pasta dos concluídos",error_folder:"a pasta de erros",temp_folder:"a pasta temporária"};
const COLOR_FIELDS=["icc_path","print_mode","mirror"];
let iccRequest=0,folderRequest=0,folderKey="",folderPath="";
function pickButton(text,action){const b=document.createElement("button");b.type="button";b.className="sm k";b.textContent=text;b.addEventListener("click",()=>action(b));return b}
// Preenche como se a pessoa tivesse digitado: a dica, o aviso de não salvo e a busca continuam valendo.
function fillCfg(id,value){const input=$(id);if(!input)return;if(input.type==="checkbox")input.checked=Boolean(value);else if(input.tagName==="SELECT"){const same=[...input.options].find(o=>o.value===String(value)||(o.value!==""&&Number(o.value)===Number(value)));input.value=same?same.value:String(value)}else input.value=String(value);input.dispatchEvent(new Event("input",{bubbles:true}))}
function cfgSaid(text){$("cmsg").textContent=text}

function renderIccPicker(g,input,problem){
 const box=document.createElement("div"),file=document.createElement("input"),list=document.createElement("select"),name=document.createElement("small");
 box.className="full pick-row";box.dataset.follow="1";file.type="file";file.accept=".icc,.icm";file.hidden=true;file.id="iccFile";
 const button=pickButton("Escolher arquivo do perfil",()=>file.click());button.id="iccPick";button.className="sm c";
 list.id="iccList";list.hidden=true;list.setAttribute("aria-label","Perfis que já estão neste computador");name.id="iccName";name.setAttribute("role","status");if(problem){name.className="folder-status-warning";name.textContent="⚠ "+problem}
 file.addEventListener("change",async()=>{const chosen=file.files[0];file.value="";if(!chosen)return;button.disabled=true;cfgSaid("Conferindo o perfil…");
  const r=await api("/api/icc?name="+encodeURIComponent(chosen.name),{method:"POST",body:chosen});button.disabled=false;if(r.stale)return;
  if(!r.ok){cfgSaid(r.d.error||"Não foi possível ler o perfil.");return}
  fillCfg("f_icc_path",r.d.path);name.className="";name.textContent=r.d.name?`Perfil: ${r.d.name}`:"";cfgSaid(`${chosen.name} conferido e guardado. Clique em Salvar para usar.`)});
 list.addEventListener("change",()=>{if(!list.value)return;fillCfg("f_icc_path",list.value);name.className="";name.textContent=`Perfil: ${list.selectedOptions[0].textContent}`;list.value="";cfgSaid("Perfil escolhido. Clique em Salvar para usar.")});
 box.append(button,file,list,name);g.append(box);loadIccList(list,name,input)}
async function loadIccList(list,name,input){const request=++iccRequest,r=await api("/api/icc");if(r.stale||!r.ok||request!==iccRequest||!list.isConnected)return;
 const profiles=r.d.profiles||[],used=profiles.find(p=>p.path===input.value);if(used&&used.name&&!name.textContent)name.textContent=`Perfil: ${used.name}`;
 const others=profiles.filter(p=>p.path!==r.d.current);if(!others.length)return;
 const first=document.createElement("option");first.value="";first.textContent="Ou use um que já está aqui…";
 list.replaceChildren(first,...others.map(p=>{const o=document.createElement("option");o.value=p.path;o.textContent=p.name&&p.name!==p.file?`${p.file} (${p.name})`:p.file;return o}));list.hidden=false}

function renderFolderPicker(g,key){const box=document.createElement("div");box.className="full pick-row";box.dataset.follow="1";
 const button=pickButton("Escolher "+FOLDER_FIELDS[key],()=>openFolders(key));button.id="pick_"+key;box.append(button);g.append(box)}
function openFolders(key){folderKey=key;$("folderTitle").textContent="Escolher "+FOLDER_FIELDS[key];$("folderNew").value="";$("folderDlg").showModal();showFolder($("f_"+key).value.trim())}
async function showFolder(path){const request=++folderRequest;$("folderMsg").textContent="Abrindo…";const r=await api("/api/folders?path="+encodeURIComponent(path));if(r.stale||request!==folderRequest)return;
 if(!r.ok){$("folderMsg").textContent=r.d.error||"Não foi possível abrir a pasta.";return}
 folderPath=r.d.path;$("folderNow").textContent=r.d.path;
 $("folderPlaces").replaceChildren(...r.d.shortcuts.map(s=>{const b=pickButton(s.name,()=>showFolder(s.path));return b}));
 const rows=(r.d.parent?[{name:"⬆ Pasta de cima",path:r.d.parent}]:[]).concat(r.d.folders.map(f=>({name:"📁 "+f.name,path:f.path})));
 $("folderList").replaceChildren(...rows.map(f=>{const li=document.createElement("li"),b=pickButton(f.name,()=>showFolder(f.path));b.className="folder-row";li.append(b);return li}));$("folderList").scrollTop=0;
 $("folderMsg").textContent=r.d.more?`Mostrando as primeiras ${r.d.folders.length} pastas.`:r.d.folders.length?"":"Não há outras pastas aqui dentro."}
async function newFolder(){const name=$("folderNew").value.trim();if(!name){$("folderMsg").textContent="Escreva o nome da pasta nova.";$("folderNew").focus();return}
 const r=await api("/api/folders",{method:"POST",body:JSON.stringify({parent:folderPath,name})});if(r.stale)return;if(!r.ok){$("folderMsg").textContent=r.d.error||"Não foi possível criar a pasta.";return}
 $("folderNew").value="";await showFolder(r.d.path)}
function useFolder(){fillCfg("f_"+folderKey,folderPath);$("folderDlg").close();cfgSaid("Pasta escolhida. Clique em Salvar para usar.");$("f_"+folderKey).focus()}

function factoryCfg(){const wanted=window._cfg&&window._cfg._defaults;if(!wanted)return;let changed=0;
 for(const [key,value] of Object.entries(wanted)){const pairs=key==="ink_limit"?Object.entries(value).map(([c,v])=>["ink_"+c,v]):[["f_"+key,value]];
  for(const [id,want] of pairs){const input=$(id);if(!input)continue;const before=input.type==="checkbox"?input.checked:input.value;fillCfg(id,want);if(before!==(input.type==="checkbox"?input.checked:input.value))changed++}}
 cfgSaid(changed?`${changed} ${changed===1?"ajuste voltou":"ajustes voltaram"} ao padrão. Confira e clique em Salvar, ou feche sem salvar para manter como estava.`:"Cor, branco e resolução já estão no padrão.")}
// Mudou o que sai no filme: lembra de conferir antes de produzir.
function changesPrint(before,after){const keys=COLOR_FIELDS.concat(Object.keys(before._defaults||{})).filter(key=>key!=="experimental_fast_rip"||after[key]);
 return keys.some(key=>key in after&&JSON.stringify(before[key])!==JSON.stringify(after[key]))}
