// Run: node pi-quota-wait.test.mjs
import assert from 'node:assert';
import quotaWait from './pi-quota-wait.js';

let handler;
quotaWait({ on: (_, h) => { handler = h; } });
const fail = (errorMessage) => handler({ message: { role: 'assistant', stopReason: 'error', errorMessage } })?.message.errorMessage;
const succeed = () => handler({ message: { role: 'assistant', stopReason: 'stop' } });

const cooldown = 'cliproxy API error (429): {"code":"model_cooldown","last_upstream_error":"see billing","reset_time":"3h2m0s"}';
for (let i = 0; i < 50; i++) assert.equal(fail(cooldown), '429 rate limit: quota is used up, waiting for the reset in 3h2m0s');
assert.match(fail('429 {"error":{"type":"rate_limit_error"}}'), /waiting for the reset$/);

for (let i = 0; i < 8; i++) assert.equal(fail('400 bad request'), undefined);
assert.match(fail('400 bad request'), /^Stopped after 8 retries .*out of budget.*400 bad request$/);
for (let i = 0; i < 8; i++) fail('503 overloaded');
succeed();
assert.equal(fail('503 overloaded'), undefined, 'a success starts the count again');
console.log('ok');
