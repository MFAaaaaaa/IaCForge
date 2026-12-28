"""Offline CLI integration with a local chat completion fixture."""
from http.server import BaseHTTPRequestHandler, HTTPServer
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import threading
import unittest

from run import ROOT, RUNS, local_api

HCL = 'resource "aws_s3_bucket" "own_label" { bucket = "offline-test-sample" }'
REPLIES = [
    '{"types":["aws_s3_bucket"],"graph":{"roles":{"bucket":"aws_s3_bucket"},"edges":[]}}',
    HCL,
    '{"types":["aws_s3_bucket","aws_s3_bucket_inventory"]}',
    HCL,
    '{"types":[]}',
]


class Fixture(BaseHTTPRequestHandler):
    def log_message(self, *_):
        pass

    def send(self, data):
        raw = json.dumps(data).encode()
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(raw)))
        self.end_headers()
        self.wfile.write(raw)

    def do_GET(self):
        if self.path == "/unavailable":
            self.send_error(503)
            return
        assert self.path == "/v1/models"
        assert self.headers["Authorization"] == "Bearer fake"
        self.send({"object":"list", "data":[{"id":"fixture","object":"model","created":0,"owned_by":"test"}]})

    def do_POST(self):
        assert self.path == "/v1/chat/completions"
        assert self.headers["Authorization"] == "Bearer fake"
        self.server.calls.append(json.loads(self.rfile.read(int(self.headers["Content-Length"]))))
        text = REPLIES[len(self.server.calls) - 1]
        self.send({"id":"test","object":"chat.completion","created":0,"model":"fixture",
                   "choices":[{"index":0,"finish_reason":"stop",
                               "message":{"role":"assistant","content":text}}],
                   "usage":{"prompt_tokens":12,"completion_tokens":4,"total_tokens":16}})


class Integration(unittest.TestCase):
    def test_service_error(self):
        with HTTPServer(("127.0.0.1", 0), Fixture) as server:
            thread = threading.Thread(target=server.handle_request, daemon=True)
            thread.start()
            with self.assertRaisesRegex(RuntimeError, "HTTP 503"):
                local_api(server.server_port, "/unavailable")
            thread.join(timeout=5)

    def test_loopback_and_resume(self):
        RUNS.mkdir(exist_ok=True)
        with tempfile.TemporaryDirectory(prefix="check-", dir=RUNS) as folder:
            root = Path(folder)
            with HTTPServer(("127.0.0.1", 0), Fixture) as server:
                server.calls = []
                thread = threading.Thread(target=server.serve_forever, daemon=True)
                thread.start()
                cmd = [sys.executable, "-B", "-S", "run.py", root.name, "--model", "fixture",
                       "--port", str(server.server_port), "--rows", "274", "275", "1"]
                env = dict(os.environ, VLLM_API_KEY="fake", NO_PROXY="127.0.0.1", no_proxy="127.0.0.1")
                try:
                    subprocess.run(cmd, check=True, cwd=ROOT, env=env, timeout=45)
                finally:
                    server.shutdown()
                    thread.join()
            self.assertEqual(["response_format" in c for c in server.calls], [True,False,True,False,True])
            for payload in server.calls:
                self.assertEqual(payload["chat_template_kwargs"], {"enable_thinking": False})
                self.assertNotIn("extra_body", payload)
                self.assertEqual([payload[k] for k in ("temperature", "top_p", "seed", "max_tokens")],
                                 [0.2, 0.95, 42, 4096])
            self.assertIn("Optional role graph", server.calls[1]["messages"][1]["content"])
            self.assertNotIn("Optional role graph", server.calls[3]["messages"][1]["content"])
            self.assertEqual((root/"hcl/274/main.tf").read_text().strip(), HCL)
            self.assertFalse((root/"hcl/275/main.tf").exists())
            self.assertEqual(json.loads((root/"275.json").read_text())["missing"], ["aws_s3_bucket_inventory"])
            self.assertEqual(json.loads((root/"001.json").read_text())["status"], "invalid_plan")
            subprocess.run(cmd, check=True, cwd=ROOT, env=env, timeout=30)
            changed = subprocess.run(cmd+["--max-tokens", "2000"], capture_output=True, cwd=ROOT, env=env)
            self.assertIn(b"Run inputs changed", changed.stderr)
            score = [sys.executable, "-B", "-S", "score.py", root.name]
            result = json.loads(subprocess.check_output(score, cwd=ROOT, timeout=240))
            self.assertEqual(result["typed"], 2)
            self.assertEqual(result["graph"], 1)
            self.assertEqual(result["type_covered"], 1)
            self.assertEqual(result["pending"], 0)
            self.assertEqual(result["percent"]["type_covered"], 33.33)
            self.assertEqual(result["tokens"], {"input":60,"output":20})
            self.assertEqual(result["validate"], 2)
            self.assertEqual(result["plan"], 2)
            self.assertEqual(result["strict"], 0)
            self.assertEqual(result, json.loads(subprocess.check_output(score, cwd=ROOT, timeout=30)))


if __name__ == "__main__":
    unittest.main()
