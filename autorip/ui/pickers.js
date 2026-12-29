"use strict";
// Botões das Configurações que poupam digitar caminhos: perfil ICC, pastas e volta ao padrão.
const FOLDER_FIELDS={hot_folder:"a pasta de entrada",output_folder:"a pasta de saída",printed_folder:"a pasta dos já impressos",done_folder:"a pasta dos concluídos",error_folder:"a pasta de erros",temp_folder:"a pasta temporária",backup_folder:"a pasta da cópia"};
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

// "Quanto cobrar pelo metro?": a mesma conta da página de vendas, com o que já está nas Configurações.
const COST_FIELDS=[["film","Filme, R$ por metro"],["inkMl","Tinta, mL por metro"],["inkLiter","Tinta, R$ por litro"],["powderG","Pó, gramas por metro"],["powderKg","Pó, R$ por quilo"],["hour","Trabalho e energia, R$ por hora"],["speed","Metros por hora"],["other","Outros, R$ por metro"],["waste","Perda (%)"],["margin","Margem (%)"]];
function pricePerMeter(v){const parts=[v.film,v.inkMl*v.inkLiter/1000,v.powderG*v.powderKg/1000,v.speed>0?v.hour/v.speed:0,v.other];
 if(!Object.values(v).every(n=>Number.isFinite(n)&&n>=0)||v.waste>90||v.margin>95)return null;const cost=parts.reduce((a,b)=>a+b,0)/(1-v.waste/100);return{cost,price:cost/(1-v.margin/100)}}
function renderPriceHelp(g,d){
 const box=document.createElement("details"),title=document.createElement("summary"),grid=document.createElement("div"),said=document.createElement("p"),inputs={};box.className="full fold price-help";box.dataset.follow="1";box.id="priceHelp";title.textContent="🧮 Fazer a conta de quanto cobrar";grid.className="price-grid";said.id="priceSaid";said.setAttribute("role","status");
 const read=()=>Object.fromEntries(Object.entries(inputs).map(([key,input])=>[key,input.value.trim()===""?0:Number(input.value.replace(",","."))]));let price=0;
 const use=pickButton("Usar este preço",()=>{fillCfg("f_sale_price_per_m",price.toFixed(2));cfgSaid("Preço preenchido. Clique em Salvar para usar.")});use.id="priceUse";use.hidden=true;
 const show=()=>{const result=pricePerMeter(read()),half=read().hour>0&&!(read().speed>0);price=result?result.price:0;use.hidden=!(price>0);said.textContent=!result?"Confira os números: perda até 90% e margem até 95%.":price>0?`Cobre ${reais(result.price)} por metro. Ele custa ${reais(result.cost)} e sobram ${reais(result.price-result.cost)}.`+(half?" Falta dizer quantos metros por hora para somar o trabalho.":""):"Preencha pelo menos o preço do filme."};
 const start={inkLiter:d.ink_price_per_liter,speed:d.print_speed_m_h,waste:"5",margin:"50"};
 for(const [key,label] of COST_FIELDS){const holder=document.createElement("label"),input=document.createElement("input");input.type="text";input.inputMode="decimal";input.id="price_"+key;input.maxLength=9;input.value=Number(start[key])>0?String(start[key]).replace(".",","):"";input.addEventListener("input",event=>{event.stopPropagation();show()});inputs[key]=input;holder.append(label,input);grid.append(holder)}
 box.append(title,grid,said,use);g.append(box);show()}
function factoryCfg(){const wanted=window._cfg&&window._cfg._defaults;if(!wanted)return;let changed=0;
 for(const [key,value] of Object.entries(wanted)){const pairs=key==="ink_limit"?Object.entries(value).map(([c,v])=>["ink_"+c,v]):[["f_"+key,value]];
  for(const [id,want] of pairs){const input=$(id);if(!input)continue;const before=input.type==="checkbox"?input.checked:input.value;fillCfg(id,want);if(before!==(input.type==="checkbox"?input.checked:input.value))changed++}}
 cfgSaid(changed?`${changed} ${changed===1?"ajuste voltou":"ajustes voltaram"} ao padrão. Confira e clique em Salvar, ou feche sem salvar para manter como estava.`:"Cor, branco e resolução já estão no padrão.")}
// Mudou o que sai no filme: lembra de conferir antes de produzir.
function changesPrint(before,after){const keys=COLOR_FIELDS.concat(Object.keys(before._defaults||{})).filter(key=>key!=="experimental_fast_rip"||after[key]);
 const flat=v=>v&&typeof v==="object"?Object.keys(v).sort().map(k=>k+Number(v[k])).join():String(v);return keys.some(key=>key in after&&flat(before[key])!==flat(after[key]))}

