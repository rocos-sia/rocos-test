// Visible Viz controls only. No injected application state or mock responses.
module.exports = async function extended({page,browser,origin,scenario,control,folder,click,shot,check,observe,actions}) {
  const button = name=>page.getByRole('button',{name,exact:true});
  const tab = name=>page.getByRole('tab',{name,exact:true});
  const go = name=>click(name,page.locator('a[href$="/'+name+'"]'));
  const state = name=>page.locator('.teach-controlbar-state span').filter({hasText:new RegExp('^'+name+'$')}).waitFor();
  const bar = page.locator('.teach-run-buttons');
  const response = (path,method='POST')=>page.waitForResponse(r=>
    new URL(r.url()).pathname===path && r.request().method()===method,{timeout:10000});
  async function send(label,locator,path,code=0,method='POST') {
    const [res]=await Promise.all([response(path,method),click(label,locator)]);
    const body=await res.json();
    check(res.ok() && body.code===code && body.success===(code===0),label+' code='+body.code);
    return body.data;
  }
  const settings = async()=>{
    await go('settings');
    await click('connection',tab(/控制器连接|Controller connection/i));
  };
  const tools = async()=>{
    await go('devices');
    await click('end tooling',tab(/末端工具|End tooling/));
  };
  const speed = async()=>{
    const slider=page.locator('.teach-speed [role=slider]');
    await slider.press('Home');
    check(await slider.getAttribute('aria-valuenow')==='1','Expected 1% speed');
  };
  const target = async()=>{
    await click('use current',page.locator('.precise-fill-current'));
    const j1=page.getByRole('spinbutton',{name:'J1',exact:true});
    await j1.fill('2');
    await j1.press('Tab');
    check(Number(await j1.inputValue())===2,'Wrong J1 target');
  };
  if(scenario==='ui-competition') {
    const peer=await browser.newContext({locale:'zh-CN',viewport:{width:1440,height:1000}});
    try {
      const other=await peer.newPage();
      await observe(other,'peer');
      await other.goto(origin+'/#/settings?tab=connection');
      const form=other.locator('.teach-connection-form');
      await form.locator('#host').fill('127.0.0.1');
      await form.locator('#port').fill(control);
      const [res]=await Promise.all([
        other.waitForResponse(r=>r.url().endsWith('/api/control/acquire')),
        click('second client',form.locator('button[type=submit]'))]);
      const body=await res.json();
      check(!body.success && body.code===3008,'Competition must reject second acquisition');
      await other.getByRole('button',{name:/强制夺权|Force takeover/}).waitFor();
      check(await other.locator('.teach-enable-icon').isDisabled(),'Peer may enable');
      await other.screenshot({path:folder+'/peer.png'});
    } finally { await peer.close(); }
    await page.bringToFront();
    check(await page.locator('.teach-enable-icon').isEnabled(),'First owner lost control');
    return;
  }
  if(scenario==='ui-preview') {
    await go('teaching');
    const mode=page.getByRole('radiogroup',{name:/运动模式|Motion mode/});
    await click('simulation',mode.getByText(/^(仿真|Simulation)$/));
    await target();
    const preview=await send('preview',button(/(生成预览|Generate preview).*\(MoveJ\)/),'/api/robot/motion/preview');
    check(preview.points.length>1 && Math.abs(preview.points.at(-1).positions[0]-Math.PI/90)<1e-6,'Wrong preview target');
    await click('pause preview',button(/暂停预览|Pause preview/));
    await button(/播放预览|Play preview/).waitFor();
    await shot('preview');
    await click('return to actual',mode.getByText(/^(真机|Real robot)$/));
  } else if(scenario==='ui-jog'||scenario==='ui-blur') {
    await go('teaching');
    await speed();
    const jog=button('J1 +');
    await jog.hover();
    const blur=scenario==='ui-blur';
    if(blur) await jog.focus();
    const feed=()=>page.waitForResponse(r=>r.url().endsWith('/api/robot/jog/joint'),{timeout:1000});
    const stop=page.waitForResponse(r=>r.url().endsWith('/api/robot/jog/stop'),{timeout:1500});
    stop.catch(()=>{});
    try {
      actions.push({label:blur?'hold Space on J1 +':'hold J1 +',mono_ns:process.hrtime.bigint().toString()});
      await Promise.all([feed(),blur?page.keyboard.down('Space'):page.mouse.down()]);
      await feed();
      if(blur) {
        // Tab transfers real keyboard focus while Space is still held.
        actions.push({label:'move focus via Tab',mono_ns:process.hrtime.bigint().toString()});
        await page.keyboard.press('Tab');
        check(!await page.locator('.jog-btn:focus[aria-label="J1 +"]').count(),'Focus stayed on J1');
        await stop;
      }
    } finally {
      actions.push({label:blur?'release Space':'release J1 +',mono_ns:process.hrtime.bigint().toString()});
      if(blur) await page.keyboard.up('Space');
      else await page.mouse.up();
    }
    check((await (await stop).json()).success,'Jog stop failed');
    await state('STOPPED');
    await shot('stopped');
  } else if(scenario==='ui-trajectory') {
    await go('teaching');
    await speed();
    await click('precise',tab(/精确控制|Precise control/));
    await target();
    await send('move',button(/\(MoveJ\)$/),'/api/robot/movej');
    await state('RUNNING');
    await send('pause',bar.getByRole('button',{name:/^(暂\s*停|Pause)$/}),'/api/robot/pause');
    await state('PAUSED');
    await shot('paused');
    await send('resume',bar.getByRole('button',{name:/^(运\s*行|Run)$/}),'/api/robot/resume');
    await state('RUNNING');
    await state('STOPPED');
  } else if(scenario==='ui-rci') {
    const rci=button(/RCI 开关|RCI switch/i);
    await send('enter RCI',rci,'/api/robot/rci/enable');
    await state('RCI');
    await page.getByTestId('rci-status').filter({hasText:/只读监控|read-only monitoring/i}).waitFor();
    await shot('rci');
    await send('exit RCI',rci,'/api/robot/rci/disable');
    await state('STOPPED');
    return;
  } else if(scenario==='ui-logs') {
    // The parent only interrupts its own stationary simulator. The browser
    // owns the lease throughout, including the recovery command.
    const fs=require('node:fs');
    fs.writeFileSync(folder+'/stationary.ready','',{flag:'wx'});
    await state('ERROR_STATE');
    await go('diagnostics');
    await click('logs',tab(/^(日志|Logs)$/));
    const log=page.locator('.teach-controller-logs:visible');
    const [res]=await Promise.all([response('/api/logs','GET'),click('refresh',log.getByRole('button',{name:/刷新|Refresh/}))]);
    const data=(await res.json()).data;
    check(!data.gap && data.events.some(e=>e.code===-1008 && e.module==='Robot' && e.level==='error'),
          'LostHeartbeat missing from controller log');
    await log.locator('.teach-log-line').filter({hasText:/LostHeartbeat/}).filter({hasText:/-1008/}).waitFor();
    await log.locator('.teach-log-line time').first().waitFor();
    await shot('logs');
    await go('teaching');
    check(fs.existsSync(folder+'/recovered.ready'),'Simulator recovery not confirmed');
    await send('reset fault',page.locator('.robot-reset-overlay.visible .robot-reset-btn'),'/api/robot/reset');
    await state('IDLE');
  } else if(scenario==='ui-tooling') {
    await tools();
    await click('new tool',button('新增工具'));
    const dialog=page.getByRole('dialog');
    await dialog.getByRole('textbox',{name:'工具名称'}).fill('ui_fixture');
    await dialog.getByRole('spinbutton',{name:'TCP 位姿 Z'}).fill('20');
    await send('save TCP',dialog.getByRole('button',{name:/^保\s*存$/}),'/api/robot/tool_frame');
    await button('编辑工具 ui_fixture').waitFor();
    await page.getByRole('spinbutton',{name:'负载',exact:true}).fill('0.25');
    await Promise.all([response('/api/robot/load_params/save'),
      send('payload',button('保存负载参数'),'/api/robot/load_params')]);
    await shot('payload');
    await click('remove TCP',button('删除工具 ui_fixture'));
    await send('confirm delete',page.getByRole('tooltip').getByRole('button',{name:/确\s*定/}),'/api/robot/tool_frame',0,'DELETE');
    await button('编辑工具 ui_fixture').waitFor({state:'hidden'});
  } else if(scenario==='ui-packages') {
    await tools();
    await click('tool packages',tab('工具包'));
    const [picker]=await Promise.all([page.waitForEvent('filechooser'),click('import',button('导入工具 ZIP'))]);
    const [res]=await Promise.all([response('/api/robot/tool_packages/import'),picker.setFiles(folder+'/fixture.zip')]);
    // Chromium can evict the binary request from inspector cache. Verify
    // the business response in App Trace, then compare exported ZIP entries.
    check(res.ok(),'Import HTTP failure');
    await page.locator('.teach-package-select').filter({hasText:'test_fixture'}).waitFor();
    const [dl]=await Promise.all([page.waitForEvent('download'),click('export',button('导出原始工具包'))]);
    await dl.saveAs(folder+'/export.zip');
    await shot('package');
  } else if(scenario==='ui-calibration') {
    // Negative geometry: capture all six real stationary samples, no valid solution may be persisted.
    await tools();
    await click('calibration',tab('六点法标定'));
    await page.getByRole('textbox',{name:'标定工具名称'}).fill('ui_calibration');
    let id;
    for(let n=1;n<=6;n++) {
      const data=await send('capture '+n,button('采集 P'+n),'/api/calibration/pose');
      if(n===1) id=data.session_id;
      check(id && id===data.session_id && data.captured===n,'Calibration capture mismatch');
    }
    await send('reject identical poses',button('计算标定结果'),'/api/calibration/run',4002);
    check(!await button('保存标定工具').isVisible(),'Cannot persist degenerate calibration');
    await shot('rejected');
  } else throw new Error('Unknown UI case '+scenario);
  await settings();
};
