import json
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest import IsolatedAsyncioTestCase
from unittest.mock import AsyncMock, patch

from fastapi import Request, Response

from quant.dashboard.hosted import private
from quant.query_cli import CliUsageError, client_config


class HostedTests(IsolatedAsyncioTestCase):
    async def call(self, method, headers, status):
        auth = ("https://quant.test", "127.0.0.1:8001", b"Basic abc", b"Bearer xyz")
        request = Request(
            dict(
                type="http",
                method=method,
                headers=[(b"host", b"quant.test"), *headers],
                app=SimpleNamespace(state=SimpleNamespace(auth=auth)),
            )
        )
        downstream = AsyncMock(return_value=Response())
        with patch.dict("os.environ", {"QUANT_PROXY_CLIENTS": ""}):
            response = await private(request, downstream)
        self.assertEqual(response.status_code, status)
        self.assertEqual(downstream.await_count, int(status == 200))
        if method == "POST" and status == 200:
            self.assertTrue(request.state.owner_write)

    async def test_owner_boundary(self):
        basic = [(b"authorization", b"Basic abc")]
        api = [(b"authorization", b"Bearer xyz")]
        await self.call("GET", [], 401)
        await self.call("GET", basic + api, 401)
        await self.call("GET", basic, 200)
        await self.call("POST", basic, 403)
        await self.call("POST", basic + [(b"origin", b"https://other.test")], 403)
        await self.call("POST", basic + [(b"origin", b"https://quant.test")], 200)
        await self.call("POST", api, 200)
        await self.call("GET", api + [(b"tailscale-funnel-request", b"1")], 403)

    def test_never_forward_owner_credentials_to_a_url_override(self):
        self.assertIsNone(client_config("https://elsewhere.test/api/alpha", 10).token)

    def test_client_requires_private_file_and_secure_transport(self):
        with TemporaryDirectory() as tmp:
            path = Path(tmp, "client.json")
            token = "x" * 32
            with patch.dict("os.environ", {"QUANT_CLIENT_CONFIG": str(path)}):
                for url in ("http://example.test", "https://example.test"):
                    path.write_text(json.dumps({"url": url, "token": token}))
                    path.chmod(0o644)
                    with self.assertRaises(CliUsageError):
                        client_config(None, 30)
                    path.chmod(0o600)
                    if url.startswith("https:"):
                        config = client_config(None, 30)
                        self.assertEqual(config.token, token)
                        self.assertNotIn(token, repr(config))
                    else:
                        with self.assertRaises(ValueError):
                            client_config(None, 30)
