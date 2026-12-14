import pytest

from brainstem.config import BrainstemConfig
from brainstem.credentials import MemoryStore

PAIRED = {"device_id": "mac-test", "device_secret": "a" * 64, "vercel_url": "https://jarvis.example.com/"}


def test_config_loads_its_pairing_from_the_store():
    cfg = BrainstemConfig.load(MemoryStore(PAIRED))
    assert (cfg.vercel_url, cfg.device_id, cfg.device_secret, cfg.device_type) == (
        "https://jarvis.example.com", "mac-test", "a" * 64, "mac")


@pytest.mark.parametrize("missing", ["device_id", "device_secret", "vercel_url"])
def test_config_raises_naming_a_missing_account(missing):
    with pytest.raises(ValueError, match=missing):
        BrainstemConfig.load(MemoryStore({k: v for k, v in PAIRED.items() if k != missing}))
