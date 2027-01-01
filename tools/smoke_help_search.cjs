// Busca acessível na Ajuda em navegador real, incluindo acentos e telas estreitas.
const {chromium}=require(process.env.AUTORIP_PLAYWRIGHT_MODULE||'playwright');
const {spawn}=require('node:child_process');
const {createInterface}=require('node:readline');
const fs=require('node:fs'),path=require('node:path'),os=require('node:os'),assert=require('node:assert/strict');
const output=process.argv[2]||fs.mkdtempSync(path.join(os.tmpdir(),'autorip-help-search-'));
fs.mkdirSync(output,{recursive:true});
(async()=>{
 let child,browser,lines;
 try{
  child=spawn(process.env.AUTORIP_PYTHON||'python',[path.join(__dirname,'_queue_smoke_app.py'),'--polling-fixtures']);
  let stderr='';child.stderr.on('data',data=>stderr+=data);
  lines=createInterface({input:child.stdout});
  const ready=await new Promise((resolve,reject)=>{const timeout=setTimeout(()=>reject(new Error(stderr||'Harness timeout')),20000);lines.once('line',line=>{clearTimeout(timeout);resolve(JSON.parse(line))})});
  browser=await chromium.launch({headless:true,...(process.env.AUTORIP_CHROMIUM?{executablePath:process.env.AUTORIP_CHROMIUM}:{}),args:process.env.AUTORIP_NO_SANDBOX==='1'?['--no-sandbox']:[]});
  const page=await browser.newPage({viewport:{width:1280,height:900}}),errors=[],missing=[];
  page.on('pageerror',error=>errors.push(error.message));page.on('response',response=>{if(response.status()===404)missing.push(response.url())});page.setDefaultTimeout(10000);
  await page.goto(ready.url);
  await page.evaluate(async()=>{token='queue-browser-token';await Promise.all([poll(true),pollPrints(true),pollHotFiles(true)]);dlg.close()});
  const opener=page.getByRole('button',{name:'❔ Ajuda',exact:true}),dialog=page.locator('#helpDlg'),search=page.locator('#helpSearch');
  await opener.click();assert(await dialog.evaluate(element=>element.open));
  assert.equal(await page.evaluate(()=>document.activeElement.id),'helpSearch','opening the help dialog focuses its search field');
  const allItems=page.locator('#helpDlg .help-card, #helpDlg > .help-note:not(:last-child)'),initialCount=await allItems.count();
  assert(initialCount>=15,`expected the help topics and notes to be searchable; got ${initialCount}`);
  const visibleCards=page.locator('#helpDlg .help-card:not([hidden])');
  await search.fill('varias artes');
  assert.equal(await visibleCards.count(),1,'accent-insensitive search finds “Várias artes numa folha”');
  assert.equal(await visibleCards.first().locator('h3').innerText(),'Várias artes numa folha');
  assert.equal(await page.locator('#helpSearchStatus').innerText(),'1 resultado.');
  assert(await page.locator('#helpSearchClear').isVisible());
  await search.fill('nao existe este assunto');
  assert.equal(await visibleCards.count(),0);
  assert.equal(await page.locator('#helpSearchStatus').innerText(),'Nenhum resultado. Tente outra palavra.');
  assert.equal(await page.locator('#helpDlg .help-grid:not([hidden])').count(),0,'empty grids are hidden');
  await page.locator('#helpSearchClear').click();
  assert.equal(await page.locator('#helpDlg .help-card:not([hidden]), #helpDlg > .help-note:not(:last-child):not([hidden])').count(),initialCount,'clear restores all help topics');
  assert.equal(await page.locator('#helpSearchStatus').innerText(),'Todos os tópicos e dicas.');
  await search.fill('perfil ICC');
  assert((await visibleCards.allInnerTexts()).some(text=>text.includes('Impressora nova ou troca de tinta')));
  await page.keyboard.press('Escape');await page.keyboard.press('Escape');
  assert.equal(await dialog.evaluate(element=>element.open),false,'Escape closes the native dialog');
  assert(await page.evaluate(()=>document.activeElement.tagName==='BUTTON'&&document.activeElement.textContent.includes('Ajuda')),'closing returns focus to the opener');
  await opener.click();
  assert.equal(await search.inputValue(),'','reopening starts with a clean search');
  assert.equal(await page.evaluate(()=>document.activeElement.id),'helpSearch');
  await page.setViewportSize({width:390,height:844});
  assert(await dialog.evaluate(element=>element.scrollWidth<=element.clientWidth),'help dialog has no horizontal overflow on mobile');
  await search.fill('varias artes');
  assert.equal(await visibleCards.count(),1);
  assert(await page.evaluate(()=>document.documentElement.scrollWidth<=innerWidth),'the panel has no horizontal overflow on mobile');
  await page.waitForTimeout(300);
  await page.screenshot({path:path.join(output,'help-search-mobile.png')});
  assert.deepEqual(errors,[],'browser console has no uncaught page errors');assert.deepEqual(missing,[],'the panel requests no missing assets');
  const report={passed:true,searchableItems:initialCount,accentInsensitiveSearch:true,clearAndNoResults:true,keyboardCloseAndFocusReturn:true,reopenResetsSearch:true,mobileWidth:390,noHorizontalOverflow:true,pageErrors:errors,missingAssets:missing};
  fs.writeFileSync(path.join(output,'report.json'),JSON.stringify(report,null,2));console.log(JSON.stringify(report,null,2));
 }finally{
  if(browser)await browser.close();
  if(child&&child.exitCode===null){const stopped=new Promise(resolve=>child.once('exit',resolve));child.stdin.end(JSON.stringify({operation:'stop'})+'\n');await stopped}
  if(lines)lines.close();
 }
})().catch(error=>{console.error(error);process.exitCode=1});
