import assert from "node:assert/strict";
import fs from "node:fs";
import path from "node:path";
import { fileURLToPath, pathToFileURL } from "node:url";

const __dirname = path.dirname(fileURLToPath(import.meta.url));
const helperEntry = path.resolve(__dirname, "../src/lib/lineDeviceLayout.ts");
const typesPath = path.resolve(__dirname, "../src/types/api.ts");
const clientPath = path.resolve(__dirname, "../src/api/client.ts");
const assetsPath = path.resolve(__dirname, "../src/components/AssetIngestView.tsx");
const dashboardPath = path.resolve(__dirname, "../src/components/DashboardView.tsx");

async function loadHelperModule() {
  try {
    return await import(pathToFileURL(helperEntry).href);
  } catch (err) {
    if (err && typeof err === "object" && "code" in err && err.code === "ERR_UNKNOWN_FILE_EXTENSION") {
      const { build } = await import("esbuild");
      const result = await build({
        entryPoints: [helperEntry],
        bundle: true,
        format: "esm",
        platform: "browser",
        write: false,
      });
      const code = result.outputFiles[0].text;
      const dataUrl = `data:text/javascript;base64,${Buffer.from(code, "utf8").toString("base64")}`;
      return import(dataUrl);
    }
    throw err;
  }
}

