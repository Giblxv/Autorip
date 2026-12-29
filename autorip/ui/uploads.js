// Envia os objetos File diretamente; não duplica artes grandes em base64/ArrayBuffer.
let uploadFiles=[],uploadRunning=false,uploadEpoch=0,uploadController=null;
window.pendingUploadOpen=false;

function uploadResponse(path,options,headers,signal,keepAlive){
 return new Promise((resolve,reject)=>{
  const xhr=new XMLHttpRequest();
  const abort=()=>xhr.abort();
  function finish(error,response){
   signal.removeEventListener("abort",abort);xhr.onload=xhr.onerror=xhr.onabort=xhr.onprogress=xhr.upload.onprogress=null;
   if(error)reject(error);else resolve(response);
  }
  if(signal.aborted){reject(new DOMException("Envio interrompido","AbortError"));return}
  xhr.open("POST",path);for(const [key,value] of Object.entries(headers))xhr.setRequestHeader(key,value);
  xhr.onload=()=>finish(null,new Response(xhr.responseText,{status:xhr.status,headers:{"Content-Type":xhr.getResponseHeader("Content-Type")||"application/json"}}));
  xhr.onerror=()=>finish(new Error("Falha de conexão durante o envio"));
  xhr.onabort=()=>finish(new DOMException("Envio interrompido","AbortError"));
  xhr.onprogress=keepAlive;
  xhr.upload.onprogress=event=>{keepAlive();options.onUploadProgress(event)};
  signal.addEventListener("abort",abort,{once:true});
  try{xhr.send(options.body)}catch(error){finish(error)}
 });
}

function uploadControls(){
 $("pickUploadFiles").disabled=$("pickUploadPhotos").disabled=$("uploadWidth").disabled=$("uploadNote").disabled=$("uploadClear").disabled=uploadRunning;
 $("sendUpload").disabled=$("keepUpload").disabled=uploadRunning||!uploadFiles.length;
}
// Lê só o cabeçalho do PNG ou do JPEG: tamanho, DPI e se há transparência, sem abrir a imagem inteira.
async function readArtHeader(file){
 const view=new DataView(await file.slice(0,262144).arrayBuffer()),size=view.byteLength;
 const text=(at,length)=>{let out="";for(let i=0;i<length&&at+i<size;i++)out+=String.fromCharCode(view.getUint8(at+i));return out};
 if(size>33&&view.getUint32(0)===0x89504e47){
  const art={width:view.getUint32(16),height:view.getUint32(20),dpi:0,opaque:[0,2,3].includes(view.getUint8(25))};
  for(let at=8;at+12<=size;){const length=view.getUint32(at),kind=text(at+4,4);if(kind==="IDAT"||kind==="IEND")break;
   if(kind==="tRNS")art.opaque=false;if(kind==="pHYs"&&at+17<=size&&view.getUint8(at+16)===1)art.dpi=view.getUint32(at+8)*.0254;at+=12+length}
  return art;
 }
 if(size>4&&view.getUint16(0)===0xffd8){
  const art={width:0,height:0,dpi:0,opaque:true};let turned=false;
  for(let at=2;at+10<=size&&view.getUint8(at)===0xff;){const marker=view.getUint8(at+1),length=view.getUint16(at+2);
   if(marker===0xe0&&text(at+4,4)==="JFIF"&&at+16<=size){const unit=view.getUint8(at+11),density=view.getUint16(at+12);if(density>1)art.dpi=unit===1?density:unit===2?density*2.54:0}
   if(marker===0xe1&&text(at+4,4)==="Exif"){const base=at+10,little=text(base,2)==="II";const dir=base+view.getUint32(base+4,little);
    if(dir+2<=size)for(let i=0,n=view.getUint16(dir,little);i<n&&dir+14+i*12<=size;i++)if(view.getUint16(dir+2+i*12,little)===274)turned=view.getUint16(dir+10+i*12,little)>=5}
   if(marker>=0xc0&&marker<=0xcf&&![0xc4,0xc8,0xcc].includes(marker)){art.height=view.getUint16(at+5);art.width=view.getUint16(at+7);break}
   at+=2+length}
  if(turned)[art.width,art.height]=[art.height,art.width];
  return art.width&&art.height?art:null;
 }
 return null;
}
const artHeaders=new WeakMap();
function describeArt(art,widthCm){
 const dpi=art.dpi>=30&&art.dpi<=2400?art.dpi:300,width=widthCm>0?widthCm:art.width/dpi*2.54,real=art.width*2.54/width,parts=[`${formatCm(width)} × ${formatCm(width*art.height/art.width)} cm`],warnings=[];
 if(!art.dpi&&!(widthCm>0))warnings.push("sem DPI no arquivo: confira o tamanho");
 if(real<150)warnings.push(`resolução baixa (${Math.round(real)} dpi)`);if(art.opaque)warnings.push("sem transparência: o fundo também imprime");
 return{size:parts.join(""),warnings};
}
function showArtInfo(file,row){
 const paint=art=>{if(!art||!row.isConnected)return;const info=describeArt(art,Number($("uploadWidth").value));row.querySelectorAll("small").forEach(node=>node.remove());
  for(const [text,name] of [[info.size,"upload-size"],...info.warnings.map(text=>["⚠ "+text,"upload-warning"])]){const node=document.createElement("small");node.className=name;node.textContent=text;row.append(node)}};
 if(artHeaders.has(file)){paint(artHeaders.get(file));return}
 readArtHeader(file).catch(()=>null).then(art=>{artHeaders.set(file,art);paint(art);showClear()});
}
// Tirar o fundo só aparece quando alguma arte escolhida não tem transparência, e vale só para elas.
function showClear(){const n=uploadFiles.filter(file=>artHeaders.get(file)?.opaque).length;$("uploadClearBox").hidden=!n;if(!n)$("uploadClear").checked=false;
 $("uploadClearText").textContent=`Tirar o fundo de uma cor só ${n===uploadFiles.length?(n===1?"desta arte":"destas artes"):n===1?"da arte sem transparência":`das ${n} artes sem transparência`}. Se o fundo tiver desenho, a arte não entra e o motivo aparece aqui.`}
