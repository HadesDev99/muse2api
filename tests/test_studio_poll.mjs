/**
 * Run: node tests/test_studio_poll.mjs
 *
 * Deterministic clock tests for Studio pollTask (web/src/lib/studioPoll.ts):
 * reproduces the real 3-videos-on-1-account >900s queue scenario, unlimited
 * queue_timeout=0, retry queue_elapsed extension, server hang timeout,
 * immediate 401/403/404 failure, transient 502 recovery, and unmount abort.
 */
import assert from "node:assert/strict";
import { dirname, join } from "node:path";
import { fileURLToPath } from "node:url";

const here = dirname(fileURLToPath(import.meta.url));
const { pollTask } = await import(join(here, "..", "web", "src", "lib", "studioPoll.ts"));

const run = async (name, fn) => {
  await fn();
  console.log("PASS", name);
};

// Reproduces the exact reported bug: job waits 950s in queue behind earlier videos on 1 account,
// then runs for 450s (total 1400s > old 900s hardcoded deadline) and completes cleanly.
await run("queued 950s + processing 450s (1400s total) completes without premature 900s timeout", async () => {
  let clock = 0;
  const phases = [];
  const res = await pollTask({
    api: async () => {
      const sec = clock / 1000;
      if (sec < 950) return { id: "vid-2", status: "queued", queue_elapsed: sec };
      if (sec < 1400) return { id: "vid-2", status: "processing", account: "muse-5", queue_elapsed: 950 };
      return { id: "vid-2", status: "completed", account: "muse-5", url: "/v1/media/vid-2.mp4" };
    },
    path: "/v1/videos/vid-2",
    intervalMs: 10_000,
    initial: null,
    queueTimeoutSec: 3600,
    execTimeoutSec: 600,
    isMounted: () => true,
    onUpdate: (r) => phases.push(r.status),
    now: () => clock,
    sleep: async (ms) => { clock += ms; },
  });
  assert.equal(res.status, "completed");
  assert.equal(res.url, "/v1/media/vid-2.mp4");
  assert.ok(phases.includes("queued") && phases.includes("processing"));
  assert.equal(clock, 1_400_000);
});

await run("queue_timeout=0 (unlimited) never times out while queued for 2 hours", async () => {
  let clock = 0;
  const res = await pollTask({
    api: async () => {
      const sec = clock / 1000;
      if (sec < 7200) return { id: "vid-3", status: "queued", queue_elapsed: sec };
      return { id: "vid-3", status: "completed", url: "/v1/media/vid-3.mp4" };
    },
    path: "/v1/videos/vid-3",
    intervalMs: 60_000,
    initial: null,
    queueTimeoutSec: 0,
    execTimeoutSec: 600,
    isMounted: () => true,
    onUpdate: () => {},
    now: () => clock,
    sleep: async (ms) => { clock += ms; },
  });
  assert.equal(res.status, "completed");
  assert.equal(clock, 7_200_000);
});

await run("failover retry increasing queue_elapsed mid-processing extends processing budget", async () => {
  let clock = 0;
  const res = await pollTask({
    api: async () => {
      const sec = clock / 1000;
      // Enters processing at 10s; at 1000s a failover retry adds +500s queue_elapsed;
      // finishes at 1400s (> 1200s base execBudgetMs without the shift).
      if (sec < 1000) return { id: "vid-retry", status: "processing", queue_elapsed: 0 };
      if (sec < 1400) return { id: "vid-retry", status: "processing", queue_elapsed: 500 };
      return { id: "vid-retry", status: "completed", url: "/v1/media/vid-retry.mp4" };
    },
    path: "/v1/videos/vid-retry",
    intervalMs: 10_000,
    initial: null,
    queueTimeoutSec: 3600,
    execTimeoutSec: 600,
    isMounted: () => true,
    onUpdate: () => {},
    now: () => clock,
    sleep: async (ms) => { clock += ms; },
  });
  assert.equal(res.status, "completed");
  assert.equal(clock, 1_400_000);
});

await run("server hung forever in processing throws STUDIO_POLL_TIMEOUT at exec safety ceiling", async () => {
  let clock = 0;
  await assert.rejects(
    () =>
      pollTask({
        api: async () => ({ id: "vid-hang", status: "processing" }),
        path: "/v1/videos/vid-hang",
        intervalMs: 30_000,
        initial: null,
        queueTimeoutSec: 300,
        execTimeoutSec: 600,
        isMounted: () => true,
        onUpdate: () => {},
        now: () => clock,
        sleep: async (ms) => { clock += ms; },
      }),
    (err) => err.message === "STUDIO_POLL_TIMEOUT",
  );
  // 30s initial wait before entering processing + 1200s safety ceiling
  assert.equal(clock, 1_230_000);
});

await run("401/403/404 fails immediately on first poll without 6 retries", async () => {
  for (const status of [401, 403, 404]) {
    let calls = 0;
    await assert.rejects(
      () =>
        pollTask({
          api: async () => {
            calls += 1;
            const err = new Error(`HTTP ${status}`);
            err.status = status;
            throw err;
          },
          path: "/v1/videos/missing",
          intervalMs: 1000,
          initial: null,
          queueTimeoutSec: 600,
          execTimeoutSec: 600,
          isMounted: () => true,
          onUpdate: () => {},
          now: () => 0,
          sleep: async () => {},
        }),
      (err) => err.status === status,
    );
    assert.equal(calls, 1, `HTTP ${status} must stop after 1 call`);
  }
});

await run("5 transient 502 errors recover on poll 6, 6 consecutive errors fail", async () => {
  let calls = 0;
  const ok = await pollTask({
    api: async () => {
      calls += 1;
      if (calls <= 5) {
        const err = new Error("HTTP 502");
        err.status = 502;
        throw err;
      }
      return { id: "vid-ok", status: "completed", url: "/v1/media/ok.mp4" };
    },
    path: "/v1/videos/vid-ok",
    intervalMs: 1000,
    initial: null,
    queueTimeoutSec: 600,
    execTimeoutSec: 600,
    isMounted: () => true,
    onUpdate: () => {},
    now: () => 0,
    sleep: async () => {},
  });
  assert.equal(ok.status, "completed");
  assert.equal(calls, 6);

  let failCalls = 0;
  await assert.rejects(
    () =>
      pollTask({
        api: async () => {
          failCalls += 1;
          const err = new Error("HTTP 502");
          err.status = 502;
          throw err;
        },
        path: "/v1/videos/vid-down",
        intervalMs: 1000,
        initial: null,
        queueTimeoutSec: 600,
        execTimeoutSec: 600,
        isMounted: () => true,
        onUpdate: () => {},
        now: () => 0,
        sleep: async () => {},
      }),
    (err) => err.status === 502,
  );
  assert.equal(failCalls, 6);
});

await run("unmount aborts cleanly returning null", async () => {
  let mounted = true;
  const res = await pollTask({
    api: async () => ({ id: "vid-unmount", status: "processing" }),
    path: "/v1/videos/vid-unmount",
    intervalMs: 1000,
    initial: null,
    queueTimeoutSec: 600,
    execTimeoutSec: 600,
    isMounted: () => mounted,
    onUpdate: () => {},
    now: () => 0,
    sleep: async () => { mounted = false; },
  });
  assert.equal(res, null);
});

console.log("ALL STUDIO POLL TESTS PASS");
