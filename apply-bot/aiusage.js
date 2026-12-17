// AI token usage per model over the last 24 hours (Groq's daily window), read from n8n's own execution history.
const M = '/usr/local/lib/node_modules/n8n/node_modules/';
const sqlite3 = require(M + 'sqlite3'); const flatted = require(M + 'flatted');
const db = new sqlite3.Database('/home/node/.n8n/database.sqlite', sqlite3.OPEN_READONLY);
const since = new Date(Date.now() - 24 * 3600 * 1000).toISOString().replace('T', ' ').slice(0, 19);
const out = { models: {}, limits: {}, exhausted: {}, calls: 0, since };
const seen = new Set();
const add = (model, u, t, id) => {
  if (!model || !u) return;
  if (id) { if (seen.has(id)) return; seen.add(id); }
  const m = out.models[model] = out.models[model] || { tokens: 0, prompt: 0, completion: 0, calls: 0, last: '' };
  m.tokens += u.total_tokens || 0; m.prompt += u.prompt_tokens || 0; m.completion += u.completion_tokens || 0; m.calls += 1;
  if (t > m.last) m.last = t; out.calls += 1;
  // tokens per hour, so the dashboard can tell when the next ones free up (each comes back 24 h after it was used)
  m.hist = m.hist || {}; const hk = String(t).slice(0, 13); const h = m.hist[hk] = m.hist[hk] || { t, n: 0 };
  if (t < h.t) h.t = t; h.n += u.total_tokens || 0;
};
const lim = (msg, t) => {
  const m = String(msg || '').match(/model `([^`]+)`[\s\S]*?\(TPD\): Limit (\d+), Used (\d+)/);
  if (m) { const prev = out.limits[m[1]]; if (!prev || t > prev.at) out.limits[m[1]] = { limit: +m[2], used: +m[3], at: t }; }
};
const walk = (j, t) => {   // only the top level of each item: AI call results and their errors (no deep walk: execution data is cyclic)
  if (!j || typeof j !== 'object') return;
  if (j.usage && j.usage.total_tokens && j.model) add(String(j.model), j.usage, t, j.id || (j.x_groq && j.x_groq.id));
  const e = j.error;
  if (e) lim(typeof e === 'string' ? e : (e.description || e.message || ''), t);
};
// one execution at a time (some hold resume PDFs), and only the ones that called the AI
db.each("select e.startedAt, d.data from execution_entity e join execution_data d on d.executionId = e.id where e.startedAt >= ? and (d.data like '%total_tokens%' or d.data like '%(TPD)%')", [since], (err, r) => {
    if (err || !r) return;
    let rd; try { rd = flatted.parse(r.data).resultData.runData; } catch (e) { return; }
    for (const runs of Object.values(rd || {})) for (const run of runs) {
      if (run.error) lim(run.error.description || run.error.message, r.startedAt);
      for (const it of ((run.data && run.data.main) || []).flat().filter(Boolean)) walk(it.json, r.startedAt);
    }
    r.data = null;
}, () => {
  db.all("select id, staticData from workflow_entity", (e2, ws) => {
    for (const w of ws || []) { try { const sd = JSON.parse(w.staticData || '{}'); const ex = (sd.global || {}).modelExhausted || {}; Object.assign(out.exhausted, ex); } catch (e) {} }
    console.log(JSON.stringify(out));
  });
});