// Integrações: "Testar" usa o que está na tela, mesmo antes de salvar.
const INTEGRATION_ENDS={webhook_url:"webhook",trello_out_list:"trello",notion_db:"notion",jira_project:"jira"};
const INTEGRATION_NAMES={webhook:"o webhook",trello:"o Trello",notion:"o Notion",jira:"o Jira"};
function integrationData(service){const data={service};for(const f of SCHEMA)if(f[0].startsWith(service+"_")){const input=$("f_"+f[0]);if(input)data[f[0]]=input.value}return data}
function renderIntegration(g,service){const box=document.createElement("div"),said=document.createElement("small");box.className="full pick-row";box.dataset.follow="1";said.id="said_"+service;said.setAttribute("role","status");
 const ask=async(button,extra)=>{button.disabled=true;said.className="";said.textContent="Falando com "+INTEGRATION_NAMES[service]+"…";const r=await api("/api/integrations/check",{method:"POST",body:JSON.stringify({...integrationData(service),...extra})});button.disabled=false;if(r.stale)return null;if(!r.ok){said.className="folder-status-warning";said.textContent="⚠ "+cfgError(r.d.error||"Não deu certo.");return null}return r.d};
 const test=pickButton("Testar "+INTEGRATION_NAMES[service],async button=>{const d=await ask(button,{});if(d)said.textContent="✓ "+d.message});test.id="test_"+service;box.append(test);
 if(service==="trello"){const find=pickButton("Buscar minhas listas",async button=>{const d=await ask(button,{lists:true});if(!d)return;said.textContent=d.lists.length?`${d.lists.length} listas encontradas. Escolha acima e clique em Salvar.`:"Esta conta não tem quadros abertos.";for(const key of ["trello_in_list","trello_out_list"])chooseList(key,d.lists)});find.id="findLists";box.append(find)}
 box.append(said);g.append(box)}
// O campo de código continua valendo; a lista só o preenche.
function chooseList(key,lists){const input=$("f_"+key);if(!input||!lists.length)return;let select=$("pick_"+key);if(!select){select=document.createElement("select");select.id="pick_"+key;select.setAttribute("aria-label",key==="trello_in_list"?"Lista de entrada":"Lista de prontos");select.addEventListener("change",()=>fillCfg("f_"+key,select.value));input.closest("label").append(select)}
 const none=document.createElement("option");none.value="";none.textContent="Nenhuma";select.replaceChildren(none,...lists.map(l=>{const o=document.createElement("option");o.value=l.id;o.textContent=l.name;return o}));select.value=lists.some(l=>l.id===input.value)?input.value:""}

async function restoreBackup(input){const file=input.files[0];input.value="";if(!file)return;
 if(!confirm(`Restaurar ${file.name}?\n\nOs relatórios da cópia são somados aos daqui, sem repetir. As configurações, o perfil ICC e a marca passam a ser os da cópia. Senhas, contas e pastas deste computador ficam.`))return;
 const button=$("backupRestore");button.disabled=true;cfgSaid("Restaurando a cópia…");const r=await api("/api/backup/restore",{method:"POST",body:file});button.disabled=false;if(r.stale)return;
 if(!r.ok){cfgSaid(r.d.error||"Não foi possível restaurar a cópia.");return}
 const d=r.d,rows=d.rows?`${d.rows} ${d.rows===1?"linha nova":"linhas novas"} de relatório`:"nenhum relatório novo",text=`Cópia restaurada: ${rows}`+(d.settings?", configurações aplicadas.":`. As configurações ficaram como estavam: ${cfgError(d.problem)}`)+(d.folders_kept?" As pastas que não existem aqui foram mantidas.":"");
 await showCfg();cfgSaid(text);poll(true)}

// Clientes do dia ou do mês escolhido no relatório, com a mensagem de pedido pronto.
let customersRequest=0;
function openCustomers(){if(!token){openCfg();return}$("customersDlg").showModal();loadCustomers(false)}
function customerMessage(c){const arts=c.arts.slice(0,20).map(a=>`- ${a.name}${a.prints>1?` (${a.prints} vezes)`:""}`);if(c.arts.length>20)arts.push(`- e mais ${c.arts.length-20}`);
 return `Olá, ${c.name}! Seu pedido está pronto:\n${arts.join("\n")}\nTotal: ${c.meters.toLocaleString("pt-BR",{minimumFractionDigits:2,maximumFractionDigits:2})} m de filme${c.value!=null?`, ${reais(c.value)}`:""}`}
