import assert from "node:assert/strict";
import { waitForSketchFonts } from "../../board/src/sketchFonts.js";

// Simulates Excalidraw registering its font face only after mount: the first
// probes return no faces, then the font is available and check() succeeds.
async function testRetriesUntilFontLoaded() {
  let calls = 0;
  const doc = {
    fonts: {
      async load() {
        calls += 1;
        return calls < 3 ? [] : [{ family: "Excalifont", status: "loaded" }];
      },
      check() {
        return calls >= 3;
      },
    },
  };
  const ok = await waitForSketchFonts(doc, {
    timeoutMs: 500,
    intervalMs: 5,
  });
  assert.equal(ok, true);
  assert.equal(calls, 3);
}

async function testTimesOutWhenFontNeverLoads() {
  let calls = 0;
  const doc = {
    fonts: {
      async load() {
        calls += 1;
        return [];
      },
      check() {
        return false;
      },
    },
  };
  const ok = await waitForSketchFonts(doc, {
    timeoutMs: 30,
    intervalMs: 5,
  });
  assert.equal(ok, false);
  assert.ok(calls >= 2, "should retry before timing out");
}

async function testNoFontsApiIsSafe() {
  assert.equal(await waitForSketchFonts(null), false);
  assert.equal(await waitForSketchFonts({}), false);
}

await testRetriesUntilFontLoaded();
await testTimesOutWhenFontNeverLoads();
await testNoFontsApiIsSafe();
console.log("sketch font tests passed");
