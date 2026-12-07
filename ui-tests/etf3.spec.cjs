const { test, expect } = require('@playwright/test');

const data = { version: 1, updated: '2027-01-05T16:41+09:00', as_of: '2027-01-04', other_pct: 0,
  prices: [['2026-12-01', 10000], ['2026-12-02', 10500], ['2027-01-04', 11000]],
  holdings: [['AAPL', '애플', 6.5]], log: [] };

test('3지수 화면: 금액을 넣으면 월초 종가로 수량을 계산한다', async ({ page }) => {
  await page.route('**/data/etf3/etf3.json', r => r.fulfill({ json: data }));
  await page.setViewportSize({ width: 390, height: 844 });
  await page.goto('http://127.0.0.1:8765/app.html');
  await page.getByRole('button', { name: '3지수' }).click();
  await page.getByLabel('월 적립').fill('1000000');
  await page.getByRole('button', { name: '적용' }).click();
  // 12월 100주(10,000원), 1월 90주(11,000원) + 이월 10,000원
  await expect(page.locator('#etf3-shares')).toHaveText('190주');
  await expect(page.locator('#etf3-value')).toHaveText('2,100,000원');
  await page.screenshot({ path: 'test-results/etf3.png' });
  await page.getByRole('button', { name: '닫기' }).click();
  await expect(page.locator('#etf3')).toHaveCount(0);
});

test('ETF3 exact start date skips earlier trades and preserves monthly cadence', async ({ page }) => {
  await page.route('**/data/etf3/etf3.json', r => r.fulfill({ json: data }));
  await page.setViewportSize({ width: 390, height: 844 });
  await page.goto('http://127.0.0.1:8765/app.html');
  await page.getByRole('button', { name: '3지수' }).click();
  await expect(page.locator('#etf3-start')).toHaveValue('2026-12-01');
  await page.getByLabel('월 적립').fill('1000000');
  await page.getByLabel('투자 시작일').fill('2026-12-02');
  await page.getByRole('button', { name: '적용' }).click();
  const result = await page.evaluate(() => window.etf3Simulate([['2026-12-01',10000],['2026-12-02',10500],['2027-01-04',11000]],1000000,'2026-12-02'));
  expect(result.buys.map(x=>x.date)).toEqual(['2026-12-02','2027-01-04']);
  await page.reload();
  await page.getByRole('button', { name: '3지수' }).click();
  await expect(page.locator('#etf3-start')).toHaveValue('2026-12-02');
});
