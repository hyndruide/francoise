// @ts-check
const { test: base, expect } = require('@playwright/test');

/** Uncaught JS errors fail the test: they are invisible otherwise. */
const test = base.extend({
  page: async ({ page }, use) => {
    const errors = [];
    page.on('pageerror', (err) => errors.push(err.message));
    await use(page);
    expect(errors, 'uncaught JS errors in the page').toEqual([]);
  },
});

test.beforeEach(async ({ page }) => {
  await page.goto('/');
  // App is ready once a conversation is selected and rendered.
  await expect(page.locator('#drawer-content .conv-item.active')).toHaveCount(1);
});

async function newChat(page) {
  const before = await page.locator('#drawer-content .conv-item').count();
  await page.locator('#btn-new-chat').click();
  await expect(page.locator('#drawer-content .conv-item')).toHaveCount(before + 1);
}

async function renameActive(page, title) {
  page.once('dialog', (d) => d.accept(title));
  await page.locator('#active-conv-title').click();
  await expect(page.locator('#active-conv-title')).toHaveText(title);
}

test('loads and selects a conversation', async ({ page }) => {
  await expect(page.locator('#drawer-content .conv-item.active')).toHaveCount(1);
  await expect(page.locator('#btn-send')).toHaveText('➤');
});

test('sends a message and renders the streamed Markdown reply', async ({ page }) => {
  await newChat(page);
  await page.locator('#prompt-input').fill('Allume la cuisine');
  await page.locator('#prompt-input').press('Enter');

  const user = page.locator('#messages-list .message-row.user').last();
  await expect(user).toContainText('Allume la cuisine');

  const assistant = page.locator('#messages-list .message-row.assistant').last();
  await expect(assistant.locator('strong', { hasText: 'Allume la cuisine' })).toBeVisible();
  await expect(assistant.locator('pre code')).toContainText('light.cuisine');
  await expect(page.locator('#btn-send')).toHaveText('➤'); // no longer "thinking"
  await expect(page.locator('#prompt-input')).toHaveValue('');

  // Persisted server-side: still there after a reload.
  await page.reload();
  await expect(page.locator('#messages-list .message-row')).toHaveCount(2);
  await expect(page.locator('#messages-list .message-row.assistant pre code')).toContainText('light.cuisine');
});

test('a late response does not overwrite the newly selected conversation', async ({ page }) => {
  await newChat(page);
  await renameActive(page, 'Lente');
  await newChat(page);
  await renameActive(page, 'Rapide');

  const slow = page.locator('#drawer-content .conv-item', { hasText: 'Lente' });
  const fast = page.locator('#drawer-content .conv-item', { hasText: 'Rapide' });
  const slowId = await slow.getAttribute('data-id');

  // Delay only the load of the "Lente" conversation.
  await page.route(`**/api/conversations/${slowId}`, async (route) => {
    await new Promise((r) => setTimeout(r, 800));
    await route.continue();
  });

  await slow.locator('.conv-item-left').click();
  await fast.locator('.conv-item-left').click();
  await expect(page.locator('#active-conv-title')).toHaveText('Rapide');
  await page.waitForTimeout(1200); // let the slow response arrive
  await expect(page.locator('#active-conv-title')).toHaveText('Rapide');
});

test('renames and deletes a conversation', async ({ page }) => {
  await newChat(page);
  await renameActive(page, 'Discussion à supprimer');
  const item = page.locator('#drawer-content .conv-item', { hasText: 'Discussion à supprimer' });
  await expect(item).toHaveCount(1);

  page.once('dialog', (d) => d.accept());
  await item.locator('.delete').click({ force: true });
  await expect(item).toHaveCount(0);
});

test('filters conversations in the drawer', async ({ page }) => {
  await newChat(page);
  await renameActive(page, 'Zèbre unique');
  await page.locator('#search-input').fill('zèbre');
  await expect(page.locator('#drawer-content .conv-item')).toHaveCount(1);
  await page.locator('#search-input').fill('aucun-resultat-xyz');
  await expect(page.locator('#drawer-content .conv-item')).toHaveCount(0);
  await expect(page.locator('#drawer-content')).toContainText('Aucune discussion trouvée');
});

