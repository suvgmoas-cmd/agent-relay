import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT_DIR = Path(__file__).resolve().parent.parent
RELAY_PY = ROOT_DIR / "relay.py"


class RelayTests(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.tmp_path = Path(self.tmp.name)
        self.hub = self.tmp_path / "hub"
        self.proj = self.tmp_path / "project"
        self.proj.mkdir(parents=True, exist_ok=True)

    def tearDown(self) -> None:
        self.tmp.cleanup()

    def run_cli(self, *args: str, stdin_text: str | None = None) -> subprocess.CompletedProcess[str]:
        env = os.environ.copy()
        env["AGENT_RELAY_HOME"] = str(self.hub)
        env["PYTHONIOENCODING"] = "utf-8"
        return subprocess.run(
            [sys.executable, str(RELAY_PY), *args],
            input=stdin_text,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            env=env,
            timeout=15,
        )

    def test_01_init_idempotent(self) -> None:
        r1 = self.run_cli("init")
        self.assertEqual(r1.returncode, 0, r1.stderr)
        self.assertTrue((self.hub / "handoffs" / "active").is_dir())
        self.assertTrue((self.hub / "handoffs" / "completed").is_dir())
        self.assertTrue((self.hub / "ACTIVE_TASKS.md").is_file())

        r2 = self.run_cli("init")
        self.assertEqual(r2.returncode, 0, r2.stderr)

    def test_02_new_slug_collision_and_board_table(self) -> None:
        body_file = self.tmp_path / "body.md"
        body_file.write_text(
            "# 当前目标\n测试新建交接单。\n\n"
            "# 当前进度\n- [x] 初始化\n\n"
            "# 已确认决策与约束\n无\n\n"
            "# 已产生的成果\n无\n\n"
            "# 下一步\n1. 编辑 README.md 完成文档\n\n"
            "# 未解决问题与风险\n无\n\n"
            "# 对话追溯\n- 来源：codex\n",
            encoding="utf-8",
        )
        r1 = self.run_cli(
            "new",
            "--title",
            "My Feature!! Build",
            "--owner",
            "codex",
            "--project",
            str(self.proj),
            "--body-file",
            str(body_file),
        )
        self.assertEqual(r1.returncode, 0, r1.stderr)
        self.assertIn("my-feature-build-", r1.stdout)

        r2 = self.run_cli(
            "new",
            "--title",
            "My Feature!! Build",
            "--owner",
            "claude",
            "--project",
            str(self.proj),
            "--body-file",
            str(body_file),
        )
        self.assertEqual(r2.returncode, 0, r2.stderr)
        self.assertIn("-2", r2.stdout)

        board_text = (self.hub / "ACTIVE_TASKS.md").read_text(encoding="utf-8")
        self.assertIn("my-feature-build-", board_text)
        self.assertIn("编辑 README.md 完成文档", board_text)
        self.assertIn("handoffs/active/", board_text)

    def test_03_secret_guardrail_blocks_writes(self) -> None:
        # Build dummy test tokens dynamically so static scanners do not misread test fixtures.
        fake_sk = "sk-" + ("A1b2C3d4E5" * 3)
        fake_g = "AIza" + ("Xy98Zw76Vu54" * 3)
        fake_pem = "-----BEGIN RSA " + "PRIVATE KEY-----"

        for idx, payload in enumerate((fake_sk, fake_g, fake_pem), 1):
            bad_body = self.tmp_path / f"bad_{idx}.md"
            bad_body.write_text(f"# 当前目标\n测试拦截 {payload}\n\n# 下一步\n1. 修复\n", encoding="utf-8")
            res = self.run_cli(
                "new",
                "--title",
                f"secret-test-{idx}",
                "--owner",
                "claude",
                "--body-file",
                str(bad_body),
            )
            self.assertEqual(res.returncode, 2, f"Expected exit code 2 for secret case {idx}, got {res.returncode}")
            self.assertIn("[BLOCKED]", res.stderr)

        active_files = list((self.hub / "handoffs" / "active").glob("*.md"))
        self.assertEqual(active_files, [])

    def test_04_board_listing_and_status_filter(self) -> None:
        self.run_cli("new", "--title", "alpha-task", "--owner", "codex", "--status", "active")
        self.run_cli("new", "--title", "beta-task", "--owner", "claude", "--status", "blocked")

        all_json = self.run_cli("board", "--json")
        self.assertEqual(all_json.returncode, 0, all_json.stderr)
        items = json.loads(all_json.stdout)
        self.assertEqual(len(items), 2)

        blocked = self.run_cli("board", "--status", "blocked")
        self.assertEqual(blocked.returncode, 0, blocked.stderr)
        self.assertIn("beta-task-", blocked.stdout)
        self.assertNotIn("alpha-task-", blocked.stdout)

    def test_05_show_verifies_existing_and_missing_artifacts(self) -> None:
        real_file = self.proj / "output.txt"
        real_file.write_text("hello", encoding="utf-8")
        missing_file = self.proj / "ghost.txt"

        body = (
            "# 当前目标\n校验成果\n\n"
            f"# 已产生的成果\n- `{real_file}`（已生成）\n- `{missing_file}`（未生成）\n\n"
            "# 下一步\n1. 继续检查\n"
        )
        r_new = self.run_cli(
            "new",
            "--title",
            "verify-paths",
            "--owner",
            "antigravity",
            "--project",
            str(self.proj),
            "--body-file",
            "-",
            stdin_text=body,
        )
        self.assertEqual(r_new.returncode, 0, r_new.stderr)
        task_id = r_new.stdout.splitlines()[0].split(": ", 1)[1].strip()

        r_show = self.run_cli("show", task_id)
        self.assertEqual(r_show.returncode, 0, r_show.stderr)
        self.assertIn("[OK]", r_show.stdout)
        self.assertIn("output.txt", r_show.stdout)
        self.assertIn("[MISSING]", r_show.stdout)
        self.assertIn("ghost.txt", r_show.stdout)

    def test_06_claim_updates_owner_and_board(self) -> None:
        r_new = self.run_cli("new", "--title", "handoff-demo", "--owner", "codex", "--project", str(self.proj))
        task_id = r_new.stdout.splitlines()[0].split(": ", 1)[1].strip()

        r_claim = self.run_cli("claim", task_id, "--owner", "claude")
        self.assertEqual(r_claim.returncode, 0, r_claim.stderr)
        self.assertIn("Claimed", r_claim.stdout)
        self.assertIn("codex -> claude", r_claim.stdout)

        handoff_text = (self.hub / "handoffs" / "active" / f"{task_id}.md").read_text(encoding="utf-8")
        self.assertIn("owner: claude", handoff_text)
        board_text = (self.hub / "ACTIVE_TASKS.md").read_text(encoding="utf-8")
        self.assertIn("| claude |", board_text)

    def test_07_update_modifies_without_duplicating_board_rows(self) -> None:
        r_new = self.run_cli("new", "--title", "update-demo", "--owner", "claude")
        task_id = r_new.stdout.splitlines()[0].split(": ", 1)[1].strip()

        r_upd = self.run_cli(
            "update",
            task_id,
            "--status",
            "awaiting_review",
            "--body-file",
            "-",
            stdin_text="# 当前目标\n已更新\n\n# 下一步\n1. 等用户验收\n",
        )
        self.assertEqual(r_upd.returncode, 0, r_upd.stderr)

        board_lines = (self.hub / "ACTIVE_TASKS.md").read_text(encoding="utf-8").splitlines()
        matches = [ln for ln in board_lines if task_id in ln]
        self.assertEqual(len(matches), 1)
        self.assertIn("awaiting_review", matches[0])
        self.assertIn("等用户验收", matches[0])

    def test_08_finish_archives_and_removes_from_board(self) -> None:
        r_new = self.run_cli("new", "--title", "done-demo", "--owner", "codex")
        task_id = r_new.stdout.splitlines()[0].split(": ", 1)[1].strip()

        r_fin = self.run_cli("finish", task_id, "--reason", "done")
        self.assertEqual(r_fin.returncode, 0, r_fin.stderr)
        self.assertFalse((self.hub / "handoffs" / "active" / f"{task_id}.md").exists())
        completed_file = self.hub / "handoffs" / "completed" / f"{task_id}.md"
        self.assertTrue(completed_file.is_file())
        self.assertIn("status: done", completed_file.read_text(encoding="utf-8"))

        board_text = (self.hub / "ACTIVE_TASKS.md").read_text(encoding="utf-8")
        self.assertNotIn(task_id, board_text)

    def test_09_rescue_scans_and_tails_mock_logs(self) -> None:
        mock_root = self.tmp_path / "mock_sessions"
        # Mock Claude JSONL
        claude_log = mock_root / "projects" / "demo" / "sess1.jsonl"
        claude_log.parent.mkdir(parents=True, exist_ok=True)
        claude_log.write_text(
            "\n".join(
                [
                    json.dumps({"type": "user", "message": {"role": "user", "content": "请帮我写脚本"}}),
                    json.dumps(
                        {
                            "type": "assistant",
                            "message": {"role": "assistant", "content": [{"type": "text", "text": "已写好 app.py，待测"}]},
                        }
                    ),
                ]
            ),
            encoding="utf-8",
        )

        # Mock Codex JSONL
        codex_log = mock_root / "sessions" / "2026" / "rollout-1.jsonl"
        codex_log.parent.mkdir(parents=True, exist_ok=True)
        codex_log.write_text(
            json.dumps(
                {
                    "type": "response_item",
                    "payload": {
                        "type": "message",
                        "role": "assistant",
                        "content": [{"type": "output_text", "text": "Codex 已完成接口改造"}],
                    },
                }
            ),
            encoding="utf-8",
        )

        # Mock Antigravity transcript JSONL
        agy_log = mock_root / "brain" / "conv-1" / ".system_generated" / "logs" / "transcript.jsonl"
        agy_log.parent.mkdir(parents=True, exist_ok=True)
        agy_log.write_text(
            json.dumps({"role": "model", "content": "Antigravity 已更新 README.md"}),
            encoding="utf-8",
        )

        for src, expected_file, expected_text in (
            ("claude", claude_log, "已写好 app.py，待测"),
            ("codex", codex_log, "Codex 已完成接口改造"),
            ("antigravity", agy_log, "Antigravity 已更新 README.md"),
        ):
            r_list = self.run_cli("rescue", "--from", src, "--root", str(mock_root))
            self.assertEqual(r_list.returncode, 0, r_list.stderr)
            self.assertIn(expected_file.name, r_list.stdout)

            r_tail = self.run_cli("rescue", "--tail", str(expected_file), "--lines", "10")
            self.assertEqual(r_tail.returncode, 0, r_tail.stderr)
            self.assertIn(expected_text, r_tail.stdout)


if __name__ == "__main__":
    unittest.main()