async function loadCustomers(month){const request=++customersRequest,day=$("reportDay").value||reportToday;$("customersDay").setAttribute("aria-pressed",String(!month));$("customersMonth").setAttribute("aria-pressed",String(month));$("customersMsg").textContent="Somando…";
 const r=await api("/api/customers"+(!day?"":month?`?month=${day.slice(0,7)}`:`?day=${day}`));if(r.stale||request!==customersRequest)return;if(!r.ok){$("customersMsg").textContent=r.d.error||"Não foi possível ler o relatório.";return}
 const list=r.d.customers,when=r.d.period.split("-").reverse().join("/"),named=list.filter(c=>c.name).length;
 $("customersMsg").textContent=list.length?`${when}: ${named} ${named===1?"cliente":"clientes"}. O nome vem da observação de cada arte.`:`${when}: nada impresso.`;
 $("customersList").replaceChildren(...list.map(c=>{const li=document.createElement("li"),name=document.createElement("strong"),text=document.createElement("small");name.textContent=c.name||"Sem observação";
  text.textContent=`${c.arts.length} ${c.arts.length===1?"arte":"artes"}, ${c.prints} ${c.prints===1?"impressão":"impressões"}, ${c.meters.toLocaleString("pt-BR",{maximumFractionDigits:2})} m${c.value!=null?`, ${reais(c.value)}`:""}`;li.append(name,text);
  if(c.name){const copy=pickButton("📋 Copiar aviso de pedido pronto",async b=>{const label=b.textContent;b.textContent=await copyText(customerMessage(c))?"✓ Copiado":"Não deu para copiar";setTimeout(()=>{b.textContent=label},2500)});li.append(copy)}return li}))}

// Ajustar arte: a prévia vem do mesmo código que grava o arquivo final.
let artShown=null,artRequest=0,artUrl="";
function artButton(name,where){const b=pickButton("🪄 Ajustar",()=>openArt(name,where));b.dataset.action="adjust";b.title="Tirar o fundo, tirar o preto ou cortar a sobra";b.setAttribute("aria-label","Ajustar "+name);return b}
function artChoice(){return{background:$("artBackground").checked,inside:$("artInside").checked,tolerance:$("artTolerance").value,black:$("artBlack").value,trim:$("artTrim").checked}}
function openArt(name,where){if(!token){openCfg();return}artShown={name,where};$("artForm").reset();$("artName").textContent=name;$("artImage").hidden=true;document.querySelector("[name=artCloth]").checked=true;artCloth();$("artDlg").showModal();previewArt()}
function artCloth(){$("artCloth").style.background=document.querySelector("[name=artCloth]:checked").value}
async function previewArt(){const request=++artRequest,choice=artChoice(),any=choice.background||choice.black||choice.trim;$("artTolerance").disabled=$("artInside").disabled=!choice.background;$("artSave").disabled=!any;$("artMsg").textContent="Preparando a prévia…";
 let r;try{r=await fetch("/api/art/preview",{method:"POST",headers:{"X-Token":token,"Content-Type":"application/json"},body:JSON.stringify({...artShown,...choice,after:Boolean(any)})})}catch(e){if(request===artRequest)$("artMsg").textContent="Sem resposta do AutoRIP.";return}
 if(request!==artRequest)return;if(!r.ok){const d=await r.json().catch(()=>({}));if(request!==artRequest)return;$("artMsg").textContent="⚠ "+(d.error||"Não foi possível mostrar a prévia.");$("artSave").disabled=true;return}
 const blob=await r.blob();if(request!==artRequest)return;if(artUrl)URL.revokeObjectURL(artUrl);artUrl=URL.createObjectURL(blob);const image=$("artImage");image.src=artUrl;image.alt="Prévia de "+artShown.name;image.hidden=false;$("artMsg").textContent=choice.black?"Confira no tecido preto: tem que parecer igual.":"Confira as bordas antes de guardar."}
async function saveArt(){const button=$("artSave"),label=button.textContent;button.disabled=true;button.textContent="Guardando…";try{const r=await api("/api/art/adjust",{method:"POST",body:JSON.stringify({...artShown,...artChoice()})});if(r.stale)return;
  if(!r.ok){$("artMsg").textContent="⚠ "+(r.d.error||"Não foi possível guardar.");return}
  $("artDlg").close();const less=Math.round(r.d.saved*100);notify(`${r.d.name} está na entrada${less>0?`, com ${less}% menos área impressa`:""}. A original fica em Concluídos.`);pollHotFiles(true);if($("doneBox").open)loadDoneFiles()}finally{button.disabled=false;button.textContent=label}}
