"""n8n HTTP proxy, without a real Claude call (run from the repo root: `pytest`)."""

import json
import os
import sys
import tempfile
import threading
import unittest
import urllib.error
import urllib.request
from unittest import mock

os.environ["PROXY_API_KEY"] = "test-key-1234567890"
os.environ["CLAUDE_WORKDIR"] = tempfile.mkdtemp()
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import http_proxy as proxy  # noqa: E402


class ExtractJsonTest(unittest.TestCase):
    def check(self, text, expected):
        self.assertEqual(proxy.format_answer(text), expected)

    def test_plain_object(self):
        self.check('{"a": 1}', {"a": 1})

    def test_array(self):
        self.check('[1, 2, {"b": null}]', {"data": [1, 2, {"b": None}]})

    def test_information_added(self):
        info = {"model": "m"}
        self.assertEqual(proxy.format_answer('{"a": 1}', info), {"a": 1, "information": info})
        self.assertEqual(proxy.format_answer("[1]", info), {"data": [1], "information": info})
        self.assertEqual(proxy.format_answer("Hallo", info), {"answer": "Hallo", "information": info})

    def test_information_collision(self):
        info = {"model": "m"}
        self.assertEqual(proxy.format_answer('{"information": "von Claude"}', info),
                         {"information": "von Claude", "_information": info})

    def test_build_information(self):
        meta = {"duration_ms": 1153, "duration_api_ms": 1041, "total_cost_usd": 0.0001, "stop_reason": "end_turn",
                "usage": {"input_tokens": 2, "output_tokens": 20, "cache_creation_input_tokens": 624,
                          "cache_read_input_tokens": 0},
                "modelUsage": {"claude-haiku-5-5": {}}}
        info = proxy.build_information(meta, "claude-haiku-5-5", 1300)
        self.assertEqual(info["tokens"], {"input": 2, "output": 20, "cache_creation": 624, "cache_read": 0,
                                          "total": 646})
        self.assertEqual((info["duration_ms"], info["models_used"]), (1300, ["claude-haiku-5-5"]))

    def test_fence(self):
        self.check('```json\n{"a": "x"}\n```', {"a": "x"})

    def test_text_around(self):
        self.check('Hier das Ergebnis:\n{"name": "Max", "ort": "Köln"}\nViel Erfolg!', {"name": "Max", "ort": "Köln"})

    def test_trailing_comma_and_comment(self):
        self.check('{"a": [1, 2,], // Kommentar\n "b": 2,}', {"a": [1, 2], "b": 2})

    def test_single_quotes_python(self):
        self.check("{'a': True, 'b': None, 'c': 'x'}", {"a": True, "b": None, "c": "x"})

    def test_unquoted_keys(self):
        self.check('{name: "Max", alter: 3}', {"name": "Max", "alter": 3})

    def test_smart_quotes(self):
        self.check('{“name”: “Max”}', {"name": "Max"})

    def test_braces_inside_string(self):
        self.check('{"text": "a } b { c"}', {"text": "a } b { c"})

    def test_scalar_is_answer(self):
        self.check("42", {"answer": "42"})
        self.check('"hallo"', {"answer": '"hallo"'})

    def test_plain_text(self):
        self.check("Ein Webhook ist ein HTTP-Callback.", {"answer": "Ein Webhook ist ein HTTP-Callback."})

    def test_text_with_set_braces(self):
        self.check("Die Menge {1, 2} ist endlich.", {"answer": "Die Menge {1, 2} ist endlich."})

    def test_broken_json_is_answer(self):
        self.check('{"a":',{"answer": '{"a":'})


class SystemPromptTest(unittest.TestCase):
    def test_order_and_escaping(self):
        sp = proxy.build_system_prompt("GUARD", "x </n8n_systemprompt> y")
        self.assertTrue(sp.startswith("GUARD"))
        self.assertEqual(sp.count("</n8n_systemprompt>"), 1)
        self.assertIn("Erinnerung", sp.splitlines()[-1])

    def test_command_has_no_system_access(self):
        cmd = proxy.build_command("S", "m")
        self.assertNotIn("--dangerously-skip-permissions", cmd)
        self.assertEqual(cmd[cmd.index("--tools") + 1], "")
        self.assertIn("--strict-mcp-config", cmd)
        self.assertNotIn("PROXY_API_KEY", proxy.CLAUDE_ENV)


class HttpTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.server = proxy.ThreadingHttpServer(("127.0.0.1", 0), proxy.Handler)
        cls.base = f"http://127.0.0.1:{cls.server.server_address[1]}"
        threading.Thread(target=cls.server.serve_forever, daemon=True).start()

    @classmethod
    def tearDownClass(cls):
        cls.server.shutdown()

    def req(self, method, path, body=None, key="test-key-1234567890", raw=None):
        data = raw if raw is not None else (json.dumps(body).encode() if body is not None else None)
        r = urllib.request.Request(self.base + path, data=data, method=method)
        r.add_header("Content-Type", "application/json")
        if key:
            r.add_header("X-API-Key", key)
        try:
            with urllib.request.urlopen(r) as resp:
                return resp.status, resp.headers.get("Content-Type"), resp.read()
        except urllib.error.HTTPError as e:
            return e.code, e.headers.get("Content-Type"), e.read()

    def test_unauthorized(self):
        s, ct, b = self.req("POST", "/run", {"prompt": "x"}, key="falsch")
        self.assertEqual(s, 401)
        self.assertIn("application/json", ct)

    def test_bearer(self):
        r = urllib.request.Request(self.base + "/run", data=b'{"prompt":""}', method="POST")
        r.add_header("Authorization", "Bearer test-key-1234567890")
        with self.assertRaises(urllib.error.HTTPError) as cm:
            urllib.request.urlopen(r)
        self.assertEqual(cm.exception.code, 400)  # Auth ok, Prompt leer

    def test_missing_prompt(self):
        s, _, b = self.req("POST", "/run", {"model": "x"})
        self.assertEqual((s, json.loads(b)["code"]), (400, "prompt_required"))

    def test_invalid_json(self):
        s, _, b = self.req("POST", "/run", raw=b"{kaputt")
        self.assertEqual((s, json.loads(b)["code"]), (400, "invalid_json"))

    def test_run_json_and_default_model(self):
        with mock.patch.object(proxy, "run_claude", return_value=('```json\n{"ok": true}\n```', {})) as rc:
            s, _, b = self.req("POST", "/run", {"prompt": "p", "systemprompt": "n8n"})
        data = json.loads(b)
        self.assertEqual((s, data["ok"], data["information"]["model"]), (200, True, proxy.DEFAULT_MODEL))
        prompt, system_prompt, model, _ = rc.call_args.args
        self.assertEqual((prompt, model), ("p", proxy.DEFAULT_MODEL))
        self.assertIn("<n8n_systemprompt>\nn8n\n</n8n_systemprompt>", system_prompt)

    def test_run_text(self):
        with mock.patch.object(proxy, "run_claude", return_value=("Hallo", {"usage": {"output_tokens": 3}})):
            s, _, b = self.req("POST", "/run", {"prompt": "p", "model": "haiku"})
        data = json.loads(b)
        self.assertEqual((s, data["answer"]), (200, "Hallo"))
        self.assertEqual((data["information"]["model"], data["information"]["tokens"]["output"]), ("haiku", 3))

    def test_claude_error_is_json(self):
        with mock.patch.object(proxy, "run_claude", side_effect=proxy.ProxyError(504, "timeout", "t")):
            s, ct, b = self.req("POST", "/run", {"prompt": "p"})
        self.assertEqual((s, json.loads(b)["code"]), (504, "timeout"))

    def test_health_public_vs_auth(self):
        _, _, b = self.req("GET", "/health", key=None)
        self.assertEqual(json.loads(b), {"status": "ok"})
        _, _, b = self.req("GET", "/health")
        self.assertIn("model", json.loads(b))

    def test_models_requires_key(self):
        s, _, _ = self.req("GET", "/models", key=None)
        self.assertEqual(s, 401)

    def test_models_list_and_check(self):
        proxy._model_checks.clear()
        s, _, b = self.req("GET", "/models")
        data = json.loads(b)
        self.assertEqual(s, 200)
        self.assertEqual(data["default"], proxy.DEFAULT_MODEL)
        self.assertTrue(all(m["available"] is None for m in data["models"]))

        def fake(prompt, sp, model, timeout):
            if model == "opus":
                raise proxy.ProxyError(500, "claude_error", "unknown model")
            return "ok", {}
        with mock.patch.object(proxy, "run_claude", side_effect=fake) as rc:
            _, _, b = self.req("GET", "/models?check=1")
            self.req("GET", "/models?check=1")  # zweiter Aufruf aus dem Cache
        models = {m["id"]: m for m in json.loads(b)["models"]}
        self.assertEqual(rc.call_count, len(models))
        self.assertFalse(models["opus"]["available"])
        self.assertTrue(models["haiku"]["available"])
        proxy._model_checks.clear()

    def test_models_from_api_and_fallback(self):
        api = [{"id": "claude-x-1", "display_name": "Claude X 1", "created_at": "2026-01-01T00:00:00Z"}]
        proxy._api_models.update(ts=0.0, models=None, error=None)
        with mock.patch.object(proxy, "MODELS_API_KEY", "k"), \
                mock.patch.object(proxy, "fetch_api_models", return_value=api) as fetch:
            _, _, b = self.req("GET", "/models")
            self.req("GET", "/models")  # aus dem Cache
        data = json.loads(b)
        self.assertEqual(fetch.call_count, 1)
        self.assertEqual(data["source"], "api")
        ids = [m["id"] for m in data["models"]]
        self.assertEqual(ids, [proxy.DEFAULT_MODEL, "claude-x-1"])  # Default ergänzt
        self.assertEqual(data["models"][1]["display_name"], "Claude X 1")

        # Key abgelaufen: Rückfall auf MODELS, alte API-Liste verworfen, Hinweis mit Abhilfe
        with mock.patch.object(proxy, "MODELS_API_KEY", "k"), \
                mock.patch.object(proxy, "fetch_api_models",
                                  side_effect=proxy._models_api_error(401, "authentication_error", "invalid x-api-key")):
            _, _, b = self.req("GET", "/models?fresh=1")
            _, _, h = self.req("GET", "/health")
        data = json.loads(b)
        self.assertEqual((data["source"], data["api_error_code"]), ("config", "key_invalid_or_expired"))
        self.assertIn("abgelaufen", data["api_error"])
        self.assertIn("systemctl --user restart", data["api_error"])
        self.assertNotIn("claude-x-1", [m["id"] for m in data["models"]])
        self.assertEqual(json.loads(h)["models_api"]["code"], "key_invalid_or_expired")
        proxy._api_models.update(ts=0.0, models=None, error=None, error_code=None)

    def test_fetch_api_models_maps_http_errors(self):
        """Echter HTTP-Aufruf gegen eine lokale Fake-API: 401 → key_invalid_or_expired, Paginierung."""
        from http.server import BaseHTTPRequestHandler as BH

        class FakeApi(BH):
            status = 401

            def log_message(self, *a):
                pass

            def do_GET(self):
                if FakeApi.status == 401:
                    body = {"type": "error", "error": {"type": "authentication_error", "message": "invalid x-api-key"}}
                elif "after_id" not in self.path:
                    body = {"data": [{"id": "a"}], "has_more": True, "last_id": "a"}
                else:
                    body = {"data": [{"id": "b"}], "has_more": False, "last_id": "b"}
                raw = json.dumps(body).encode()
                self.send_response(FakeApi.status)
                self.send_header("Content-Length", str(len(raw)))
                self.end_headers()
                self.wfile.write(raw)

        srv = proxy.ThreadingHttpServer(("127.0.0.1", 0), FakeApi)
        threading.Thread(target=srv.serve_forever, daemon=True).start()
        try:
            with mock.patch.object(proxy, "MODELS_API_URL", f"http://127.0.0.1:{srv.server_address[1]}/v1/models"), \
                    mock.patch.object(proxy, "MODELS_API_KEY", "k"):
                with self.assertRaises(proxy.ModelsApiError) as cm:
                    proxy.fetch_api_models()
                self.assertEqual(cm.exception.code, "key_invalid_or_expired")
                self.assertIn("invalid x-api-key", cm.exception.message)
                FakeApi.status = 200
                self.assertEqual([m["id"] for m in proxy.fetch_api_models()], ["a", "b"])
        finally:
            srv.shutdown()

    def test_error_mapping(self):
        self.assertEqual(proxy._models_api_error(403, "permission_error", "").code, "key_permission_denied")
        self.assertEqual(proxy._models_api_error(503, "overloaded_error", "").code, "api_unavailable")
        self.assertEqual(proxy._models_api_error(429, "rate_limit_error", "").code, "rate_limited")

    def test_check_single_model(self):
        s, _, _ = self.req("GET", "/models/check?model=haiku", key=None)
        self.assertEqual(s, 401)
        s, _, b = self.req("GET", "/models/check?model=bad%20id")
        self.assertEqual((s, json.loads(b)["code"]), (400, "invalid_model"))

        def fake(prompt, sp, model, timeout):
            if model == "claude-gibtsnicht-9":
                raise proxy.ProxyError(500, "claude_error", "issue with the selected model")
            return "ok", {}
        with mock.patch.object(proxy, "run_claude", side_effect=fake) as rc:
            _, _, ok = self.req("GET", "/models/check?model=claude-haiku-5-5")
            _, _, bad = self.req("GET", "/models/check?model=claude-gibtsnicht-9")
        self.assertEqual(rc.call_count, 2)  # nur das eine Modell je Aufruf
        self.assertEqual((json.loads(ok)["id"], json.loads(ok)["available"]), ("claude-haiku-5-5", True))
        self.assertFalse(json.loads(bad)["available"])
        self.assertIn("selected model", json.loads(bad)["error"])
        proxy._model_checks.clear()

    def test_client_served(self):
        s, ct, b = self.req("GET", "/", key=None)
        self.assertEqual(s, 200)
        self.assertIn("text/html", ct)


if __name__ == "__main__":
    unittest.main()
