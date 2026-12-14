"""Phase 2 checks: tool registry validation and the agent loop. No network: the LLM is faked."""
import json
import threading
import unittest
from http.server import BaseHTTPRequestHandler, HTTPServer
from types import SimpleNamespace as NS
from unittest.mock import MagicMock, patch

import openai

import agent
import config
from tools import registry


def llm_reply(content=None, tool_calls=()):
    calls = [NS(id=f"c{i}", function=NS(name=n, arguments=a)) for i, (n, a) in enumerate(tool_calls)] or None
    return NS(choices=[NS(message=NS(content=content, tool_calls=calls))])


def fake_client(*replies):
    client = MagicMock()
    client.chat.completions.create.side_effect = list(replies)
    return client


def mock_tool(name="open_application", result="Launch request sent for vscode."):
    fn = MagicMock(return_value=result)
    return patch.dict(registry.REGISTRY, {name: (fn, {"name": ("string", None)})}), fn


class Registry(unittest.TestCase):
    def test_bad_requests_run_nothing(self):
        patcher, fn = mock_tool()
        bad = [
            ("run_shell", '{"command": "rm -rf /"}'),  # tool that doesn't exist
            ("open_application", "not json"),
            ("open_application", '["vscode"]'),
            ("open_application", "{}"),
            ("open_application", '{"name": 5}'),
            ("open_application", '{"name": "vscode", "extra": "x"}'),
        ]
        with patcher:
            for name, args in bad:
                self.assertTrue(registry.call(name, args).startswith("Error"), (name, args))
        fn.assert_not_called()

    def test_valid_call_reaches_the_tool(self):
        patcher, fn = mock_tool()
        with patcher:
            self.assertEqual(registry.call("open_application", '{"name": "vscode"}'), "Launch request sent for vscode.")
        fn.assert_called_once_with(name="vscode")

    def test_crashing_tool_is_contained(self):
        patcher, fn = mock_tool()
        fn.side_effect = RuntimeError("boom")
        with patcher:
            self.assertIn("boom", registry.call("open_application", '{"name": "vscode"}'))

    def test_specs_limit_the_ai_to_approved_names(self):
        spec = {s["function"]["name"]: s["function"]["parameters"]["properties"] for s in registry.SPECS}
        self.assertIn("vscode", spec["open_application"]["name"]["enum"])
        self.assertIn("youtube", spec["open_website"]["name"]["enum"])
        self.assertNotIn("enum", spec["search_web"]["query"])


class SearchWeb(unittest.TestCase):
    def test_query_is_encoded_and_host_is_fixed(self):
        from tools import browser_tools

        with patch("webbrowser.open", return_value=True) as wb:
            browser_tools.search_web("cats & dogs/../evil.com")
        url = wb.call_args.args[0]
        self.assertTrue(url.startswith("https://www.google.com/search?q="))
        self.assertNotIn(" ", url)
        self.assertNotIn("&dogs", url)

    def test_empty_or_huge_query_refused(self):
        from tools import browser_tools

        with patch("webbrowser.open") as wb:
            self.assertIn("1 to 200", browser_tools.search_web("   "))
            self.assertIn("1 to 200", browser_tools.search_web("x" * 201))
            wb.assert_not_called()


