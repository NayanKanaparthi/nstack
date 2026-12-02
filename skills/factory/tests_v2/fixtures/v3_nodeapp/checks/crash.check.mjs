// A node check that errors instead of asserting.
import test from 'node:test';
import assert from 'node:assert/strict';

test('crashes', () => {
  const value = null;
  assert.equal(value.count, 1);
});
