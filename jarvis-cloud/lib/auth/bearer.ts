import { createHash, timingSafeEqual } from "crypto";

/** The shortest shared secret any check here accepts, in bytes (the master secret's rule too). */
export const MIN_SECRET_LENGTH = 32;

const BEARER_PREFIX = "Bearer ";

function digest(value: string): Buffer {
  return createHash("sha256").update(value, "utf-8").digest();
}

/**
 * True when the request carries `Authorization: Bearer <expected>`.
 *
 * An unset or short secret matches nothing, so a missing variable fails closed
 * (a plain string compare once let `Bearer undefined` through). The compare is
 * over fixed-length digests, so its timing says nothing about the secret.
 */
export function bearerMatches(req: Request, expected: string | undefined): boolean {
  if (!expected || expected.length < MIN_SECRET_LENGTH) return false;
  const header = req.headers.get("Authorization") ?? "";
  if (!header.startsWith(BEARER_PREFIX)) return false;
  return timingSafeEqual(digest(header.slice(BEARER_PREFIX.length)), digest(expected));
}
