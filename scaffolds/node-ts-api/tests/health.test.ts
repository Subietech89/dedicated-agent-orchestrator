import assert from "node:assert/strict";
import test from "node:test";

test("health payload shape", () => {
  const payload = { status: "ok", project: "{{project_slug}}" };
  assert.equal(payload.status, "ok");
});
