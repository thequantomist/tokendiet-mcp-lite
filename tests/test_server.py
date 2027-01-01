"""End-to-end stdio JSON-RPC tests for tokendiet-mcp-lite."""

from __future__ import annotations

import json
import pathlib
import subprocess
import sys
import tempfile
import unittest

PKG_ROOT = pathlib.Path(__file__).resolve().parent.parent
SERVER_FILE = PKG_ROOT / "tokendiet_mcp_lite" / "server.py"


def _send_ndjson(proc: subprocess.Popen[bytes], payload: dict) -> None:
    assert proc.stdin is not None
    proc.stdin.write((json.dumps(payload) + "\n").encode("utf-8"))
    proc.stdin.flush()


def _recv_ndjson(proc: subprocess.Popen[bytes]) -> dict:
    assert proc.stdout is not None
    line = proc.stdout.readline()
    if not line:
        stderr = proc.stderr.read().decode("utf-8", errors="replace") if proc.stderr else ""
        raise AssertionError(f"Unexpected EOF from server. stderr={stderr}")
    return json.loads(line.decode("utf-8"))


class TestTokenDietMCPLite(unittest.TestCase):
    def _spawn(self) -> subprocess.Popen[bytes]:
        return subprocess.Popen(
            [sys.executable, "-m", "tokendiet_mcp_lite"],
            cwd=str(PKG_ROOT),
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
        )

    def test_full_stdio_flow_ndjson(self) -> None:
        proc = self._spawn()
        try:
            # 1. initialize
            _send_ndjson(
                proc,
                {
                    "jsonrpc": "2.0",
                    "id": 1,
                    "method": "initialize",
                    "params": {"protocolVersion": "2024-11-05", "capabilities": {}, "clientInfo": {"name": "test"}},
                },
            )
            init_resp = _recv_ndjson(proc)
            self.assertEqual(init_resp["id"], 1)
            self.assertEqual(init_resp["result"]["serverInfo"]["name"], "tokendiet-mcp-lite")
            self.assertEqual(init_resp["result"]["protocolVersion"], "2024-11-05")

            # 2. notifications/initialized (must produce no reply)
            _send_ndjson(proc, {"jsonrpc": "2.0", "method": "notifications/initialized"})

            # 3. ping
            _send_ndjson(proc, {"jsonrpc": "2.0", "id": 2, "method": "ping"})
            ping_resp = _recv_ndjson(proc)
            self.assertEqual(ping_resp["id"], 2)
            self.assertEqual(ping_resp["result"], {})

            # 4. tools/list
            _send_ndjson(proc, {"jsonrpc": "2.0", "id": 3, "method": "tools/list"})
            tools_resp = _recv_ndjson(proc)
            tools = tools_resp["result"]["tools"]
            names = {t["name"] for t in tools}
            self.assertEqual(names, {"code_outline", "read_symbol", "compress_text", "summarize_large_file"})

            # 5. code_outline on server.py
            _send_ndjson(
                proc,
                {
                    "jsonrpc": "2.0",
                    "id": 4,
                    "method": "tools/call",
                    "params": {"name": "code_outline", "arguments": {"file_path": str(SERVER_FILE)}},
                },
            )
            outline_resp = _recv_ndjson(proc)
            self.assertFalse(outline_resp["result"]["isError"])
            outline_text = outline_resp["result"]["content"][0]["text"]
            self.assertIn("tool_code_outline", outline_text)
            self.assertIn("% saved", outline_text)

            # 6. read_symbol on server.py
            _send_ndjson(
                proc,
                {
                    "jsonrpc": "2.0",
                    "id": 5,
                    "method": "tools/call",
                    "params": {
                        "name": "read_symbol",
                        "arguments": {"file_path": str(SERVER_FILE), "symbol_name": "_estimate_pct"},
                    },
                },
            )
            sym_resp = _recv_ndjson(proc)
            self.assertFalse(sym_resp["result"]["isError"])
            sym_text = sym_resp["result"]["content"][0]["text"]
            self.assertIn("def _estimate_pct", sym_text)
            self.assertIn("% saved", sym_text)

            # 7. compress_text with ANSI + repeated noise + errors
            log_lines = ["\x1b[32mINFO start build\x1b[0m"]
            for i in range(120):
                log_lines.append("INFO downloading chunk ok")
                if i == 50:
                    log_lines.append("\x1b[31mERROR: connection reset by peer\x1b[0m")
            log_lines.append("INFO build finished")
            raw_log = "\n".join(log_lines)

            _send_ndjson(
                proc,
                {
                    "jsonrpc": "2.0",
                    "id": 6,
                    "method": "tools/call",
                    "params": {"name": "compress_text", "arguments": {"text": raw_log, "max_lines": 25}},
                },
            )
            comp_resp = _recv_ndjson(proc)
            self.assertFalse(comp_resp["result"]["isError"])
            comp_text = comp_resp["result"]["content"][0]["text"]
            self.assertIn("ERROR: connection reset by peer", comp_text)
            self.assertNotIn("\x1b[", comp_text)
            self.assertIn("% saved", comp_text)

            # 8. summarize_large_file on temp JSON & CSV
            with tempfile.TemporaryDirectory() as tmp:
                jpath = pathlib.Path(tmp) / "big.json"
                jpath.write_text(json.dumps([{"id": i, "name": f"item_{i}", "val": i * 2} for i in range(500)]), encoding="utf-8")
                _send_ndjson(
                    proc,
                    {
                        "jsonrpc": "2.0",
                        "id": 7,
                        "method": "tools/call",
                        "params": {"name": "summarize_large_file", "arguments": {"file_path": str(jpath), "max_lines": 20}},
                    },
                )
                sum_resp = _recv_ndjson(proc)
                self.assertFalse(sum_resp["result"]["isError"])
                sum_text = sum_resp["result"]["content"][0]["text"]
                self.assertIn("500 items", sum_text)
                self.assertIn("% saved", sum_text)

                cpath = pathlib.Path(tmp) / "data.csv"
                csv_body = "id,label,amount\n" + "\n".join(f"{i},row_{i},{i*3.5:.2f}" for i in range(200))
                cpath.write_text(csv_body, encoding="utf-8")
                _send_ndjson(
                    proc,
                    {
                        "jsonrpc": "2.0",
                        "id": 8,
                        "method": "tools/call",
                        "params": {"name": "summarize_large_file", "arguments": {"file_path": str(cpath), "max_lines": 20}},
                    },
                )
                csv_resp = _recv_ndjson(proc)
                self.assertFalse(csv_resp["result"]["isError"])
                csv_text = csv_resp["result"]["content"][0]["text"]
                self.assertIn("200 data rows", csv_text)
                self.assertIn("% saved", csv_text)

            # 9. EOF clean exit
            assert proc.stdin is not None
            proc.stdin.close()
            rc = proc.wait(timeout=5)
            self.assertEqual(rc, 0)
        finally:
            if proc.poll() is None:
                proc.kill()

    def test_content_length_framing(self) -> None:
        proc = self._spawn()
        try:
            assert proc.stdin is not None and proc.stdout is not None
            payload = json.dumps({"jsonrpc": "2.0", "id": 10, "method": "ping"}).encode("utf-8")
            proc.stdin.write(f"Content-Length: {len(payload)}\r\n\r\n".encode("ascii") + payload)
            proc.stdin.flush()

            hdr = proc.stdout.readline().decode("ascii")
            self.assertTrue(hdr.lower().startswith("content-length:"))
            length = int(hdr.split(":", 1)[1].strip())
            blank = proc.stdout.readline()
            self.assertEqual(blank, b"\r\n")
            body = json.loads(proc.stdout.read(length).decode("utf-8"))
            self.assertEqual(body["id"], 10)
            self.assertEqual(body["result"], {})

            proc.stdin.close()
            self.assertEqual(proc.wait(timeout=5), 0)
        finally:
            if proc.poll() is None:
                proc.kill()


if __name__ == "__main__":
    unittest.main()
