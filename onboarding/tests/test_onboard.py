"""Tests for the setup wizard. Standard library only:  python -m unittest discover onboarding/tests"""
from __future__ import annotations

import http.client
import json
import sys
import tempfile
import threading
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
import onboard  # noqa: E402


class ParseEnvTests(unittest.TestCase):
    def test_reads_values_and_skips_comments_and_blanks(self):
        text = "# comment\n\nA=1\nexport B = two \nC=\"quoted\"\nD='single'\nnot a line\n"
        self.assertEqual(onboard.parse_env(text), {"A": "1", "B": "two", "C": "quoted", "D": "single"})

    def test_keeps_equals_signs_inside_values(self):
        self.assertEqual(onboard.parse_env("KEY=abc=="), {"KEY": "abc=="})


class MergeEnvTests(unittest.TestCase):
    def test_new_file_gets_header_and_values(self):
        out = onboard.merge_env("", {"ANTHROPIC_API_KEY": "sk-ant-x", "OLLAMA_MODEL": None})
        self.assertTrue(out.startswith("# Azimuth settings"))
        self.assertIn("ANTHROPIC_API_KEY=sk-ant-x\n", out)
        self.assertNotIn("OLLAMA_MODEL", out)

    def test_replaces_in_place_removes_and_keeps_other_lines(self):
        text = "# mine\nDATABASE_URL=sqlite:///x\nANTHROPIC_API_KEY=old\nOLLAMA_MODEL=qwen\n"
        out = onboard.merge_env(text, {"ANTHROPIC_API_KEY": "new", "OLLAMA_MODEL": None, "GENAI_MIL_MODEL": "g"})
        self.assertEqual(out, "# mine\nDATABASE_URL=sqlite:///x\nANTHROPIC_API_KEY=new\nGENAI_MIL_MODEL=g\n")

    def test_commented_out_key_is_left_alone(self):
        out = onboard.merge_env("#ANTHROPIC_API_KEY=old\n", {"ANTHROPIC_API_KEY": "new"})
        self.assertEqual(out, "#ANTHROPIC_API_KEY=old\nANTHROPIC_API_KEY=new\n")


class BuildUpdatesTests(unittest.TestCase):
    def test_null_keeps_empty_removes_text_sets(self):
        updates = onboard.build_updates({"ANTHROPIC_API_KEY": None, "STARK_API_KEY": "",
                                         "ANTHROPIC_EFFORT": "high", "OLLAMA_MODEL": " qwen2.5:7b "})
        self.assertEqual(updates, {"STARK_API_KEY": None, "ANTHROPIC_EFFORT": "high", "OLLAMA_MODEL": "qwen2.5:7b"})

    def test_ignores_unmanaged_keys(self):
        self.assertEqual(onboard.build_updates({"DATABASE_URL": "postgres://evil"}), {})

    def test_rejects_newlines_spaces_and_quotes(self):
        for bad in ("abc\nRENDER=true", "has space", 'quo"te', "a#b"):
            with self.subTest(bad=bad), self.assertRaises(onboard.UserError):
                onboard.build_updates({"ANTHROPIC_API_KEY": bad})

    def test_rejects_unknown_effort_and_non_text(self):
        with self.assertRaises(onboard.UserError):
            onboard.build_updates({"ANTHROPIC_EFFORT": "turbo"})
        with self.assertRaises(onboard.UserError):
            onboard.build_updates({"OLLAMA_MODEL": 7})


