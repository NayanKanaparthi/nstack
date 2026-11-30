import fs from 'node:fs';
import path from 'node:path';
fs.writeFileSync(path.join(process.env.FACTORY_DATA, 'items.json'), '[]');
console.log('seeded');
