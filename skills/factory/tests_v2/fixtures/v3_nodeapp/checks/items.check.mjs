// The real check, written with node:test: adding a fresh item answers with that name and a count of one.
import test from 'node:test';
import assert from 'node:assert/strict';

test('adding a fresh item counts one', async () => {
  const fresh = process.env.FACTORY_FRESH;
  const reply = await fetch(`http://127.0.0.1:${process.env.FACTORY_PORT}/items`, {
    method: 'POST', headers: { 'content-type': 'application/json' }, body: JSON.stringify({ name: fresh }),
  });
  assert.equal(reply.status, 201);
  const body = await reply.json();
  assert.equal(body.name, fresh);
  assert.equal(body.count, 1);
});
