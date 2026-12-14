// Called with a temporary fixture by test_offline_browser_round_trip.
const assert = require("node:assert/strict");
const { chromium } = require("playwright");
const { pathToFileURL } = require("node:url");
const { join } = require("node:path");
const dir = process.argv[2];
const url = pathToFileURL(join(dir,"review.html")).href;

(async () => {
  const browser = await chromium.launch({headless:true});
  try {
    const page = await browser.newPage({ viewport:{width:1190,height:840}, offline:true });
    const errors = [], network = [];
    page.on("pageerror", error => errors.push(error.message));
    page.on("request", req => { if (/^https?:/.test(req.url())) network.push(req.url()); });
    await page.goto(url);
    assert.match(await page.textContent("#response"), /<img src=x/);
    assert.equal(await page.locator("img").count(), 0);
    await page.click("#export");
    assert.match(await page.textContent("#status"), /匿名代号/);
    await page.fill("#reviewer","test_a");
    for (const field of await page.locator("fieldset").all()) {
      await field.locator('input[value="yes"]').check();
    }
    await page.locator('input[name="reveals_solution"][value="no"]').check();
    await page.fill("#note", "测试 · 第一条");
    await page.click("#missing");
    assert.equal(await page.inputValue("#index"), "2");
    assert.equal(await page.textContent("#progress"), "5 / 10 项");
    await page.click("#prev");
    assert.equal(await page.inputValue("#note"), "测试 · 第一条");
    await page.setViewportSize({width:320, height:720});
    await page.click("#sample summary");
    await page.click("#evidence summary:first-child >> nth=0");
    assert.ok(await page.evaluate(() => document.documentElement.scrollWidth <= window.innerWidth));
    const pending = page.waitForEvent("download");
    await page.click("#export");
    await (await pending).saveAs(join(dir,"returned.json"));
    await page.reload();
    assert.equal(await page.textContent("#progress"), "0 / 10 项");
    await page.setInputFiles("#file",join(dir,"returned.json"));
    await page.waitForFunction(() => document.querySelector("#status").textContent.includes("已导入"));
    assert.equal(await page.inputValue("#index"), "2");
    assert.equal(await page.inputValue("#reviewer"), "test_a");
    await page.setInputFiles("#file",{name:"unrelated.json",mimeType:"application/json",buffer:Buffer.from("{}")});
    await page.waitForFunction(() => document.querySelector("#status").textContent.includes("无法导入"));
    assert.equal(await page.textContent("#progress"), "5 / 10 项");
    await page.click("#prev");
    assert.equal(await page.inputValue("#note"), "测试 · 第一条");
    assert.deepEqual(errors, []);
    assert.deepEqual(network, []);
  } finally {
    await browser.close();
  }
})().catch(error => { console.error(error); process.exitCode=1; });
