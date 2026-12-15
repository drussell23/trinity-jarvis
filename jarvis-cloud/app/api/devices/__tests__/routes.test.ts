import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { MIN_SECRET_LENGTH } from "@/lib/auth/bearer";

/** Redis as a plain map: enough for the device and pairing keys these routes touch. */
const store = new Map<string, unknown>();
const redis = {
  get: vi.fn(async (key: string) => store.get(key) ?? null),
  set: vi.fn(async (key: string, value: unknown) => { store.set(key, value); return "OK"; }),
  del: vi.fn(async (key: string) => (store.delete(key) ? 1 : 0)),
};
vi.mock("@/lib/redis/client", () => ({ getRedis: () => redis }));

/** Tokens are made at run time, so no token-shaped literal sits in the tree. */
const TOKEN = "o".repeat(MIN_SECRET_LENGTH + 8);
const WRONG = "w".repeat(MIN_SECRET_LENGTH + 8);
const AS_OPERATOR = { Authorization: `Bearer ${TOKEN}` };
const params = (deviceId: string) => ({ params: Promise.resolve({ deviceId }) });

function post(body: unknown, headers: Record<string, string> = {}): Request {
  return new Request("https://cloud.test/api", {
    method: "POST", body: JSON.stringify(body), headers: { "Content-Type": "application/json", ...headers },
  });
}

async function issueCode(deviceType = "iphone"): Promise<string> {
  const { POST } = await import("../pairing-code/route");
  const res = await POST(post({ device_type: deviceType }, AS_OPERATOR));
  expect(res.status).toBe(200);
  return ((await res.json()) as { pairing_code: string }).pairing_code;
}

async function pair(code: string, deviceId = "phone-1"): Promise<Response> {
  const { POST } = await import("../pair/route");
  return POST(post({ pairing_code: code, device_id: deviceId, device_type: "iphone", device_name: "Phone" }));
}

beforeEach(() => {
  store.clear();
  vi.stubEnv("JARVIS_OPERATOR_TOKEN", TOKEN);
  vi.stubEnv("JARVIS_MASTER_SECRET", "v1-master-secret-at-least-32-bytes-long!!");
});
afterEach(() => vi.unstubAllEnvs());

describe("POST /api/devices/pairing-code", () => {
  it.each([[{}], [{ Authorization: `Bearer ${WRONG}` }]])(
    "refuses without the operator's token",
    async (headers) => {
      const { POST } = await import("../pairing-code/route");
      expect((await POST(post({ device_type: "iphone" }, headers))).status).toBe(401);
      expect(redis.set).not.toHaveBeenCalledWith(expect.stringMatching(/^pairing:/), expect.anything(), expect.anything());
    },
  );

  it("refuses a device type that cannot pair", async () => {
    const { POST } = await import("../pairing-code/route");
    expect((await POST(post({ device_type: "toaster" }, AS_OPERATOR))).status).toBe(400);
  });

  it("issues a code that is never cached and expires", async () => {
    const { POST } = await import("../pairing-code/route");
    const res = await POST(post({ device_type: "mac" }, AS_OPERATOR));
    const body = (await res.json()) as { pairing_code: string; expires_in_s: number };
    expect(res.headers.get("Cache-Control")).toBe("no-store");
    expect(body.pairing_code).toMatch(/^[A-Z0-9]{8}$/);
    expect(body.expires_in_s).toBeGreaterThan(0);
    expect(store.has(`pairing:${body.pairing_code}`)).toBe(true);
  });
});

describe("POST /api/devices/pair", () => {
  it("pairs with an issued code, once", async () => {
    const code = await issueCode();
    expect((await pair(code)).status).toBe(200);
    expect((await pair(code, "phone-2")).status).toBe(401);
  });

  it("records the newest master secret's version and hands out its secret", async () => {
    vi.stubEnv("JARVIS_MASTER_SECRET_V2", "v2-master-secret-at-least-32-bytes-long!!");
    const { deriveDeviceSecret } = await import("@/lib/auth/hkdf");
    const res = await pair(await issueCode());
    const body = (await res.json()) as { device_secret: string };
    expect(JSON.parse(store.get("device:phone-1") as string).hkdf_version).toBe(2);
    expect(body.device_secret).toBe(await deriveDeviceSecret("phone-1", 2));
  });

  it("re-pairing after a rotation gives the device a new secret", async () => {
    const first = (await (await pair(await issueCode())).json()) as { device_secret: string };
    vi.stubEnv("JARVIS_MASTER_SECRET_V2", "v2-master-secret-at-least-32-bytes-long!!");
    const second = (await (await pair(await issueCode())).json()) as { device_secret: string };
    expect(second.device_secret).not.toBe(first.device_secret);
  });

  it("refuses a revoked device and leaves the code unspent", async () => {
    expect((await pair(await issueCode())).status).toBe(200);
    const { POST: revoke } = await import("../[deviceId]/revoke/route");
    expect((await revoke(post({}, AS_OPERATOR), params("phone-1"))).status).toBe(200);
    const code = await issueCode();
    expect((await pair(code)).status).toBe(403);
    expect(JSON.parse(store.get("device:phone-1") as string).active).toBe(false);
    expect(store.has(`pairing:${code}`)).toBe(true);
  });

  it("refuses a device type that cannot pair", async () => {
    const { POST } = await import("../pair/route");
    const res = await POST(post({ pairing_code: await issueCode(), device_id: "x", device_type: "toaster", device_name: "X" }));
    expect(res.status).toBe(400);
  });
});

describe("operator-only device routes", () => {
  it("revoke refuses without the token and changes nothing", async () => {
    expect((await pair(await issueCode())).status).toBe(200);
    const { POST: revoke } = await import("../[deviceId]/revoke/route");
    expect((await revoke(post({}), params("phone-1"))).status).toBe(401);
    expect(JSON.parse(store.get("device:phone-1") as string).active).toBe(true);
  });

  it("the device list refuses without the token and lists with it", async () => {
    expect((await pair(await issueCode())).status).toBe(200);
    const { GET } = await import("../route");
    expect((await GET(new Request("https://cloud.test/api/devices"))).status).toBe(401);
    const res = await GET(new Request("https://cloud.test/api/devices", { headers: AS_OPERATOR }));
    const body = (await res.json()) as { devices: { device_id: string }[] };
    expect(body.devices.map((d) => d.device_id)).toEqual(["phone-1"]);
  });
});
