import fs from 'node:fs';
const root = new URL('../', import.meta.url);
const spec = JSON.parse(fs.readFileSync(new URL('contracts/openapi.json', root), 'utf8'));
let refs = 0, operations = 0;
function visit(value) {
  if (!value || typeof value !== 'object') return;
  if (value.$ref) {
    refs++;
    if (!value.$ref.startsWith('#/')) throw Error(`Unexpected external reference: ${value.$ref}`);
    let target = spec;
    for (const key of value.$ref.slice(2).split('/')) target = target?.[key.replaceAll('~1','/').replaceAll('~0','~')];
    if (!target) throw Error(`Broken reference: ${value.$ref}`);
  }
  Object.values(value).forEach(visit);
}
visit(spec);
const ids = new Set();
for (const [path, methods] of Object.entries(spec.paths)) {
  for (const [method, operation] of Object.entries(methods)) {
    operations++;
    if (ids.has(operation.operationId)) throw Error('Duplicate operation ID');
    ids.add(operation.operationId);
    for (const name of [...path.matchAll(/\{([^}]+)\}/g)].map(m=>m[1])) {
      if (!operation.parameters?.some(p=>p.name===name && p.in==='path' && p.required)) throw Error(`Missing path parameter: ${path}`);
    }
    if (method==='post' && !path.includes('/auth/') && !operation.parameters?.some(p=>p.name==='Idempotency-Key' && p.required)) throw Error(`Missing idempotency contract: ${path}`);
  }
}
console.log(`Contract references valid: ${refs}; operations: ${operations}. This is structural validation, not backend conformance.`);
