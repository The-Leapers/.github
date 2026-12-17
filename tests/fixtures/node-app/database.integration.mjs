import assert from "node:assert/strict";
import { test } from "node:test";
import postgres from "postgres";

test("reaches PostgreSQL through DATABASE_URL", async () => {
  const sql = postgres(process.env.DATABASE_URL);
  const [row] = await sql`select 1 as one`;
  await sql.end();
  assert.equal(row.one, 1);
});
