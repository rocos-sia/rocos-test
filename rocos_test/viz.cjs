// No mocks, injected session state, or direct control API calls.
const fs = require('node:fs');
const path = require('node:path');
const {createHash} = require('node:crypto');
const [viz, port, control, scenario, folder, input] = process.argv.slice(2);
const {chromium} = require(require.resolve('playwright', {paths:[viz]}));
const origin = 'http://127.0.0.1:' + port;
const ns = () => process.hrtime.bigint().toString();
const artifact = name => path.join(folder,name);
const requests = [], actions = [], pending = new Map();
const check = (ok, msg) => { if (!ok) throw Object.assign(new Error(msg), {assertion:true}); };
const source = fs.readFileSync(input,'utf8');
const sha = s => createHash('sha256').update(s).digest('hex');

async function main() {
  const browser = await chromium.launch({channel:'chrome',headless:true,
    args:['--use-angle=swiftshader','--enable-unsafe-swiftshader','--no-proxy-server']});
  const context = await browser.newContext({locale:'zh-CN',viewport:{width:1440,height:1000}});
  const page = await context.newPage();
  page.setDefaultTimeout(12000);
  const shot = name => page.screenshot({path:artifact(name+'.png'),timeout:5000});
  const button = name => page.getByRole('button',{name,exact:true});
  const power = page.locator('.teach-controlbar .teach-enable-icon');
  const click = async (label, locator) => {
    actions.push({label,mono_ns:ns()});
    await locator.click();
  };
  let powered = false;
  const waitPower = state => page.locator('.teach-enable-icon[aria-pressed="'+state+'"]').waitFor();
  page.on('request', r => {
    const url = new URL(r.url());
    if (!url.pathname.startsWith('/api/') || r.method()==='OPTIONS') return;
    const item = {method:r.method(),path:url.pathname,start_ns:ns(),local:url.origin===origin};
    if(item.path==='/api/script/upload') item.sha256=sha(r.postDataJSON().source);
    requests.push(item);
    pending.set(r,item);
  });
  page.on('response', res => {
    const item=pending.get(res.request());
    if(item) Object.assign(item,{status:res.status(),end_ns:ns()});
  });
  try {
    await page.goto(origin+'/#/settings?tab=connection',{waitUntil:'domcontentloaded'});
    const form=page.locator('.teach-connection-form');
    await form.locator('input#host').fill('127.0.0.1');
    await form.locator('input#port').fill(control);
    await click('connect',form.locator('button[type=submit]'));
    const disconnect=button(/^(断\s*开|Disconnect)$/);
    await disconnect.waitFor();
    await page.locator('.teach-controlbar-state span').filter({hasText:/^IDLE$/}).waitFor();
    await shot('connected');
    if(scenario!=='ui-connect') {
      if(scenario==='ui-lua') {
        await click('programming',page.locator('a[href$="/programming"]'));
        await click('new',button(/^(新建草稿|New draft)$/));
        const editor=page.locator('.teach-code-editor .cm-content');
        await editor.click();
        await page.keyboard.press('Control+a');
        await page.keyboard.insertText(source);
      }
      await waitPower('false');
      await click('enable',power);
      await waitPower('true');
      powered = true;
      await page.locator('.teach-controlbar-state span').filter({hasText:/^STOPPED$/}).waitFor();
      await shot('enabled');
      if(scenario==='ui-lua') {
        const run=page.locator('button').filter({hasText:/上传并运行|Upload & run/});
        const dialog=page.locator('.ant-popconfirm:visible');
        await click('prepare',run);
        await click('cancel',dialog.getByRole('button',{name:/^(取\s*消|Cancel)$/}));
        await dialog.waitFor({state:'hidden'});
        check(!requests.some(x=>/\/script\/(upload|run)$/.test(x.path)),'Cancel sent a command');
        await click('prepare',run);
        const done = page.waitForResponse(async r=>{
          if(!r.url().endsWith('/api/script/status') || !requests.some(x=>x.path==='/api/script/run')) return false;
          const s=(await r.json()).data?.state;
          return ['COMPLETED','FAILED','STOPPED'].includes(s);
        });
        await Promise.all([click('confirm',dialog.getByRole('button',{name:/^(确\s*定|OK)$/})),done]);
        check(requests.find(x=>x.path==='/api/script/upload')?.sha256===sha(source),'Editor text changed');
        await shot('program');
        await page.getByText(/COMPLETED/).first().waitFor();
      }
      powered = false;
      await click('disable',power);
      await waitPower('false');
      if(scenario==='ui-lua') {
        await click('settings',page.locator('a[href*="/settings"]').first());
        await click('connection',page.getByRole('tab',{name:/控制器连接|Controller connection/i}));
      }
    }
    await click('disconnect',disconnect);
    await click('confirm',page.locator('.ant-popconfirm:visible').getByRole('button',{name:/^(确\s*定|OK)$/}));
    await form.locator('button[type=submit]').waitFor();
    await shot('disconnected');
    check(requests.every(x=>x.local),'Unexpected API origin');
  } catch(e) {
    await shot('error').catch(()=>{});
    if(powered && await power.getAttribute('aria-pressed').catch(()=>null)==='true') {
      await power.click({timeout:2000}).catch(()=>{});
      await page.locator('.teach-enable-icon[aria-pressed="false"]').waitFor({timeout:3000}).catch(()=>{});
    }
    console.error(String(e).slice(0,900));
    process.exitCode=e.assertion?2:1;
  } finally {
    await context.close();
    fs.writeFileSync(artifact('network.json'),JSON.stringify({browser:browser.version(),requests,actions},null,2));
    await browser.close();
  }
}
main().catch(e=>{console.error(e.message);process.exitCode=1;});
