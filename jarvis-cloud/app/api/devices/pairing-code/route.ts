import { requireOperator } from "@/lib/auth/operator";
import { PAIRING_TTL, generatePairingCode } from "@/lib/auth/pairing";
import { DEVICE_TYPES, isDeviceType } from "@/lib/routing/types";

/** Who issued a code: the operator's token is the only issuer. */
const ISSUER = "operator-token";

/**
 * Issue a one-time pairing code for a device of the given type.
 * Body: `{ "device_type": "iphone" }`. Operator only.
 */
export async function POST(req: Request): Promise<Response> {
  const denied = requireOperator(req);
  if (denied) return denied;
  const body = (await req.json().catch(() => ({}))) as { device_type?: unknown };
  if (!isDeviceType(body.device_type)) {
    return new Response(`device_type must be one of: ${DEVICE_TYPES.join(", ")}`, { status: 400 });
  }
  const code = await generatePairingCode(ISSUER, body.device_type);
  return Response.json(
    { pairing_code: code, expires_in_s: PAIRING_TTL },
    { headers: { "Cache-Control": "no-store" } },
  );
}