test('settings: personality preview, save and persistence', async ({ page }) => {
  await page.locator('#btn-open-settings').click();
  await expect(page.locator('#settings-modal')).toHaveClass(/active/);
  await page.locator('.modal-tab[data-tab="tab-model"]').click();
  await expect(page.locator('#tab-model')).toHaveClass(/active/);

  await page.locator('#select-personality').selectOption('marvin');
  await expect(page.locator('#personality-preview')).toBeVisible();
  await expect(page.locator('#personality-preview-title')).toContainText('Marvin');
  await expect(page.locator('#input-pre-prompt')).toHaveValue(/Marvin/);

  const saved = page.waitForRequest((r) => r.url().endsWith('/api/settings') && r.method() === 'POST');
  await page.locator('#btn-save-settings').click();
  const body = (await saved).postDataJSON();
  expect(body.personality).toBe('marvin');
  await expect(page.locator('#settings-modal')).not.toHaveClass(/active/);

  await page.reload();
  await page.locator('#btn-open-settings').click();
  await page.locator('.modal-tab[data-tab="tab-model"]').click();
  await expect(page.locator('#select-personality')).toHaveValue('marvin');
});

test('notes tab edits the house notes', async ({ page }) => {
  const loaded = page.waitForResponse((r) => r.url().endsWith('/api/notes'));
  await page.locator('#btn-open-settings').click();
  await page.locator('.modal-tab[data-tab="tab-notes"]').click();
  await loaded;
  const input = page.locator('#input-notes');
  await expect(input).toHaveValue('');
  await expect(page.locator('#btn-save-notes')).toBeDisabled();

  await input.fill('## PAC\n- Priorité ECS : chauffage en pause.');
  await expect(page.locator('#notes-counter')).toHaveText('43 / 6000 caractères');
  await page.locator('#btn-save-notes').click();
  await expect(page.locator('#notes-feedback')).toHaveText('Notes enregistrées.');
  await expect(page.locator('#btn-save-notes')).toBeDisabled();

  await page.reload();
  await page.locator('#btn-open-settings').click();
  await page.locator('.modal-tab[data-tab="tab-notes"]').click();
  await expect(page.locator('#input-notes')).toHaveValue('## PAC\n- Priorité ECS : chauffage en pause.');

  // The main save button also saves edited notes.
  await page.locator('#input-notes').fill('');
  await page.locator('#btn-save-settings').click();
  await expect(page.locator('#settings-modal')).not.toHaveClass(/active/);
  const notes = await page.evaluate(async () => (await fetch('api/notes')).json());
  expect(notes.notes).toBe('');
});

test('memory tab adds and deletes a document', async ({ page }) => {
  await page.locator('#btn-open-settings').click();
  await page.locator('.modal-tab[data-tab="tab-notes"]').click();
  await expect(page.locator('#docs-list')).toContainText('Aucun document');
  await page.locator('#input-doc-file').setInputFiles({
    name: 'notice-pac.txt', mimeType: 'text/plain', buffer: Buffer.from('Mode Éco : économie maximale.'),
  });
  await page.locator('#input-doc-device').fill('PAC Alfea');
  await page.locator('#btn-add-doc').click();
  await expect(page.locator('#docs-feedback')).toContainText('ajouté (1 p.)');
  const item = page.locator('#docs-list .docs-item');
  await expect(item).toHaveCount(1);
  await expect(item).toContainText('notice-pac');
  await expect(item).toContainText('PAC Alfea');
  page.once('dialog', (d) => d.accept());
  await item.locator('.docs-delete').click();
  await expect(page.locator('#docs-list')).toContainText('Aucun document');
});

