// Run with: node --experimental-vm-modules tests/frontend/uploads.test.mjs
import assert from "node:assert/strict";
import { readFile } from "node:fs/promises";
import test from "node:test";
import { createContext, SourceTextModule, SyntheticModule } from "node:vm";
import { ApiError } from "../../frontend/js/api.js";

const source = await readFile(new URL("../../frontend/js/uploads.js", import.meta.url), "utf8");
const file = (name = "scan.pdf") => ({ name, type: "application/pdf", size: 100 });
const accepted = { status: 202, body: { document_id: "doc", job_id: "job" } };
const deferred = () => Promise.withResolvers();

async function queue(uploadDocument, api = async () => {}) {
  const context = createContext({ AbortController, addEventListener() {} });
  const module = new SourceTextModule(source, { context });
  await module.link((specifier) => {
    const exports = specifier === "./api.js" ? { ApiError, uploadDocument, api } : { formatBytes: String };
    return new SyntheticModule(Object.keys(exports), function () {
      for (const [name, value] of Object.entries(exports)) this.setExport(name, value);
    }, { context });
  });
  await module.evaluate();
  return module.namespace.uploads;
}

test("cancelling a waiting file prevents it from ever being uploaded", async () => {
  const first = deferred();
  const sent = [];
  const uploads = await queue((file) => { sent.push(file.name); return first.promise; });
  uploads.concurrency = 1;
  uploads.add([file("first.pdf"), file("second.pdf")]);
  const waiting = uploads.items.find((item) => item.state === "waiting");
  await uploads.cancel(waiting.id);
  first.resolve(accepted);
  await uploads.items[0].uploadTask;
  assert.deepEqual(sent, ["first.pdf"]);
});

test("cancellation waits for upload acknowledgement and survives queue polling", async () => {
  const response = deferred(), deletion = deferred();
  const calls = [];
  let signal;
  const uploads = await queue((_, options) => { signal = options.signal; return response.promise; }, (path, options) => {
    calls.push([path, options.method]);
    return deletion.promise;
  });
  uploads.add([file()]);
  const item = uploads.items[0];
  const cancelled = uploads.cancel(item.id);
  assert.equal(signal.aborted, false);
  assert.equal(calls.length, 0);
  response.resolve(accepted);
  await item.uploadTask;
  await Promise.resolve();
  uploads.forgetAccepted(new Set(["job"]));
  assert.equal(uploads.items.length, 1);
  assert.equal(uploads.busy, true);
  assert.deepEqual(calls, [["/jobs/job/cancel", "POST"]]);
  deletion.resolve();
  assert.equal((await cancelled).documentId, "doc");
  assert.equal(uploads.items.length, 0);
  assert.equal(uploads.busy, false);
});

test("cancelling a duplicate upload never deletes the existing document", async () => {
  const response = deferred();
  let deletes = 0;
  const uploads = await queue(() => response.promise, async () => { deletes++; });
  uploads.add([file()]);
  const cancelled = uploads.cancel(uploads.items[0].id);
  response.resolve({ status: 409, body: { error: { code: "duplicate_document", existing_document_id: "existing" } } });
  assert.equal((await cancelled).documentId, null);
  assert.equal(deletes, 0);
  assert.equal(uploads.items.length, 0);
});

test("failed cancellations remain visible and retry deletes the same saved upload", async () => {
  let attempts = 0;
  const uploads = await queue(async () => ({ status: 503, body: { error: { document_id: "doc", job_id: "job" } } }), async () => {
    if (++attempts === 1) throw new ApiError(503);
  });
  uploads.add([file()]);
  const item = uploads.items[0];
  await item.uploadTask;
  await assert.rejects(uploads.cancel(item.id));
  uploads.forgetAccepted(new Set(["job"]));
  assert.equal(uploads.items.length, 1);
  assert.ok(item.cancelError);
  await uploads.cancel(item.id);
  assert.equal(attempts, 2);
  assert.equal(uploads.items.length, 0);
});

test("repeated cancellation clicks issue only one deletion", async () => {
  const deletion = deferred();
  let calls = 0;
  const uploads = await queue(async () => accepted, () => { calls++; return deletion.promise; });
  uploads.add([file()]);
  const item = uploads.items[0];
  await item.uploadTask;
  const first = uploads.cancel(item.id), second = uploads.cancel(item.id);
  deletion.resolve();
  await Promise.all([first, second]);
  assert.equal(calls, 1);
});

test("a lost upload response reports uncertainty instead of claiming cancellation succeeded", async () => {
  const response = deferred();
  const uploads = await queue(() => response.promise);
  uploads.add([file()]);
  const item = uploads.items[0];
  const cancelled = uploads.cancel(item.id);
  response.reject(new ApiError(0, null, { network: true }));
  await assert.rejects(cancelled, /Couldn't confirm the upload outcome/);
  assert.equal(uploads.items.length, 1);
  assert.ok(item.cancelError);
});

test("signing out during cancellation never deletes from a later session", async () => {
  const response = deferred();
  let calls = 0;
  const uploads = await queue(() => response.promise, async () => { calls++; });
  uploads.add([file()]);
  const cancelled = uploads.cancel(uploads.items[0].id);
  uploads.cancelAll();
  response.resolve(accepted);
  assert.equal(await cancelled, null);
  assert.equal(calls, 0);
});
