import { describe, it, expect, vi } from "vitest";

vi.stubEnv("JARVIS_MASTER_SECRET", "test-master-secret-at-least-32-bytes-long!!");

describe("deriveDeviceSecret", () => {
  it("derives a 64-char hex string", async () => {
    const { deriveDeviceSecret } = await import("../hkdf");
    const secret = await deriveDeviceSecret("device-abc", 1);
    expect(secret).toHaveLength(64);
    expect(secret).toMatch(/^[0-9a-f]{64}$/);
  });

  it("produces different secrets for different device IDs", async () => {
    const { deriveDeviceSecret } = await import("../hkdf");
    const a = await deriveDeviceSecret("device-abc", 1);
    const b = await deriveDeviceSecret("device-xyz", 1);
    expect(a).not.toBe(b);
  });

  it("produces different secrets for different versions, even from the same master value", async () => {
    const { deriveDeviceSecret } = await import("../hkdf");
    vi.stubEnv("JARVIS_MASTER_SECRET_V2", "test-master-secret-at-least-32-bytes-long!!");
    const v1 = await deriveDeviceSecret("device-abc", 1);
    const v2 = await deriveDeviceSecret("device-abc", 2);
    expect(v1).not.toBe(v2);
    vi.stubEnv("JARVIS_MASTER_SECRET_V2", "");
  });

  it("is deterministic for same inputs", async () => {
    const { deriveDeviceSecret } = await import("../hkdf");
    const a = await deriveDeviceSecret("device-abc", 1);
    const b = await deriveDeviceSecret("device-abc", 1);
    expect(a).toBe(b);
  });
});

describe("versioned master secrets", () => {
  const A = "a".repeat(32);
  const B = "b".repeat(32);

  it("counts the unversioned secret as version 1", async () => {
    const { currentHkdfVersion } = await import("../hkdf");
    expect(currentHkdfVersion({ JARVIS_MASTER_SECRET: A })).toBe(1);
  });

  it("takes the newest configured version", async () => {
    const { currentHkdfVersion } = await import("../hkdf");
    expect(currentHkdfVersion({ JARVIS_MASTER_SECRET: A, JARVIS_MASTER_SECRET_V2: B })).toBe(2);
    expect(currentHkdfVersion({ JARVIS_MASTER_SECRET_V3: A, JARVIS_MASTER_SECRET_V12: B })).toBe(12);
  });

  it("skips a version whose secret is too short", async () => {
    const { currentHkdfVersion } = await import("../hkdf");
    expect(currentHkdfVersion({ JARVIS_MASTER_SECRET: A, JARVIS_MASTER_SECRET_V2: "short" })).toBe(1);
  });

  it("refuses when no version is configured", async () => {
    const { currentHkdfVersion } = await import("../hkdf");
    expect(() => currentHkdfVersion({ JARVIS_MASTER_SECRET: "short" })).toThrow(/no master secret/);
    expect(() => currentHkdfVersion({})).toThrow(/no master secret/);
  });

  it("derives each version from its own secret", async () => {
    const { deriveDeviceSecret } = await import("../hkdf");
    vi.stubEnv("JARVIS_MASTER_SECRET_V2", A);
    const before = await deriveDeviceSecret("device-abc", 2);
    vi.stubEnv("JARVIS_MASTER_SECRET_V2", B);
    expect(await deriveDeviceSecret("device-abc", 2)).not.toBe(before);
    vi.unstubAllEnvs();
  });

  it("refuses to derive a version that has no secret: removing it retires its devices", async () => {
    const { deriveDeviceSecret } = await import("../hkdf");
    await expect(deriveDeviceSecret("device-abc", 7)).rejects.toThrow(/v7 is not configured/);
  });
});