test('draws mermaid diagrams and charts once the reply is complete', async ({ page }) => {
  await newChat(page);
  await page.locator('#prompt-input').fill('Fais un schéma');
  await page.locator('#prompt-input').press('Enter');
  const last = page.locator('#messages-list .message-row.assistant').last();

  const diagram = last.locator('.visual-mermaid');
  await expect(diagram.locator('.mermaid-figure svg')).toBeVisible({ timeout: 15000 });
  await expect(diagram.locator('.mermaid-figure')).toContainText('Vanne 3 voies');

  const charts = last.locator('.visual-chart');
  await expect(charts).toHaveCount(4);
  const line = charts.nth(0);
  await expect(line.locator('.visual-title')).toHaveText('Température du ballon');
  await expect(line.locator('.uplot canvas')).toBeVisible();
  const plot = line.locator('.u-over');
  await plot.scrollIntoViewIfNeeded();
  const box = await plot.boundingBox();
  await page.mouse.move(box.x + box.width - 4, box.y + box.height / 2);
  await expect(line.locator('.chart-tooltip')).toContainText('54 °C');
  const bars = charts.nth(1);
  await expect(bars.locator('.chart-bar')).toHaveCount(6);
  await expect(bars.locator('.chart-legend')).toContainText('Chauffage');
  await bars.locator('[data-action="table"]').click();
  await expect(bars.locator('.chart-table')).toContainText('12,98');
  // A broken spec shows the error and its code instead of a chart.
  await expect(charts.nth(2).locator('.visual-error')).toContainText('data');
  await expect(charts.nth(2).locator('.code-block-container')).toBeVisible();
  // A chart naming an entity gets its values from the bridge, not from the reply.
  const entity = charts.nth(3);
  await expect(entity.locator('.visual-title')).toHaveText('Chauffage par jour');
  await expect(entity.locator('.chart-bar')).toHaveCount(3);
  await expect(entity.locator('.chart-plot svg')).toContainText('4 déc.');
  await expect(last.locator('.visual-pending')).toHaveCount(0);

  // Code toggle, and drawn diagrams survive a reload (rendered from history).
  await diagram.locator('[data-action="code"]').click();
  await expect(diagram.locator('.code-block-container')).toBeVisible();
  await page.reload();
  await expect(page.locator('#messages-list .visual-mermaid .mermaid-figure svg').last()).toBeVisible({ timeout: 15000 });
});

test('inventory tab shows counts and filters entities', async ({ page }) => {
  await page.locator('#btn-open-inventory-drawer').click();
  await expect(page.locator('#tab-inventory')).toHaveClass(/active/);
  await expect(page.locator('#count-lights')).toHaveText('2');
  await expect(page.locator('#count-covers')).toHaveText('1');
  const table = page.locator('#inventory-table-container');
  await expect(table).toContainText('light.cuisine');
  await page.locator('#inventory-search').fill('bureau');
  await expect(table).toContainText('light.bureau');
  await expect(table).not.toContainText('light.cuisine');
});

test('effort toggle cycles through levels', async ({ page }) => {
  const label = page.locator('#effort-toggle-text');
  const first = await label.textContent();
  await page.locator('#btn-effort-toggle').click();
  await expect(label).not.toHaveText(first || '');
});

test('/usage command opens the provider tab instead of sending', async ({ page }) => {
  // A new chat: the selected conversation's messages may still be loading otherwise.
  await newChat(page);
  const rows = 0;
  await page.locator('#prompt-input').fill('/usage');
  await page.locator('#prompt-input').press('Enter');
  await expect(page.locator('#settings-modal')).toHaveClass(/active/);
  await expect(page.locator('#tab-model')).toHaveClass(/active/);
  await expect(page.locator('#messages-list .message-row')).toHaveCount(rows);
});

test('MCP tab reconnects through the API', async ({ page }) => {
  await page.locator('#btn-topbar-mcp').click();
  await expect(page.locator('#tab-mcp')).toHaveClass(/active/);
  await page.locator('#btn-connect-mcp').click();
  await expect(page.locator('#mcp-feedback-banner')).toContainText('MCP configuré');
});

test.describe('mobile', () => {
  test('drawer opens from the hamburger and closes on backdrop @mobile', async ({ page }) => {
    await expect(page.locator('#drawer')).not.toHaveClass(/open/);
    await page.locator('#btn-hamburger').click();
    await expect(page.locator('#drawer')).toHaveClass(/open/);
    const { width } = page.viewportSize() || { width: 400 };
    await page.mouse.click(width - 10, 300); // backdrop area, right of the drawer
    await expect(page.locator('#drawer')).not.toHaveClass(/open/);
  });

  test('quick chips open the matching settings tab @mobile', async ({ page }) => {
    await page.locator('#chip-inventory').click();
    await expect(page.locator('#settings-modal')).toHaveClass(/active/);
    await expect(page.locator('#tab-inventory')).toHaveClass(/active/);
    await page.locator('#btn-close-modal').click();

    await page.locator('#chip-settings').click();
    await expect(page.locator('#settings-modal')).toHaveClass(/active/);
    await expect(page.locator('.tab-pane.active')).toHaveCount(1);
    await expect(page.locator('#tab-model')).toHaveClass(/active/);
  });
});

