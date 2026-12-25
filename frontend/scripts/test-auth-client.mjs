import assert from "node:assert/strict";
import path from "node:path";
import { fileURLToPath } from "node:url";
import { build } from "esbuild";

const __dirname = path.dirname(fileURLToPath(import.meta.url));
const clientEntry = path.resolve(__dirname, "../src/api/client.ts");

async function loadClientModule() {
  const result = await build({
    entryPoints: [clientEntry],
    bundle: true,
    format: "esm",
    platform: "browser",
    write: false,
  });
  const code = result.outputFiles[0].text;
  const dataUrl = `data:text/javascript;base64,${Buffer.from(code, "utf8").toString("base64")}`;
  return import(dataUrl);
}

function createMemoryStorage(initial = {}) {
  const store = new Map(Object.entries(initial));
  const stats = { setCalls: 0, removeCalls: 0, getCalls: 0 };
  return {
    stats,
    store,
    storage: {
      getItem(key) {
        stats.getCalls += 1;
        return store.has(key) ? store.get(key) : null;
      },
      setItem(key, value) {
        stats.setCalls += 1;
        store.set(key, String(value));
      },
      removeItem(key) {
        stats.removeCalls += 1;
        store.delete(key);
      },
    },
  };
}

function jsonResponse(status, body) {
  return new Response(JSON.stringify(body), {
    status,
    headers: { "Content-Type": "application/json" },
  });
}

async function runTests() {
  // -------------------------------------------------------------------------
  // Test 1 (P1-2): In-flight 401 with sentToken === null MUST NOT wipe fresh token
  // -------------------------------------------------------------------------
  {
    const mem = createMemoryStorage();
    globalThis.window = { localStorage: mem.storage };
    const mod = await loadClientModule();

    let unauthorizedCount = 0;
    mod.setUnauthorizedHandler(() => {
      unauthorizedCount += 1;
    });

    let resolveFetch;
    globalThis.fetch = () =>
      new Promise((resolve) => {
        resolveFetch = resolve;
      });

    // Start protected request while unauthenticated (sentToken === null)
    const pendingReq = mod.apiClient.listDevices();

    // User logs in before the earlier unauthenticated request completes
    mod.setAuthToken("fresh-session-token");
    assert.equal(mod.getAuthToken(), "fresh-session-token");

    // Earlier in-flight request resolves with 401
    resolveFetch(
      jsonResponse(401, {
        ok: false,
        error_code: "UNAUTHORIZED",
        message: "Authentication required.",
      }),
    );

    await assert.rejects(pendingReq, (err) => err?.status === 401);
    assert.equal(mod.getAuthToken(), "fresh-session-token", "fresh token must remain intact");
    assert.equal(unauthorizedCount, 0, "unauthorizedHandler must not fire for stale null-token 401");

    // In-flight request with previous token ("old-token") returning 401 after switching to "new-token"
    mod.setAuthToken("old-token");
    const oldTokenReq = mod.apiClient.listDevices();
    mod.setAuthToken("new-token");
    resolveFetch(
      jsonResponse(401, {
        ok: false,
        error_code: "UNAUTHORIZED",
        message: "Revoked.",
      }),
    );
    await assert.rejects(oldTokenReq, (err) => err?.status === 401);
    assert.equal(mod.getAuthToken(), "new-token", "switched token must remain intact");
    assert.equal(unauthorizedCount, 0, "unauthorizedHandler must not fire for stale old-token 401");

    // Matching active token returning 401 MUST clear token and invoke unauthorizedHandler
    const activeReq = mod.apiClient.listDevices();
    resolveFetch(
      jsonResponse(401, {
        ok: false,
        error_code: "UNAUTHORIZED",
        message: "Expired.",
      }),
    );
    await assert.rejects(activeReq, (err) => err?.status === 401);
    assert.equal(mod.getAuthToken(), null, "expired active token must be cleared");
    assert.equal(unauthorizedCount, 1, "unauthorizedHandler must fire for matching token 401");

    // Anonymous request (sentToken === null) while still unauthenticated (currentToken === null)
    const anonReq = mod.apiClient.listDevices();
    resolveFetch(
      jsonResponse(401, {
        ok: false,
        error_code: "UNAUTHORIZED",
        message: "Auth required.",
      }),
    );
    await assert.rejects(anonReq, (err) => err?.status === 401);
    assert.equal(unauthorizedCount, 2, "unauthorizedHandler must fire when both sent and current are null");
  }

  // -------------------------------------------------------------------------
  // Test 2 (P1-3): QuotaExceededError on setItem preserves memoryAuthToken across repeated reads
  // -------------------------------------------------------------------------
  {
    let throwOnSet = true;
    let throwOnRemove = false;
    let storedValue = "stale-previous-token";
    let removeAttempts = 0;

    globalThis.window = {
      localStorage: {
        getItem() {
          return storedValue;
        },
        setItem(_key, value) {
          if (throwOnSet) {
            const err = new Error("Quota exceeded");
            err.name = "QuotaExceededError";
            throw err;
          }
          storedValue = String(value);
        },
        removeItem() {
          removeAttempts += 1;
          if (throwOnRemove) {
            throw new Error("Storage read-only");
          }
          storedValue = null;
        },
      },
    };

    const mod = await loadClientModule();

    // Case 2a: setItem throws QuotaExceededError, removeItem clears stale key (getItem returns null)
    mod.setAuthToken("fresh-memory-token");
    assert.equal(removeAttempts, 1, "failed setItem must attempt removeItem cleanup");
    assert.equal(storedValue, null, "stale storage entry should be removed");
    assert.equal(mod.getAuthToken(), "fresh-memory-token");
    assert.equal(mod.getAuthToken(), "fresh-memory-token", "repeated getAuthToken must not clobber with null");

    // Case 2b: Both setItem AND removeItem throw while getItem still returns stale value
    storedValue = "sticky-stale-token";
    throwOnRemove = true;
    mod.setAuthToken("fresh-memory-token-2");
    assert.equal(mod.getAuthToken(), "fresh-memory-token-2");
    assert.equal(mod.getAuthToken(), "fresh-memory-token-2", "must not revert to sticky stale storage value");

    // Case 2c: clearAuthToken when removeItem throws must still return null (not resurrect stale value)
    mod.clearAuthToken();
    assert.equal(mod.getAuthToken(), null, "clearAuthToken must keep null even if removeItem fails");

    // Case 2d: Recovery once storage writes succeed again
    throwOnSet = false;
    throwOnRemove = false;
    mod.setAuthToken("persisted-recovered-token");
    assert.equal(storedValue, "persisted-recovered-token");
    assert.equal(mod.getAuthToken(), "persisted-recovered-token");

    // External storage update (e.g. another tab) is now visible again after recovery
    storedValue = "other-tab-token";
    assert.equal(mod.getAuthToken(), "other-tab-token");
  }

  console.log("PASS: frontend auth client tests (P1-2 401 race guard + P1-3 storage write fallback)");
}

runTests().catch((err) => {
  console.error("FAIL:", err);
  process.exit(1);
});
