// A tiny real web service for the v3 runner tests (node): it keeps item names in $FACTORY_DATA.
import http from 'node:http';
import fs from 'node:fs';
import path from 'node:path';

const DATA = path.join(process.env.FACTORY_DATA, 'items.json');
const load = () => { try { return JSON.parse(fs.readFileSync(DATA, 'utf8')); } catch { return []; } };

const server = http.createServer((req, res) => {
  const send = (code, value) => {
    res.writeHead(code, { 'content-type': 'application/json' });
    res.end(JSON.stringify(value));
  };
  if (req.method === 'GET' && req.url === '/health') return send(200, { ok: true });
  if (req.method === 'POST' && req.url === '/items') {
    let body = '';
    req.on('data', (chunk) => { body += chunk; });
    req.on('end', () => {
      const name = JSON.parse(body).name;
      const items = load();
      items.push(name);
      fs.writeFileSync(DATA, JSON.stringify(items));
      send(201, { name, count: items.filter((x) => x === name).length });
    });
    return undefined;
  }
  return send(404, { error: 'not found' });
});
console.log(`app pid ${process.pid}`);
server.listen(Number(process.env.FACTORY_PORT), '127.0.0.1');
