const { test, expect } = require('@playwright/test');
const fs = require('fs');
const os = require('os');
const path = require('path');
const { execFileSync } = require('child_process');

const root = process.env.COMIC_BROWSER_ROOT;
if (!root) throw new Error('COMIC_BROWSER_ROOT must name an explicit isolated library');
const writable = process.env.COMIC_BROWSER_MUTATE === 'isolated';
const home = process.env.HOME || os.homedir();
const rawXdg = (process.env.XDG_DATA_HOME || '').trim();
const xdgData = rawXdg
  ? (rawXdg === '~' ? home : rawXdg.startsWith('~/') ? path.join(home, rawXdg.slice(2)) : rawXdg)
  : path.join(home, '.local/share');
const protectedDirs = [
  path.join(home, 'Library/Application Support/ComicWorkbench'),
  path.join(home, '.local/share/ComicWorkbench'),
  path.join(xdgData, 'ComicWorkbench'),
].map((dir) => {
  let resolved = path.resolve(dir);
  try { if (fs.existsSync(dir)) resolved = fs.realpathSync(dir); } catch { /* sandbox may deny lstat */ }
  return resolved;
});
if (writable && protectedDirs.includes(fs.realpathSync(root))) {
  throw new Error('Mutation of daily library forbidden');
}
const session = JSON.parse(fs.readFileSync(path.join(root, '.studio-session.json'), 'utf8'));
if (new URL(session.base).hostname !== '127.0.0.1' || new URL(session.base).protocol !== 'http:') {
  throw new Error('Only local HTTP sessions are allowed');
}
const fixtureWorkId = process.env.COMIC_BROWSER_WORK || JSON.parse(fs.readFileSync(path.join(root, 'fixture.json'), 'utf8')).work;
const headers = { Authorization: `Bearer ${session.token}` };

async function openWorkbench(page, viewport = { width: 1440, height: 900 }) {
  await page.setViewportSize(viewport);
  const errors = [];
  page.on('pageerror', (e) => errors.push(e.message));
  page.on('console', (msg) => {
    if (msg.type() === 'error' && msg.text().includes('Content Security Policy')) errors.push(msg.text());
  });
  await page.route('**/*', (route) => {
    const u = new URL(route.request().url());
    return u.origin === session.base || ['blob:', 'data:'].includes(u.protocol) ? route.continue() : route.abort();
  });
  await page.goto(session.url);
  await expect(page.locator('#connectionStatus')).toContainText('Codex 已连接');
  return errors;
}

async function selectFixtureWork(page) {
  const btn = page.locator(`#libraryNav button[data-work-id="${fixtureWorkId}"]`);
  await expect(btn).toBeVisible();
  await btn.click();
  await expect(page.locator('#downloadZip')).toBeEnabled();
}

test('desktop gallery images, blind text check diff, lightbox, revision, and ZIP export', async ({ page }, info) => {
  const errors = await openWorkbench(page);
  await selectFixtureWork(page);

  await page.getByRole('tab', { name: '画稿与审阅' }).click();
  const imgs = page.locator('#paneGallery img.gallery-img');
  await expect(imgs).toHaveCount(2);
  await expect.poll(() => imgs.evaluateAll((arr) => arr.every((i) => i.complete && i.naturalWidth > 0 && i.src.startsWith('blob:')))).toBeTruthy();

  await imgs.first().click();
  await expect(page.locator('#lightboxDialog')).toBeVisible();
  await expect.poll(() => page.locator('#lightboxImg').evaluate((i) => i.complete && i.naturalWidth > 0)).toBeTruthy();
  await page.locator('#lightboxCloseBtn').click();
  await expect(page.locator('#lightboxDialog')).toBeHidden();

  const p1Card = page.locator('#paneGallery article[data-page-key="p1"]');
  await expect(p1Card).toContainText('疑似差异');
  const p1Drawer = p1Card.locator('details.review-drawer');
  await expect(p1Drawer).toBeVisible();
  await expect(p1Drawer).not.toHaveAttribute('open', '');
  await expect(p1Drawer.locator('> summary')).toContainText('人工核对与手动修订');
  await expect(p1Drawer.locator('> summary')).toContainText('文字 3 项');
  await p1Drawer.locator('> summary').click();
  await expect(p1Drawer).toHaveAttribute('open', '');
  await expect(p1Drawer).toContainText('改画面或修错字可用此处；若要改台词原稿本身，建议发到讨论区或直接改分镜。');

  const mainIssues = p1Drawer.locator('.review-drawer-body > .issue-list');
  await expect(mainIssues).toContainText('第 1 格 · 对白 1');
  await expect(mainIssues).toContainText('文字差异');
  await expect(p1Card).not.toContainText('panel_1.dialogue_1');
  await expect(p1Card).not.toContainText('（没有读到）');
  await expect(p1Card).not.toContainText('（原稿没有这处文字）');

  const minorDetails = p1Drawer.locator('details.minor-issues');
  await expect(minorDetails).toBeVisible();
  await expect(minorDetails).not.toHaveAttribute('open', '');
  await expect(minorDetails.locator('summary')).toContainText('轻微提示（2 项');
  await minorDetails.locator('summary').click();
  await expect(minorDetails).toContainText('主标题');
  await expect(minorDetails).toContainText('界面小符号');
  await expect(minorDetails).toContainText('>');

  const firstCheck = mainIssues.locator('.issue-item input[type="checkbox"]').first();
  await expect(firstCheck).toBeVisible();
  await firstCheck.check();
  await expect(p1Drawer.locator('> summary')).toContainText('已选 1 项');
  const noteInput = p1Drawer.getByLabel('p1 补充修订说明');
  await noteInput.fill('保留原有构图；触发命令拦截测试');
  await p1Drawer.getByRole('button', { name: '按勾选问题修此页' }).click();

  // Failure recovery: plain-Chinese notice + inline box outside drawer, drawer stays open, preserved note & checkbox
  const errBox = p1Card.locator('> .page-error-box');
  await expect(errBox).toBeVisible({ timeout: 20000 });
  await expect(p1Drawer).toHaveAttribute('open', '');
  await expect(errBox.locator('.notice-msg')).toContainText('自动拦下');
  await expect(errBox.locator('.notice-msg')).not.toContainText('/bin/zsh');
  await expect(errBox.locator('.notice-msg')).not.toContainText('commandExecution');
  await expect(page.locator('#notice .notice-msg')).toContainText('自动拦下');
  await expect(page.locator('#notice .notice-msg')).not.toContainText('/bin/zsh');
  await expect(noteInput).toHaveValue('保留原有构图；触发命令拦截测试');
  await expect(firstCheck).toBeChecked();

  // Collapsible technical detail expands cleanly
  const errDetail = errBox.locator('details.notice-detail');
  await expect(errDetail).not.toHaveAttribute('open', '');
  await errDetail.locator('summary').click();
  await expect(errDetail.locator('pre')).toContainText('policy_violation');

  // Dismiss top notice via close button
  await page.locator('#notice').getByRole('button', { name: '关闭提示' }).click();
  await expect(page.locator('#notice')).toBeHidden();

  // One-click inline retry succeeds, creates 版本 2, clears note and error box
  await errBox.getByRole('button', { name: '重试本次修订' }).click();
  await expect(p1Card.getByRole('button', { name: '版本 2' })).toBeVisible({ timeout: 20000 });
  await expect(errBox).toHaveCount(0);
  await expect(noteInput).toHaveValue('');
  await p1Card.getByRole('button', { name: '版本 2' }).click();
  await expect(p1Card).toContainText('完全一致');
  await expect(p1Drawer.locator('> summary')).toHaveText('手动补充修订（点击展开）');
  await p1Card.getByRole('button', { name: '设为采用' }).click();
  await expect(p1Card.getByRole('button', { name: '已采用', exact: true })).toBeDisabled();

  const dlWait = page.waitForEvent('download');
  await page.locator('#downloadZip').click();
  const download = await dlWait;
  const zipPath = info.outputPath('delivery.zip');
  await download.saveAs(zipPath);
  const names = JSON.parse(execFileSync('python3', ['-c', 'import zipfile,json,sys; print(json.dumps(sorted(zipfile.ZipFile(sys.argv[1]).namelist())))', zipPath], { encoding: 'utf8' }));
  expect(names).toEqual(expect.arrayContaining(['pages/01_p1.png', 'pages/02_app1.png', 'storyboard.json', 'storyboard.md', 'publication.json', 'publication.md', 'report.json']));
  expect(errors).toEqual([]);
});

test('desktop storyboard editing, live marks, and persistence across reload', async ({ page }) => {
  const errors = await openWorkbench(page);
  await selectFixtureWork(page);

  await page.getByRole('tab', { name: '分镜与文案' }).click();
  const titleInput = page.locator('#paneStoryboard').getByLabel('漫画标题');
  await expect(titleInput).toHaveValue('浏览器合成验收');
  await titleInput.fill('浏览器合成验收·修订版');
  await expect(page.locator('#paneStoryboard')).toContainText('有未保存修改');

  await page.locator('#paneStoryboard').getByRole('button', { name: '+ 添加页面' }).click();
  await expect(page.locator('#paneStoryboard article[data-page-key="p1"]')).toContainText('1/2');
  await page.locator('#paneStoryboard article').last().getByRole('button', { name: '删页' }).click();
  await expect(page.locator('#paneStoryboard article[data-page-key="p1"]')).toContainText('1/1');

  await page.locator('#paneStoryboard').getByRole('button', { name: '保存分镜' }).click();
  await expect(page.locator('#notice')).toContainText('分镜已保存');

  await page.reload();
  await selectFixtureWork(page);
  await expect(page.locator('#paneStoryboard').getByLabel('漫画标题')).toHaveValue('浏览器合成验收·修订版');
  expect(errors).toEqual([]);
});

test('desktop chat streaming, draft auto-save, auto-title, and storyboard generation', async ({ page }) => {
  const errors = await openWorkbench(page);
  await page.locator('#newWorkBtn').click();
  const composer = page.locator('#composerInput');
  await expect(composer).toBeFocused();
  await composer.fill('想画一篇讲图书馆索引卡片如何加快查找的漫画。');
  await expect(page.locator('#draftStatus')).toContainText('草稿已自动保存');

  await page.reload();
  await expect(composer).toHaveValue('想画一篇讲图书馆索引卡片如何加快查找的漫画。');

  await page.locator('#sendDiscussBtn').click();
  const assistantBody = page.locator('#messages .message.assistant .body.md-body');
  await expect(assistantBody).toContainText('图书馆目录柜');
  await expect(assistantBody.locator('strong')).toContainText('《图书馆目录的原理》');
  await expect(assistantBody.locator('code')).toContainText('SELECT');
  await expect(assistantBody.locator('ul li')).toHaveCount(2);
  await expect(assistantBody).not.toContainText('**');
  await expect(page.locator('#messages .message.user .body')).not.toHaveClass(/md-body/);
  await expect(page.locator('#workTitle')).toHaveText('图书馆目录的原理');

  await page.locator('#generateStoryboardBtn').click();
  await expect(page.getByRole('tab', { name: '分镜与文案' })).toHaveAttribute('aria-selected', 'true');
  await expect(page.locator('#paneStoryboard').getByLabel('漫画标题')).toHaveValue('合成生成分镜漫画');
  expect(errors).toEqual([]);
});

test('desktop mix-and-match publication copy and manual candidate preservation', async ({ page }) => {
  const errors = await openWorkbench(page);
  await selectFixtureWork(page);

  await page.getByRole('tab', { name: '发布文案' }).click();
  await page.locator('#panePublication').getByLabel('发布文案写作要求').fill('简洁克制，突出检索原理');
  await page.locator('#panePublication').getByRole('button', { name: '生成文案候选' }).click();

  await expect(page.locator('#panePublication')).toContainText('合成标题 1');
  await page.getByRole('button', { name: '选用标题候选1' }).click();
  await page.getByRole('button', { name: '选用正文候选2' }).click();
  await page.getByRole('button', { name: '选用Hashtag候选3' }).click();

  const preview = page.locator('.pub-preview');
  await expect(preview).toContainText('合成标题 1');
  await expect(preview).toContainText('第 2 版合成发布正文');
  await expect(preview).toContainText('#合成标签3');

  await page.getByLabel('新增标题候选').fill('手动补充的新标题');
  await page.getByRole('button', { name: '保存标题为新候选' }).click();
  await expect(page.locator('#panePublication')).toContainText('手动补充的新标题');
  await expect(page.locator('#panePublication')).toContainText('标题候选（4）');
  expect(errors).toEqual([]);
});

test('desktop projects, trash restore, and settings persistence', async ({ page }) => {
  const errors = await openWorkbench(page);

  await page.locator('#newProjectBtn').click();
  await page.locator('#projectNameInput').fill('测试系列项目');
  await page.locator('#projectDescInput').fill('用于验证项目设置与废纸篓');
  await page.locator('#projectCharsInput').fill('蓝色围巾馆长');
  await page.locator('#projectSaveBtn').click();

  const group = page.locator('.project-group').filter({ hasText: '测试系列项目' });
  await expect(group).toBeVisible();
  await group.getByRole('button', { name: '+ 新建作品' }).click();
  await expect(page.locator('#composerProject')).toContainText('测试系列项目');

  const memberRow = group.locator('.shelf-row').first();
  await memberRow.locator('.more-btn').click();
  await page.getByRole('menuitem', { name: '移到废纸篓' }).click();
  await page.locator('#confirmOkBtn').click();
  await expect(group.locator('.shelf-row')).toHaveCount(0);

  await page.locator('#trashBtn').click();
  await expect(page.locator('#trashDialog')).toBeVisible();
  await page.locator('#trashList button').first().click();
  await page.locator('#trashCloseBtn').click();
  await expect(group.locator('.shelf-row')).toHaveCount(1);

  await page.locator('#settingsBtn').click();
  const dlg = page.locator('#settingsDialog');
  await expect(dlg).toBeVisible();
  await dlg.getByRole('button', { name: '检查可用模型' }).click();
  await expect(dlg.locator('#settingsModelSelect option')).toHaveText(['跟随 Codex 默认模型', '合成模型 A', '合成模型 B']);
  await expect(dlg.locator('#settingsModelSelect')).not.toContainText('快捷日常模型');
  await expect(dlg.locator('#settingsModelSelect')).not.toContainText('复杂任务最强模型');
  await expect(dlg.locator('#settingsModelDesc')).toHaveCount(0);
  await expect(dlg.locator('#settingsPersonalPrompt')).toHaveAttribute('placeholder', /画风/);
  await dlg.getByLabel('Codex 模型').selectOption('fixture-b');
  await expect(dlg.locator('#settingsReasoningEffort option')).toHaveText(['low', 'medium', 'high (recommended)', 'xhigh']);
  await expect(dlg.getByLabel('推理深度', { exact: true })).toHaveValue('high');
  await expect(dlg.getByLabel('绘图推理深度', { exact: true })).toHaveValue('low');
  await expect(dlg).toContainText('生图默认 low 可显著提速；讨论、分镜与视觉复核仍使用全局推理深度；轻量盲读固定保持 medium。');
  await dlg.getByLabel('推理深度', { exact: true }).selectOption('xhigh');
  await dlg.getByLabel('绘图推理深度', { exact: true }).selectOption('medium');
  await expect(dlg.getByLabel('多页并行绘制数量')).toHaveValue('3');
  await dlg.getByLabel('多页并行绘制数量').selectOption('2');
  await expect(dlg).toContainText('发现明确文字差异时自动发起一次定向修复（视觉复核建议留待人工审阅）');
  await dlg.getByText('运行详情', { exact: true }).click();
  await expect(dlg.locator('#runtimeInfo')).toContainText(root);
  await dlg.getByRole('button', { name: '保存设置' }).click();
  await expect(dlg).toBeHidden();

  const saved = await (await page.request.get(`${session.base}/api/settings`, { headers })).json();
  expect(saved.model).toBe('fixture-b');
  expect(saved.reasoning_effort).toBe('xhigh');
  expect(saved.draw_reasoning_effort).toBe('medium');
  expect(saved.draw_concurrency).toBe(2);

  // Settings dialog -> composer dropdowns sync immediately with clean names & English effort options
  const cModel = page.locator('#composerModelSelect');
  const cEffort = page.locator('#composerEffortSelect');
  await expect(cModel).toHaveValue('fixture-b');
  await expect(cEffort).toHaveValue('xhigh');
  await expect(cModel.locator('option')).toHaveText(['跟随默认模型', '合成模型 A', '合成模型 B']);
  await expect(cEffort.locator('option')).toHaveText(['low', 'medium', 'high (recommended)', 'xhigh']);

  // Composer dropdowns -> persist immediately, survive reload, and sync back into settings dialog
  await Promise.all([
    page.waitForResponse((r) => r.url().endsWith('/api/settings') && r.request().method() === 'PUT' && r.ok()),
    cModel.selectOption('fixture-a'),
  ]);
  await Promise.all([
    page.waitForResponse((r) => r.url().endsWith('/api/settings') && r.request().method() === 'PUT' && r.ok()),
    cEffort.selectOption('medium'),
  ]);

  await page.reload();
  await expect(page.locator('#connectionStatus')).toContainText('Codex 已连接');
  await expect(cModel).toHaveValue('fixture-a');
  await expect(cEffort).toHaveValue('medium');

  await page.locator('#settingsBtn').click();
  await expect(dlg).toBeVisible();
  await expect(dlg.getByLabel('Codex 模型')).toHaveValue('fixture-a');
  await expect(dlg.getByLabel('推理深度', { exact: true })).toHaveValue('medium');
  await dlg.getByRole('button', { name: '取消' }).click();
  await expect(dlg).toBeHidden();

  if (writable) {
    const latest = await (await page.request.get(`${session.base}/api/settings`, { headers })).json();
    const restoreRes = await page.request.put(`${session.base}/api/settings`, {
      headers,
      data: { revision: latest.revision, model: '', reasoning_effort: 'high', draw_concurrency: 3 },
    });
    expect(restoreRes.ok()).toBeTruthy();
  }
  expect(errors).toEqual([]);
});

