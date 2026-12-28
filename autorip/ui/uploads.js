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
 $("pickUploadFiles").disabled=$("pickUploadPhotos").disabled=$("uploadWidth").disabled=$("uploadNote").disabled=uploadRunning;
 $("sendUpload").disabled=uploadRunning||!uploadFiles.length;
}
function renderUploadSelection(){
 const list=$("uploadSelection");list.replaceChildren();
 for(const file of uploadFiles.slice(0,100)){const row=document.createElement("li");row.textContent=file.name+" · "+humanSize(file.size);list.append(row)}
 const bytes=uploadFiles.reduce((sum,file)=>sum+file.size,0);
 $("uploadSummary").textContent=uploadFiles.length?`${uploadFiles.length} arquivo(s) · ${humanSize(bytes)}`+(uploadFiles.length>100?" · exibindo os primeiros 100":""):"";
 uploadControls();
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
async function sendSelectedUploads(){
 if(uploadRunning||!uploadFiles.length)return;
 if(!token){openUpload();return}
 const width=$("uploadWidth").value,note=($("uploadNote")?.value||"").trim();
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
   const r=await api(`/api/upload?name=${encodeURIComponent(file.name)}&width=${encodeURIComponent(width)}${note?`&note=${encodeURIComponent(note)}`:""}`,{
    method:"POST",body:file,signal:uploadController.signal,
    onUploadProgress:event=>{if(!current())return;const loaded=Math.min(event.loaded,file.size);$("uploadProgress").value=(bytes+loaded)/total;
     $("uploadStatus").textContent=loaded>=file.size?`Validando ${done+1}/${batch.length} e adicionando à fila: ${file.name}`:
      `Enviando ${done+1}/${batch.length}: ${file.name} · ${humanSize(loaded)} de ${humanSize(file.size)}`}
   });
   if(!current()||r.stale)return;
   // Arte recusada (corrompida, grande demais): as outras continuam. Fila cheia, disco ou rede param tudo.
   if([400,413,415,422].includes(r.status)&&batch.length>1){failed.push(file);reasons.push(`${file.name}: ${r.d.error||"recusado"}`);done++;bytes+=file.size;uploadFiles.shift();$("uploadProgress").value=bytes/total;continue}
   if(!r.ok){uploadFiles=[...failed,...uploadFiles];$("uploadStatus").textContent=`${sent} de ${batch.length} enviado(s). ${file.name}: ${r.d.error||"Falha no envio; confira a fila antes de tentar novamente."}`;return}
   sent++;done++;bytes+=file.size;uploadFiles.shift();$("uploadProgress").value=bytes/total;
  }
  if(current()&&failed.length){uploadFiles=failed;$("uploadStatus").textContent=`${sent} de ${batch.length} enviado(s). Não entrou: ${reasons.join(" · ")}`;notify(`${failed.length} ${failed.length===1?"arte não entrou":"artes não entraram"} na fila. Veja o motivo na janela de envio.`)}
  else if(current()){$("uploadStatus").textContent=`${sent} arquivo(s) enviado(s) e adicionado(s) à fila de RIP.`;notify("Artes recebidas pelo AutoRIP.")}
 }finally{
  if(current()){uploadController=null;uploadRunning=false;renderUploadSelection();poll(true)}
 }
}
$("file").onchange=event=>selectUploadFiles(event.target.files);
$("uploadPhotos").onchange=event=>selectUploadFiles(event.target.files);
$("dlg").addEventListener("close",()=>window.pendingUploadOpen=false);
