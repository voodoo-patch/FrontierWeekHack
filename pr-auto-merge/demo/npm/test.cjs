const assert = require("node:assert/strict");
const { join } = require("node:path");
const base = require("./package.json");
const [mode, changed, version] = process.argv.slice(2);

assert.ok(Object.hasOwn(base.dependencies, changed));
assert.match(version, /^(0|[1-9]\d*)\.(0|[1-9]\d*)\.(0|[1-9]\d*)$/);
function installed(name) {
  const dir = join(__dirname, "vendor", name === changed ? `${name}-${version}`
    : base.dependencies[name].slice("file:vendor/".length));
  assert.equal(require(join(dir, "package.json")).name, name);
  if (name === changed) assert.equal(require(join(dir, "package.json")).version, version);
  return require(dir);
}

const json = JSON.parse(installed("example-serializer").serialize(123));
if (mode === "ci") {
  assert.match(installed("example-logger").format("demo"), /demo$/);
  assert.deepEqual(Object.values(json), [123]);
} else if (mode === "contract") {
  assert.deepEqual(json, { customerId: 123 });
} else {
  throw new Error("Unsupported check");
}
