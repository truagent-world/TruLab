import assert from 'node:assert/strict';
import {readFileSync} from 'node:fs';
import {openLibraryDraft} from '../docs/builder/openlibrary.mjs';
import {serialize, validate} from '../docs/builder/model.mjs';

const root = new URL('../', import.meta.url);
const manifest = JSON.parse(readFileSync(new URL('scenarios/openlibrary_sampled/scenario.json', root)));
const bundled = JSON.parse(readFileSync(new URL('docs/builder/presets/openlibrary/manifest.json', root)));
assert.deepEqual(bundled.manifest, manifest, 'Static preset must match the current backend');
for (const file of bundled.files) {
  assert.deepEqual(readFileSync(new URL('docs/builder/presets/openlibrary/'+file, root)),
    readFileSync(new URL('scenarios/openlibrary_sampled/'+file, root)), file);
}
const draft = openLibraryDraft(manifest);
draft.tasks = structuredClone(draft.libraryTasks);
const files = new Map([['database', {name: 'openlibrary.sqlite'}]]);
assert.deepEqual(validate(draft, files), []);
const result = serialize(draft, files);
assert.deepEqual(result.config.world, manifest.config.world);
assert.deepEqual(result.config.task_machine, {...manifest.config.task_machine, max_claims_per_turn: draft.maxClaims});
assert.equal(result.schema_version, '3.0');
assert.ok(!('outputs' in result) && !('groups' in result.config));
assert.deepEqual(result.config.channels, manifest.config.channels);
assert.deepEqual(result.config.tasks, manifest.config.tasks);
assert.deepEqual(result.config.events, manifest.config.events);
const timedTask = draft.tasks.pop();
const edited = serialize(draft, files);
assert.ok(!edited.config.events.flatMap(e=>e.actions).some(a=>a.title===timedTask.title));
assert.ok(result.config.tasks.every(task => !('assignee' in task) && task.eligible.length));
assert.ok(!JSON.stringify(result).includes('world list_changes'));
// Python also consumes this exact frontend payload through the current scenario loader.
if (process.argv.includes('--emit')) process.stdout.write(JSON.stringify(result));
else console.log('PASS: frontend preset, assets, permissions, task fields and output paths match current backend');
