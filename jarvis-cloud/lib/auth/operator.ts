import { bearerMatches } from "./bearer";

/**
 * The operator's credential: `Authorization: Bearer <JARVIS_OPERATOR_TOKEN>`.
 *
 * It guards what only the owner may do (issue pairing codes, list and revoke
 * devices). The dashboard's session cookie is not a credential: its sign-in is
 * not built, and any cookie value passes the page proxy.
 */
export function verifyOperator(req: Request): boolean {
  return bearerMatches(req, process.env.JARVIS_OPERATOR_TOKEN);
}

/** A 401 for a request without the operator's credential; null when it has it. */
export function requireOperator(req: Request): Response | null {
  return verifyOperator(req) ? null : new Response("Unauthorized", { status: 401 });
}