async function runTests() {
  const helper = await loadHelperModule();

  // 1. Protocol filter supports all 3 protocols: mqtt, http, http_pull
  const sampleDevices = [
    {
      device_id: "dev-mqtt-01",
      name: "外部 Broker CNC",
      line_id: "line-a",
      device_type: "cnc_machine",
      status: "running",
      protocol: "mqtt",
      mqtt_broker_mode: "custom",
      mqtt_broker_host: "broker.example.com",
      mqtt_broker_port: 8883,
      mqtt_use_tls: true,
      has_mqtt_password: true,
      simulator_enabled: false,
      temp_threshold: 75,
      vibration_threshold: 6,
      current_threshold: 38,
      latest_health_score: 94.2,
      updated_at: "2026-01-01T00:00:00Z",
    },
    {
      device_id: "dev-push-01",
      name: "HTTP Push 传感节点",
      line_id: "line-a",
      device_type: "vibration_sensor",
      status: "running",
      protocol: "http",
      simulator_enabled: false,
      temp_threshold: 70,
      vibration_threshold: 7.5,
      current_threshold: 30,
      latest_health_score: 91.0,
      updated_at: "2026-01-01T00:00:00Z",
    },
    {
      device_id: "dev-pull-01",
      name: "HTTP Pull 网关",
      line_id: "line-a",
      device_type: "hydraulic_pump",
      status: "warning",
      protocol: "http_pull",
      http_pull_url: "https://gateway.example.com/api/telemetry",
      http_pull_interval_sec: 10,
      http_pull_headers: { Authorization: "••••9912" },
      simulator_enabled: false,
      temp_threshold: 70,
      vibration_threshold: 7.5,
      current_threshold: 32,
      latest_health_score: 68.5,
      updated_at: "2026-01-01T00:00:00Z",
    },
  ];

  const onlyPull = helper.filterDevices({
    devices: sampleDevices,
    lineFilter: "all",
    protocolFilter: "http_pull",
    statusFilter: "all",
    query: "",
  });
  assert.deepEqual(
    onlyPull.map((d) => d.device_id),
    ["dev-pull-01"],
  );

  const onlyMqtt = helper.filterDevices({
    devices: sampleDevices,
    lineFilter: "all",
    protocolFilter: "mqtt",
    statusFilter: "all",
    query: "",
  });
  assert.deepEqual(
    onlyMqtt.map((d) => d.device_id),
    ["dev-mqtt-01"],
  );

  // 2. TypeScript contracts & API client invariants
  const typesSrc = fs.readFileSync(typesPath, "utf8");
  const clientSrc = fs.readFileSync(clientPath, "utf8");
  const assetsSrc = fs.readFileSync(assetsPath, "utf8");
  const dashboardSrc = fs.readFileSync(dashboardPath, "utf8");

  assert.match(typesSrc, /export type DeviceProtocol = "mqtt" \| "http" \| "http_pull";/);
  assert.match(typesSrc, /export type MqttBrokerMode = "platform" \| "custom";/);
  assert.match(typesSrc, /export interface PublicIngestEndpointsResponse/);
  assert.match(typesSrc, /export interface PublicIngestEndpointsUpdateRequest/);
  assert.match(typesSrc, /export interface HttpPullNowResponse/);
  assert.match(typesSrc, /has_mqtt_password/);
  assert.match(typesSrc, /clear_mqtt_password/);
  assert.match(typesSrc, /http_pull_url/);
  assert.match(typesSrc, /http_pull_interval_sec/);
  assert.match(typesSrc, /http_pull_headers/);

  assert.match(clientSrc, /getPublicIngestEndpoints/);
  assert.match(clientSrc, /updatePublicIngestEndpoints/);
  assert.match(clientSrc, /pullDeviceNow/);
  assert.match(clientSrc, /\/api\/ingest\/public-endpoints/);
  assert.match(clientSrc, /\/pull-now/);

  // 3. AssetIngestView 3-protocol modal, external broker form, HTTP Pull form & public endpoints modal
  assert.match(assetsSrc, /data-public-endpoints-btn="true"/);
  assert.match(assetsSrc, /data-public-endpoints-modal="true"/);
  assert.match(assetsSrc, /data-pub-http-url-input="true"/);
  assert.match(assetsSrc, /data-pub-mqtt-host-input="true"/);
  assert.match(assetsSrc, /data-pub-mqtt-port-input="true"/);
  assert.match(assetsSrc, /data-pub-mqtt-tls-switch="true"/);
  assert.match(assetsSrc, /data-pub-endpoints-save-btn="true"/);
  assert.match(assetsSrc, /const\s+canEditPublicEndpoints\s*=\s*userRole\s*===\s*"admin"/);

  // 3-protocol tabs & selector cards
  assert.match(assetsSrc, /id:\s*"http_pull",\s*label:\s*"HTTP Pull"/);
  assert.match(assetsSrc, /id:\s*"http_pull",\s*title:\s*"HTTP Pull"/);
  assert.match(assetsSrc, /data-mqtt-broker-mode-section="true"/);
  assert.match(assetsSrc, /data-external-mqtt-form="true"/);
  assert.match(assetsSrc, /data-mqtt-broker-host-input="true"/);
  assert.match(assetsSrc, /data-mqtt-broker-port-input="true"/);
  assert.match(assetsSrc, /data-mqtt-use-tls-switch="true"/);
  assert.match(assetsSrc, /data-mqtt-username-input="true"/);
  assert.match(assetsSrc, /data-mqtt-password-input="true"/);
  assert.match(assetsSrc, /data-mqtt-clear-password-btn="true"/);

  // HTTP Pull form + simulator disabled explanation + pull-now button
  assert.match(assetsSrc, /data-http-pull-form="true"/);
  assert.match(assetsSrc, /data-http-pull-url-input="true"/);
  assert.match(assetsSrc, /data-http-pull-interval-input="true"/);
  assert.match(assetsSrc, /data-http-pull-headers-section="true"/);
  assert.match(assetsSrc, /data-add-pull-header-btn="true"/);
  assert.match(assetsSrc, /data-pull-sim-disabled-note=/);
  assert.match(assetsSrc, /disabled=\{devProtocolInput === "http_pull"\}/);
  assert.match(assetsSrc, /data-device-pull-now-btn=\{dev\.device_id\}/);
  assert.match(assetsSrc, /data-conn-pull-now-btn="true"/);
  assert.match(assetsSrc, /data-http-pull-detail-panel="true"/);

  // P2-1: handlePullDeviceNow guards connPullReceipt against stale modal switch
  assert.match(
    assetsSrc,
    /if\s*\(fromConnModal\s*&&\s*connActiveDeviceIdRef\.current\s*===\s*device\.device_id\)\s*\{\s*setConnPullReceipt\(res\);/,
  );
  assert.match(
    assetsSrc,
    /connPullReceipt\s*&&\s*connPullReceipt\.device_id\s*===\s*connData\.device_id/,
  );

  // DashboardView nicely formats http_pull protocol badge
  assert.match(dashboardSrc, /selectedDevice\.protocol === "http_pull"/);

  console.log("PASS: external device ingestion frontend tests (3 protocols, external MQTT broker, HTTP Pull form, public endpoints RBAC & client API)");
}

runTests().catch((err) => {
  console.error("FAIL:", err);
  process.exit(1);
});
