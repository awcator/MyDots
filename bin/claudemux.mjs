#!/usr/bin/env node
/*
 * claudemux — 127.0.0.1 proxy pass routing <provider>/<model> to claudeload backends (default :8787)
 *
 * curl -s http://127.0.0.1:8787/models
 * curl -s http://127.0.0.1:8787/v1/models
 * curl -s http://127.0.0.1:8787/v1/chat/completions -H 'Content-Type: application/json' -d '{"model":"devin/claude-haiku-5-5-high","messages":[{"role":"user","content":"hi"}]}'
 * curl -sN http://127.0.0.1:8787/v1/chat/completions -H 'Content-Type: application/json' -d '{"model":"deepseek/deepseek-flash","stream":true,"messages":[{"role":"user","content":"hi"}]}'
 * curl -s http://127.0.0.1:8787/v1/responses -H 'Content-Type: application/json' -d '{"model":"devin/claude-haiku-5-5-high","input":"hi"}'
 * curl -s http://127.0.0.1:8787/v1/messages -H 'Content-Type: application/json' -H 'anthropic-version: 2023-06-01' -d '{"model":"devin/claude-haiku-5-5-high","max_tokens":64,"messages":[{"role":"user","content":"hi"}]}'
 */
import http from 'http';
import https from 'https';
import { readFileSync } from 'fs';
import { randomUUID } from 'crypto';

const grep = (p, r) => { try { return (readFileSync(p, 'utf8').match(r)?.[1] || '').trim().replace(/^['"]|['"]$/g, ''); } catch { return ''; } };
const H = process.env.HOME;
const OPENCODE_GO_KEY = process.env.OPENCODE_GO_KEY || '';
const OPENCODE_GO_SESSION = randomUUID();

const BACKENDS = {
  devin:          ['http://127.0.0.1:3003',  grep(`${H}/Documents/WindsurfAPI/.env`, /^API_KEY=(.+)$/m)],
  codexproxy:     ['http://127.0.0.1:8081',  grep(`${H}/Documents/codex-proxy/data/local.yaml`, /^\s*proxy_api_key:\s*([^\s#]+)/m)],
  copilot:        ['http://127.0.0.1:4141',  'dummy'],
  junie:          ['http://127.0.0.1:4143',  'dummy'],
  omniroute:      ['http://127.0.0.1:20128', process.env.OMNIROUTE_KEY || 'sk-dummy'],
  antigravity:    ['http://127.0.0.1:9080',  'test'],
  deepseek:       ['https://api.deepseek.com', process.env.DEEPSEEK_KEY || ''],
  opencodego:     ['https://opencode.ai/inference/go/anthropic', OPENCODE_GO_KEY, {
    models: 'https://opencode.ai/zen/go/v1/models',
    headers: { 'x-opencode-session': OPENCODE_GO_SESSION },
    // Only chat-capable models (skip embeddings / decision / media endpoints).
    filter: m => ['messages', 'chat-completions', 'responses'].some(api => m?.api?.[api]),
  }],
  strata:         ['http://127.0.0.1:8090',  'test'],
  'strata-coder': ['http://127.0.0.1:8091',  'test'],
  polystrata:     ['http://127.0.0.1:8080',  'test'],
};

const DROP_IN = ['host', 'content-length', 'connection', 'transfer-encoding', 'keep-alive', 'proxy-connection', 'proxy-authorization', 'forwarded', 'via', 'x-forwarded-for', 'x-forwarded-host', 'x-forwarded-proto', 'x-real-ip', 'origin', 'referer'];
const port = +(process.argv[2] || 8787);
const log = (req, p, m, s, t) => console.error(
  `\x1b[2m${new Date().toTimeString().slice(0, 8)}\x1b[0m ${req.method} ${req.url.split('?')[0]} \x1b[36m→ ${p}\x1b[0m \x1b[1m${m}\x1b[0m \x1b[${s < 400 ? 32 : 31}m${s}\x1b[0m \x1b[2m${Date.now() - t}ms\x1b[0m`
);

http.createServer(async (req, res) => {
  const t = Date.now();
  if (req.method === 'GET' && /^\/(v1\/)?models\/?$/.test(req.url.split('?')[0])) {
    const all = await Promise.all(Object.entries(BACKENDS).map(async ([k, [u, a, cfg = {}]]) => {
      try {
        const r = await fetch(cfg.models || u + (k === 'deepseek' ? '/models' : '/v1/models'), {
          headers: { ...(a ? { authorization: `Bearer ${a}` } : {}), ...(cfg.headers || {}) },
          signal: AbortSignal.timeout(2000),
        });
        if (!r.ok) return [];
        const d = await r.json();
        return (d.data || d || []).filter(m => m?.id && (!cfg.filter || cfg.filter(m)))
          .map(m => ({ ...m, id: `${k}/${m.id}`, owned_by: k }));
      } catch { return []; }
    }));
    const data = all.flat().sort((a, b) => a.id.localeCompare(b.id));
    log(req, 'all', `${data.length} models`, 200, t);
    res.writeHead(200, { 'content-type': 'application/json' });
    return res.end(JSON.stringify({ object: 'list', data }));
  }

  let body;
  try {
    const chunks = [];
    for await (const c of req) chunks.push(c);
    body = JSON.parse(Buffer.concat(chunks));
  } catch { log(req, '-', 'bad-json', 400, t); return res.writeHead(400).end('bad json'); }

  const i = (body.model || '').indexOf('/');
  const k = i > 0 ? body.model.slice(0, i) : '', b = BACKENDS[k];
  if (!b) { log(req, k || '-', body.model || '-', 400, t); return res.writeHead(400).end(`use <provider>/<model>: ${Object.keys(BACKENDS).join(', ')}`); }

  body.model = body.model.slice(i + 1);
  const [base, auth, cfg = {}] = b;
  const u = new URL((k === 'deepseek' && req.url.startsWith('/v1/messages') ? base + '/anthropic' : base) + req.url);
  const payload = Buffer.from(JSON.stringify(body));
  const headers = { ...req.headers, 'content-type': 'application/json', 'content-length': payload.length };
  for (const h of DROP_IN) delete headers[h];
  if (req.headers['x-api-key'] || !req.headers.authorization) headers['x-api-key'] = auth; else delete headers['x-api-key'];
  if (req.headers.authorization || !req.headers['x-api-key']) headers.authorization = `Bearer ${auth}`; else delete headers.authorization;
  Object.assign(headers, cfg.headers || {});

  const upReq = (u.protocol === 'https:' ? https : http).request(u, { method: req.method, headers }, up => {
    log(req, k, body.model, up.statusCode, t);
    res.writeHead(up.statusCode, up.headers);
    up.pipe(res);
  }).on('error', e => {
    log(req, k, body.model, 502, t);
    if (!res.headersSent) res.writeHead(502);
    res.end(`${k}: ${e.message}`);
  });
  req.on('close', () => upReq.destroy());
  upReq.end(payload);
}).listen(port, '127.0.0.1', () => console.error(`claudemux http://127.0.0.1:${port}`));