test('narrow mobile 390x844 has zero horizontal overflow and preserves state', async ({ page }) => {
  const errors = await openWorkbench(page, { width: 390, height: 844 });

  const checkOverflow = async () => {
    const dims = await page.evaluate(() => ({ sw: document.documentElement.scrollWidth, cw: document.documentElement.clientWidth }));
    expect(dims.sw).toBeLessThanOrEqual(dims.cw);
  };
  await checkOverflow();

  await page.locator('#openShelf').click();
  await expect(page.locator('#shelfDrawer')).toBeVisible();
  await page.locator(`#shelfDrawer button[data-work-id="${fixtureWorkId}"]`).click();
  await expect(page.locator('#shelfDrawer')).toBeHidden();
  await expect(page.locator('#downloadZip')).toBeEnabled();
  await checkOverflow();

  const composer = page.locator('#composerInput');
  await expect(page.locator('#composerModelSelect')).toBeVisible();
  await expect(page.locator('#composerEffortSelect')).toBeVisible();
  await composer.fill('移动端正在输入的草稿');
  await checkOverflow();
  await page.locator('#paneStudio').click();
  await page.getByRole('tab', { name: '画稿与审阅' }).click();
  await expect(page.locator('#paneGallery img.gallery-img').first()).toBeVisible();
  await checkOverflow();

  await page.locator('#paneChat').click();
  await expect(composer).toHaveValue('移动端正在输入的草稿');
  await page.locator('#paneStudio').click();
  await expect(page.getByRole('tab', { name: '画稿与审阅' })).toHaveAttribute('aria-selected', 'true');
  await checkOverflow();
  expect(errors).toEqual([]);
});

const TINY_PNG = Buffer.from(
  'iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR4nGOI6rn0HwAFtAK48SQA/QAAAABJRU5ErkJggg==',
  'base64',
);

async function apiGet(request, p) {
  const res = await request.get(`${session.base}${p}`, { headers });
  expect(res.ok(), `GET ${p} -> ${res.status()}`).toBeTruthy();
  return res.json();
}

async function clearActiveLibrary(request, purge = false) {
  const lib = await apiGet(request, '/api/library');
  const projIds = (lib.projects || []).map((p) => p.id);
  const workIds = (lib.standalone_works || []).map((w) => w.id);
  for (const pid of projIds) {
    expect((await request.delete(`${session.base}/api/projects/${encodeURIComponent(pid)}`, { headers })).ok()).toBeTruthy();
    if (purge) expect((await request.post(`${session.base}/api/trash/empty`, { headers, data: { kind: 'project', id: pid } })).ok()).toBeTruthy();
  }
  for (const wid of workIds) {
    expect((await request.delete(`${session.base}/api/works/${encodeURIComponent(wid)}`, { headers })).ok()).toBeTruthy();
    if (purge) expect((await request.post(`${session.base}/api/trash/empty`, { headers, data: { kind: 'work', id: wid } })).ok()).toBeTruthy();
  }
  return { projIds, workIds };
}

async function withEmptyLibrary(page, fn) {
  const saved = await clearActiveLibrary(page.request, false);
  try {
    await fn();
  } finally {
    await clearActiveLibrary(page.request, true);
    for (const pid of saved.projIds) {
      expect((await page.request.post(`${session.base}/api/trash/restore`, { headers, data: { kind: 'project', id: pid } })).ok()).toBeTruthy();
    }
    for (const wid of saved.workIds) {
      expect((await page.request.post(`${session.base}/api/trash/restore`, { headers, data: { kind: 'work', id: wid } })).ok()).toBeTruthy();
    }
  }
}

async function assertEmptyWorkbenchState(page) {
  await expect(page.locator('#messages .empty-state')).toContainText('自动创建新主题');
  await expect(page.locator('#sendDiscussBtn')).toBeDisabled();
  await expect(page.locator('#generateStoryboardBtn')).toBeDisabled();
  await expect(page.locator('#saveMaterialsBtn')).toBeDisabled();
  await expect(page.locator('#uploadWorkRefBtn')).toBeDisabled();
}

test('desktop empty-state auto-creates topic via shortcut, saves materials, auto-titles, and persists across reload', async ({ page }) => {
  test.skip(!writable, 'Only mutate isolated fixture library');
  await withEmptyLibrary(page, async () => {
    const errors = await openWorkbench(page);
    await assertEmptyWorkbenchState(page);

    await page.locator('#materialsDrawer summary').click();
    await page.locator('#materialsInput').fill('核心素材：图书馆索引卡片定位法\n\n');
    await expect(page.locator('#sendDiscussBtn')).toBeDisabled();
    await expect(page.locator('#generateStoryboardBtn')).toBeEnabled();
    await expect(page.locator('#saveMaterialsBtn')).toBeEnabled();

    const composer = page.locator('#composerInput');
    await composer.fill('   \n ');
    await expect(page.locator('#sendDiscussBtn')).toBeDisabled();
    await composer.fill('想画一篇讲图书馆索引卡片如何加快查找的漫画。');
    await expect(page.locator('#sendDiscussBtn')).toBeEnabled();
    await expect(page.locator('#generateStoryboardBtn')).toBeEnabled();

    await composer.press(process.platform === 'darwin' ? 'Meta+Enter' : 'Control+Enter');
    const assistantBody = page.locator('#messages .message.assistant .body.md-body');
    await expect(assistantBody).toContainText('图书馆目录柜');
    await expect(assistantBody.locator('strong')).toContainText('《图书馆目录的原理》');
    await expect(assistantBody).not.toContainText('**');
    await expect(page.locator('#workTitle')).toHaveText('图书馆目录的原理');
    await expect(page.locator('#materialsInput')).toHaveValue('核心素材：图书馆索引卡片定位法');
    await expect(page.locator('#materialsStatus')).toHaveText('已保存');

    const lib = await apiGet(page.request, '/api/library');
    expect(lib.standalone_works).toHaveLength(1);
    const createdId = lib.standalone_works[0].id;
    const detail = await apiGet(page.request, `/api/works/${encodeURIComponent(createdId)}`);
    expect(detail.work.materials).toBe('核心素材：图书馆索引卡片定位法');

    await page.reload();
    await expect(page.locator('#workTitle')).toHaveText('图书馆目录的原理');
    await expect(page.locator('#messages .message.user .body')).toContainText('想画一篇讲图书馆索引卡片如何加快查找的漫画。');
    await expect(page.locator('#messages .message.assistant .body.md-body')).toContainText('图书馆目录柜');
    await expect(page.locator('#materialsInput')).toHaveValue('核心素材：图书馆索引卡片定位法');
    expect(await page.evaluate(() => sessionStorage.getItem('cw_active_work'))).toBe(createdId);
    expect(errors).toEqual([]);
  });
});

test('desktop empty-state generates storyboard directly from materials-only input', async ({ page }) => {
  test.skip(!writable, 'Only mutate isolated fixture library');
  await withEmptyLibrary(page, async () => {
    const errors = await openWorkbench(page);
    await assertEmptyWorkbenchState(page);

    await page.locator('#materialsDrawer summary').click();
    await page.locator('#materialsInput').fill('目录卡片：先按字母查抽屉，再直达书架位置。');
    await expect(page.locator('#sendDiscussBtn')).toBeDisabled();
    await expect(page.locator('#generateStoryboardBtn')).toBeEnabled();
    await expect(page.locator('#saveMaterialsBtn')).toBeEnabled();

    await page.locator('#generateStoryboardBtn').click();
    await expect(page.getByRole('tab', { name: '分镜与文案' })).toHaveAttribute('aria-selected', 'true');
    await expect(page.locator('#paneStoryboard').getByLabel('漫画标题')).toHaveValue('合成生成分镜漫画');

    const lib = await apiGet(page.request, '/api/library');
    expect(lib.standalone_works).toHaveLength(1);
    const detail = await apiGet(page.request, `/api/works/${encodeURIComponent(lib.standalone_works[0].id)}`);
    expect(detail.work.materials).toBe('目录卡片：先按字母查抽屉，再直达书架位置。');
    expect(errors).toEqual([]);
  });
});

test('desktop empty-state saves materials and uploads reference image while preserving unsaved draft', async ({ page }) => {
  test.skip(!writable, 'Only mutate isolated fixture library');
  await withEmptyLibrary(page, async () => {
    const errors = await openWorkbench(page);
    await assertEmptyWorkbenchState(page);

    // 1. Save materials directly from empty state while preserving unsaved draft
    await page.locator('#composerInput').fill('尚未发送的构思草稿');
    await page.locator('#materialsDrawer summary').click();
    await page.locator('#materialsInput').fill('  专业术语：B+ 树叶子节点  \n\n');
    await page.locator('#saveMaterialsBtn').click();

    await expect(page.locator('#materialsStatus')).toHaveText('已保存');
    await expect(page.locator('#materialsInput')).toHaveValue('专业术语：B+ 树叶子节点');
    await expect(page.locator('#messages .empty-state')).toContainText('先聊聊这篇想讲清什么');
    await expect(page.locator('#workTitle')).toHaveText('未命名主题');
    await expect(page.locator('#composerInput')).toHaveValue('尚未发送的构思草稿');
    const libAfterMat = await apiGet(page.request, '/api/library');
    expect(libAfterMat.standalone_works).toHaveLength(1);

    // Return to empty library for reference-image upload scenario
    await clearActiveLibrary(page.request, true);
    await page.evaluate(() => sessionStorage.removeItem('cw_active_work'));
    await page.reload();
    await expect(page.locator('#connectionStatus')).toContainText('Codex 已连接');
    await assertEmptyWorkbenchState(page);

    // 2. Upload reference image directly from empty state while preserving unsaved draft
    await page.locator('#composerInput').fill('带参考图的未发草稿');
    await page.locator('#materialsDrawer summary').click();
    await page.locator('#workRefMode').selectOption('style');
    await page.locator('#workRefFile').setInputFiles({ name: 'mascot.png', mimeType: 'image/png', buffer: TINY_PNG });
    await expect(page.locator('#uploadWorkRefBtn')).toBeEnabled();
    await page.locator('#uploadWorkRefBtn').click();

    const refImg = page.locator('#workRefsList img');
    await expect(refImg).toHaveCount(1);
    await expect.poll(() => refImg.first().evaluate((i) => i.complete && i.naturalWidth > 0 && i.src.startsWith('blob:'))).toBeTruthy();
    await expect(page.locator('#workRefsList')).toContainText('mascot');
    await expect(page.locator('#messages .empty-state')).toContainText('先聊聊这篇想讲清什么');
    await expect(page.locator('#composerInput')).toHaveValue('带参考图的未发草稿');
    await expect(page.locator('#workRefFile')).toHaveValue('');
    const libAfterRef = await apiGet(page.request, '/api/library');
    expect(libAfterRef.standalone_works).toHaveLength(1);
    expect(errors).toEqual([]);
  });
});

test('desktop empty-state recovers cleanly from create-work and send-message failures without duplicate works', async ({ page }) => {
  test.skip(!writable, 'Only mutate isolated fixture library');
  await withEmptyLibrary(page, async () => {
    const errors = await openWorkbench(page);
    await assertEmptyWorkbenchState(page);

    let failCreateWork = true;
    let failFirstMessage = true;
    await page.route('**/api/works', async (route) => {
      if (route.request().method() === 'POST' && failCreateWork) {
        return route.fulfill({ status: 500, contentType: 'application/json', body: JSON.stringify({ error: '模拟创建主题失败' }) });
      }
      return route.fallback();
    });
    await page.route('**/api/works/*/messages', async (route) => {
      if (route.request().method() === 'POST' && failFirstMessage) {
        failFirstMessage = false;
        return route.fulfill({ status: 500, contentType: 'application/json', body: JSON.stringify({ error: '模拟发送消息失败' }) });
      }
      return route.fallback();
    });

    const composer = page.locator('#composerInput');
    await composer.fill('测试失败恢复与防重复建主题');

    // 1. POST /api/works fails -> stays in empty state, input preserved, 0 works created
    await page.locator('#sendDiscussBtn').click();
    await expect(page.locator('#notice .notice-msg')).toContainText('模拟创建主题失败');
    await expect(page.locator('#messages .empty-state')).toContainText('自动创建新主题');
    await expect(composer).toHaveValue('测试失败恢复与防重复建主题');
    expect((await apiGet(page.request, '/api/library')).standalone_works).toHaveLength(0);

    // 2. POST /api/works succeeds, first POST /messages fails -> new topic stays active, input restored
    failCreateWork = false;
    await page.locator('#sendDiscussBtn').click();
    await expect(page.locator('#notice .notice-msg')).toContainText('模拟发送消息失败');
    await expect(page.locator('#workTitle')).toHaveText('未命名主题');
    await expect(page.locator('#libraryNav .shelf-row.active')).toHaveCount(1);
    await expect(composer).toHaveValue('测试失败恢复与防重复建主题');
    expect((await apiGet(page.request, '/api/library')).standalone_works).toHaveLength(1);

    // 3. Retry succeeds on the same work without creating a duplicate work
    await page.locator('#sendDiscussBtn').click();
    await expect(page.locator('#messages .message.assistant .body.md-body')).toContainText('图书馆目录柜');
    await expect(page.locator('#workTitle')).toHaveText('图书馆目录的原理');
    expect((await apiGet(page.request, '/api/library')).standalone_works).toHaveLength(1);
    expect(errors).toEqual([]);
  });
});

test('desktop multi-page gallery preserves scroll anchor on candidate switch, adopt, and SSE refresh, and resets on work switch', async ({ page }) => {
  test.skip(!writable, 'Only mutate isolated fixture library');
  const createdRes = await page.request.post(`${session.base}/api/works`, { headers, data: { title: '多页滚动锚点回归', project_id: null } });
  expect(createdRes.ok()).toBeTruthy();
  const createdWork = await createdRes.json();
  const workId = createdWork.id;

  const waitWorkIdle = async (predicate) => {
    let detail = null;
    await expect.poll(async () => {
      detail = await apiGet(page.request, `/api/works/${encodeURIComponent(workId)}`);
      return !detail.active_job && predicate(detail);
    }, { timeout: 20000 }).toBeTruthy();
    return detail;
  };

  try {
    const makePanel = (scene, text) => ({ scene, shot_focus: '中景', dialogue: [{ speaker: '馆长', text }], interface_label: '索引柜', screen_text: 'O(log N)', diagram: {} });
    const spec = {
      title: '多页滚动锚点回归',
      subtitle: '多页画稿滚动稳定性测试',
      footer: '知识漫画工坊',
      core_question: '切换候选版本时为什么不能跳回顶部？',
      art_direction: '暖白纸面手绘线稿',
      characters: [{ name: '馆长', appearance: '蓝色围巾的图书管理员' }],
      pages: [
        { page_key: 'p1', role: 'main', subtitle: '', page_label: '', purpose: '第 1 页', panels: [makePanel('书架全景', '第一页对白')] },
        { page_key: 'p2', role: 'main', subtitle: '', page_label: '', purpose: '第 2 页', panels: [makePanel('目录抽屉', '第二页对白')] },
        { page_key: 'p3', role: 'main', subtitle: '', page_label: '', purpose: '第 3 页', panels: [makePanel('卡片定位', '第三页对白')] },
        { page_key: 'app1', role: 'appendix', subtitle: '一页总结', page_label: '总结附页', purpose: '回顾索引核心要点', panels: [makePanel('馆长在白板前总结两步查书流程', '先查索引再取书')] },
      ],
    };
    expect((await page.request.put(`${session.base}/api/works/${encodeURIComponent(workId)}/storyboard`, { headers, data: { spec } })).ok()).toBeTruthy();
    expect((await page.request.post(`${session.base}/api/works/${encodeURIComponent(workId)}/draw`, { headers, data: { request_id: `scroll-draw-${workId}` } })).ok()).toBeTruthy();
    await waitWorkIdle((d) => d.pages.length === 4 && d.pages.every((p) => p.candidates.length >= 1));

    expect((await page.request.post(`${session.base}/api/works/${encodeURIComponent(workId)}/pages/app1/redraw`, { headers, data: { request_id: `scroll-redraw-${workId}` } })).ok()).toBeTruthy();
    const detail = await waitWorkIdle((d) => (d.pages.find((p) => p.page_key === 'app1')?.candidates.length || 0) >= 2);
    const app1Page = detail.pages.find((p) => p.page_key === 'app1');
    const v2Id = app1Page.candidates[0].id;
    const v1Id = app1Page.candidates[1].id;
    expect((await page.request.post(`${session.base}/api/works/${encodeURIComponent(workId)}/pages/app1/adopt`, { headers, data: { candidate_id: v1Id } })).ok()).toBeTruthy();

    const errors = await openWorkbench(page);
    await page.route(`**/api/works/${workId}/candidates/${v2Id}/image`, async (route) => {
      await new Promise((r) => setTimeout(r, 120));
      return route.continue();
    });

    const workBtn = page.locator(`#libraryNav button[data-work-id="${workId}"]`);
    await expect(workBtn).toBeVisible();
    await workBtn.click();
    await page.getByRole('tab', { name: '画稿与审阅' }).click();

    const pane = page.locator('#paneGallery');
    const imgs = pane.locator('img.gallery-img');
    await expect(imgs).toHaveCount(4);
    await expect.poll(() => imgs.evaluateAll((arr) => arr.every((i) => i.complete && i.naturalWidth > 0 && i.src.startsWith('blob:')))).toBeTruthy();

    const lastCard = pane.locator('article[data-page-key="app1"]');
    const v2Btn = lastCard.getByRole('button', { name: '版本 2', exact: true });
    await v2Btn.scrollIntoViewIfNeeded();

    const measure = () => pane.evaluate((el) => {
      const card = el.querySelector('article[data-page-key="app1"]');
      const pr = el.getBoundingClientRect();
      const cr = card ? card.getBoundingClientRect() : null;
      return {
        scrollTop: el.scrollTop,
        maxScroll: el.scrollHeight - el.clientHeight,
        cardVisible: Boolean(cr && cr.bottom > pr.top + 20 && cr.top < pr.bottom - 20),
        cardOffset: cr ? cr.top - pr.top : null,
      };
    });

    const before = await measure();
    expect(before.maxScroll).toBeGreaterThan(1000);
    expect(before.scrollTop).toBeGreaterThan(1000);
    expect(before.cardVisible).toBeTruthy();

    const v1Src = await lastCard.locator('img.gallery-img').evaluate((i) => i.src);
    await page.evaluate(() => { window.__p1Card = document.querySelector('#paneGallery article[data-page-key="p1"]'); });

    // 1. Switch to uncached 版本 2 on the last page -> scrollTop stays at last page during & after async load, p1 untouched
    await v2Btn.click();
    const duringLoad = await measure();
    expect(duringLoad.scrollTop).toBeGreaterThan(1000);
    expect(Math.abs(duringLoad.scrollTop - before.scrollTop)).toBeLessThan(200);
    expect(duringLoad.cardVisible).toBeTruthy();
    expect(await page.evaluate(() => window.__p1Card === document.querySelector('#paneGallery article[data-page-key="p1"]'))).toBeTruthy();

    await expect(v2Btn).toHaveClass(/selected/);
    await expect.poll(() => lastCard.locator('img.gallery-img').evaluate((i, oldSrc) => i.complete && i.naturalWidth > 0 && i.src.startsWith('blob:') && i.src !== oldSrc, v1Src)).toBeTruthy();
    const afterV2 = await measure();
    expect(afterV2.scrollTop).toBeGreaterThan(1000);
    expect(Math.abs(afterV2.scrollTop - before.scrollTop)).toBeLessThan(200);
    expect(afterV2.cardVisible).toBeTruthy();

    // 2. Switch back to cached 版本 1（已采用）-> stays anchored and restores v1Src synchronously
    await lastCard.getByRole('button', { name: '版本 1（已采用）' }).click();
    await expect(lastCard.getByRole('button', { name: '版本 1（已采用）' })).toHaveClass(/selected/);
    expect(await lastCard.locator('img.gallery-img').evaluate((i) => i.src)).toBe(v1Src);
    const afterV1 = await measure();
    expect(afterV1.scrollTop).toBeGreaterThan(1000);
    expect(Math.abs(afterV1.scrollTop - before.scrollTop)).toBeLessThan(200);
    expect(afterV1.cardVisible).toBeTruthy();
    expect(await page.evaluate(() => window.__p1Card === document.querySelector('#paneGallery article[data-page-key="p1"]'))).toBeTruthy();

    // 3. Switch to 版本 2 and click 设为采用 -> stays anchored across runAction + SSE refresh
    await v2Btn.click();
    const adoptBtn = lastCard.getByRole('button', { name: '设为采用' });
    await expect(adoptBtn).toBeEnabled();
    await adoptBtn.scrollIntoViewIfNeeded();
    const beforeAdopt = await measure();
    expect(beforeAdopt.scrollTop).toBeGreaterThan(1000);
    expect(beforeAdopt.cardVisible).toBeTruthy();
    await adoptBtn.click();
    await expect(lastCard.getByRole('button', { name: '已采用', exact: true })).toBeDisabled();
    await expect(lastCard.getByRole('button', { name: '版本 2（已采用）' })).toHaveClass(/selected/);
    await page.waitForTimeout(300);
    const afterAdopt = await measure();
    expect(afterAdopt.scrollTop).toBeGreaterThan(1000);
    expect(Math.abs(afterAdopt.scrollTop - beforeAdopt.scrollTop)).toBeLessThan(200);
    expect(afterAdopt.cardVisible).toBeTruthy();

    // 4. Trigger background SSE refresh via 核对文字 -> stays anchored on last page after job finishes & refreshes
    const checkBtn = lastCard.getByRole('button', { name: '核对文字' });
    await checkBtn.scrollIntoViewIfNeeded();
    const beforeCheck = await measure();
    expect(beforeCheck.scrollTop).toBeGreaterThan(1000);
    expect(beforeCheck.cardVisible).toBeTruthy();
    await Promise.all([
      page.waitForResponse((r) => r.url().includes('/check') && r.request().method() === 'POST' && r.ok()),
      checkBtn.click(),
    ]);
    await waitWorkIdle(() => true);
    await expect(checkBtn).toBeEnabled({ timeout: 20000 });
    await page.waitForTimeout(300);
    const afterCheck = await measure();
    expect(afterCheck.scrollTop).toBeGreaterThan(1000);
    expect(Math.abs(afterCheck.scrollTop - beforeCheck.scrollTop)).toBeLessThan(200);
    expect(afterCheck.cardVisible).toBeTruthy();

    // 5. Switch to another work -> resets scrollTop back to 0
    await selectFixtureWork(page);
    await expect(pane.locator('article')).toHaveCount(2);
    await expect.poll(() => pane.evaluate((el) => el.scrollTop)).toBe(0);
    expect(errors).toEqual([]);
  } finally {
    await page.request.delete(`${session.base}/api/works/${encodeURIComponent(workId)}`, { headers });
    await page.request.post(`${session.base}/api/trash/empty`, { headers, data: { kind: 'work', id: workId } });
  }
});