class AgentLoop(unittest.TestCase):
    def test_tool_call_then_final_answer(self):
        client = fake_client(
            llm_reply(tool_calls=[("open_application", '{"name": "vscode"}')]),
            llm_reply("I've requested VS Code."),
        )
        patcher, fn = mock_tool()
        with patcher:
            answer = agent.Jarvis(client).handle("open VS Code")
        self.assertEqual(answer, "I've requested VS Code.")
        fn.assert_called_once_with(name="vscode")
        second_request = client.chat.completions.create.call_args_list[1].kwargs["messages"]
        self.assertEqual(second_request[-1], {"role": "tool", "tool_call_id": "c0", "content": "Launch request sent for vscode."})
        self.assertEqual(second_request[-2]["tool_calls"][0]["function"]["name"], "open_application")

    def test_plain_answer_needs_no_tool(self):
        self.assertEqual(agent.Jarvis(fake_client(llm_reply("Hello!"))).handle("hi"), "Hello!")

    def test_invented_tool_is_not_executed(self):
        client = fake_client(llm_reply(tool_calls=[("run_shell", '{"command": "id"}')]), llm_reply("I can't do that."))
        with patch("subprocess.Popen") as popen:
            agent.Jarvis(client).handle("run id")
        popen.assert_not_called()
        tool_msg = client.chat.completions.create.call_args_list[1].kwargs["messages"][-1]
        self.assertIn("unknown tool", tool_msg["content"])

    def test_endless_tool_calls_are_stopped(self):
        looping = llm_reply(tool_calls=[("open_application", '{"name": "vscode"}')])
        client = fake_client(*[looping] * agent.MAX_STEPS)
        patcher, fn = mock_tool()
        with patcher:
            self.assertIn("too many steps", agent.Jarvis(client).handle("loop"))
        self.assertEqual(fn.call_count, agent.MAX_STEPS)

    def test_recent_history_is_sent_and_trimmed(self):
        client = fake_client(*[llm_reply(f"r{i}") for i in range(10)])
        jarvis = agent.Jarvis(client)
        for i in range(10):
            jarvis.handle(f"q{i}")
        sent = client.chat.completions.create.call_args_list[-1].kwargs["messages"]
        self.assertEqual(sent[-1], {"role": "user", "content": "q9"})
        self.assertEqual(sent[-agent.RECENT_MESSAGES - 1 : -1][-2:], [{"role": "user", "content": "q8"}, {"role": "assistant", "content": "r8"}])
        self.assertNotIn({"role": "user", "content": "q0"}, sent)

    def test_api_errors_become_plain_messages_and_leave_no_history(self):
        request = MagicMock()  # stand-ins, so the test doesn't depend on which HTTP library the SDK uses
        auth = openai.AuthenticationError("bad key", response=MagicMock(status_code=401), body=None)
        client = MagicMock()
        client.chat.completions.create.side_effect = auth
        jarvis = agent.Jarvis(client)
        self.assertIn("API key", jarvis.handle("hi"))
        self.assertEqual(jarvis.memory.recent(10), [])
        client.chat.completions.create.side_effect = openai.APIConnectionError(request=request)
        self.assertIn("internet", jarvis.handle("hi"))


class RealSdkAgainstLocalServer(unittest.TestCase):
    """Runs the real OpenAI SDK against a tiny local server shaped like OpenRouter's reply."""

    def test_round_trip(self):
        seen = []

        class Handler(BaseHTTPRequestHandler):
            def do_POST(self):
                body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
                seen.append((self.path, self.headers["Authorization"], body))
                if any(m["role"] == "tool" for m in body["messages"]):
                    message = {"role": "assistant", "content": "VS Code requested."}
                else:
                    message = {"role": "assistant", "content": None, "tool_calls": [
                        {"id": "call_1", "type": "function",
                         "function": {"name": "open_application", "arguments": '{"name": "vscode"}'}}]}
                payload = json.dumps({"id": "x", "object": "chat.completion", "created": 0, "model": body["model"],
                                      "choices": [{"index": 0, "finish_reason": "stop", "message": message}]}).encode()
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(payload)))
                self.end_headers()
                self.wfile.write(payload)

            def log_message(self, *args):
                pass

        server = HTTPServer(("127.0.0.1", 0), Handler)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        client = openai.OpenAI(base_url=f"http://127.0.0.1:{server.server_port}/api/v1", api_key="test-key", max_retries=0)
        patcher, fn = mock_tool()
        with patcher:
            answer = agent.Jarvis(client).handle("open VS Code")
        self.assertEqual(answer, "VS Code requested.")
        fn.assert_called_once_with(name="vscode")
        path, auth, body = seen[0]
        self.assertEqual(path, "/api/v1/chat/completions")
        self.assertEqual(auth, "Bearer test-key")
        self.assertEqual(body["model"], config.MODEL)
        self.assertEqual({t["function"]["name"] for t in body["tools"]}, set(registry.REGISTRY))


if __name__ == "__main__":
    unittest.main()