test('works under a Home Assistant Ingress prefix', async ({ page }) => {
  const prefix = '/api/hassio_ingress/e2e-token/';
  // Leave the page loaded by beforeEach first: its last requests may still be in flight.
  await page.goto('about:blank');
  const requests = [];
  page.on('request', (r) => {
    if (r.url().startsWith('http')) requests.push(new URL(r.url()).pathname);
  });
  await page.goto(prefix);
  await expect(page.locator('#drawer-content .conv-item.active')).toHaveCount(1);
  await page.locator('#prompt-input').fill('Sous Ingress');
  await page.locator('#prompt-input').press('Enter');
  await expect(page.locator('#messages-list .message-row.assistant strong', { hasText: 'Sous Ingress' })).toBeVisible();
  // Every module and API call went through the prefix.
  const local = requests.filter((p) => !p.startsWith(prefix));
  expect(local).toEqual([]);
});

test.describe('API-key providers', () => {
  async function openProviderTab(page) {
    await page.locator('#btn-open-settings').click();
    await page.locator('.modal-tab[data-tab="tab-model"]').click();
  }

  function captureConfig(page) {
    return page.waitForRequest((r) => r.url().endsWith('/api/providers/config') && r.method() === 'POST');
  }

  test('Claude: only its key box is shown, the key is sent then cleared', async ({ page }) => {
    await openProviderTab(page);
    await page.locator('#select-provider').selectOption('anthropic');
    await expect(page.locator('#provider-config-anthropic')).toBeVisible();
    await expect(page.locator('#provider-config-gemini')).toBeHidden();
    await expect(page.locator('#provider-config-custom')).toBeHidden();

    await page.locator('#input-anthropic-key').fill('sk-ant-e2e');
    const selected = page.waitForRequest((r) => r.url().endsWith('/api/providers/select'));
    const config = captureConfig(page);
    await page.locator('#btn-save-settings').click();
    expect((await selected).postDataJSON()).toEqual({ provider: 'anthropic' });
    const body = (await config).postDataJSON();
    expect(body.provider).toBe('anthropic');
    expect(body.config.api_key).toBe('sk-ant-e2e');
    await expect(page.locator('#input-anthropic-key')).toHaveValue(''); // secret not kept in the page
  });

  test('custom OpenAI-compatible endpoint sends url, key and free-text model', async ({ page }) => {
    await openProviderTab(page);
    await page.locator('#select-provider').selectOption('custom');
    await expect(page.locator('#provider-config-custom')).toBeVisible();
    await page.locator('#input-custom-url').fill('https://api.mistral.ai/v1');
    await page.locator('#input-custom-key').fill('mistral-key');
    await page.locator('#input-custom-model').fill('mistral-large-latest');
    const config = captureConfig(page);
    await page.locator('#btn-save-settings').click();
    expect((await config).postDataJSON()).toEqual({
      provider: 'custom',
      config: { api_key: 'mistral-key', url: 'https://api.mistral.ai/v1', model: 'mistral-large-latest' },
    });
  });
});