test('desktop storyboard selective draw checkboxes, single-page draw, and selected-pages batch draw', async ({ page }) => {
  test.skip(!writable, 'Only mutate isolated fixture library');
  const createdRes = await page.request.post(`${session.base}/api/works`, { headers, data: { title: '分镜精准选页回归', project_id: null } });
  expect(createdRes.ok()).toBeTruthy();
  const createdWork = await createdRes.json();
  const workId = createdWork.id;

  const waitWorkIdle = async (predicate) => {
    let detail = null;
    await expect.poll(async () => {
      detail = await apiGet(page.request, `/api/works/${encodeURIComponent(workId)}`);
      return !detail.active_job && predicate(detail);
    }, { timeout: 20000 }).toBeTruthy();
    return detail;
  };

  try {
    const spec = {
      title: '分镜精准选页回归',
      subtitle: '单页直画与勾选批绘测试',
      footer: '知识漫画工坊',
      core_question: '如何精准只画需要的页面？',
      art_direction: '暖白纸面手绘线稿',
      characters: [{ name: '馆长', appearance: '蓝色围巾的图书管理员' }],
      pages: [
        {
          page_key: 'p1', role: 'main', subtitle: '', page_label: '', purpose: '目录卡片对比',
          panels: [{ scene: '馆长展示索引目录柜', shot_focus: '中景', dialogue: [{ speaker: '馆长', text: '目录卡片帮你快速定位书架' }], interface_label: '索引目录柜', screen_text: 'SELECT * FROM catalog', diagram: {} }],
        },
        {
          page_key: 'app1', role: 'appendix', subtitle: '一页总结', page_label: '总结附页', purpose: '回顾核心要点',
          panels: [{ scene: '馆长在白板前总结两步查书流程', shot_focus: '全景', dialogue: [{ speaker: '馆长', text: '先查索引再取书' }], interface_label: '要点回顾', screen_text: 'O(log N)', diagram: {} }],
        },
      ],
    };
    expect((await page.request.put(`${session.base}/api/works/${encodeURIComponent(workId)}/storyboard`, { headers, data: { spec } })).ok()).toBeTruthy();

    const errors = await openWorkbench(page);
    const workBtn = page.locator(`#libraryNav button[data-work-id="${workId}"]`);
    await expect(workBtn).toBeVisible();
    await workBtn.click();
    await page.getByRole('tab', { name: '分镜与文案' }).click();

    const sbPane = page.locator('#paneStoryboard');
    const p1Card = sbPane.locator('article[data-page-key="p1"]');
    const app1Card = sbPane.locator('article[data-page-key="app1"]');
    const p1Chk = p1Card.locator('input[data-draw-check="p1"]');
    const app1Chk = app1Card.locator('input[data-draw-check="app1"]');
    const drawSelectedBtn = sbPane.locator('button[data-draw-btn="1"]');

    await expect(p1Card).toContainText('待绘制');
    await expect(app1Card).toContainText('待绘制');
    await expect(p1Chk).toBeChecked();
    await expect(app1Chk).toBeChecked();
    await expect(drawSelectedBtn).toHaveText('绘制选中页（2）');
    await expect(drawSelectedBtn).toBeEnabled();

    // Uncheck all -> button disabled with plain-Chinese hint
    await sbPane.locator('button[data-select-all-btn="1"]').click();
    await expect(p1Chk).not.toBeChecked();
    await expect(app1Chk).not.toBeChecked();
    await expect(drawSelectedBtn).toHaveText('绘制选中页（0）');
    await expect(drawSelectedBtn).toBeDisabled();
    await expect(sbPane).toContainText('请先勾选要绘制的页面');

    // Single-page quick draw on p1 -> switches to gallery and draws ONLY p1
    await p1Card.locator('button[data-draw-page-btn="p1"]').click();
    await expect(page.getByRole('tab', { name: '画稿与审阅' })).toHaveAttribute('aria-selected', 'true');
    const afterP1 = await waitWorkIdle((d) => (d.pages.find((p) => p.page_key === 'p1')?.candidates.length || 0) >= 1);
    expect(afterP1.pages.find((p) => p.page_key === 'p1').has_current_candidate).toBe(true);
    expect(afterP1.pages.find((p) => p.page_key === 'app1').candidates).toHaveLength(0);

    // Back to storyboard: p1 shows 已有最新画稿 (unchecked), app1 shows 待绘制 (checked)
    await page.getByRole('tab', { name: '分镜与文案' }).click();
    await expect(p1Card).toContainText('已有最新画稿');
    await expect(app1Card).toContainText('待绘制');
    await expect(p1Chk).not.toBeChecked();
    await expect(app1Chk).toBeChecked();
    await expect(drawSelectedBtn).toHaveText('绘制选中页（1）');

    // Click 绘制选中页（1） -> draws ONLY app1 without redrawing p1
    await drawSelectedBtn.click();
    await expect(page.getByRole('tab', { name: '画稿与审阅' })).toHaveAttribute('aria-selected', 'true');
    const afterApp1 = await waitWorkIdle((d) => (d.pages.find((p) => p.page_key === 'app1')?.candidates.length || 0) >= 1);
    expect(afterApp1.pages.find((p) => p.page_key === 'p1').candidates).toHaveLength(1);
    expect(afterApp1.pages.find((p) => p.page_key === 'app1').has_current_candidate).toBe(true);

    // Back to storyboard: both pages have latest candidate -> both unchecked, button disabled
    await page.getByRole('tab', { name: '分镜与文案' }).click();
    await expect(p1Card).toContainText('已有最新画稿');
    await expect(app1Card).toContainText('已有最新画稿');
    await expect(p1Chk).not.toBeChecked();
    await expect(app1Chk).not.toBeChecked();
    await expect(drawSelectedBtn).toHaveText('绘制选中页（0）');
    await expect(drawSelectedBtn).toBeDisabled();
    expect(errors).toEqual([]);
  } finally {
    await page.request.delete(`${session.base}/api/works/${encodeURIComponent(workId)}`, { headers });
    await page.request.post(`${session.base}/api/trash/empty`, { headers, data: { kind: 'work', id: workId } });
  }
});

test('desktop gallery guided clean redraw with AI vision-refine checkbox creates new version and clears note', async ({ page }) => {
  test.skip(!writable, 'Only mutate isolated fixture library');
  const createdRes = await page.request.post(`${session.base}/api/works`, { headers, data: { title: '带说明干净重画回归', project_id: null } });
  expect(createdRes.ok()).toBeTruthy();
  const workId = (await createdRes.json()).id;

  const waitWorkIdle = async (predicate) => {
    let detail = null;
    await expect.poll(async () => {
      detail = await apiGet(page.request, `/api/works/${encodeURIComponent(workId)}`);
      return !detail.active_job && predicate(detail);
    }, { timeout: 20000 }).toBeTruthy();
    return detail;
  };

  try {
    const spec = {
      title: '带说明干净重画回归',
      subtitle: '防常识错误与看图润色定位',
      footer: '知识漫画工坊',
      core_question: '如何通过带说明干净重画修复顽固结构错误？',
      art_direction: '暖白纸面手绘线稿',
      characters: [{ name: '馆长', appearance: '蓝色围巾的图书管理员' }],
      pages: [
        {
          page_key: 'p1', role: 'main', subtitle: '', page_label: '', purpose: '目录柜与终端机位',
          panels: [{ scene: '馆长坐在桌前查看单面屏笔记本电脑，电源线插在机身左侧', shot_focus: '中景', dialogue: [{ speaker: '馆长', text: '先查目录再取书' }], interface_label: '索引终端', screen_text: 'SELECT * FROM catalog', diagram: {} }],
        },
      ],
    };
    expect((await page.request.put(`${session.base}/api/works/${encodeURIComponent(workId)}/storyboard`, { headers, data: { spec } })).ok()).toBeTruthy();
    expect((await page.request.post(`${session.base}/api/works/${encodeURIComponent(workId)}/draw`, { headers, data: { request_id: `guided-init-${workId}` } })).ok()).toBeTruthy();
    await waitWorkIdle((d) => (d.pages.find((p) => p.page_key === 'p1')?.candidates.length || 0) >= 1);

    const errors = await openWorkbench(page);
    const workBtn = page.locator(`#libraryNav button[data-work-id="${workId}"]`);
    await expect(workBtn).toBeVisible();
    await workBtn.click();
    await page.getByRole('tab', { name: '画稿与审阅' }).click();

    const p1Card = page.locator('#paneGallery article[data-page-key="p1"]');
    const p1Drawer = p1Card.locator('details.review-drawer');
    await expect(p1Drawer).not.toHaveAttribute('open', '');
    await p1Drawer.locator('> summary').click();
    const noteInput = p1Drawer.getByLabel('p1 补充修订说明');
    const refineChk = p1Drawer.getByLabel('先由 AI 看图润色定位指令');
    const guidedBtn = p1Drawer.getByRole('button', { name: '带说明重画此页', exact: true });

    await expect(refineChk).not.toBeChecked();

    // Empty note guard shows friendly reminder without submitting redraw
    await guidedBtn.click();
    await expect(page.locator('#notice')).toContainText('请先填写补充说明或勾选问题');

    // Check AI refine + fill note + click 带说明重画此页 -> sends refine_prompt=true & creates 版本 2 & clears note
    await refineChk.check();
    await expect(refineChk).toBeChecked();
    await noteInput.fill('第1格笔记本顶盖背面空白，电源线改插机身左侧边');

    const [redrawReq] = await Promise.all([
      page.waitForRequest((r) => r.url().includes(`/api/works/${workId}/pages/p1/redraw`) && r.method() === 'POST'),
      guidedBtn.click(),
    ]);
    const reqBody = redrawReq.postDataJSON();
    expect(reqBody.refine_prompt).toBe(true);
    expect(reqBody.note).toContain('第1格笔记本顶盖背面空白，电源线改插机身左侧边');
    expect(reqBody.source_candidate_id).toBeTruthy();

    await expect(p1Card.getByRole('button', { name: '版本 2', exact: true })).toBeVisible({ timeout: 20000 });
    await waitWorkIdle((d) => (d.pages.find((p) => p.page_key === 'p1')?.candidates.length || 0) >= 2);
    await expect(noteInput).toHaveValue('');
    expect(errors).toEqual([]);
  } finally {
    await page.request.delete(`${session.base}/api/works/${encodeURIComponent(workId)}`, { headers });
    await page.request.post(`${session.base}/api/trash/empty`, { headers, data: { kind: 'work', id: workId } });
  }
});

test('desktop gallery discuss-with-image diagnosis and one-click rewrite-and-redraw updates only target page', async ({ page }) => {
  test.skip(!writable, 'Only mutate isolated fixture library');
  const createdRes = await page.request.post(`${session.base}/api/works`, { headers, data: { title: '带图诊断联动回归', project_id: null } });
  expect(createdRes.ok()).toBeTruthy();
  const workId = (await createdRes.json()).id;

  const waitWorkIdle = async (predicate) => {
    let detail = null;
    await expect.poll(async () => {
      detail = await apiGet(page.request, `/api/works/${encodeURIComponent(workId)}`);
      return !detail.active_job && predicate(detail);
    }, { timeout: 20000 }).toBeTruthy();
    return detail;
  };

  try {
    const spec = {
      title: '带图诊断联动回归',
      subtitle: '审稿带图讨论与一键动作卡',
      footer: '知识漫画工坊',
      core_question: '如何把问题画稿直接带到讨论区诊断并一键执行？',
      art_direction: '暖白纸面手绘线稿',
      characters: [{ name: '馆长', appearance: '蓝色围巾的图书管理员' }],
      pages: [
        {
          page_key: 'p1', role: 'main', subtitle: '', page_label: '', purpose: '原始第一页目标',
          panels: [{ scene: '馆长面对笔记本电脑查看目录', shot_focus: '中景', dialogue: [{ speaker: '馆长', text: '目录卡片帮你快速定位书架' }], interface_label: '索引终端', screen_text: 'SELECT * FROM catalog', diagram: {} }],
        },
        {
          page_key: 'app1', role: 'appendix', subtitle: '一页总结', page_label: '总结附页', purpose: '原始附页目标',
          panels: [{ scene: '馆长在白板前总结两步查书流程', shot_focus: '全景', dialogue: [{ speaker: '馆长', text: '先查索引再取书' }], interface_label: '要点回顾', screen_text: 'O(log N)', diagram: {} }],
        },
      ],
    };
    expect((await page.request.put(`${session.base}/api/works/${encodeURIComponent(workId)}/storyboard`, { headers, data: { spec } })).ok()).toBeTruthy();
    expect((await page.request.post(`${session.base}/api/works/${encodeURIComponent(workId)}/draw`, { headers, data: { request_id: `diag-init-${workId}` } })).ok()).toBeTruthy();
    await waitWorkIdle((d) => d.pages.length === 2 && d.pages.every((p) => p.candidates.length === 1));

    const errors = await openWorkbench(page);
    const workBtn = page.locator(`#libraryNav button[data-work-id="${workId}"]`);
    await expect(workBtn).toBeVisible();
    await workBtn.click();
    await page.getByRole('tab', { name: '画稿与审阅' }).click();

    const p1Card = page.locator('#paneGallery article[data-page-key="p1"]');
    await p1Card.getByRole('button', { name: '发到讨论区诊断', exact: true }).click();

    const attBar = page.locator('#composerAttachment');
    await expect(attBar).toBeVisible();
    await expect(attBar).toContainText('已附画稿：1/1 · 版本 1');
    await expect.poll(() => attBar.locator('img').evaluate((i) => i.complete && i.naturalWidth > 0 && i.src.startsWith('blob:'))).toBeTruthy();
    await expect(page.locator('#composerInput')).toBeFocused();

    await page.locator('#composerInput').fill('第1格笔记本画成了双屏，帮我分析原因并给个改法');
    await page.locator('#sendDiscussBtn').click();

    await expect(page.locator('#messages .message.user .msg-attachment')).toContainText('已附画稿：1/1 · 版本 1');
    const assistantMsg = page.locator('#messages .message.assistant').last();
    await expect(assistantMsg.locator('.body.md-body')).toContainText('分镜机位描述冲突');
    await expect(assistantMsg).not.toContainText('[[ACTION:');
    await expect(assistantMsg).not.toContainText('recommended_mode');

    const proposal = assistantMsg.locator('.action-proposal');
    await expect(proposal).toBeVisible();
    await expect(proposal).toContainText('建议：更新本页分镜并干净重画');
    const reviseBtn = proposal.getByRole('button', { name: '按方案微调此页', exact: true });
    const rewriteRedrawBtn = proposal.getByRole('button', { name: '更新本页分镜并重画', exact: true });
    const cleanRedrawBtn = proposal.getByRole('button', { name: '不改分镜，带说明干净重画', exact: true });
    await expect(reviseBtn).toBeVisible();
    await expect(rewriteRedrawBtn).toHaveClass(/primary/);
    await expect(cleanRedrawBtn).toBeVisible();

    const [redrawReq] = await Promise.all([
      page.waitForRequest((r) => r.url().includes(`/api/works/${workId}/pages/p1/redraw`) && r.method() === 'POST'),
      rewriteRedrawBtn.click(),
    ]);
    const redrawBody = redrawReq.postDataJSON();
    expect(redrawBody.note).toBeUndefined();
    expect(redrawBody.source_candidate_id).toBeTruthy();
    expect(redrawBody.request_id).toBeTruthy();
    await expect(page.getByRole('tab', { name: '画稿与审阅' })).toHaveAttribute('aria-selected', 'true');
    await expect(p1Card.getByRole('button', { name: '版本 2', exact: true })).toBeVisible({ timeout: 20000 });

    const finalDetail = await waitWorkIdle((d) => (d.pages.find((p) => p.page_key === 'p1')?.candidates.length || 0) >= 2);
    expect(finalDetail.pages.find((p) => p.page_key === 'p1').candidates).toHaveLength(2);
    expect(finalDetail.pages.find((p) => p.page_key === 'app1').candidates).toHaveLength(1);
    expect(finalDetail.storyboard.spec.pages.find((p) => p.page_key === 'p1').purpose).toBe('改写后的本页叙事目标');
    expect(finalDetail.storyboard.spec.pages.find((p) => p.page_key === 'app1').purpose).toBe('原始附页目标');
    expect(errors).toEqual([]);
  } finally {
    await page.request.delete(`${session.base}/api/works/${encodeURIComponent(workId)}`, { headers });
    await page.request.post(`${session.base}/api/trash/empty`, { headers, data: { kind: 'work', id: workId } });
  }
});

