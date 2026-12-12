# [Ouroboros] Modified by Ouroboros (op=op-01a162c4-) at 2026-10-22 08:42 UTC
# Reason: `backend/core/prime_client.py` has no corresponding test module. CREATE `tests/test_prime_client.py` containing focused 

import asyncio
import json
import pytest
from unittest.mock import AsyncMock, MagicMock, patch, call
from backend.core.prime_client import (
    PrimeClientConfig,
    CircuitState,
    PrimeStatus,
    TaskProfile,
    PrimeRequest,
    PrimeVisionRequest,
    PrimeResponse,
    CapabilityFetchError,
    PrimeClient,
    get_prime_client,
)


class TestPrimeClientConfig:
    def test_config_defaults(self):
        config = PrimeClientConfig()
        assert config.prime_host == "localhost"
        assert config.prime_port == 8000
        assert config.pool_size == 10
        assert config.connect_timeout == 5.0
        assert config.read_timeout == 300.0
        assert config.total_timeout == 0.0
        assert config.max_retries == 3
        assert config.circuit_failure_threshold == 5
        assert config.circuit_reset_timeout == 30.0
        assert config.health_check_interval == 10.0
        assert config.health_check_timeout == 15.0
        assert config.enable_cloud_fallback is True
        assert config.prefer_local is True
        assert config.prime_vision_port == 8001

    def test_config_base_url(self):
        config = PrimeClientConfig(prime_host="192.168.1.1", prime_port=8080, prime_api_version="v2")
        assert config.base_url == "http://192.168.1.1:8080/v2"

    def test_config_health_url(self):
        config = PrimeClientConfig(prime_host="example.com", prime_port=9000)
        # Default health endpoint
        assert config.health_url == "http://example.com:9000/v1/models"

        # With env override
        with patch.dict("os.environ", {"JARVIS_PRIME_HEALTH_ENDPOINT": "/custom/health"}):
            assert config.health_url == "http://example.com:9000/custom/health"

    def test_config_vision_base_url(self):
        config = PrimeClientConfig(prime_host="10.0.0.1", prime_port=8000, prime_vision_port=8001)
        assert config.vision_base_url == "http://10.0.0.1:8001/v1"



class TestPrimeClient:
    @pytest.mark.asyncio
    async def test_get_prime_client_smoke(self):
        # This should not raise an exception
        client = await get_prime_client()
        assert isinstance(client, PrimeClient)

    @pytest.mark.asyncio
    async def test_initialize_not_already_initialized(self):
        config = PrimeClientConfig()
        client = PrimeClient(config=config)
        
        with patch.object(client, "_health_monitor_loop", new_callable=AsyncMock) as mock_loop:
            await client.initialize()
            assert client._initialized is True
            mock_loop.assert_called_once()

    @pytest.mark.asyncio
    async def test_initialize_already_initialized(self):
        config = PrimeClientConfig()
        client = PrimeClient(config=config)
        client._initialized = True
        
        with patch.object(client, "_health_monitor_loop", new_callable=AsyncMock) as mock_loop:
            await client.initialize()
            mock_loop.assert_not_called()

    @pytest.mark.asyncio
    async def test_generate_success(self):
        config = PrimeClientConfig()
        client = PrimeClient(config=config)
        
        # Mock the internal _execute_request method
        with patch.object(client, "_execute_request", new_callable=AsyncMock) as mock_execute:
            mock_execute.return_value = PrimeResponse(content="test response", request_id="test-id")
            
            result = await client.generate(prompt="test prompt")
            
            assert result.content == "test response"
            assert result.request_id == "test-id"
            mock_execute.assert_called_once()


    @pytest.mark.asyncio
    async def test_generate_with_fallback_success(self):
        config = PrimeClientConfig()
        client = PrimeClient(config=config)
        
        # Mock the internal _execute_request method
        with patch.object(client, "_execute_request", new_callable=AsyncMock) as mock_execute:
            mock_execute.return_value = PrimeResponse(content="test response", request_id="test-id")
            
            result = await client.generate_with_fallback(prompt="test prompt")
            
            assert result.content == "test response"
            assert result.request_id == "test-id"
            mock_execute.assert_called_once()




    @pytest.mark.asyncio
    async def test_send_vision_request_with_error(self):
        config = PrimeClientConfig()
        client = PrimeClient(config=config)
        
        # Mock the internal _execute_request method to raise an exception
        with patch.object(client, "_execute_request", new_callable=AsyncMock) as mock_execute:
            mock_execute.side_effect = Exception("vision error")
            
            with pytest.raises(Exception):
                await client.send_vision_request(
                    image_base64="test-image",
                    prompt="vision prompt"
                )


    @pytest.mark.asyncio
    async def test_fetch_capability_error(self):
        config = PrimeClientConfig()
        client = PrimeClient(config=config)
        
        # Mock the internal _execute_request method to raise an exception
        with patch.object(client, "_execute_request", new_callable=AsyncMock) as mock_execute:
            mock_execute.side_effect = Exception("capability error")
            
            with pytest.raises(CapabilityFetchError):
                await client.fetch_capability()


    @pytest.mark.asyncio
    async def test_update_endpoint_health_check_fails(self):
        config = PrimeClientConfig()
        client = PrimeClient(config=config)
        
        # Mock the internal methods
        with patch.object(client, "_check_health", new_callable=AsyncMock) as mock_check:
            mock_check.return_value = False
            
            with pytest.raises(Exception):
                await client.update_endpoint("new-host", 9000)