test.describe('photos', () => {
  // 2x2 red PNG.
  const PNG = Buffer.from(
    'iVBORw0KGgoAAAANSUhEUgAAAAIAAAACCAIAAAD91JpzAAAAFklEQVR4nGP8z8DAwMDAxMDAwMDAAAANHQEDasKb6QAAAABJRU5ErkJggg==',
    'base64'
  );
  const photo = (name) => ({ name, mimeType: 'image/png', buffer: PNG });

  test('attaches a photo, sends it, and shows it again after a reload', async ({ page }) => {
    await newChat(page);
    await page.locator('#input-attach').setInputFiles([photo('a.png'), photo('b.png')]);
    await expect(page.locator('#attachment-previews .attachment-preview img')).toHaveCount(2);

    // Remove one before sending.
    await page.locator('#attachment-previews .attachment-remove').first().click();
    await expect(page.locator('#attachment-previews .attachment-preview img')).toHaveCount(1);

    const sent = page.waitForRequest((r) => r.url().endsWith('/send'));
    await page.locator('#prompt-input').fill("C'est quoi ?");
    await page.locator('#prompt-input').press('Enter');
    const body = (await sent).postDataJSON();
    expect(body.prompt).toBe("C'est quoi ?");
    expect(body.images).toHaveLength(1);
    expect(body.images[0]).toMatch(/^data:image\/jpeg;base64,/); // resized in the browser

    await expect(page.locator('#attachment-previews')).toBeHidden();
    const user = page.locator('#messages-list .message-row.user').last();
    await expect(user.locator('.message-images img')).toHaveCount(1);
    await expect(page.locator('#messages-list .message-row.assistant').last()).toContainText("C'est quoi ?");

    // Stored server-side and served back.
    await page.reload();
    const img = page.locator('#messages-list .message-row.user .message-images img');
    await expect(img).toHaveCount(1);
    await expect.poll(() => img.evaluate((i) => i.complete && i.naturalWidth)).toBeGreaterThan(0);

    // Full-size viewer.
    await img.click();
    await expect(page.locator('.image-lightbox img')).toBeVisible();
    await page.keyboard.press('Escape');
    await expect(page.locator('.image-lightbox')).toHaveCount(0);
  });

  test('attaches any file next to a photo, sends it, and offers it for download', async ({ page }) => {
    await newChat(page);
    const csv = { name: 'conso décembre.csv', mimeType: 'text/csv', buffer: Buffer.from('date;kWh\n01/12;12,5\n') };
    await page.locator('#input-attach').setInputFiles([photo('a.png'), csv]);
    await expect(page.locator('#attachment-previews .attachment-preview img')).toHaveCount(1);
    const chip = page.locator('#attachment-previews .attachment-file');
    await expect(chip).toHaveCount(1);
    await expect(chip).toContainText('conso décembre.csv');

    const sent = page.waitForRequest((r) => r.url().endsWith('/send'));
    await page.locator('#btn-send').click();
    const body = (await sent).postDataJSON();
    expect(body.images).toHaveLength(1);
    expect(body.files).toEqual([
      { name: 'conso décembre.csv', data: 'data:text/csv;base64,' + csv.buffer.toString('base64') },
    ]);
    await expect(page.locator('#attachment-previews')).toBeHidden();
    await expect(page.locator('#messages-list .message-row.user .message-file')).toContainText('conso décembre.csv');

    // Stored server-side: after a reload the chip is a download link.
    await page.reload();
    const link = page.locator('#messages-list .message-row.user a.message-file');
    await expect(link).toHaveCount(1);
    const download = page.waitForEvent('download');
    await link.click();
    expect((await download).suggestedFilename()).toBe('conso décembre.csv');
  });

  test('a photo can be sent without text', async ({ page }) => {
    await newChat(page);
    await page.locator('#input-attach').setInputFiles([photo('a.png')]);
    await expect(page.locator('#attachment-previews .attachment-preview img')).toHaveCount(1);
    await page.locator('#btn-send').click();
    await expect(page.locator('#messages-list .message-row.user .message-images img')).toHaveCount(1);
    await expect(page.locator('#messages-list .message-row.assistant').last()).toContainText('Voici une photo.');
  });
});

test('quick model menu switches the model used for the next message', async ({ page }) => {
  const button = page.locator('#btn-model-menu');
  await expect(button).toBeVisible();
  await button.click();
  const menu = page.locator('#model-menu-popup');
  await expect(menu).toBeVisible();
  await expect(menu.locator('.model-menu-item[data-model]')).toHaveCount(2);
  const saved = page.waitForRequest((r) => r.url().endsWith('/api/providers/config') && r.method() === 'POST');
  await menu.getByRole('menuitemradio', { name: 'Fake Fast' }).click();
  expect((await saved).postDataJSON()).toEqual({ provider: 'fake', config: { model: 'fake-fast' } });
  await expect(menu).toBeHidden();
  await expect(page.locator('#model-menu-label')).toHaveText('Fake Fast');

  // The next message is sent with the chosen model.
  await newChat(page);
  const sent = page.waitForRequest((r) => r.method() === 'POST' && r.postData()?.includes('Bonjour modèle'));
  await page.locator('#prompt-input').fill('Bonjour modèle');
  await page.locator('#prompt-input').press('Enter');
  expect((await sent).postDataJSON().model).toBe('fake-fast');

  // Reopened, the menu shows the choice; Escape closes it.
  await button.click();
  await expect(menu.locator('.model-menu-item.selected')).toHaveAttribute('data-model', 'fake-fast');
  await page.keyboard.press('Escape');
  await expect(menu).toBeHidden();
});

test('quick model menu lists the models while the provider list is still loading', async ({ page }) => {
  // /api/providers queries every provider and can take seconds: hold it back.
  let release;
  const held = new Promise((r) => { release = r; });
  await page.route('**/api/providers', async (route) => { await held; await route.continue(); });
  await page.reload();
  await page.locator('#btn-model-menu').click();
  const menu = page.locator('#model-menu-popup');
  await expect(menu.locator('.model-menu-item[data-model]')).toHaveCount(2);
  await expect(menu.getByRole('menuitemradio', { name: 'Fake Fast' })).toBeVisible();
  release();
});