test('desktop per-page independent concurrency unlocks sibling pages and shows multi-job banner with per-job stop buttons', async ({ page }) => {
  test.skip(!writable, 'Only mutate isolated fixture library');
  const createdRes = await page.request.post(`${session.base}/api/works`, { headers, data: { title: '按页独立并发回归', project_id: null } });
  expect(createdRes.ok()).toBeTruthy();
  const workId = (await createdRes.json()).id;

  const waitWorkIdle = async (predicate) => {
    let detail = null;
    await expect.poll(async () => {
      detail = await apiGet(page.request, `/api/works/${encodeURIComponent(workId)}`);
      return !detail.active_job && !(detail.active_jobs || []).length && predicate(detail);
    }, { timeout: 20000 }).toBeTruthy();
    return detail;
  };

  try {
    const spec = {
      title: '按页独立并发回归',
      subtitle: '独立页重画不锁其他页',
      footer: '知识漫画工坊',
      core_question: '重画第 1 页时能否同时发起第 2 页重画？',
      art_direction: '暖白纸面手绘线稿',
      characters: [{ name: '馆长', appearance: '蓝色围巾的图书管理员' }],
      pages: [
        {
          page_key: 'p1', role: 'main', subtitle: '', page_label: '', purpose: '目录卡片对比',
          panels: [{ scene: '馆长展示索引目录柜', shot_focus: '中景', dialogue: [{ speaker: '馆长', text: '目录卡片帮你快速定位书架' }], interface_label: '索引目录柜', screen_text: 'SELECT * FROM catalog', diagram: {} }],
        },
        {
          page_key: 'app1', role: 'appendix', subtitle: '一页总结', page_label: '总结附页', purpose: '回顾核心要点',
          panels: [{ scene: '馆长在白板前总结两步查书流程', shot_focus: '全景', dialogue: [{ speaker: '馆长', text: '先查索引再取书' }], interface_label: '要点回顾', screen_text: 'O(log N)', diagram: {} }],
        },
      ],
    };
    expect((await page.request.put(`${session.base}/api/works/${encodeURIComponent(workId)}/storyboard`, { headers, data: { spec } })).ok()).toBeTruthy();
    expect((await page.request.post(`${session.base}/api/works/${encodeURIComponent(workId)}/draw`, { headers, data: { request_id: `conc-init-${workId}` } })).ok()).toBeTruthy();
    await waitWorkIdle((d) => d.pages.length === 2 && d.pages.every((p) => p.candidates.length === 1));

    const errors = await openWorkbench(page);
    const workBtn = page.locator(`#libraryNav button[data-work-id="${workId}"]`);
    await expect(workBtn).toBeVisible();
    await workBtn.click();
    await page.getByRole('tab', { name: '画稿与审阅' }).click();

    const p1Card = page.locator('#paneGallery article[data-page-key="p1"]');
    const app1Card = page.locator('#paneGallery article[data-page-key="app1"]');
    await p1Card.locator('details.review-drawer > summary').click();
    await p1Card.getByLabel('p1 补充修订说明').fill('慢速并发测试：优化构图');
    await p1Card.getByRole('button', { name: '带说明重画此页', exact: true }).click();

    // While p1 is running: p1 shows busy pill & disables p1 redraw, while app1 stays completely enabled!
    await expect(p1Card.locator('[data-page-busy]')).toBeVisible();
    await expect(p1Card.getByRole('button', { name: '重画此页', exact: true })).toBeDisabled();
    const app1RedrawBtn = app1Card.getByRole('button', { name: '重画此页', exact: true });
    await expect(app1RedrawBtn).toBeEnabled();

    // Immediately trigger app1 redraw concurrently -> studio-pane banner shows 2 rows with 2 independent stop buttons
    await app1RedrawBtn.click();
    const bannerRows = page.locator('.studio-pane #activeJobBanner .job-banner-row');
    await expect(bannerRows).toHaveCount(2);
    await expect(page.locator('.studio-pane #activeJobBanner button[data-cancel-job]')).toHaveCount(2);

    // Both pages finish cleanly and each produces 版本 2
    await expect(p1Card.getByRole('button', { name: '版本 2', exact: true })).toBeVisible({ timeout: 20000 });
    await expect(app1Card.getByRole('button', { name: '版本 2', exact: true })).toBeVisible({ timeout: 20000 });
    await waitWorkIdle((d) => d.pages.every((p) => p.candidates.length === 2));
    await expect(page.locator('#activeJobBanner')).toBeHidden();
    expect(errors).toEqual([]);
  } finally {
    await page.request.delete(`${session.base}/api/works/${encodeURIComponent(workId)}`, { headers });
    await page.request.post(`${session.base}/api/trash/empty`, { headers, data: { kind: 'work', id: workId } });
  }
});

test('desktop header display settings propagate across global settings, project settings, blank storyboard, and storyboard editor', async ({ page }) => {
  test.skip(!writable, 'Only mutate isolated fixture library');
  const errors = await openWorkbench(page);
  const origSettings = await apiGet(page.request, '/api/settings');
  let createdProjId = null;

  try {
    // 1. Update global settings default header display modes and verify persistence
    await page.locator('#settingsBtn').click();
    const dlg = page.locator('#settingsDialog');
    await expect(dlg).toBeVisible();
    await expect(dlg.getByLabel('新建主题默认主标题')).toHaveValue('first_page');
    await expect(dlg.getByLabel('新建主题默认副标题')).toHaveValue('page_override');
    await dlg.getByLabel('新建主题默认主标题').selectOption('every_page');
    await dlg.getByLabel('新建主题默认副标题').selectOption('first_both');
    await dlg.getByRole('button', { name: '保存设置' }).click();
    await expect(dlg).toBeHidden();

    const afterGlobal = await apiGet(page.request, '/api/settings');
    expect(afterGlobal.default_title_display).toBe('every_page');
    expect(afterGlobal.default_subtitle_display).toBe('first_both');

    // 2. Create project overriding title_display='none' while leaving subtitle_display='' (follow global)
    await page.locator('#newProjectBtn').click();
    await page.locator('#projectNameInput').fill('页眉继承测试项目');
    await page.locator('#projectTitleDisplay').selectOption('none');
    await expect(page.locator('#projectSubtitleDisplay')).toHaveValue('');
    await page.locator('#projectSaveBtn').click();
    await expect(page.locator('#projectDialog')).toBeHidden();

    const lib = await apiGet(page.request, '/api/library');
    const createdProj = lib.projects.find((p) => p.name === '页眉继承测试项目');
    expect(createdProj).toBeTruthy();
    createdProjId = createdProj.id;
    expect(createdProj.settings.default_title_display).toBe('none');
    expect(createdProj.settings.default_subtitle_display).toBe('');

    // Reopen project settings to confirm echo
    const projGroup = page.locator('.project-group').filter({ hasText: '页眉继承测试项目' });
    await projGroup.locator('summary .more-btn').click();
    await page.getByRole('menuitem', { name: '项目设置' }).click();
    await expect(page.locator('#projectTitleDisplay')).toHaveValue('none');
    await expect(page.locator('#projectSubtitleDisplay')).toHaveValue('');
    await page.locator('#projectCancelBtn').click();

    // 3. Create blank work inside project -> manual blank storyboard inherits header_defaults (none / first_both)
    await projGroup.getByRole('button', { name: '+ 新建作品' }).click();
    await page.getByRole('tab', { name: '分镜与文案' }).click();
    const sbPane = page.locator('#paneStoryboard');
    await sbPane.getByRole('button', { name: '+ 手动新建分镜' }).click();
    const headerDrawer = sbPane.locator('[data-header-settings="1"]');
    await expect(headerDrawer).toBeVisible();
    await expect(headerDrawer).not.toHaveAttribute('open', '');
    await expect(headerDrawer.locator('> summary')).toContainText('主标题：不印');
    await expect(headerDrawer.locator('> summary')).toContainText('副标题：首页双副标题');
    await headerDrawer.locator('> summary').click();
    await expect(headerDrawer).toHaveAttribute('open', '');
    await expect(sbPane.getByLabel('主标题显示')).toHaveValue('none');
    await expect(sbPane.getByLabel('副标题显示')).toHaveValue('first_both');

    // 4. Edit header display modes in storyboard editor, save, and verify persistence across reload
    await sbPane.getByLabel('主标题显示').selectOption('first_page');
    await sbPane.getByLabel('副标题显示').selectOption('global_only');
    await expect(headerDrawer.locator('> summary')).toContainText('主标题：仅第 1 页');
    await expect(headerDrawer.locator('> summary')).toContainText('副标题：仅整篇副标题');
    await sbPane.getByLabel('第1格对白1').fill('测试页眉配置持久化');
    await sbPane.getByRole('button', { name: '保存分镜' }).click();
    await expect(page.locator('#notice')).toContainText('分镜已保存');

    await page.reload();
    await expect(page.locator('#connectionStatus')).toContainText('Codex 已连接');
    await page.getByRole('tab', { name: '分镜与文案' }).click();
    const reloadedHeaderDrawer = sbPane.locator('[data-header-settings="1"]');
    await expect(reloadedHeaderDrawer).not.toHaveAttribute('open', '');
    await expect(reloadedHeaderDrawer.locator('> summary')).toContainText('主标题：仅第 1 页');
    await expect(reloadedHeaderDrawer.locator('> summary')).toContainText('副标题：仅整篇副标题');
    await reloadedHeaderDrawer.locator('> summary').click();
    await expect(sbPane.getByLabel('主标题显示')).toHaveValue('first_page');
    await expect(sbPane.getByLabel('副标题显示')).toHaveValue('global_only');
    expect(errors).toEqual([]);
  } finally {
    if (createdProjId) {
      await page.request.delete(`${session.base}/api/projects/${encodeURIComponent(createdProjId)}`, { headers });
      await page.request.post(`${session.base}/api/trash/empty`, { headers, data: { kind: 'project', id: createdProjId } });
    }
    const cur = await apiGet(page.request, '/api/settings');
    await page.request.put(`${session.base}/api/settings`, {
      headers,
      data: {
        revision: cur.revision,
        default_title_display: origSettings.default_title_display,
        default_subtitle_display: origSettings.default_subtitle_display,
      },
    });
  }
});

test('desktop gallery review drawer defaults collapsed, remembers toggle across candidate switch, auto-opens on note, and resets on work switch', async ({ page }) => {
  test.skip(!writable, 'Only mutate isolated fixture library');
  const createdRes = await page.request.post(`${session.base}/api/works`, { headers, data: { title: '审阅抽屉回归', project_id: null } });
  expect(createdRes.ok()).toBeTruthy();
  const workId = (await createdRes.json()).id;

  const waitWorkIdle = async (predicate) => {
    let detail = null;
    await expect.poll(async () => {
      detail = await apiGet(page.request, `/api/works/${encodeURIComponent(workId)}`);
      return !detail.active_job && !(detail.active_jobs || []).length && predicate(detail);
    }, { timeout: 20000 }).toBeTruthy();
    return detail;
  };

  try {
    const spec = {
      title: '审阅抽屉回归',
      subtitle: '默认折叠与状态记忆验证',
      footer: '知识漫画工坊',
      core_question: '审阅抽屉如何保持默认清爽又不丢状态？',
      art_direction: '暖白纸面手绘线稿',
      characters: [{ name: '馆长', appearance: '蓝色围巾的图书管理员' }],
      pages: [{
        page_key: 'p1', role: 'main', subtitle: '', page_label: '', purpose: '抽屉交互测试',
        panels: [{ scene: '馆长展示索引卡片', shot_focus: '中景', dialogue: [{ speaker: '馆长', text: '先查目录再找书' }], interface_label: '目录柜', screen_text: 'O(log N)', diagram: {} }],
      }],
    };
    expect((await page.request.put(`${session.base}/api/works/${encodeURIComponent(workId)}/storyboard`, { headers, data: { spec } })).ok()).toBeTruthy();
    expect((await page.request.post(`${session.base}/api/works/${encodeURIComponent(workId)}/draw`, { headers, data: { request_id: `drawer-init-${workId}` } })).ok()).toBeTruthy();
    await waitWorkIdle((d) => (d.pages.find((p) => p.page_key === 'p1')?.candidates.length || 0) >= 1);
    expect((await page.request.post(`${session.base}/api/works/${encodeURIComponent(workId)}/pages/p1/redraw`, { headers, data: { request_id: `drawer-v2-${workId}` } })).ok()).toBeTruthy();
    await waitWorkIdle((d) => (d.pages.find((p) => p.page_key === 'p1')?.candidates.length || 0) >= 2);

    const errors = await openWorkbench(page);
    await page.locator(`#libraryNav button[data-work-id="${workId}"]`).click();
    await page.getByRole('tab', { name: '画稿与审阅' }).click();

    const p1Card = page.locator('#paneGallery article[data-page-key="p1"]');
    const drawer = p1Card.locator('details.review-drawer');
    const summary = drawer.locator('> summary');
    await expect(drawer).not.toHaveAttribute('open', '');
    await expect(summary).toContainText('点击展开');
    await expect(summary).not.toContainText('0 项');

    // Expand -> switch candidate version -> stays open
    await summary.click();
    await expect(drawer).toHaveAttribute('open', '');
    await p1Card.getByRole('button', { name: '版本 1', exact: true }).click();
    await expect(drawer).toHaveAttribute('open', '');

    // Collapse manually -> switch candidate version -> stays collapsed
    await summary.click();
    await expect(drawer).not.toHaveAttribute('open', '');
    await p1Card.getByRole('button', { name: '版本 2', exact: true }).click();
    await expect(drawer).not.toHaveAttribute('open', '');

    // Enter note, collapse manually, switch candidate -> auto-opens because note is non-empty
    await summary.click();
    await drawer.getByLabel('p1 补充修订说明').fill('保留此说明以验证自动展开');
    await summary.click();
    await expect(drawer).not.toHaveAttribute('open', '');
    await p1Card.getByRole('button', { name: '版本 1', exact: true }).click();
    await expect(drawer).toHaveAttribute('open', '');
    await expect(drawer.getByLabel('p1 补充修订说明')).toHaveValue('保留此说明以验证自动展开');

    // Switch to another work -> drawer memory resets and starts collapsed
    await selectFixtureWork(page);
    await expect(page.locator('#paneGallery article[data-page-key="p1"] details.review-drawer')).not.toHaveAttribute('open', '');
    expect(errors).toEqual([]);
  } finally {
    await page.request.delete(`${session.base}/api/works/${encodeURIComponent(workId)}`, { headers });
    await page.request.post(`${session.base}/api/trash/empty`, { headers, data: { kind: 'work', id: workId } });
  }
});

test('desktop gallery ref-guide banner appears after first adopt, supports one-click add and dismiss memory', async ({ page }) => {
  test.skip(!writable, 'Only mutate isolated fixture library');
  const createDrawnWork = async (title) => {
    const res = await page.request.post(`${session.base}/api/works`, { headers, data: { title, project_id: null } });
    expect(res.ok()).toBeTruthy();
    const id = (await res.json()).id;
    const spec = {
      title,
      subtitle: '参考图轻提示引导验证',
      footer: '知识漫画工坊',
      core_question: '首次采用后如何一键锁定人物外观？',
      art_direction: '暖白纸面手绘线稿',
      characters: [{ name: '馆长', appearance: '蓝色围巾的图书管理员' }],
      pages: [{
        page_key: 'p1', role: 'main', subtitle: '', page_label: '', purpose: '首图定稿',
        panels: [{ scene: '馆长手持目录卡片微笑', shot_focus: '中景', dialogue: [{ speaker: '馆长', text: '先定形象再画下一页' }], interface_label: '目录柜', screen_text: 'O(log N)', diagram: {} }],
      }],
    };
    expect((await page.request.put(`${session.base}/api/works/${encodeURIComponent(id)}/storyboard`, { headers, data: { spec } })).ok()).toBeTruthy();
    expect((await page.request.post(`${session.base}/api/works/${encodeURIComponent(id)}/draw`, { headers, data: { request_id: `ref-guide-${id}` } })).ok()).toBeTruthy();
    await expect.poll(async () => {
      const d = await apiGet(page.request, `/api/works/${encodeURIComponent(id)}`);
      return !d.active_job && (d.pages.find((p) => p.page_key === 'p1')?.candidates.length || 0) >= 1;
    }, { timeout: 20000 }).toBeTruthy();
    return id;
  };

  const workA = await createDrawnWork('参考图引导-一键加入');
  const workB = await createDrawnWork('参考图引导-暂不需要');
  try {
    const errors = await openWorkbench(page);
    const pane = page.locator('#paneGallery');
    const banner = pane.locator('.ref-guide-banner');

    // 1. Work A: hidden before adopt -> appears after adopt -> one-click add hides banner & persists reference
    await page.locator(`#libraryNav button[data-work-id="${workA}"]`).click();
    await page.getByRole('tab', { name: '画稿与审阅' }).click();
    await expect(banner).toHaveCount(0);

    await pane.locator('article[data-page-key="p1"]').getByRole('button', { name: '设为采用' }).click();
    await expect(banner).toBeVisible();
    await expect(banner).toContainText('当前尚未设置角色参考图');
    await expect(banner).toContainText('「1/1 · p1」');

    const [refReq] = await Promise.all([
      page.waitForRequest((r) => r.url().includes(`/api/works/${workA}/references`) && r.method() === 'POST'),
      banner.getByRole('button', { name: '一键加入角色参考图' }).click(),
    ]);
    expect(refReq.postDataJSON()).toEqual({ adopt: true, source_work_id: workA, source_page_key: 'p1', use_mode: 'appearance' });
    await expect(banner).toHaveCount(0);
    const detailA = await apiGet(page.request, `/api/works/${encodeURIComponent(workA)}`);
    expect(detailA.references).toHaveLength(1);

    // 2. Work B: appears after adopt -> dismiss hides immediately & stays hidden across work switches
    await page.locator(`#libraryNav button[data-work-id="${workB}"]`).click();
    await expect(banner).toHaveCount(0);
    await pane.locator('article[data-page-key="p1"]').getByRole('button', { name: '设为采用' }).click();
    await expect(banner).toBeVisible();
    await banner.getByRole('button', { name: '暂不需要' }).click();
    await expect(banner).toHaveCount(0);

    await page.locator(`#libraryNav button[data-work-id="${workA}"]`).click();
    await page.locator(`#libraryNav button[data-work-id="${workB}"]`).click();
    await expect(banner).toHaveCount(0);
    expect(errors).toEqual([]);
  } finally {
    for (const id of [workA, workB]) {
      await page.request.delete(`${session.base}/api/works/${encodeURIComponent(id)}`, { headers });
      await page.request.post(`${session.base}/api/trash/empty`, { headers, data: { kind: 'work', id } });
    }
  }
});

