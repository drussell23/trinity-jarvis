import type { getRedis } from "../redis/client";
import type { DeviceRecord } from "../routing/types";

type Redis = ReturnType<typeof getRedis>;

export const deviceKey = (deviceId: string): string => `device:${deviceId}`;

/** A device's stored record, or null when it never paired. */
export async function readDevice(redis: Redis, deviceId: string): Promise<DeviceRecord | null> {
  const raw = await redis.get(deviceKey(deviceId));
  if (!raw) return null;
  return typeof raw === "string" ? (JSON.parse(raw) as DeviceRecord) : (raw as DeviceRecord);
}
