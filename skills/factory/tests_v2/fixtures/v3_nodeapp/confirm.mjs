import fs from 'node:fs';
import path from 'node:path';
const items = JSON.parse(fs.readFileSync(path.join(process.env.FACTORY_DATA, 'items.json'), 'utf8'));
console.log(items.filter((x) => x === process.env.FACTORY_FRESH).length);