test('desktop studio-pane job banner placement, adaptive effort select width, and persistent chatActivityBar for discussion and storyboard', async ({ page }) => {
  test.skip(!writable, 'Only mutate isolated fixture library');
  const origSettings = await apiGet(page.request, '/api/settings');
  const createdRes = await page.request.post(`${session.base}/api/works`, { headers, data: { title: '活动进度条回归', project_id: null } });
  expect(createdRes.ok()).toBeTruthy();
  const workId = (await createdRes.json()).id;

  try {
    const errors = await openWorkbench(page);
    await expect(page.locator('.studio-pane #activeJobBanner')).toHaveCount(1);
    await expect(page.locator('.chat-pane #activeJobBanner')).toHaveCount(0);

    // Adaptive effort select: xhigh bounding width is noticeably narrower than high (recommended)
    const effortSel = page.locator('#composerEffortSelect');
    if (await effortSel.inputValue() !== 'high') {
      await Promise.all([
        page.waitForResponse((r) => r.url().endsWith('/api/settings') && r.request().method() === 'PUT' && r.ok()),
        effortSel.selectOption('high'),
      ]);
    }
    const highBox = await effortSel.boundingBox();
    await Promise.all([
      page.waitForResponse((r) => r.url().endsWith('/api/settings') && r.request().method() === 'PUT' && r.ok()),
      effortSel.selectOption('xhigh'),
    ]);
    await expect(page.locator('#notice')).toContainText('后续讨论、分镜与绘制生效');
    const xhighBox = await effortSel.boundingBox();
    expect(highBox && xhighBox).toBeTruthy();
    expect(xhighBox.width).toBeLessThan(highBox.width - 20);
    await Promise.all([
      page.waitForResponse((r) => r.url().endsWith('/api/settings') && r.request().method() === 'PUT' && r.ok()),
      effortSel.selectOption('high'),
    ]);

    await page.locator(`#libraryNav button[data-work-id="${workId}"]`).click();
    await expect(page.locator('#workTitle')).toHaveText('活动进度条回归');
    const activityBar = page.locator('#chatActivityBar');
    await expect(activityBar).toBeHidden();

    // Discussion activity bar displays backend chat.progress & elapsed seconds, then hides once streamed
    await page.locator('#composerInput').fill('慢速思考进度测试：请聊聊索引目录');
    await page.locator('#sendDiscussBtn').click();
    await expect(activityBar).toBeVisible({ timeout: 10000 });
    await expect(activityBar).toContainText('正在思考回复：正在梳理知识脉络与案例…');
    await expect(activityBar).toContainText('已用');
    await expect(page.locator('#messages .message.assistant .body.md-body')).toContainText('图书馆目录柜', { timeout: 15000 });
    await expect(activityBar).toBeHidden();

    // Storyboard activity bar displays backend chat.progress & button switches to 生成中…, then hides and restores
    const sbBtn = page.locator('#generateStoryboardBtn');
    await page.locator('#composerInput').fill('慢速分镜进度测试：整理两页知识漫画');
    await sbBtn.click();
    await expect(sbBtn).toHaveText('生成中…');
    await expect(activityBar).toBeVisible({ timeout: 10000 });
    await expect(activityBar).toContainText('正在生成分镜：正在规划分镜格数与对白…');
    await expect(activityBar).toContainText('已用');
    await expect(page.getByRole('tab', { name: '分镜与文案' })).toHaveAttribute('aria-selected', 'true', { timeout: 15000 });
    await expect(activityBar).toBeHidden();
    await expect(sbBtn).toHaveText('生成分镜');
    expect(errors).toEqual([]);
  } finally {
    await page.request.delete(`${session.base}/api/works/${encodeURIComponent(workId)}`, { headers });
    await page.request.post(`${session.base}/api/trash/empty`, { headers, data: { kind: 'work', id: workId } });
    const cur = await apiGet(page.request, '/api/settings');
    await page.request.put(`${session.base}/api/settings`, {
      headers,
      data: { revision: cur.revision, model: origSettings.model, reasoning_effort: origSettings.reasoning_effort },
    });
  }
});

test('desktop per-page live progress bar, frozen config pill, running config switch notice, and card-level independent stop', async ({ page }) => {
  test.skip(!writable, 'Only mutate isolated fixture library');
  const origSettings = await apiGet(page.request, '/api/settings');
  const createdRes = await page.request.post(`${session.base}/api/works`, { headers, data: { title: '每页进度条与局部停止回归', project_id: null } });
  expect(createdRes.ok()).toBeTruthy();
  const workId = (await createdRes.json()).id;

  const waitWorkIdle = async (predicate) => {
    let detail = null;
    await expect.poll(async () => {
      detail = await apiGet(page.request, `/api/works/${encodeURIComponent(workId)}`);
      return !detail.active_job && !(detail.active_jobs || []).length && predicate(detail);
    }, { timeout: 20000 }).toBeTruthy();
    return detail;
  };

  try {
    const spec = {
      title: '每页进度条与局部停止回归',
      subtitle: '专属进度条与冻结配置胶囊',
      footer: '知识漫画工坊',
      core_question: '忙碌页卡片如何独立展示进度与停止？',
      art_direction: '暖白纸面手绘线稿',
      characters: [{ name: '馆长', appearance: '蓝色围巾的图书管理员' }],
      pages: [
        {
          page_key: 'p1', role: 'main', subtitle: '', page_label: '', purpose: '目录卡片对比',
          panels: [{ scene: '馆长展示索引目录柜', shot_focus: '中景', dialogue: [{ speaker: '馆长', text: '目录卡片帮你快速定位书架' }], interface_label: '索引目录柜', screen_text: 'SELECT * FROM catalog', diagram: {} }],
        },
        {
          page_key: 'app1', role: 'appendix', subtitle: '一页总结', page_label: '总结附页', purpose: '回顾核心要点',
          panels: [{ scene: '馆长在白板前总结两步查书流程', shot_focus: '全景', dialogue: [{ speaker: '馆长', text: '先查索引再取书' }], interface_label: '要点回顾', screen_text: 'O(log N)', diagram: {} }],
        },
      ],
    };
    expect((await page.request.put(`${session.base}/api/works/${encodeURIComponent(workId)}/storyboard`, { headers, data: { spec } })).ok()).toBeTruthy();
    expect((await page.request.post(`${session.base}/api/works/${encodeURIComponent(workId)}/draw`, { headers, data: { request_id: `livebar-init-${workId}` } })).ok()).toBeTruthy();
    await waitWorkIdle((d) => d.pages.length === 2 && d.pages.every((p) => p.candidates.length === 1));

    const errors = await openWorkbench(page);
    await page.locator(`#libraryNav button[data-work-id="${workId}"]`).click();
    await expect(page.locator('#workTitle')).toHaveText('每页进度条与局部停止回归');
    await page.getByRole('tab', { name: '画稿与审阅' }).click();

    const p1Card = page.locator('#paneGallery article[data-page-key="p1"]');
    const app1Card = page.locator('#paneGallery article[data-page-key="app1"]');
    await p1Card.locator('details.review-drawer > summary').click();
    await p1Card.getByLabel('p1 补充修订说明').fill('长时并发取消测试：验证每页专属进度条');
    await p1Card.getByRole('button', { name: '带说明重画此页', exact: true }).click();

    const p1Live = p1Card.locator('.page-live-bar');
    await expect(p1Live).toBeVisible({ timeout: 10000 });
    await expect(p1Live).toContainText('慢速并发绘制中…');
    const p1CfgPill = p1Live.locator('.job-config-pill');
    await expect(p1CfgPill).toBeVisible();
    const frozenCfg = await p1CfgPill.textContent();
    await expect(p1Live.getByRole('button', { name: '停止本页', exact: true })).toBeVisible();
    await expect(p1Card.locator('.page-busy-tip')).toContainText('本页正在处理中，完成后即可继续修订（其他空闲页可同时操作）。');
    await expect(page.locator('.studio-pane #activeJobBanner .job-config-pill').first()).toHaveText(frozenCfg);

    // Switch reasoning effort while p1 is running -> running-job notice & p1 frozen pill unchanged
    const nextEff = origSettings.reasoning_effort === 'xhigh' ? 'medium' : 'xhigh';
    await Promise.all([
      page.waitForResponse((r) => r.url().endsWith('/api/settings') && r.request().method() === 'PUT' && r.ok()),
      page.locator('#composerEffortSelect').selectOption(nextEff),
    ]);
    await expect(page.locator('#notice')).toContainText('当前运行中的任务沿用原配置，新任务起生效');
    await expect(p1CfgPill).toHaveText(frozenCfg);

    // Start app1 redraw concurrently, then cancel ONLY p1 via card-level 停止本页 button
    await app1Card.getByRole('button', { name: '重画此页', exact: true }).click();
    await p1Live.locator('button[data-cancel-page-job]').click();

    await expect(app1Card.getByRole('button', { name: '版本 2', exact: true })).toBeVisible({ timeout: 20000 });
    const finalDetail = await waitWorkIdle((d) => (d.pages.find((p) => p.page_key === 'app1')?.candidates.length || 0) === 2);
    expect(finalDetail.pages.find((p) => p.page_key === 'p1').candidates).toHaveLength(1);
    await expect(p1Live).toHaveCount(0);
    await expect(page.locator('#activeJobBanner')).toBeHidden();
    expect(errors).toEqual([]);
  } finally {
    await page.request.delete(`${session.base}/api/works/${encodeURIComponent(workId)}`, { headers });
    await page.request.post(`${session.base}/api/trash/empty`, { headers, data: { kind: 'work', id: workId } });
    const cur = await apiGet(page.request, '/api/settings');
    await page.request.put(`${session.base}/api/settings`, {
      headers,
      data: { revision: cur.revision, model: origSettings.model, reasoning_effort: origSettings.reasoning_effort },
    });
  }
});

test('desktop batch draw releases finished/failed pages immediately, shrinks banner remaining count, and keeps partial-failure error box after completion', async ({ page }) => {
  test.skip(!writable, 'Only mutate isolated fixture library');
  const createdRes = await page.request.post(`${session.base}/api/works`, { headers, data: { title: '批绘单页先完与部分失败回归', project_id: null } });
  expect(createdRes.ok()).toBeTruthy();
  const workId = (await createdRes.json()).id;

  try {
    const spec = {
      title: '批绘单页先完与部分失败回归',
      subtitle: '单页先完即消红条与 0 次出图报错',
      footer: '知识漫画工坊',
      core_question: '批绘中先完页如何立即解锁且保留失败页报错？',
      art_direction: '暖白纸面手绘线稿',
      characters: [{ name: '馆长', appearance: '蓝色围巾的图书管理员' }],
      pages: [
        {
          page_key: 'p1', role: 'main', subtitle: '', page_label: '', purpose: '批绘单页先完测试：p1 立刻完成',
          panels: [{ scene: '馆长展示索引目录柜', shot_focus: '中景', dialogue: [{ speaker: '馆长', text: '目录卡片帮你快速定位书架' }], interface_label: '索引目录柜', screen_text: "SELECT shelf FROM catalog WHERE key = 'B-12'", diagram: { rows: [{ items: ['目录卡片', '书架位置'] }] } }],
        },
        {
          page_key: 'p2', role: 'main', subtitle: '', page_label: '', purpose: '批绘单页先完测试：p2 模拟 0 次画图失败',
          panels: [{ scene: '馆长讲解目录检索细节', shot_focus: '近景', dialogue: [{ speaker: '馆长', text: '第 2 页测试未出图报错' }], interface_label: '检索提示', screen_text: 'INDEX', diagram: {} }],
        },
        {
          page_key: 'app1', role: 'appendix', subtitle: '一页总结', page_label: '总结附页', purpose: '批绘单页先完测试：app1 慢速绘制',
          panels: [{ scene: '馆长在白板前总结两步查书流程', shot_focus: '全景', dialogue: [{ speaker: '馆长', text: '先查索引再取书' }], interface_label: '要点回顾', screen_text: 'O(log N)', diagram: {} }],
        },
      ],
    };
    expect((await page.request.put(`${session.base}/api/works/${encodeURIComponent(workId)}/storyboard`, { headers, data: { spec } })).ok()).toBeTruthy();

    const errors = await openWorkbench(page);
    await page.locator(`#libraryNav button[data-work-id="${workId}"]`).click();
    await expect(page.locator('#workTitle')).toHaveText('批绘单页先完与部分失败回归');
    await page.getByRole('tab', { name: '分镜与文案' }).click();
    await page.locator('#paneStoryboard').getByRole('button', { name: '绘制选中页（3）' }).click();

    await expect(page.getByRole('tab', { name: '画稿与审阅' })).toHaveAttribute('aria-selected', 'true');
    const p1Card = page.locator('#paneGallery article[data-page-key="p1"]');
    const p2Card = page.locator('#paneGallery article[data-page-key="p2"]');
    const app1Card = page.locator('#paneGallery article[data-page-key="app1"]');
    const banner = page.locator('.studio-pane #activeJobBanner');

    // Mid-batch (while app1 is still slow-drawing): p1 & p2 release immediately, banner shrinks to 剩余 1/3 页（app1…）
    await expect(app1Card.locator('.page-live-bar')).toBeVisible({ timeout: 10000 });
    await expect(banner).toContainText('剩余 1/3 页（app1', { timeout: 10000 });
    await expect(p1Card.locator('.page-live-bar')).toHaveCount(0);
    await expect(p1Card.getByRole('button', { name: '重画此页', exact: true })).toBeEnabled();
    await expect(p2Card.locator('.page-live-bar')).toHaveCount(0);
    await expect(p2Card.getByRole('button', { name: '重画此页', exact: true })).toBeEnabled();
    await expect(p2Card.locator('.page-error-box')).toBeVisible();
    await expect(p2Card.locator('.page-error-box')).toContainText('未调用绘图工具');
    await expect(p2Card.locator('.alert-banner')).toHaveCount(0);

    // After batch finishes (status='completed' with page_errors): all live bars gone, p1/app1 images ready, p2 error box preserved
    await expect(banner).toBeHidden({ timeout: 20000 });
    await expect(page.locator('#paneGallery .page-live-bar')).toHaveCount(0);
    await expect(p1Card.locator('img.gallery-img')).toHaveCount(1);
    await expect(app1Card.locator('img.gallery-img')).toHaveCount(1);
    await expect.poll(() => page.locator('#paneGallery img.gallery-img').evaluateAll((arr) => arr.length === 2 && arr.every((i) => i.complete && i.naturalWidth > 0 && i.src.startsWith('blob:')))).toBeTruthy();
    await expect(p2Card.locator('.page-error-box')).toBeVisible();
    await expect(p2Card.locator('.page-error-box')).toContainText('未调用绘图工具');
    await expect(p2Card.locator('.alert-banner')).toHaveCount(0);
    expect(errors).toEqual([]);
  } finally {
    await page.request.delete(`${session.base}/api/works/${encodeURIComponent(workId)}`, { headers });
    await page.request.post(`${session.base}/api/trash/empty`, { headers, data: { kind: 'work', id: workId } });
  }
});

