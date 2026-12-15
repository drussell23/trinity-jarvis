import { bearerMatches } from "./bearer";

export function verifyCron(req: Request): boolean {
  return bearerMatches(req, process.env.CRON_SECRET);
}
