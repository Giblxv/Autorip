// Smoke obrigatório antes de publicar: abre o painel num navegador de verdade e usa as contas
// pela tela (primeiro acesso, sair, entrar, trocar a senha), sem atalhos por token.
const {chromium}=require(process.env.AUTORIP_PLAYWRIGHT_MODULE||'playwright');
const {spawn}=require('node:child_process');
const {createInterface}=require('node:readline');
const path=require('node:path'),fs=require('node:fs'),assert=require('node:assert/strict');
const shots=process.argv[2];if(shots)fs.mkdirSync(shots,{recursive:true});
const FIRST='senha-de-teste-1',SECOND='senha-de-teste-2';
(async()=>{
 const child=spawn(process.env.AUTORIP_PYTHON||'python',[path.join(__dirname,'_account_smoke_app.py')]);
 let stderr='';child.stderr.on('data',data=>stderr+=data);
 const lines=createInterface({input:child.stdout});
 let browser;const errors=[],results=[];
 try{
  const {url}=await new Promise((resolve,reject)=>{const timer=setTimeout(()=>reject(new Error('O AutoRIP não iniciou: '+stderr)),30000);
   lines.once('line',line=>{clearTimeout(timer);resolve(JSON.parse(line))});child.once('exit',code=>{clearTimeout(timer);reject(new Error(`O AutoRIP saiu (${code}): ${stderr}`))})});
  browser=await chromium.launch({headless:true,...(process.env.AUTORIP_CHROMIUM?{executablePath:process.env.AUTORIP_CHROMIUM}:{}),args:process.env.AUTORIP_NO_SANDBOX==='1'?['--no-sandbox']:[]});
  async function open(options={}){const context=await browser.newContext({viewport:{width:1366,height:850},reducedMotion:'reduce',...options}),page=await context.newPage();
   page.setDefaultTimeout(10000);page.on('pageerror',e=>errors.push(e.message));page.on('dialog',d=>d.accept());await page.goto(url);return page}
  async function step(name,fn){await fn();results.push(name)}
  const text=(page,id)=>page.locator('#'+id).innerText();
  const logged=(page,name)=>page.waitForFunction(n=>!document.getElementById('dlg').open&&document.getElementById('acctLabel').textContent===n,name);
  async function login(page,password){await page.fill('#acctInput','Operador');await page.fill('#pw',password);await page.click('#loginBtn')}
  async function openSettings(page){await page.evaluate(()=>document.getElementById('dlg').open)||await page.click('header button[onclick="openCfg()"]');await page.waitForSelector('#cfgBox',{state:'visible'});await page.waitForSelector('#pwAcct option',{state:'attached'})}
  const pc=await open();
  await step('o painel abre e pede para criar a primeira conta',async()=>{
   await pc.waitForSelector('#loginBox',{state:'visible'});assert.match(await text(pc,'dlgTitle'),/Criar conta/);
   if(shots)await pc.screenshot({path:path.join(shots,'1-primeiro-acesso.png')})});
  await step('a senha digitada não se apaga sozinha',async()=>{
   await pc.fill('#acctInput','Operador');await pc.fill('#pw',FIRST);await pc.fill('#pw2',FIRST);await pc.waitForTimeout(2500);
   assert.equal(await pc.inputValue('#pw'),FIRST);assert.equal(await pc.inputValue('#pw2'),FIRST)});
  await step('a primeira conta é criada e o painel carrega',async()=>{
   await pc.click('#loginBtn');await logged(pc,'Operador');await pc.waitForFunction(()=>!document.getElementById('jobs').textContent.includes('Faça login'));
   if(shots)await pc.screenshot({path:path.join(shots,'2-painel.png')})});
  const phone=await open({viewport:{width:390,height:844}});
  await step('um segundo navegador abre logado no mesmo computador',async()=>{await logged(phone,'Operador')});
  await step('senha atual errada não troca a senha',async()=>{
   await openSettings(pc);await pc.fill('#pwCur','senha-errada-0');await pc.fill('#pwNew',SECOND);await pc.click('button[onclick="changePassword()"]');
   await pc.waitForFunction(()=>/senha atual/i.test(document.getElementById('acctMsg').textContent))});
  await step('senha atual certa troca a senha',async()=>{
   await pc.fill('#pwCur',FIRST);await pc.fill('#pwNew',SECOND);await pc.click('button[onclick="changePassword()"]');
   await pc.waitForFunction(()=>/trocada/i.test(document.getElementById('acctMsg').textContent));
   if(shots)await pc.screenshot({path:path.join(shots,'3-senha-trocada.png')})});
  await step('o outro aparelho é desconectado',async()=>{await phone.waitForSelector('#loginBox',{state:'visible'})});
  await step('sair pede login de novo',async()=>{await pc.click('.session-row button[onclick="logoutPanel(false)"]');await pc.waitForSelector('#loginBox',{state:'visible'})});
  await step('a senha antiga não entra mais',async()=>{await login(pc,FIRST);await pc.waitForFunction(()=>/incorreta/i.test(document.getElementById('lmsg').textContent))});
  await step('a senha nova entra',async()=>{await login(pc,SECOND);await logged(pc,'Operador')});
  assert.deepEqual(errors,[]);
  console.log(JSON.stringify({passed:true,steps:results},null,1));
 }catch(error){console.log(JSON.stringify({passed:false,steps:results,error:error.message,pageErrors:errors,server:stderr.slice(-1500)},null,1));process.exitCode=1}
 finally{if(browser)await browser.close();child.removeAllListeners('exit');child.kill()}
})();