class WriteAndConfigTests(unittest.TestCase):
    def test_write_then_public_config_masks_secrets(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / ".env"
            onboard.write_env({"ANTHROPIC_API_KEY": "sk-ant-fake-abcdefghijkl1234"}, path)
            config = onboard.public_config(onboard.read_env(path))
        self.assertEqual(config["ANTHROPIC_API_KEY"], {"set": True, "masked": "sk-a…1234"})
        self.assertEqual(config["STARK_API_KEY"], {"set": False, "masked": ""})
        self.assertEqual(config["ANTHROPIC_MODEL"], onboard.DEFAULTS["ANTHROPIC_MODEL"])
        self.assertEqual(config["OLLAMA_MODEL"], "")

    def test_short_secret_is_fully_masked(self):
        self.assertEqual(onboard.mask("short"), "••••")

    def test_read_env_missing_file_is_empty(self):
        self.assertEqual(onboard.read_env(Path(tempfile.gettempdir()) / "no-such-azimuth.env"), {})


class GenaiUrlTests(unittest.TestCase):
    def test_default_and_subdomain_allowed(self):
        self.assertEqual(onboard.genai_base_url({}), onboard.GENAI_DEFAULT_URL)
        self.assertEqual(onboard.genai_base_url({"GENAI_MIL_BASE_URL": "https://x.genai.mil/v1/"}),
                         "https://x.genai.mil/v1")

    def test_key_never_sent_off_genai_mil_or_over_http(self):
        for url in ("http://api.genai.mil/v1", "https://genai.mil.evil.com/v1", "https://u:p@api.genai.mil"):
            with self.subTest(url=url), self.assertRaises(onboard.UserError):
                onboard.genai_base_url({"GENAI_MIL_BASE_URL": url})


class ScanLinksTests(unittest.TestCase):
    def test_finds_verify_link_and_recipient(self):
        server = onboard.AppServer()
        server.port = 8000
        server._scan("WARNING:azimuth.email:[console email] to=cadet@westpoint.edu subject=Confirm your Azimuth account")
        server._scan("Confirm here: http://localhost:8000/verify#token=AbC_123-x")
        self.assertEqual(len(server.links), 1)
        self.assertEqual(server.links[0]["to"], "cadet@westpoint.edu")
        self.assertEqual(server.links[0]["kind"], "verify")
        self.assertEqual(server.links[0]["url"], "http://localhost:8000/verify#token=AbC_123-x")

    def test_newest_first_and_capped(self):
        server = onboard.AppServer()
        server.port = 8000
        for i in range(onboard.MAX_LINKS + 3):
            server._scan(f"http://localhost:8000/reset#token=t{i}")
        self.assertEqual(len(server.links), onboard.MAX_LINKS)
        self.assertTrue(server.links[0]["url"].endswith(f"t{onboard.MAX_LINKS + 2}"))

    def test_ignores_links_to_other_hosts(self):
        server = onboard.AppServer()
        server.port = 8000
        server._scan("http://evil.example/verify#token=abc")
        server._scan("http://localhost:8001/verify#token=abc")
        self.assertEqual(server.links, [])


def make_app(folder: Path) -> Path:
    (folder / "app").mkdir(parents=True)
    (folder / "app" / "main.py").write_text("")
    (folder / "requirements.txt").write_text("")
    return folder


class LocationTests(unittest.TestCase):
    """Setup must work wherever the Azimuth folder is put, on any computer."""

    def test_finds_app_next_to_launcher(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = make_app(Path(tmp) / "Azimuth")
            self.assertEqual(onboard.find_app_root(root), root)

    def test_finds_app_nested_beside_or_above(self):
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            nested = make_app(base / "outer" / "Azimuth")
            self.assertEqual(onboard.find_app_root(base / "outer"), nested)
            sibling = make_app(base / "copy2")
            (base / "launchers").mkdir()
            self.assertEqual(onboard.find_app_root(base / "launchers"), sibling)
            (sibling / "onboarding").mkdir()
            self.assertEqual(onboard.find_app_root(sibling / "onboarding"), sibling)

    def test_missing_app_explains_extract_all(self):
        with tempfile.TemporaryDirectory() as tmp:
            empty = Path(tmp)
            with mock.patch.object(onboard, "ROOT", onboard.find_app_root(empty)):
                problem = onboard.app_problem()
        self.assertIn("Extract All", problem)

    def test_each_copy_gets_its_own_environment(self):
        a, b = Path("/x/Azimuth"), Path("/y/Azimuth")
        self.assertNotEqual(onboard.install_id(a), onboard.install_id(b))
        self.assertEqual(onboard.install_id(a), onboard.install_id(Path("/x/Azimuth")))

    def test_packages_live_outside_the_azimuth_folder(self):
        self.assertNotIn(onboard.ROOT, onboard.VENV_DIR.parents)
        self.assertIn(onboard.user_home(), onboard.VENV_DIR.parents)

    def test_writable_detects_read_only_folder(self):
        with tempfile.TemporaryDirectory() as tmp:
            self.assertTrue(onboard.writable(Path(tmp)))
            self.assertFalse(onboard.writable(Path(tmp) / "does-not-exist"))

    def test_read_only_folder_moves_database_to_user_folder(self):
        captured = {}
        with tempfile.TemporaryDirectory() as tmp, \
                mock.patch.multiple(onboard, DATABASE_FILE=Path(tmp) / "azimuth.db", ENV_FILE=Path(tmp) / ".env"), \
                mock.patch.object(onboard, "deps_installed", return_value=True), \
                mock.patch.object(onboard, "app_problem", return_value=None), \
                mock.patch.object(onboard.Job, "start", lambda self, steps, env=None, on_success=None:
                                  captured.update(env=env) or True), \
                mock.patch.object(onboard.AppServer, "_watch", lambda *a: None):
            onboard.AppServer().start()
        self.assertEqual(captured["env"]["DATABASE_URL"], f"sqlite:///{(Path(tmp) / 'azimuth.db').as_posix()}")

    def test_install_refused_without_app_and_creates_nothing(self):
        with tempfile.TemporaryDirectory() as tmp, \
                mock.patch.multiple(onboard, ROOT=Path(tmp), REQUIREMENTS=Path(tmp) / "requirements.txt",
                                    VENV_DIR=Path(tmp) / "home" / "venv",
                                    DEPS_MARKER=Path(tmp) / "home" / "venv" / ".azimuth-deps"):
            with self.assertRaises(onboard.UserError):
                onboard.Wizard().start_install()
            self.assertFalse((Path(tmp) / "home").exists())

    def test_env_file_folder_is_created_on_save(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "new" / "dir" / ".env"
            onboard.write_env({"OLLAMA_MODEL": "qwen2.5:7b"}, path)
            self.assertEqual(onboard.read_env(path), {"OLLAMA_MODEL": "qwen2.5:7b"})


class LifecycleTests(unittest.TestCase):
    def test_user_stop_is_not_reported_as_crash(self):
        server = onboard.AppServer()
        server.state, server.port = "running", 8000
        server.stop()
        server._set_state(0, "failed")        # a stale watcher from the run that was stopped
        self.assertEqual(server.state, "stopped")

    def test_launch_refused_during_install(self):
        wizard = onboard.Wizard()
        wizard.install.status = "running"
        with self.assertRaises(onboard.UserError):
            wizard.launch()

    def test_utf16_env_is_readable(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / ".env"
            path.write_bytes("OLLAMA_MODEL=qwen2.5:7b\n".encode("utf-16"))
            self.assertEqual(onboard.read_env(path), {"OLLAMA_MODEL": "qwen2.5:7b"})
            onboard.write_env({"ANTHROPIC_EFFORT": "low"}, path)    # rewritten as UTF-8
            self.assertEqual(onboard.read_env(path), {"OLLAMA_MODEL": "qwen2.5:7b", "ANTHROPIC_EFFORT": "low"})
            self.assertFalse(path.with_name(".env.tmp").exists())

    @unittest.skipIf(onboard.IS_WINDOWS, "POSIX permissions")
    def test_env_is_owner_only(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / ".env"
            onboard.write_env({"ANTHROPIC_API_KEY": "sk-ant-fake-abcdefghijkl1234"}, path)
            self.assertEqual(path.stat().st_mode & 0o777, 0o600)


class JobTests(unittest.TestCase):
    def test_progress_lines_collapse(self):
        job = onboard.Job("t")
        for line in ("pulling manifest", "pulling 10%", "pulling 55%", "pulling 100%", "success"):
            job.log(line)
        self.assertEqual(job.snapshot()["lines"], ["pulling manifest", "pulling 100%", "success"])

    def test_console_that_cannot_encode_does_not_kill_job(self):
        job = onboard.Job("t", echo=True)
        with mock.patch("builtins.print", side_effect=UnicodeEncodeError("cp1252", "▸", 0, 1, "no")):
            job.start([("▸ step", [sys.executable, "-c", "print('ok')"], "")])
            for _ in range(200):
                if job.status != "running":
                    break
                threading.Event().wait(0.05)
        self.assertEqual(job.status, "ok")

    def test_unexpected_error_marks_job_failed(self):
        job = onboard.Job("t")
        job.start([("x", [sys.executable, "-c", "pass"], "")], on_success=lambda: 1 / 0)
        for _ in range(200):
            if job.status != "running":
                break
            threading.Event().wait(0.05)
        self.assertEqual(job.status, "failed")

    def test_runs_steps_and_reports_failure_hint(self):
        job = onboard.Job("t")
        job.start([("ok", [sys.executable, "-c", "print('hello')"], ""),
                   ("bad", [sys.executable, "-c", "import sys; sys.exit(3)"], "Try again.")])
        for _ in range(200):
            if job.status != "running":
                break
            threading.Event().wait(0.05)
        snap = job.snapshot()
        self.assertEqual(snap["status"], "failed")
        self.assertIn("hello", snap["lines"])
        self.assertTrue(any("exit code 3" in line and "Try again." in line for line in snap["lines"]))


class RunTestValidationTests(unittest.TestCase):
    def test_unknown_provider(self):
        with self.assertRaises(onboard.UserError):
            onboard.run_test({"provider": "openai"})

    def test_missing_key_asks_for_it(self):
        with mock.patch.object(onboard, "read_env", return_value={}), self.assertRaises(onboard.UserError):
            onboard.run_test({"provider": "anthropic", "key": ""})

    def test_anthropic_statuses(self):
        cases = [((401, None), "error"), ((200, {"data": [{"id": "claude-sonnet-5-5"}]}), "ok"),
                 ((200, {"data": [{"id": "other"}]}), "warn"), ((500, None), "error")]
        for response, level in cases:
            with self.subTest(response=response), mock.patch.object(onboard, "http_get_json", return_value=response):
                self.assertEqual(onboard.test_anthropic("k", "claude-sonnet-5-5")["level"], level)

    def test_ollama_needs_pull(self):
        with mock.patch.object(onboard, "http_get_json", return_value=(200, {"models": [{"name": "llama3:latest"}]})):
            r = onboard.test_ollama("qwen2.5:7b")
        self.assertEqual(r["level"], "warn")
        self.assertTrue(r["needs_pull"])


class HttpTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.port = onboard.free_port(range(18765, 18800))
        cls.httpd = onboard.make_server(cls.port)
        cls.thread = threading.Thread(target=cls.httpd.serve_forever, daemon=True)
        cls.thread.start()

    @classmethod
    def tearDownClass(cls):
        cls.httpd.shutdown()
        cls.httpd.server_close()

    def request(self, method, path, body=None, headers=None):
        conn = http.client.HTTPConnection("127.0.0.1", self.port, timeout=5)
        base = {"Host": f"127.0.0.1:{self.port}"}
        conn.request(method, path, body=json.dumps(body) if body is not None else None, headers={**base, **(headers or {})})
        resp = conn.getresponse()
        data = resp.read()
        conn.close()
        return resp.status, data, resp

    def auth(self):
        return {"X-Setup-Token": self.httpd.token, "Content-Type": "application/json"}

    def test_page_has_token_and_security_headers(self):
        status, data, resp = self.request("GET", "/")
        self.assertEqual(status, 200)
        self.assertIn(self.httpd.token.encode(), data)
        self.assertIn("script-src 'self'", resp.getheader("Content-Security-Policy"))

    def test_wrong_host_rejected(self):
        status, _, _ = self.request("GET", "/", headers={"Host": "evil.example:80"})
        self.assertEqual(status, 403)

    def test_api_needs_token(self):
        self.assertEqual(self.request("GET", "/api/state")[0], 403)
        status, data, _ = self.request("GET", "/api/state", headers=self.auth())
        self.assertEqual(status, 200)
        self.assertIn("deps", json.loads(data))

    def test_cross_origin_post_rejected(self):
        headers = {**self.auth(), "Origin": "http://evil.example"}
        self.assertEqual(self.request("POST", "/api/stop", {}, headers)[0], 403)

    def test_save_writes_env_and_never_returns_secret(self):
        with tempfile.TemporaryDirectory() as tmp, mock.patch.object(onboard, "ENV_FILE", Path(tmp) / ".env"):
            key = "sk-ant-fake-secretsecretsecret9999"
            status, data, _ = self.request("POST", "/api/save", {"ANTHROPIC_API_KEY": key}, self.auth())
            self.assertEqual(status, 200)
            self.assertNotIn(key.encode(), data)
            self.assertEqual(onboard.read_env()["ANTHROPIC_API_KEY"], key)

    def test_bad_input_gives_400_with_message(self):
        status, data, _ = self.request("POST", "/api/save", {"ANTHROPIC_EFFORT": "turbo"}, self.auth())
        self.assertEqual(status, 400)
        self.assertIn("effort", json.loads(data)["message"])

    def test_launch_without_deps_is_refused(self):
        with mock.patch.object(onboard, "deps_installed", return_value=False), \
                mock.patch.object(onboard, "app_problem", return_value=None):
            status, data, _ = self.request("POST", "/api/launch", {}, self.auth())
        self.assertEqual(status, 400)
        self.assertIn("Install", json.loads(data)["message"])


if __name__ == "__main__":
    unittest.main()
