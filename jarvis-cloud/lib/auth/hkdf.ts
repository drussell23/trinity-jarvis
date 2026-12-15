import { hkdf } from "crypto";
import { promisify } from "util";
import { MIN_SECRET_LENGTH } from "./bearer";

const hkdfAsync = promisify(hkdf);

/** Version 1's master secret may also be set under this unversioned name. */
const LEGACY_MASTER_ENV = "JARVIS_MASTER_SECRET";
const VERSIONED_MASTER_ENV = /^JARVIS_MASTER_SECRET_V([1-9]\d*)$/;

type Env = Record<string, string | undefined>;

function masterSecretFor(version: number, env: Env): string | undefined {
  const versioned = env[`${LEGACY_MASTER_ENV}_V${version}`];
  return versioned ?? (version === 1 ? env[LEGACY_MASTER_ENV] : undefined);
}

function usable(secret: string | undefined): secret is string {
  return !!secret && secret.length >= MIN_SECRET_LENGTH;
}

/**
 * The newest HKDF version whose master secret is configured: new pairings use it.
 *
 * Rotation (design 4.8): set JARVIS_MASTER_SECRET_V<n+1>, re-pair each device
 * (its record moves to the new version), then remove the old secret, which
 * retires every device still on it.
 */
export function currentHkdfVersion(env: Env = process.env): number {
  const versions = Object.keys(env)
    .map((key) => VERSIONED_MASTER_ENV.exec(key))
    .filter((found): found is RegExpExecArray => found !== null)
    .map((found) => Number(found[1]));
  versions.push(1);
  const configured = versions.filter((v) => usable(masterSecretFor(v, env)));
  if (configured.length === 0) {
    throw new Error(
      `no master secret configured: set ${LEGACY_MASTER_ENV}_V<n> (at least ${MIN_SECRET_LENGTH} bytes)`,
    );
  }
  return Math.max(...configured);
}

/**
 * Derive a per-device secret from the version's master secret using RFC 5869 HKDF-SHA256.
 *
 * Extract:  salt = "jarvis-hkdf-salt-v1"
 * Expand:   info = "jarvis-device-v{version}:{deviceId}"
 * Output:   32 bytes → 64-char hex string
 */
export async function deriveDeviceSecret(
  deviceId: string,
  version: number,
): Promise<string> {
  const masterSecret = masterSecretFor(version, process.env);
  if (!usable(masterSecret)) {
    throw new Error(
      `master secret v${version} is not configured (at least ${MIN_SECRET_LENGTH} bytes)`,
    );
  }

  const okm = await hkdfAsync(
    "sha256",
    Buffer.from(masterSecret, "utf-8"),
    Buffer.from("jarvis-hkdf-salt-v1", "utf-8"),
    Buffer.from(`jarvis-device-v${version}:${deviceId}`, "utf-8"),
    32,
  );

  return Buffer.from(okm).toString("hex");
}