test('desktop adopt-all with diff confirmation, storyboard rewrite live progress, and publication bidirectional discuss + angle pairing', async ({ page }) => {
  test.skip(!writable, 'Only mutate isolated fixture library');
  const createdRes = await page.request.post(`${session.base}/api/works`, { headers, data: { title: '一键采用与发布进度回归', project_id: null } });
  expect(createdRes.ok()).toBeTruthy();
  const workId = (await createdRes.json()).id;

  const waitWorkIdle = async (predicate) => {
    let detail = null;
    await expect.poll(async () => {
      detail = await apiGet(page.request, `/api/works/${encodeURIComponent(workId)}`);
      return !detail.active_job && predicate(detail);
    }, { timeout: 20000 }).toBeTruthy();
    return detail;
  };

  try {
    const spec = {
      title: '一键采用与发布进度回归',
      subtitle: '从索引卡片到数据库',
      footer: '知识漫画工坊',
      core_question: '为什么索引能让查找变快？',
      art_direction: '暖白纸面手绘线稿',
      characters: [{ name: '馆长', appearance: '蓝色围巾的图书管理员' }],
      pages: [
        {
          page_key: 'p1', role: 'main', subtitle: '', page_label: '', purpose: '目录卡片对比',
          panels: [{ scene: '馆长展示索引目录柜', shot_focus: '中景', dialogue: [{ speaker: '馆长', text: '一键采用差异确认测试专用对白' }], interface_label: '索引目录柜', screen_text: "SELECT shelf FROM catalog WHERE key = 'B-12'", diagram: { rows: [{ items: ['目录卡片', '书架位置'] }] } }],
        },
        {
          page_key: 'app1', role: 'appendix', subtitle: '一页总结', page_label: '总结附页', purpose: '回顾索引核心要点',
          panels: [{ scene: '馆长在白板前总结两步查书流程', shot_focus: '全景', dialogue: [{ speaker: '馆长', text: '先查索引再取书' }], interface_label: '要点回顾', screen_text: 'O(log N)', diagram: {} }],
        },
      ],
    };
    expect((await page.request.put(`${session.base}/api/works/${encodeURIComponent(workId)}/storyboard`, { headers, data: { spec } })).ok()).toBeTruthy();
    expect((await page.request.post(`${session.base}/api/works/${encodeURIComponent(workId)}/draw`, { headers, data: { request_id: `adopt-all-init-${workId}` } })).ok()).toBeTruthy();
    await waitWorkIdle((d) => d.pages.length === 2 && d.pages.every((p) => p.candidates.length === 1));

    const errors = await openWorkbench(page);
    await page.locator(`#libraryNav button[data-work-id="${workId}"]`).click();
    await expect(page.locator('#workTitle')).toHaveText('一键采用与发布进度回归');

    // 1. Gallery top adopt-all bar: diff page triggers confirmation listing reason -> confirm adopts all & disables button
    await page.getByRole('tab', { name: '画稿与审阅' }).click();
    const galleryBar = page.locator('#paneGallery [data-gallery-bar="1"]');
    await expect(galleryBar).toBeVisible();
    await expect(galleryBar).toContainText('已采用 0 / 2 页');
    const adoptAllBtn = galleryBar.locator('[data-adopt-all-btn="1"]');
    await expect(adoptAllBtn).toHaveText('一键采用全部（2）');
    await adoptAllBtn.click();

    await expect(page.locator('#confirmDialog')).toBeVisible();
    await expect(page.locator('#confirmMessage')).toContainText('文字核验有差异');
    await page.locator('#confirmOkBtn').click();

    await expect(galleryBar).toContainText('已采用 2 / 2 页', { timeout: 10000 });
    await expect(adoptAllBtn).toHaveText('已全部采用');
    await expect(adoptAllBtn).toBeDisabled();

    // 2. Storyboard single-page rewrite: expand p1 drawer -> persistent outside [data-rewrite-live="p1"] & 改写中…
    await page.getByRole('tab', { name: '分镜与文案' }).click();
    const p1SbCard = page.locator('#paneStoryboard article[data-page-key="p1"]');
    const p1SbDrawer = p1SbCard.locator('[data-panels-drawer="p1"]');
    await expect(p1SbDrawer).not.toHaveAttribute('open', '');
    await p1SbDrawer.locator('> summary').click();
    await expect(p1SbDrawer).toHaveAttribute('open', '');
    await p1SbCard.getByLabel('重写 p1 要求').fill('慢速单页改写测试：强化目录对比');
    await p1SbCard.getByRole('button', { name: '重写本页', exact: true }).click();

    const rewriteLive = p1SbCard.locator('> [data-rewrite-live="p1"]');
    await expect(rewriteLive).toBeVisible({ timeout: 5000 });
    await expect(rewriteLive).toContainText('正在重构本页镜头与对白…');
    await expect(p1SbCard.getByRole('button', { name: '改写中…', exact: true })).toBeDisabled();

    await expect(rewriteLive).toHaveCount(0, { timeout: 15000 });
    await expect(page.locator('#notice')).toContainText('已按要求强化目录对比场景');

    // 3. Publication bidirectional co-creation, dual-pane live progress, refine handoff, manual rewrite & angle pairing
    await page.getByRole('tab', { name: '发布文案' }).click();
    const panePub = page.locator('#panePublication');
    await expect(panePub).toContainText('想写出更贴近你想法的文案？建议先在左侧聊定发布方向');
    await panePub.getByRole('button', { name: '去讨论区聊方向', exact: true }).click();

    const pubHint = page.locator('#composerPubHint');
    const composer = page.locator('#composerInput');
    await expect(pubHint).toBeVisible();
    await expect(pubHint).toContainText('正在讨论发布方向');
    await expect(composer).toHaveValue('');
    await expect(composer).toBeFocused();
    await expect(page.locator('#generatePublicationBtn')).toBeVisible();
    await expect(page.locator('#generatePublicationBtn')).toBeEnabled();

    await composer.fill('慢速文案进度测试：保留作者真实判断，把索引反差讲透');
    await page.locator('#generatePublicationBtn').click();

    // Immediately clears composer, appends optimistic user bubble, and shows live progress on BOTH left & right panes
    await expect(composer).toHaveValue('');
    const messages = page.locator('#messages');
    await expect(messages).toContainText('慢速文案进度测试：保留作者真实判断，把索引反差讲透');
    const chatActivity = page.locator('#chatActivityBar');
    const pubLive = panePub.locator('[data-pub-live="1"]');
    await expect(chatActivity).toBeVisible({ timeout: 5000 });
    await expect(pubLive).toBeVisible({ timeout: 5000 });
    await expect(chatActivity).toContainText('正在提炼作者观点与发布切入角度…');
    await expect(pubLive).toContainText('正在提炼作者观点与发布切入角度…');
    await expect(panePub.getByRole('button', { name: '生成中…', exact: true })).toBeDisabled();

    await expect(pubLive).toHaveCount(0, { timeout: 15000 });
    await expect(chatActivity).toBeHidden({ timeout: 15000 });
    await expect(messages).toContainText('已为你整理本轮发布文案候选');
    await expect(messages).toContainText('合成标题 1');

    const titleSection = panePub.locator('section[data-pub-part="titles"]');
    const bodySection = panePub.locator('section[data-pub-part="bodies"]');
    await expect(titleSection).toContainText('角度 1');
    await expect(bodySection).toContainText('角度 1');

    // Pair selection selects matching title & body together
    await titleSection.getByRole('button', { name: '选用同角度成套', exact: true }).first().click();
    await expect(panePub.locator('.pub-preview')).toContainText('合成标题 1');
    await expect(panePub.locator('.pub-preview')).toContainText('第 1 版合成发布正文');

    // Click 发到讨论区打磨 on title #1 -> mounts refine hint -> send directly -> user bubble tag + editor reply
    await titleSection.getByRole('button', { name: '发到讨论区打磨', exact: true }).first().click();
    await expect(pubHint).toBeVisible();
    await expect(pubHint).toContainText('正在打磨 标题 #1：「合成标题 1」');
    await expect(composer).toHaveValue('');
    await expect(page.locator('#sendDiscussBtn')).toBeEnabled();
    await page.locator('#sendDiscussBtn').click();

    await expect(messages.locator('.msg-attachment').last()).toContainText('打磨 标题 #1：「合成标题 1」');
    await expect(messages).toContainText('从陌生读者刷到信息流的第一视角看');
    await expect(pubHint).toBeHidden();

    // Click 手动改写 on title #1 -> fills manual input and focuses it
    await titleSection.getByRole('button', { name: '手动改写', exact: true }).first().click();
    const titleManualInput = titleSection.locator('[data-manual-input="titles"]');
    await expect(titleManualInput).toHaveValue('合成标题 1');
    await expect(titleManualInput).toBeFocused();
    expect(errors).toEqual([]);
  } finally {
    await page.request.delete(`${session.base}/api/works/${encodeURIComponent(workId)}`, { headers });
    await page.request.post(`${session.base}/api/trash/empty`, { headers, data: { kind: 'work', id: workId } });
  }
});

test('desktop and mobile storyboard layered collapse, toggle-all, main-page field simplification, state memory, and zero narrow overflow', async ({ page }) => {
  test.skip(!writable, 'Only mutate isolated fixture library');
  const createdRes = await page.request.post(`${session.base}/api/works`, { headers, data: { title: '分镜分层展开回归', project_id: null } });
  expect(createdRes.ok()).toBeTruthy();
  const workId = (await createdRes.json()).id;

  try {
    const spec = {
      title: '分镜分层展开回归',
      subtitle: '主线先清晰，分格按需展开',
      footer: '知识漫画工坊',
      core_question: '多页分镜如何兼顾全局节奏与逐格精修？',
      art_direction: '暖白纸面手绘线稿，柔和低饱和暖色点缀',
      title_display: 'first_page',
      subtitle_display: 'page_override',
      characters: [{ name: '馆长', appearance: '蓝色围巾的图书管理员' }],
      pages: [
        {
          page_key: 'p1', role: 'main', subtitle: '先看全局', page_label: '', purpose: '引入问题与场景',
          panels: [
            { scene: '馆长展示索引目录柜', shot_focus: '中景', dialogue: [{ speaker: '馆长', text: '先查索引再取书' }], interface_label: '索引柜', screen_text: 'SELECT * FROM catalog', diagram: {} },
            { scene: '读者点头理解', shot_focus: '近景', dialogue: [{ speaker: '读者', text: '原来如此！' }], interface_label: '', screen_text: '', diagram: {} },
          ],
        },
        {
          page_key: 'p2', role: 'main', subtitle: '深入机制', page_label: '', purpose: '解释二分查找原理',
          panels: [
            { scene: '抽屉按字母排布', shot_focus: '俯视', dialogue: [{ speaker: '馆长', text: '每次排除一半' }], interface_label: '目录抽屉', screen_text: 'O(log N)', diagram: {} },
          ],
        },
        {
          page_key: 'app1', role: 'appendix', subtitle: '一页总结', page_label: '速查附页', purpose: '一页回顾核心口诀',
          panels: [
            { scene: '白板总结卡片', shot_focus: '全景', dialogue: [{ speaker: '馆长', text: '索引省去逐页翻找' }], interface_label: '要点回顾', screen_text: '', diagram: {} },
          ],
        },
      ],
    };
    expect((await page.request.put(`${session.base}/api/works/${encodeURIComponent(workId)}/storyboard`, { headers, data: { spec } })).ok()).toBeTruthy();

    const errors = await openWorkbench(page);
    await page.locator(`#libraryNav button[data-work-id="${workId}"]`).click();
    await expect(page.locator('#workTitle')).toHaveText('分镜分层展开回归');
    await page.getByRole('tab', { name: '分镜与文案' }).click();

    const sbPane = page.locator('#paneStoryboard');
    const hdrDrawer = sbPane.locator('[data-header-settings="1"]');
    const p1Card = sbPane.locator('article[data-page-key="p1"]');
    const p2Card = sbPane.locator('article[data-page-key="p2"]');
    const app1Card = sbPane.locator('article[data-page-key="app1"]');
    const p1Drawer = p1Card.locator('[data-panels-drawer="p1"]');
    const p2Drawer = p2Card.locator('[data-panels-drawer="p2"]');
    const app1Drawer = app1Card.locator('[data-panels-drawer="app1"]');
    const toggleAllBtn = sbPane.locator('[data-toggle-panels-all="1"]');

    // 1. Default collapsed: header settings & all page panel drawers; summaries & panel-count pills accurate
    await expect(hdrDrawer).not.toHaveAttribute('open', '');
    await expect(hdrDrawer.locator('> summary')).toContainText('主标题：仅第 1 页 · 副标题：每页本页 · 页脚：知识漫画工坊');
    await expect(p1Drawer).not.toHaveAttribute('open', '');
    await expect(p2Drawer).not.toHaveAttribute('open', '');
    await expect(app1Drawer).not.toHaveAttribute('open', '');
    await expect(toggleAllBtn).toHaveText('展开全部分格');
    await expect(p1Card).toContainText('2 格');
    await expect(p1Drawer.locator('> summary')).toContainText('共 2 格 · 2 句对白 · 含屏幕字');
    await expect(app1Drawer.locator('> summary')).toContainText('共 1 格 · 1 句对白');

    // 2. Main pages hide 页码标签; appendix shows 页码标签
    await expect(p1Card).not.toContainText('页码标签');
    await expect(p2Card).not.toContainText('页码标签');
    await expect(app1Card).toContainText('页码标签（附页可选）');

    // 3. Expand single page p1, edit & save -> preserves p1 open while p2/app1 remain collapsed
    await p1Drawer.locator('> summary').click();
    await expect(p1Drawer).toHaveAttribute('open', '');
    await expect(toggleAllBtn).toHaveText('展开全部分格');
    await p1Card.getByLabel('第1格对白1').fill('先查索引卡片再取书');
    await sbPane.getByRole('button', { name: '保存分镜' }).click();
    await expect(page.locator('#notice')).toContainText('分镜已保存');
    await expect(p1Drawer).toHaveAttribute('open', '');
    await expect(p2Drawer).not.toHaveAttribute('open', '');
    await expect(app1Drawer).not.toHaveAttribute('open', '');

    // 4. Top toggle-all button expands all & collapses all
    await toggleAllBtn.click();
    await expect(toggleAllBtn).toHaveText('收起全部分格');
    await expect(p1Drawer).toHaveAttribute('open', '');
    await expect(p2Drawer).toHaveAttribute('open', '');
    await expect(app1Drawer).toHaveAttribute('open', '');

    await toggleAllBtn.click();
    await expect(toggleAllBtn).toHaveText('展开全部分格');
    await expect(p1Drawer).not.toHaveAttribute('open', '');
    await expect(p2Drawer).not.toHaveAttribute('open', '');
    await expect(app1Drawer).not.toHaveAttribute('open', '');

    // 5. Expand p1 then switch to another work and back -> resets all drawers to collapsed
    await p1Drawer.locator('> summary').click();
    await expect(p1Drawer).toHaveAttribute('open', '');
    await selectFixtureWork(page);
    await expect(sbPane.locator('[data-panels-drawer="p1"]')).not.toHaveAttribute('open', '');
    await page.locator(`#libraryNav button[data-work-id="${workId}"]`).click();
    await expect(page.locator('#workTitle')).toHaveText('分镜分层展开回归');
    await expect(p1Drawer).not.toHaveAttribute('open', '');
    await expect(hdrDrawer).not.toHaveAttribute('open', '');

    const checkOverflow = async () => {
      const dims = await page.evaluate(() => ({ sw: document.documentElement.scrollWidth, cw: document.documentElement.clientWidth }));
      expect(dims.sw).toBeLessThanOrEqual(dims.cw);
    };

    // 6. Medium desktop 1120x800 viewport: zero horizontal overflow on storyboard page (cards & .sb-page-meta)
    await page.setViewportSize({ width: 1120, height: 800 });
    await checkOverflow();
    const mediumCardFit = await p1Card.evaluate((el) => el.scrollWidth <= el.clientWidth + 1);
    expect(mediumCardFit).toBeTruthy();

    // 7. Narrow 390x844 viewport on storyboard page: zero horizontal overflow both collapsed and expanded
    await page.setViewportSize({ width: 390, height: 844 });
    await page.locator('#paneStudio').click();
    await page.getByRole('tab', { name: '分镜与文案' }).click();
    await checkOverflow();
    await hdrDrawer.locator('> summary').click();
    await p1Drawer.locator('> summary').click();
    await expect(hdrDrawer).toHaveAttribute('open', '');
    await expect(p1Drawer).toHaveAttribute('open', '');
    await checkOverflow();
    expect(errors).toEqual([]);
  } finally {
    await page.request.delete(`${session.base}/api/works/${encodeURIComponent(workId)}`, { headers });
    await page.request.post(`${session.base}/api/trash/empty`, { headers, data: { kind: 'work', id: workId } });
  }
});

test('desktop chat streaming sticky auto-follow yields on wheel up, resumes on scroll to bottom, and resets on send', async ({ page }) => {
  test.skip(!writable, 'Only mutate isolated fixture library');
  const createdRes = await page.request.post(`${session.base}/api/works`, { headers, data: { title: '流式滚动跟随回归', project_id: null } });
  expect(createdRes.ok()).toBeTruthy();
  const workId = (await createdRes.json()).id;

  try {
    const errors = await openWorkbench(page);
    await page.locator(`#libraryNav button[data-work-id="${workId}"]`).click();
    await expect(page.locator('#workTitle')).toHaveText('流式滚动跟随回归');

    const messages = page.locator('#messages');
    const composer = page.locator('#composerInput');
    const sendBtn = page.locator('#sendDiscussBtn');
    const streaming = messages.locator('.message.assistant.streaming');

    const metrics = () => messages.evaluate((el) => ({
      scrollTop: el.scrollTop,
      scrollHeight: el.scrollHeight,
      clientHeight: el.clientHeight,
      gap: Math.max(0, el.scrollHeight - el.clientHeight - el.scrollTop),
    }));
    const hoverMessages = async () => {
      const box = await messages.boundingBox();
      expect(box).toBeTruthy();
      await page.mouse.move(box.x + box.width / 2, box.y + box.height / 2);
    };

    // 1. Trigger long streaming reply -> verify initial auto-follow stays pinned to bottom
    await composer.fill('长回复流式滚动测试：上滑脱离');
    await sendBtn.click();
    await expect(streaming).toBeVisible({ timeout: 5000 });
    await expect.poll(async () => {
      const m = await metrics();
      return m.scrollHeight - m.clientHeight;
    }, { timeout: 5000 }).toBeGreaterThan(180);

    const initialBottom = await metrics();
    expect(initialBottom.gap).toBeLessThanOrEqual(40);
    await expect(streaming).toBeVisible();

    // 2. Wheel up mid-stream -> stays at reading position across subsequent chunks and final refresh
    await hoverMessages();
    await page.mouse.wheel(0, -320);
    await expect.poll(async () => (await metrics()).gap, { timeout: 3000 }).toBeGreaterThan(120);
    const detached = await metrics();

    await expect.poll(async () => (await metrics()).scrollHeight, { timeout: 5000 }).toBeGreaterThan(detached.scrollHeight + 200);
    const midStream = await metrics();
    expect(Math.abs(midStream.scrollTop - detached.scrollTop)).toBeLessThanOrEqual(40);
    expect(midStream.gap).toBeGreaterThan(250);

    await expect(streaming).toHaveCount(0, { timeout: 10000 });
    await expect(messages).toContainText('第 26 段机制拆解');
    await page.waitForTimeout(250);
    const afterDone = await metrics();
    expect(Math.abs(afterDone.scrollTop - detached.scrollTop)).toBeLessThanOrEqual(40);
    expect(afterDone.gap).toBeGreaterThan(300);

    // 3. Trigger second long stream -> detach mid-stream, then wheel back to bottom to resume auto-follow
    await composer.fill('长回复流式滚动测试：恢复跟随');
    await sendBtn.click();
    await expect(streaming).toBeVisible({ timeout: 5000 });
    await expect(streaming).toContainText('第 4 段机制拆解', { timeout: 5000 });

    await hoverMessages();
    await page.mouse.wheel(0, -420);
    await expect.poll(async () => (await metrics()).gap, { timeout: 3000 }).toBeGreaterThan(180);
    const detached2 = await metrics();
    await expect.poll(async () => (await metrics()).scrollHeight, { timeout: 5000 }).toBeGreaterThan(detached2.scrollHeight + 120);
    expect(Math.abs((await metrics()).scrollTop - detached2.scrollTop)).toBeLessThanOrEqual(40);

    await page.mouse.wheel(0, 5000);
    await expect.poll(async () => (await metrics()).gap, { timeout: 3000 }).toBeLessThanOrEqual(32);
    await expect(streaming).toHaveCount(0, { timeout: 10000 });
    await expect(messages.locator('.message.assistant').last()).toContainText('第 26 段机制拆解');
    await page.waitForTimeout(250);
    const afterResume = await metrics();
    expect(afterResume.gap).toBeLessThanOrEqual(40);

    // 4. While scrolled up, sending a new message immediately scrolls back to bottom and follows reply
    await hoverMessages();
    await page.mouse.wheel(0, -1200);
    await expect.poll(async () => (await metrics()).gap, { timeout: 3000 }).toBeGreaterThan(300);

    await composer.fill('收尾确认：普通短回复');
    await sendBtn.click();
    await expect(messages.locator('.message.assistant').last()).toContainText('图书馆目录柜', { timeout: 10000 });
    await page.waitForTimeout(250);
    const afterSend = await metrics();
    expect(afterSend.gap).toBeLessThanOrEqual(24);
    expect(errors).toEqual([]);
  } finally {
    await page.request.delete(`${session.base}/api/works/${encodeURIComponent(workId)}`, { headers });
    await page.request.post(`${session.base}/api/trash/empty`, { headers, data: { kind: 'work', id: workId } });
  }
});

