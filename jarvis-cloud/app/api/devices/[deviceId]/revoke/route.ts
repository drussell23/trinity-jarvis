import { requireOperator } from "@/lib/auth/operator";
import { deviceKey, readDevice } from "@/lib/devices/store";
import { getRedis } from "@/lib/redis/client";

export async function POST(
  req: Request,
  { params }: { params: Promise<{ deviceId: string }> },
): Promise<Response> {
  const denied = requireOperator(req);
  if (denied) return denied;
  const { deviceId } = await params;
  const redis = getRedis();
  const device = await readDevice(redis, deviceId);
  if (!device) return new Response("Device not found", { status: 404 });
  device.active = false;
  await redis.set(deviceKey(deviceId), JSON.stringify(device));
  return Response.json({ revoked: true, device_id: deviceId });
}
