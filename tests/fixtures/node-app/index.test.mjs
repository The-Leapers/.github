import assert from "node:assert/strict";
import { test } from "node:test";
import { setting } from "./index.mjs";

test("receives the env input", () => assert.equal(setting(), "placeholder"));