test('desktop and narrow 390x844 assistant bubble styling and rich markdown (nested lists, table, del, tilde fence)', async ({ page }) => {
  test.skip(!writable, 'Only mutate isolated fixture library');
  const createdRes = await page.request.post(`${session.base}/api/works`, { headers, data: { title: '气泡与富文本回归', project_id: null } });
  expect(createdRes.ok()).toBeTruthy();
  const workId = (await createdRes.json()).id;

  try {
    const errors = await openWorkbench(page);
    await page.locator(`#libraryNav button[data-work-id="${workId}"]`).click();
    await expect(page.locator('#workTitle')).toHaveText('气泡与富文本回归');

    const messages = page.locator('#messages');
    const composer = page.locator('#composerInput');
    await composer.fill('富文本表格与气泡测试');
    await page.locator('#sendDiscussBtn').click();

    // Capture streaming bubble geometry before stream settles to verify zero horizontal jitter
    const streamingBody = messages.locator('.message.assistant.streaming .body.md-body');
    await expect(streamingBody).toBeVisible({ timeout: 5000 });
    const streamStyle = await streamingBody.evaluate((el) => {
      const cs = getComputedStyle(el);
      return { paddingLeft: cs.paddingLeft, borderLeftWidth: cs.borderLeftWidth, x: Math.round(el.getBoundingClientRect().x) };
    });

    await expect(messages.locator('.message.assistant.streaming')).toHaveCount(0, { timeout: 10000 });
    const assistantBody = messages.locator('.message.assistant .body.md-body').last();
    const userBody = messages.locator('.message.user .body').last();
    await expect(assistantBody).toContainText('SELECT shelf, drawer');

    // 1. Desktop bubble symmetry, visible surface/border/radius, and zero streaming shift
    const desktopStyles = await page.evaluate(() => {
      const paneBg = getComputedStyle(document.querySelector('.chat-pane')).backgroundColor;
      const aEl = [...document.querySelectorAll('#messages .message.assistant .body.md-body')].at(-1);
      const uEl = [...document.querySelectorAll('#messages .message.user .body')].at(-1);
      const acs = getComputedStyle(aEl);
      const ucs = getComputedStyle(uEl);
      const aRect = aEl.getBoundingClientRect();
      const uRect = uEl.getBoundingClientRect();
      return {
        paneBg,
        aBg: acs.backgroundColor,
        aBorderW: acs.borderTopWidth,
        aBorderStyle: acs.borderTopStyle,
        aPaddingLeft: acs.paddingLeft,
        aBorderLeftW: acs.borderLeftWidth,
        aRadius: [acs.borderTopLeftRadius, acs.borderTopRightRadius, acs.borderBottomRightRadius, acs.borderBottomLeftRadius],
        uRadius: [ucs.borderTopLeftRadius, ucs.borderTopRightRadius, ucs.borderBottomRightRadius, ucs.borderBottomLeftRadius],
        aX: Math.round(aRect.x),
        uX: Math.round(uRect.x),
        aRight: Math.round(aRect.right),
        uRight: Math.round(uRect.right),
        sw: document.documentElement.scrollWidth,
        cw: document.documentElement.clientWidth,
      };
    });
    expect(desktopStyles.aBg).not.toBe('rgba(0, 0, 0, 0)');
    expect(desktopStyles.aBg).not.toBe(desktopStyles.paneBg);
    expect(desktopStyles.aBorderW).toBe('1px');
    expect(desktopStyles.aBorderStyle).toBe('solid');
    expect(desktopStyles.aRadius).toEqual(['13px', '13px', '13px', '3px']);
    expect(desktopStyles.uRadius).toEqual(['13px', '13px', '3px', '13px']);
    expect(desktopStyles.aX).toBeLessThan(desktopStyles.uX);
    expect(desktopStyles.aPaddingLeft).toBe(streamStyle.paddingLeft);
    expect(desktopStyles.aBorderLeftW).toBe(streamStyle.borderLeftWidth);
    expect(desktopStyles.aX).toBe(streamStyle.x);
    expect(desktopStyles.sw).toBeLessThanOrEqual(desktopStyles.cw);

    // 2. Rich Markdown structure: nested ol/ul, table with alignments, h5, del, tilde fence, zero inline style
    await expect(assistantBody.locator('h5')).toHaveText('逐页结构与对比');
    await expect(assistantBody.locator('ol')).toHaveCount(1);
    await expect(assistantBody.locator('ol > li')).toHaveCount(2);
    await expect(assistantBody.locator('ol > li > ul')).toHaveCount(2);
    await expect(assistantBody.locator('ol > li > ul > li')).toHaveCount(3);
    await expect(assistantBody.locator('del')).toHaveText('逐排翻找太慢');
    await expect(assistantBody.locator('.md-table-wrap table thead th')).toHaveCount(4);
    await expect(assistantBody.locator('.md-table-wrap table tbody tr')).toHaveCount(2);
    await expect(assistantBody.locator('.md-table-wrap table tbody td')).toHaveCount(8);
    await expect(assistantBody.locator('.md-table-wrap th[data-align="center"]')).toHaveCount(2);
    await expect(assistantBody.locator('.md-table-wrap th[data-align="right"]')).toHaveCount(1);
    await expect(assistantBody.locator('.md-table-wrap td[data-align="center"]')).toHaveCount(4);
    await expect(assistantBody.locator('.md-table-wrap td[data-align="right"]')).toHaveCount(2);
    await expect(assistantBody.locator('.md-table-wrap strong')).toHaveText('目录索引');
    await expect(assistantBody.locator('pre code')).toContainText("SELECT shelf, drawer FROM catalog WHERE key = 'B-12';");
    await expect(assistantBody.locator('[style]')).toHaveCount(0);

    // 3. Narrow 390x844 viewport: bubble remains styled & symmetric, table stays contained, zero page overflow
    await page.setViewportSize({ width: 390, height: 844 });
    const narrowCheck = await page.evaluate(() => {
      const aEl = [...document.querySelectorAll('#messages .message.assistant .body.md-body')].at(-1);
      const uEl = [...document.querySelectorAll('#messages .message.user .body')].at(-1);
      const wrap = aEl.querySelector('.md-table-wrap');
      const acs = getComputedStyle(aEl);
      const aRect = aEl.getBoundingClientRect();
      const uRect = uEl.getBoundingClientRect();
      const wRect = wrap.getBoundingClientRect();
      return {
        aBg: acs.backgroundColor,
        aBorderW: acs.borderTopWidth,
        aRadius: [acs.borderTopLeftRadius, acs.borderTopRightRadius, acs.borderBottomRightRadius, acs.borderBottomLeftRadius],
        aLeft: aRect.left,
        aRight: aRect.right,
        uLeft: uRect.left,
        wRight: wRect.right,
        sw: document.documentElement.scrollWidth,
        cw: document.documentElement.clientWidth,
      };
    });
    expect(narrowCheck.aBg).toBe(desktopStyles.aBg);
    expect(narrowCheck.aBorderW).toBe('1px');
    expect(narrowCheck.aRadius).toEqual(['13px', '13px', '13px', '3px']);
    expect(narrowCheck.aLeft).toBeLessThan(narrowCheck.uLeft);
    expect(narrowCheck.wRight).toBeLessThanOrEqual(narrowCheck.aRight + 1);
    expect(narrowCheck.sw).toBeLessThanOrEqual(narrowCheck.cw);
    expect(errors).toEqual([]);
  } finally {
    await page.request.delete(`${session.base}/api/works/${encodeURIComponent(workId)}`, { headers });
    await page.request.post(`${session.base}/api/trash/empty`, { headers, data: { kind: 'work', id: workId } });
  }
});

test('desktop & narrow chat supports sending images via picker and paste, lightbox preview, persistence across reload, and zero ref pollution', async ({ page }) => {
  test.skip(!writable, 'Only mutate isolated fixture library');
  const createdRes = await page.request.post(`${session.base}/api/works`, { headers, data: { title: '讨论区发图回归', project_id: null } });
  expect(createdRes.ok()).toBeTruthy();
  const workId = (await createdRes.json()).id;
  const pngB64 = 'iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAIAAACQd1PeAAAADElEQVR4nGP4z8AAAAMBAQDJ/pLvAAAAAElFTkSuQmCC';
  const pngBuf = Buffer.from(pngB64, 'base64');

  try {
    const errors = await openWorkbench(page);
    await page.locator(`#libraryNav button[data-work-id="${workId}"]`).click();
    await expect(page.locator('#workTitle')).toHaveText('讨论区发图回归');
    await expect(page.locator('#sendDiscussBtn')).toBeDisabled();
    await expect(page.locator('#composerImages')).toBeHidden();

    // 1. Pick 2 images via #chatImageFile -> preview shows 2 thumbs, open lightbox on first, then remove one
    await page.locator('#chatImageFile').setInputFiles([
      { name: 'sketch-a.png', mimeType: 'image/png', buffer: pngBuf },
      { name: 'sketch-b.png', mimeType: 'image/png', buffer: pngBuf },
    ]);
    await expect(page.locator('#composerImages')).toBeVisible();
    await expect(page.locator('#composerImages .composer-img-item')).toHaveCount(2);
    await expect(page.locator('#sendDiscussBtn')).toBeEnabled();

    await page.locator('#composerImages .composer-img-thumb').first().click();
    await expect(page.locator('#lightboxDialog')).toBeVisible();
    await expect.poll(() => page.locator('#lightboxImg').evaluate((i) => i.complete && i.naturalWidth > 0)).toBeTruthy();
    await page.locator('#lightboxCloseBtn').click();
    await expect(page.locator('#lightboxDialog')).toBeHidden();

    await page.locator('#composerImages .composer-img-rm').first().click();
    await expect(page.locator('#composerImages .composer-img-item')).toHaveCount(1);

    // 2. Paste a screenshot image into #composerInput -> preview increases to 2
    await page.locator('#composerInput').focus();
    await page.evaluate((b64) => {
      const bin = atob(b64);
      const bytes = new Uint8Array(bin.length);
      for (let i = 0; i < bin.length; i += 1) bytes[i] = bin.charCodeAt(i);
      const file = new File([bytes], 'pasted-shot.png', { type: 'image/png' });
      const dt = new DataTransfer();
      dt.items.add(file);
      const ev = new ClipboardEvent('paste', { clipboardData: dt, bubbles: true, cancelable: true });
      document.getElementById('composerInput').dispatchEvent(ev);
    }, pngB64);
    await expect(page.locator('#composerImages .composer-img-item')).toHaveCount(2);

    // 3. Send image-only (blank text) -> default prompt, user bubble renders 2 thumbs, assistant confirms seeing 2 images
    await expect(page.locator('#composerInput')).toHaveValue('');
    await page.locator('#sendDiscussBtn').click();
    await expect(page.locator('#composerImages')).toBeHidden();

    const userMsg = page.locator('#messages .message.user').last();
    await expect(userMsg.locator('.body')).toContainText('请看我发的图片，结合它聊聊想法。');
    await expect(userMsg.locator('.msg-img-thumb')).toHaveCount(2);
    await expect.poll(() => userMsg.locator('.msg-img-thumb').evaluateAll((imgs) => imgs.length === 2 && imgs.every((i) => i.complete && i.naturalWidth > 0))).toBeTruthy();

    const assistantMsg = page.locator('#messages .message.assistant .body.md-body').last();
    await expect(assistantMsg).toContainText('已收到你发来的 2 张讨论图片', { timeout: 15000 });

    // 4. Click persisted user bubble thumb -> opens lightbox with loaded blob image
    await userMsg.locator('.msg-img-thumb').first().click();
    await expect(page.locator('#lightboxDialog')).toBeVisible();
    await expect.poll(() => page.locator('#lightboxImg').evaluate((i) => i.complete && i.naturalWidth > 0 && i.src.startsWith('blob:'))).toBeTruthy();
    await page.locator('#lightboxCloseBtn').click();
    await expect(page.locator('#lightboxDialog')).toBeHidden();

    // 5. Reload page -> persisted chat images still load cleanly, and work references remain empty
    await page.reload();
    await expect(page.locator('#connectionStatus')).toContainText('Codex 已连接');
    await page.locator(`#libraryNav button[data-work-id="${workId}"]`).click();
    const reloadedThumbs = page.locator('#messages .message.user .msg-img-thumb');
    await expect(reloadedThumbs).toHaveCount(2);
    await expect.poll(() => reloadedThumbs.evaluateAll((imgs) => imgs.length === 2 && imgs.every((i) => i.complete && i.naturalWidth > 0 && i.src.startsWith('blob:')))).toBeTruthy();

    const detail = await apiGet(page.request, `/api/works/${encodeURIComponent(workId)}`);
    expect(detail.references).toHaveLength(0);

    // 6. Narrow 390x844 viewport -> zero horizontal overflow
    await page.setViewportSize({ width: 390, height: 844 });
    const overflow = await page.evaluate(() => ({ sw: document.documentElement.scrollWidth, cw: document.documentElement.clientWidth }));
    expect(overflow.sw).toBeLessThanOrEqual(overflow.cw);
    expect(errors).toEqual([]);
  } finally {
    await page.request.delete(`${session.base}/api/works/${encodeURIComponent(workId)}`, { headers });
    await page.request.post(`${session.base}/api/trash/empty`, { headers, data: { kind: 'work', id: workId } });
  }
});

test('desktop creative intent extract/confirm/reload persistence and 2-step storyboard narrative review with locate & discuss', async ({ page }) => {
  test.skip(!writable, 'Only mutate isolated fixture library');
  const createdRes = await page.request.post(`${session.base}/api/works`, { headers, data: { title: '创作意图与叙事试读回归', project_id: null } });
  expect(createdRes.ok()).toBeTruthy();
  const workId = (await createdRes.json()).id;

  try {
    const spec = {
      title: '创作意图与叙事试读回归',
      subtitle: '从索引卡片到数据库',
      footer: '知识漫画工坊',
      core_question: '为什么索引能让查找变快？',
      art_direction: '暖白纸面手绘线稿，人物动作和书架环境清晰',
      characters: [{ name: '馆长', appearance: '蓝色围巾的图书管理员' }],
      pages: [
        {
          page_key: 'p1', role: 'main', subtitle: '', page_label: '', purpose: '用书架与索引卡片对比查找成本',
          panels: [{ scene: '读者面对十排高大书架发愁，馆长指着目录柜', shot_focus: '中景双人', dialogue: [{ speaker: '馆长', text: '目录卡片帮你快速定位书架' }], interface_label: '索引目录柜', screen_text: "SELECT shelf FROM catalog WHERE key = 'B-12'", diagram: {} }],
        },
        {
          page_key: 'app1', role: 'appendix', subtitle: '一页总结', page_label: '总结附页', purpose: '回顾索引核心要点',
          panels: [{ scene: '馆长在白板前总结两步查书流程', shot_focus: '全景白板', dialogue: [{ speaker: '馆长', text: '先查索引再取书' }], interface_label: '要点回顾', screen_text: 'O(log N)', diagram: {} }],
        },
      ],
    };
    expect((await page.request.put(`${session.base}/api/works/${encodeURIComponent(workId)}/storyboard`, { headers, data: { spec } })).ok()).toBeTruthy();

    const errors = await openWorkbench(page);
    await page.locator(`#libraryNav button[data-work-id="${workId}"]`).click();
    await expect(page.locator('#workTitle')).toHaveText('创作意图与叙事试读回归');

    // 1. Open #intentDrawer and extract candidate -> does not overwrite confirmed intent automatically
    await page.locator('#intentSummary').click();
    await page.locator('#intentBody button[data-intent-extract="1"]').click();
    const candBox = page.locator('#intentBody [data-intent-candidate="1"]');
    await expect(candBox).toBeVisible({ timeout: 15000 });
    await expect(candBox).toContainText('尚未覆盖已确认意图');
    await expect(page.locator('#intentSummary')).toContainText('有待确认建议');
    await expect(page.locator('#intentSummary')).not.toContainText('已确认第 1 版');

    // 2. Apply candidate into form, refine thesis, confirm save -> persists across reload
    await candBox.locator('button[data-intent-apply-cand="1"]').click();
    const thesisInput = page.locator('#intentBody [data-intent-field="thesis"]');
    await expect(thesisInput).toHaveValue('索引把逐排线性翻找变成按目录卡片直达书架。');
    await thesisInput.fill('索引把逐排线性翻找变成按目录卡片定位（作者修订）。');
    await page.locator('#intentBody button[data-intent-save="1"]').click();
    await expect(page.locator('#intentSummary')).toContainText('已确认第 1 版');

    await page.reload();
    await expect(page.locator('#connectionStatus')).toContainText('Codex 已连接');
    await page.locator(`#libraryNav button[data-work-id="${workId}"]`).click();
    await expect(page.locator('#intentSummary')).toContainText('已确认第 1 版');
    await page.locator('#intentSummary').click();
    await expect(page.locator('#intentBody [data-intent-field="thesis"]')).toHaveValue('索引把逐排线性翻找变成按目录卡片定位（作者修订）。');

    // 3. Run 2-step storyboard narrative review -> verify blind read drawer, locate page, and send to chat
    await page.getByRole('tab', { name: '分镜与文案' }).click();
    await page.locator('#paneStoryboard button[data-narrative-review-btn="1"]').click();
    const narCard = page.locator('#paneStoryboard [data-narrative-review-card="1"]');
    await expect(narCard).toBeVisible({ timeout: 15000 });
    await expect(narCard.locator('[data-review-coherence="needs_attention"]')).toHaveText('叙事需关注');
    await expect(narCard.locator('[data-review-intent="pass"]')).toHaveText('贴合创作意图');
    await expect(narCard).toContainText('建议在总结附页补充一句白话衔接 O(log N)');

    const blindDrawer = narCard.locator('details[data-blind-read-drawer="1"]');
    await blindDrawer.locator('summary').click();
    await expect(blindDrawer).toContainText('馆长用图书馆目录柜帮发愁的读者快速定位书架');

    await narCard.locator('button[data-locate-page="app1"]').click();
    await expect(page.locator('#paneStoryboard details[data-panels-drawer="app1"]')).toHaveAttribute('open', '');

    await narCard.locator('button[data-discuss-issue="nar-iss-1"]').click();
    await expect(page.locator('#composerInput')).toHaveValue(/【整篇叙事试读 · 叙事断层】/);
    await expect(page.locator('#composerInput')).toHaveValue(/每次把范围折半/);
    expect(errors).toEqual([]);
  } finally {
    await page.request.delete(`${session.base}/api/works/${encodeURIComponent(workId)}`, { headers });
    await page.request.post(`${session.base}/api/trash/empty`, { headers, data: { kind: 'work', id: workId } });
  }
});

