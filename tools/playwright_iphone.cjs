// Faz os smokes do painel rodarem no WebKit, o motor do Safari: quem acompanha a fila pelo iPhone usa ele.
//   AUTORIP_PLAYWRIGHT_MODULE=$PWD/tools/playwright_iphone.cjs AUTORIP_PLAYWRIGHT_REAL=playwright node tools/smoke_queue_ui.cjs saida
const real=require(process.env.AUTORIP_PLAYWRIGHT_REAL||'playwright');
module.exports={...real,chromium:{launch:({executablePath,args,...options}={})=>real.webkit.launch(options)}};
