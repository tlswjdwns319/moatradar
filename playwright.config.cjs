const { defineConfig } = require('@playwright/test');
module.exports = defineConfig({
  testDir: './ui-tests',
  timeout: 30000,
  workers: 1,
  use: { browserName: 'chromium', headless: true },
  webServer: { command: 'python3 -m http.server 8765 --bind 127.0.0.1 --directory docs', url:'http://127.0.0.1:8765/app.html', reuseExistingServer:false, timeout:15000 }
});
