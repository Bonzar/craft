const assert=require('node:assert/strict');
const {chromium}=require(process.env.FIXTURE_PLAYWRIGHT);
(async()=>{
  const browser=await chromium.launch({executablePath:process.env.FIXTURE_CHROME,
    args:['--ignore-certificate-errors-spki-list='+process.env.FIXTURE_CERT_PIN]});
  try {
    const page=await browser.newPage();
    const origin=process.env.FIXTURE_ORIGIN;
    await page.route('**/*',route=>{
      const u=new URL(route.request().url());
      return u.origin===origin||['blob:','data:','about:'].includes(u.protocol)?route.continue():route.abort();
    });
    const opened=await page.goto(origin+'/visual/');
    assert.equal(opened.status(),200);
    await page.locator('#password').fill(process.env.FIXTURE_OWNER);
    await page.locator('#login-button').click();
    const queue=page.locator('#visual-queue-open');
    await queue.waitFor({state:'visible',timeout:15000});
    await queue.click();
    const observed=await page.evaluate(async()=>{
      const q=await fetch('/api/v1/capabilities?queue_status=1',{credentials:'same-origin'});
      const response=await fetch('/api/v1/events?wire=graph-v1',{credentials:'same-origin',
        headers:{Accept:'text/event-stream'},signal:AbortSignal.timeout(8000)});
      const reader=response.body.getReader();let data='';
      try {
        for (;;) {
          const chunk=await reader.read(); if(chunk.done) break;
          data+=new TextDecoder().decode(chunk.value);
          if(data.includes('event: caught-up'))break;
          if(data.length>4*1024*1024)throw Error('fixture SSE exceeds bound');
        }
      } finally {void reader.cancel();}
      return {queue:q.status,sse:response.status,hello:data.includes('event: hello'),
        graph:data.includes('event: snapshot-start')&&data.includes('event: snapshot-end'),
        caught:data.includes('event: caught-up')};
    });
    assert.deepEqual(observed,{queue:200,sse:200,hello:true,graph:true,caught:true});
    console.log('Chromium: exact-original Visual login, Queue button and real Graph SSE passed');
  } finally {await browser.close();}
})().catch(e=>{console.error(e.message);process.exitCode=1;});
