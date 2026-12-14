"""The brainstem's configuration: its pairing from the Keychain, its tuning from the environment."""
from __future__ import annotations

import os
from dataclasses import dataclass
from typing import Optional

from brainstem.credentials import SecretStore, load as load_credentials


@dataclass(frozen=True)
class BrainstemConfig:
    vercel_url: str
    device_id: str
    device_secret: str
    device_type: str = "mac"
    poll_interval_ms: int = 100
    heartbeat_interval_s: int = 15
    token_refresh_s: int = 240
    reconnect_backoff_base: float = 1.0
    reconnect_backoff_max: float = 30.0

    @classmethod
    def load(cls, credentials: Optional[SecretStore] = None) -> "BrainstemConfig":
        """The pairing from the Keychain (``brainstem.credentials``; *credentials*
        stands in for it in tests and CI), the tuning from the environment.
        ValueError when the pairing is missing or unusable."""
        paired = load_credentials(credentials)
        return cls(
            vercel_url=paired.vercel_url,
            device_id=paired.device_id,
            device_secret=paired.device_secret,
            poll_interval_ms=int(os.environ.get("JARVIS_POLL_INTERVAL_MS", "100")),
            heartbeat_interval_s=int(os.environ.get("JARVIS_HEARTBEAT_S", "15")),
            token_refresh_s=int(os.environ.get("JARVIS_TOKEN_REFRESH_S", "240")),
            reconnect_backoff_base=float(os.environ.get("JARVIS_RECONNECT_BACKOFF_BASE", "1.0")),
            reconnect_backoff_max=float(os.environ.get("JARVIS_RECONNECT_BACKOFF_MAX", "30.0")),
        )