function renderUploadSelection(){
 const list=$("uploadSelection");list.replaceChildren();
 for(const file of uploadFiles.slice(0,100)){const row=document.createElement("li");row.textContent=file.name+" · "+humanSize(file.size);list.append(row);showArtInfo(file,row)}
 const bytes=uploadFiles.reduce((sum,file)=>sum+file.size,0);
 $("uploadSummary").textContent=uploadFiles.length?`${uploadFiles.length} arquivo(s) · ${humanSize(bytes)}`+(uploadFiles.length>100?" · exibindo os primeiros 100":""):"";
 uploadControls();showClear();
}
window.resetUploads=()=>{
 uploadEpoch++;uploadController?.abort();uploadController=null;uploadRunning=false;uploadFiles=[];window.pendingUploadOpen=false;
 $("file").value=$("uploadPhotos").value="";$("uploadDlg").close();renderUploadSelection();
 $("uploadStatus").textContent="Nenhum arquivo selecionado.";$("uploadProgress").hidden=true;$("uploadProgress").value=0;
};
function openUpload(){
 if(appClosed)return;
 if(!token){window.pendingUploadOpen=true;notify("Entre para enviar arquivos do seu aparelho.");openCfg();return}
 if(!uploadRunning)$("uploadWidth").value=$("wcm").value;
 if(!$("uploadDlg").open)$("uploadDlg").showModal();renderUploadSelection();
}
function pickUploadFiles(photos){
 if(uploadRunning)return;
 $(photos?"uploadPhotos":"file").click();
}
function selectUploadFiles(files){
 if(uploadRunning){notify("Aguarde o envio atual terminar.");return}
 if(!token){openUpload();return}
 const selected=Array.from(files);if(!selected.length)return;
 const invalid=selected.filter(file=>!/^.+\.(png|jpe?g|tiff?|webp)$/i.test(file.name)||!file.size);
 const accepted=selected.filter(file=>!invalid.includes(file)),refused=invalid.map(file=>file.name);
 if(!accepted.length){notify("Selecione arquivos PNG, JPEG, TIFF ou WebP válidos e não vazios.");return}
 // Um PDF no meio da seleção não descarta as artes boas: diz qual ficou de fora.
 if(refused.length)notify(`${refused.length===1?"Ficou de fora":"Ficaram de fora"} (use PNG, JPEG, TIFF ou WebP): ${refused.slice(0,3).join(", ")}${refused.length>3?` e mais ${refused.length-3}`:""}.`);
 uploadFiles=accepted;$("file").value=$("uploadPhotos").value="";
 $("uploadProgress").hidden=true;$("uploadProgress").value=0;
 $("uploadStatus").textContent="Confira os arquivos e toque em Enviar para a fila de RIP.";openUpload();
}
async function keepSelectedUploads(){
 // No automático a pasta de entrada vai direto para o RIP: a folha não teria as artes para juntar.
 if(token&&$("sw").getAttribute("aria-checked")==="true"){
  if(!confirm("Para montar uma folha, o modo automático precisa ficar desligado: com ele ligado, cada arte vai sozinha para o RIP.\n\nDesligar o modo automático agora?"))return;
  const r=await api("/api/auto",{method:"POST",body:JSON.stringify({on:false})});
  if(r.stale)return;if(!r.ok){$("uploadStatus").textContent=r.d.error||"Não foi possível desligar o modo automático.";return}
  poll(true);
 }
 await sendSelectedUploads(true);
}
async function sendSelectedUploads(keep=false){
 const keptNames=[];
 if(uploadRunning||!uploadFiles.length)return;
 if(!token){openUpload();return}
 const width=$("uploadWidth").value,clear=$("uploadClear").checked,note=($("uploadNote")?.value||"").trim();
 if(width&&(!Number.isFinite(Number(width))||Number(width)<=0||Number(width)>300)){$("uploadStatus").textContent="Informe uma largura maior que zero e até 300 cm.";return}
 const session=token,epoch=++uploadEpoch,batch=[...uploadFiles],total=batch.reduce((sum,file)=>sum+file.size,0);
 const current=()=>!appClosed&&token===session&&epoch===uploadEpoch;
 uploadController=new AbortController();uploadRunning=true;uploadControls();$("wcm").value=width;
 $("uploadProgress").hidden=false;$("uploadProgress").value=0;
 let sent=0,bytes=0,done=0;const failed=[],reasons=[];
 try{
  for(const file of batch){
   if(!current())return;
   $("uploadStatus").textContent=`Enviando ${done+1}/${batch.length}: ${file.name}`;
   const r=await api(`/api/upload?name=${encodeURIComponent(file.name)}&width=${encodeURIComponent(width)}${note?`&note=${encodeURIComponent(note)}`:""}${keep?"&keep=1":""}${clear&&artHeaders.get(file)?.opaque?"&clear=1":""}`,{
    method:"POST",body:file,signal:uploadController.signal,
    onUploadProgress:event=>{if(!current())return;const loaded=Math.min(event.loaded,file.size);$("uploadProgress").value=(bytes+loaded)/total;
     $("uploadStatus").textContent=loaded>=file.size?`Validando ${done+1}/${batch.length} e adicionando à fila: ${file.name}`:
      `Enviando ${done+1}/${batch.length}: ${file.name} · ${humanSize(loaded)} de ${humanSize(file.size)}`}
   });
   if(!current()||r.stale)return;
   // Arte recusada (corrompida, grande demais): as outras continuam. Fila cheia, disco ou rede param tudo.
   if([400,413,415,422].includes(r.status)&&batch.length>1){failed.push(file);reasons.push(`${file.name}: ${r.d.error||"recusado"}`);done++;bytes+=file.size;uploadFiles.shift();$("uploadProgress").value=bytes/total;continue}
   if(!r.ok){uploadFiles=[...failed,...uploadFiles];$("uploadStatus").textContent=`${sent} de ${batch.length} enviado(s). ${file.name}: ${r.d.error||"Falha no envio; confira a fila antes de tentar novamente."}`;return}
   if(keep&&r.d.kept)keptNames.push(r.d.kept);
   sent++;done++;bytes+=file.size;uploadFiles.shift();$("uploadProgress").value=bytes/total;
  }
  if(current()&&failed.length){uploadFiles=failed;$("uploadStatus").textContent=`${sent} de ${batch.length} enviado(s). Não entrou: ${reasons.join(" · ")}`;notify(`${failed.length} ${failed.length===1?"arte não entrou":"artes não entraram"} na fila. Veja o motivo na janela de envio.`)}
  else if(current()&&keep){$("uploadStatus").textContent=`${sent} arquivo(s) guardado(s) na pasta de entrada.`;pollHotFiles(true);$("uploadDlg").close();openSheetPlanner(keptNames)}
  else if(current()){$("uploadStatus").textContent=`${sent} arquivo(s) enviado(s) e adicionado(s) à fila de RIP.`;notify("Artes recebidas pelo AutoRIP.")}
 }finally{
  if(current()){uploadController=null;uploadRunning=false;renderUploadSelection();poll(true)}
 }
}
$("file").onchange=event=>selectUploadFiles(event.target.files);
$("uploadPhotos").onchange=event=>selectUploadFiles(event.target.files);
$("dlg").addEventListener("close",()=>window.pendingUploadOpen=false);
