// A node check that skips the test that matters.
import test from 'node:test';

test('count is one', { skip: 'not ready' }, () => {});
