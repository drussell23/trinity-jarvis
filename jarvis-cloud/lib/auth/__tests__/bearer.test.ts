import { afterEach, describe, expect, it, vi } from "vitest";
import { MIN_SECRET_LENGTH, bearerMatches } from "../bearer";
import { verifyCron } from "../cron";
import { requireOperator, verifyOperator } from "../operator";

const SECRET = "s".repeat(MIN_SECRET_LENGTH);

function request(authorization?: string): Request {
  const headers: Record<string, string> = authorization === undefined ? {} : { Authorization: authorization };
  return new Request("https://cloud.test/api", { headers });
}

afterEach(() => vi.unstubAllEnvs());

describe("bearerMatches", () => {
  it("accepts the exact secret", () => {
    expect(bearerMatches(request(`Bearer ${SECRET}`), SECRET)).toBe(true);
  });

  it.each([
    ["no header", undefined],
    ["another secret", `Bearer ${"t".repeat(MIN_SECRET_LENGTH)}`],
    ["the secret with a suffix", `Bearer ${SECRET}x`],
    ["another scheme", `Basic ${SECRET}`],
    ["a scheme as long as Bearer", `Tokens ${SECRET}`],
    ["the scheme in lower case", `bearer ${SECRET}`],
    ["the bare secret", SECRET],
  ])("refuses %s", (_name, header) => {
    expect(bearerMatches(request(header), SECRET)).toBe(false);
  });

  it("matches nothing when the secret is unset, even the word undefined", () => {
    expect(bearerMatches(request("Bearer undefined"), undefined)).toBe(false);
    expect(bearerMatches(request("Bearer "), "")).toBe(false);
  });

  it("matches nothing when the secret is shorter than the minimum", () => {
    const short = "s".repeat(MIN_SECRET_LENGTH - 1);
    expect(bearerMatches(request(`Bearer ${short}`), short)).toBe(false);
  });
});

describe("the checks built on it", () => {
  it.each([["unset", undefined], ["empty", ""]])(
    "cron refuses every request while CRON_SECRET is %s",
    (_name, value) => {
      vi.stubEnv("CRON_SECRET", value);
      expect(verifyCron(request("Bearer undefined"))).toBe(false);
      expect(verifyCron(request("Bearer "))).toBe(false);
    },
  );

  it("cron accepts its own secret", () => {
    vi.stubEnv("CRON_SECRET", SECRET);
    expect(verifyCron(request(`Bearer ${SECRET}`))).toBe(true);
  });

  it("the operator check reads JARVIS_OPERATOR_TOKEN, not the cron secret", () => {
    vi.stubEnv("CRON_SECRET", SECRET);
    vi.stubEnv("JARVIS_OPERATOR_TOKEN", "o".repeat(MIN_SECRET_LENGTH));
    expect(verifyOperator(request(`Bearer ${SECRET}`))).toBe(false);
    expect(verifyOperator(request(`Bearer ${"o".repeat(MIN_SECRET_LENGTH)}`))).toBe(true);
  });

  it("requireOperator answers 401 without the token and nothing with it", () => {
    vi.stubEnv("JARVIS_OPERATOR_TOKEN", SECRET);
    expect(requireOperator(request())?.status).toBe(401);
    expect(requireOperator(request(`Bearer ${SECRET}`))).toBeNull();
  });
});
