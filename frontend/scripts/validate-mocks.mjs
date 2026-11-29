import { readFileSync } from 'node:fs';
import { fileURLToPath } from 'node:url';
import { parse } from 'yaml';
import Ajv2020 from 'ajv/dist/2020.js';
import addFormats from 'ajv-formats';

const root = new URL('../../contracts/', import.meta.url);
const spec = parse(readFileSync(new URL('openapi.yaml', root), 'utf8'));
const ajv = new Ajv2020({ strict: false, allErrors: true });
addFormats(ajv);
ajv.addSchema({ $id: 'signal', components: spec.components });
const manifest = JSON.parse(readFileSync(new URL('examples/manifest.json', root), 'utf8'));
let count = 0;
for (const [file, schema] of Object.entries(manifest)) {
  const validate = ajv.compile({ $ref: `signal#/components/schemas/${schema}` });
  const value = JSON.parse(readFileSync(new URL(`examples/${file}`, root), 'utf8'));
  if (!validate(value))
    throw new Error(`${fileURLToPath(root)}${file}: ${JSON.stringify(validate.errors)}`);
  count++;
}
console.log(`Validated ${count} contract examples (JSON Schema 2020-12).`);