test('desktop and narrow 390x844 gallery reader preview, page jump, and finished-work review with zero horizontal overflow', async ({ page }) => {
  test.skip(!writable, 'Only mutate isolated fixture library');
  const createdRes = await page.request.post(`${session.base}/api/works`, { headers, data: { title: '连贯预览与成稿复核回归', project_id: null } });
  expect(createdRes.ok()).toBeTruthy();
  const workId = (await createdRes.json()).id;

  const waitWorkIdle = async (predicate) => {
    let detail = null;
    await expect.poll(async () => {
      detail = await apiGet(page.request, `/api/works/${encodeURIComponent(workId)}`);
      return !detail.active_job && predicate(detail);
    }, { timeout: 20000 }).toBeTruthy();
    return detail;
  };

  try {
    const spec = {
      title: '连贯预览与成稿复核回归',
      subtitle: '连贯阅读与实图核查',
      footer: '知识漫画工坊',
      core_question: '连贯阅读下画风和叙事是否统一？',
      art_direction: '暖白纸面手绘线稿',
      characters: [{ name: '馆长', appearance: '蓝色围巾的图书管理员' }],
      pages: [
        {
          page_key: 'p1', role: 'main', subtitle: '', page_label: '', purpose: '展示目录柜对比',
          panels: [{ scene: '读者面对十排高大书架，馆长指着目录柜', shot_focus: '中景', dialogue: [{ speaker: '馆长', text: '目录卡片帮你快速定位书架' }], interface_label: '索引目录柜', screen_text: "SELECT shelf FROM catalog WHERE key = 'B-12'", diagram: {} }],
        },
        {
          page_key: 'p2', role: 'main', subtitle: '待绘制页面', page_label: '', purpose: '故意留白验证缺页提示',
          panels: [{ scene: '馆长展开索引抽屉说明字母顺序', shot_focus: '特写', dialogue: [{ speaker: '馆长', text: '按字母折半缩小范围' }], interface_label: '字母索引', screen_text: 'A-M / N-Z', diagram: {} }],
        },
        {
          page_key: 'app1', role: 'appendix', subtitle: '一页总结', page_label: '总结附页', purpose: '回顾索引要点',
          panels: [{ scene: '馆长在白板前总结两步查书流程', shot_focus: '全景', dialogue: [{ speaker: '馆长', text: '先查索引再取书' }], interface_label: '要点回顾', screen_text: 'O(log N)', diagram: {} }],
        },
      ],
    };
    expect((await page.request.put(`${session.base}/api/works/${encodeURIComponent(workId)}/storyboard`, { headers, data: { spec } })).ok()).toBeTruthy();
    // Draw only p1 and app1, leaving p2 missing to verify honest real-image coverage & reader placeholder
    expect((await page.request.post(`${session.base}/api/works/${encodeURIComponent(workId)}/draw`, { headers, data: { page_keys: ['p1', 'app1'], request_id: `reader-draw-${workId}` } })).ok()).toBeTruthy();
    const detail = await waitWorkIdle((d) => ['p1', 'app1'].every((pk) => (d.pages.find((p) => p.page_key === pk)?.candidates?.length || 0) >= 1));
    for (const pk of ['p1', 'app1']) {
      const pg = detail.pages.find((p) => p.page_key === pk);
      if (!pg.adopted_candidate_id && pg.candidates.length) {
        expect((await page.request.post(`${session.base}/api/works/${encodeURIComponent(workId)}/pages/${encodeURIComponent(pk)}/adopt`, { headers, data: { candidate_id: pg.candidates[0].id } })).ok()).toBeTruthy();
      }
    }

    const errors = await openWorkbench(page);
    await page.locator(`#libraryNav button[data-work-id="${workId}"]`).click();
    await page.getByRole('tab', { name: '画稿与审阅' }).click();

    const pane = page.locator('#paneGallery');
    await expect(pane.locator('button[data-gallery-mode="cards"]')).toHaveAttribute('aria-pressed', 'true');

    // 1. Switch to reader mode -> verify summary nav, images, missing placeholder, and page jump
    await pane.locator('button[data-gallery-mode="reader"]').click();
    const readerView = pane.locator('[data-reader-view="1"]');
    await expect(readerView).toBeVisible();
    const nav = readerView.locator('[data-reader-nav="1"]');
    await expect(nav).toContainText('共 3 页');
    await expect(nav).toContainText('已采用 2 页');
    await expect(nav).toContainText('缺页 1 页');
    await expect(readerView.locator('[data-reader-missing="p2"]')).toContainText('尚未绘制画稿');
    const readerImgs = readerView.locator('img.reader-img');
    await expect(readerImgs).toHaveCount(2);
    await expect.poll(() => readerImgs.evaluateAll((arr) => arr.every((i) => i.complete && i.naturalWidth > 0 && i.src.startsWith('blob:')))).toBeTruthy();

    await nav.locator('button[data-reader-jump="app1"]').click();
    await expect(readerView.locator('article[data-reader-page="app1"]')).toBeVisible();

    // 2. Run whole-work finished review -> verify pills, honest 2/3 real-image coverage, missing p2 disclosure, and navigation
    await pane.locator('button[data-work-review-btn="1"]').click();
    const reviewCard = pane.locator('[data-work-review-card="1"]');
    await expect(reviewCard).toBeVisible({ timeout: 15000 });
    await expect(reviewCard.locator('[data-work-review-visual="pass"]')).toHaveText('视觉一致');
    await expect(reviewCard.locator('[data-work-review-coherence="pass"]')).toHaveText('叙事连贯');
    await expect(reviewCard.locator('[data-work-review-coverage="1"]')).toContainText('已看真实成稿图 2 / 3 页');
    await expect(reviewCard.locator('[data-work-review-missing="1"]')).toContainText('p2');
    await expect(reviewCard).toContainText('已核查 2 张已采用成稿图');

    // "去改分镜" switches to storyboard tab and opens p1 panels drawer
    await reviewCard.locator('button[data-open-storyboard-page="p1"]').click();
    await expect(page.getByRole('tab', { name: '分镜与文案' })).toHaveAttribute('aria-selected', 'true');
    await expect(page.locator('#paneStoryboard details[data-panels-drawer="p1"]')).toHaveAttribute('open', '');

    // Return to gallery -> reader card still visible -> "去逐页审阅" switches back to cards mode
    await page.getByRole('tab', { name: '画稿与审阅' }).click();
    await expect(reviewCard).toBeVisible();
    await readerView.locator('button[data-open-cards-page="p1"]').click();
    await expect(pane.locator('button[data-gallery-mode="cards"]')).toHaveAttribute('aria-pressed', 'true');
    await expect(pane.locator('article[data-page-key="p1"]')).toBeVisible();

    // 3. Switch back to reader mode and verify desktop & narrow 390x844 zero horizontal overflow
    await pane.locator('button[data-gallery-mode="reader"]').click();
    const checkOverflow = async () => {
      const dims = await page.evaluate(() => ({ sw: document.documentElement.scrollWidth, cw: document.documentElement.clientWidth }));
      expect(dims.sw).toBeLessThanOrEqual(dims.cw);
    };
    await checkOverflow();

    await page.setViewportSize({ width: 390, height: 844 });
    await page.locator('#paneStudio').click();
    await expect(pane.locator('[data-reader-view="1"]')).toBeVisible();
    await expect(pane.locator('[data-work-review-card="1"]')).toBeVisible();
    await checkOverflow();

    await page.locator('#paneChat').click();
    await page.locator('#intentSummary').click();
    await expect(page.locator('#intentBody')).toBeVisible();
    await checkOverflow();
    expect(errors).toEqual([]);
  } finally {
    await page.request.delete(`${session.base}/api/works/${encodeURIComponent(workId)}`, { headers });
    await page.request.post(`${session.base}/api/trash/empty`, { headers, data: { kind: 'work', id: workId } });
  }
});

test('discussion focus switch paces topic -> research and appends research notes to materials without overflow', async ({ page }) => {
  test.skip(!writable || process.env.COMIC_BROWSER_SYNTHETIC !== '1', 'Runs against isolated synthetic fixture');
  const errors = await openWorkbench(page);
  const created = await (await page.request.post(`${session.base}/api/works`, {
    headers,
    data: { title: '未命名主题' },
  })).json();
  const workId = created.id;

  try {
    await page.reload();
    await page.locator(`#libraryNav .work-btn[data-work-id="${workId}"]`).click();

    const focusBar = page.locator('#composerFocusBar');
    await expect(focusBar).toBeVisible();
    await expect(focusBar.locator('button[data-focus-mode="auto"]')).toHaveAttribute('aria-pressed', 'true');

    // 1. Lock topic focus -> send exploratory prompt -> assistant returns short options without hijacking title
    await focusBar.locator('button[data-focus-mode="topic"]').click();
    await expect(focusBar.locator('button[data-focus-mode="topic"]')).toHaveAttribute('aria-pressed', 'true');
    await page.locator('#composerInput').fill('最近想画一篇缓存相关的漫画，还没想好切入点');
    await page.locator('#sendDiscussBtn').click();

    await expect(page.locator('#messages .message.user .msg-attachment').last()).toHaveText('讨论重点：聊选题');
    await expect(page.locator('#messages .message.assistant').last()).toContainText('方向 A');
    await expect(page.locator('#workTitle')).toHaveText('未命名主题');

    // 2. Switch to research focus -> verify searched badge, hidden raw marker, research card, and one-click append
    await focusBar.locator('button[data-focus-mode="research"]').click();
    await expect(focusBar.locator('button[data-focus-mode="research"]')).toHaveAttribute('aria-pressed', 'true');
    await page.locator('#composerInput').fill('定了方向 A，帮我查一下缓存穿透的准确定义和解法');
    await page.locator('#sendDiscussBtn').click();

    const lastAssistant = page.locator('#messages .message.assistant').last();
    await expect(lastAssistant).toContainText('已联网查证');
    await expect(lastAssistant).not.toContainText('[[RESEARCH_NOTES:');
    await expect(page.locator('#workTitle')).toHaveText('缓存为什么会骗人');

    const card = lastAssistant.locator('[data-research-card="1"]');
    await expect(card).toBeVisible();
    await expect(card).toContainText('缓存失效关键事实');
    const appendBtn = card.locator('button[data-append-materials="1"]');
    await appendBtn.click();
    await expect(appendBtn).toHaveText('已存入参考材料');
    await expect(appendBtn).toBeDisabled();

    await card.locator('button[data-open-materials="1"]').click();
    await expect(page.locator('#materialsDrawer')).toHaveAttribute('open', '');
    await expect(page.locator('#materialsInput')).toHaveValue(/【缓存失效关键事实】/);
    await expect(page.locator('#materialsInput')).toHaveValue(/布隆过滤器/);

    // 3. Reload keeps saved button state & narrow viewport 390x844 has zero horizontal overflow
    await page.reload();
    await page.locator(`#libraryNav .work-btn[data-work-id="${workId}"]`).click();
    await expect(page.locator('#messages [data-research-card="1"] button[data-append-materials="1"]')).toHaveText('已存入参考材料');
    await expect(page.locator('#messages [data-research-card="1"] button[data-append-materials="1"]')).toBeDisabled();

    await page.setViewportSize({ width: 390, height: 844 });
    await page.locator('#paneChat').click();
    await expect(focusBar).toBeVisible();
    const dims = await page.evaluate(() => ({ sw: document.documentElement.scrollWidth, cw: document.documentElement.clientWidth }));
    expect(dims.sw).toBeLessThanOrEqual(dims.cw);
    expect(errors).toEqual([]);
  } finally {
    await page.request.delete(`${session.base}/api/works/${encodeURIComponent(workId)}`, { headers });
    await page.request.post(`${session.base}/api/trash/empty`, { headers, data: { kind: 'work', id: workId } });
  }
});

test('session controls support copy, inline edit with truncate confirmation, assistant regenerate, stop in-flight reply, and zero narrow overflow', async ({ page }) => {
  test.skip(!writable || process.env.COMIC_BROWSER_SYNTHETIC !== '1', 'Runs against isolated synthetic fixture');
  const errors = await openWorkbench(page);
  const created = await (await page.request.post(`${session.base}/api/works`, {
    headers,
    data: { title: '未命名主题' },
  })).json();
  const workId = created.id;

  try {
    await page.reload();
    await page.locator(`#libraryNav .work-btn[data-work-id="${workId}"]`).click();

    // 1. Send 2 turns
    await page.locator('#composerFocusBar button[data-focus-mode="topic"]').click();
    await page.locator('#composerInput').fill('第一轮：缓存选题还不确定');
    await page.locator('#sendDiscussBtn').click();
    await expect(page.locator('#messages .message.assistant')).toHaveCount(1);

    await page.locator('#composerInput').fill('第二轮：先随便追问一句');
    await page.locator('#sendDiscussBtn').click();
    await expect(page.locator('#messages .message.assistant')).toHaveCount(2);

    // 2. Copy button switches transiently to 已复制 (stub clipboard so headless Chromium succeeds deterministically)
    await page.evaluate(() => {
      window.__copiedTexts = [];
      Object.defineProperty(navigator, 'clipboard', {
        configurable: true,
        value: { writeText: async (t) => { window.__copiedTexts.push(t); } },
      });
    });
    const firstUser = page.locator('#messages .message.user').first();
    const copyBtn = firstUser.locator('button[data-msg-copy]');
    await copyBtn.click();
    await expect(copyBtn).toHaveText('已复制');
    expect(await page.evaluate(() => window.__copiedTexts)).toEqual(['第一轮：缓存选题还不确定']);

    // 3. Inline edit on turn 1 -> change text + focus to research -> multi-turn confirm -> truncates turn 2 & runs research
    await firstUser.locator('button[data-msg-edit]').click();
    const editor = page.locator('#messages [data-msg-editor]');
    await expect(editor).toBeVisible();
    await editor.locator('textarea[data-msg-edit-input]').fill('修改第一轮：帮我查一下缓存穿透定义');
    await editor.locator('select[data-msg-edit-focus]').selectOption('research');
    await editor.locator('button[data-msg-edit-submit]').click();

    await expect(page.locator('#confirmDialog')).toBeVisible();
    await expect(page.locator('#confirmMessage')).toContainText('3 条后续对话');
    await page.locator('#confirmOkBtn').click();

    await expect(page.locator('#messages .message.user')).toHaveCount(1);
    await expect(page.locator('#messages .message.assistant')).toHaveCount(1);
    await expect(page.locator('#messages .message.user .body').first()).toHaveText('修改第一轮：帮我查一下缓存穿透定义');
    await expect(page.locator('#messages .message.assistant').first()).toContainText('已联网查证');

    // 4. Regenerate latest assistant reply directly (no confirm modal)
    await page.locator('#messages .message.assistant').first().locator('button[data-msg-retry]').click();
    await expect(page.locator('#confirmDialog')).not.toBeVisible();
    await expect(page.locator('#messages .message.assistant')).toHaveCount(1);
    await expect(page.locator('#messages .message.assistant').first()).toContainText('已联网查证');

    // 5. Send slow streaming turn -> click #stopDiscussBtn -> preserves streamed prefix with 已停止 badge across reload
    await page.locator('#composerFocusBar button[data-focus-mode="auto"]').click();
    await page.locator('#composerInput').fill('可停止流式回复测试');
    await page.locator('#sendDiscussBtn').click();

    await expect(page.locator('#stopDiscussBtn')).toBeVisible();
    await expect(page.locator('#messages .message.assistant.streaming')).toContainText('已流式输出的前半段思路。', { timeout: 5000 });
    await page.locator('#stopDiscussBtn').click();

    await expect(page.locator('#stopDiscussBtn')).toBeHidden({ timeout: 10000 });
    await expect(page.locator('#notice')).toContainText('已停止本次回复');
    const stoppedMsg = page.locator('#messages .message.assistant').last();
    await expect(stoppedMsg).toContainText('已停止');
    await expect(stoppedMsg).toContainText('已流式输出的前半段思路。');

    await page.reload();
    await page.locator(`#libraryNav .work-btn[data-work-id="${workId}"]`).click();
    await expect(page.locator('#messages .message.assistant').last()).toContainText('已停止');
    await expect(page.locator('#messages .message.assistant').last()).toContainText('已流式输出的前半段思路。');

    // 6. Narrow viewport 390x844 inline edit & actions have zero horizontal overflow
    await page.setViewportSize({ width: 390, height: 844 });
    await page.locator('#paneChat').click();
    await page.locator('#messages .message.user').last().locator('button[data-msg-edit]').click();
    await expect(page.locator('#messages [data-msg-editor]')).toBeVisible();
    const dims = await page.evaluate(() => ({ sw: document.documentElement.scrollWidth, cw: document.documentElement.clientWidth }));
    expect(dims.sw).toBeLessThanOrEqual(dims.cw);
    expect(errors).toEqual([]);
  } finally {
    await page.request.delete(`${session.base}/api/works/${encodeURIComponent(workId)}`, { headers });
    await page.request.post(`${session.base}/api/trash/empty`, { headers, data: { kind: 'work', id: workId } });
  }
});

test('exit button cleanly shuts down isolated server', async ({ page }) => {
  test.skip(!writable, 'Only shut down isolated fixture server');
  const errors = await openWorkbench(page);
  await page.locator('#quitBtn').click();
  await page.locator('#confirmOkBtn').click();
  await expect(page.locator('body')).toContainText('工作台已关闭');
  expect(errors).toEqual([]);
});
