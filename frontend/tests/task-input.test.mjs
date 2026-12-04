import test from "node:test";
import assert from "node:assert/strict";
import fs from "node:fs";
import { buildCreateRun } from "../src/task-input.js";
const spec = JSON.parse(
  fs.readFileSync(
    new URL("../contracts/openapi.json", import.meta.url),
    "utf8",
  ),
);
const schema = spec.components.schemas.CreateRun;

test("a natural language goal needs neither a project nor dates", () => {
  const body = buildCreateRun({ goal: "查询天气" });
  assert.equal(body.goal, "查询天气");
  assert.equal(body.title, "查询天气");
  assert.equal(body.approval_policy, "require_write_confirmation");
  assert.equal(body.source, undefined);
  assert.equal(body.date_range, undefined);
  assert.deepEqual(schema.required, ["goal"]);
  for (const key of Object.keys(body)) assert.ok(key in schema.properties);
  assert.equal(schema.properties.goal.minLength, 1);
});
test("whitespace is rejected while concise goals are accepted", () => {
  assert.throws(() => buildCreateRun({ goal: " \n " }), /描述/);
  assert.equal(buildCreateRun({ goal: " 查资料 " }).goal, "查资料");
});
test("optional title does not replace the original goal or bypass length limits", () => {
  assert.deepEqual(
    buildCreateRun({ goal: " 整理我提供的资料 ", title: " 资料整理 " }),
    {
      title: "资料整理",
      goal: "整理我提供的资料",
      approval_policy: "require_write_confirmation",
    },
  );
  assert.throws(() => buildCreateRun({ goal: "a".repeat(4001) }), /4000/);
  assert.throws(
    () => buildCreateRun({ goal: "整理资料", title: "a".repeat(121) }),
    /120/,
  );
});
